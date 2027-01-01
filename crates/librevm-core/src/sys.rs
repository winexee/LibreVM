use crate::model::FirmwareType;
use crate::storage::StoragePaths;
use anyhow::{Context, Result};
#[cfg(target_family = "unix")]
use nix::unistd::access;
use std::collections::HashSet;
use std::fs;
#[cfg(target_family = "unix")]
use std::os::unix::fs::{FileTypeExt, PermissionsExt};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use sysinfo::{CpuRefreshKind, MemoryRefreshKind, RefreshKind, System};

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn new_hidden_command(program: &Path) -> Command {
    #[cfg(windows)]
    {
        let mut cmd = Command::new(program);
        cmd.creation_flags(CREATE_NO_WINDOW);
        cmd
    }
    #[cfg(not(windows))]
    {
        Command::new(program)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum WindowsDisplayBackend {
    Gtk,
    Sdl,
    Vnc,
}

impl WindowsDisplayBackend {
    pub fn protocol_name(self) -> &'static str {
        match self {
            WindowsDisplayBackend::Gtk => "gtk",
            WindowsDisplayBackend::Sdl => "sdl",
            WindowsDisplayBackend::Vnc => "vnc",
        }
    }
}

pub fn select_windows_display_from_help(help_output: &str) -> WindowsDisplayBackend {
    let mut has_gtk = false;
    let mut has_sdl = false;
    for line in help_output.lines() {
        let token = line.trim().to_lowercase();
        if token == "gtk" || token.starts_with("gtk ") || token.starts_with("gtk,") {
            has_gtk = true;
        } else if token == "sdl" || token.starts_with("sdl ") || token.starts_with("sdl,") {
            has_sdl = true;
        }
    }
    if has_gtk {
        WindowsDisplayBackend::Gtk
    } else if has_sdl {
        WindowsDisplayBackend::Sdl
    } else {
        WindowsDisplayBackend::Vnc
    }
}

pub fn detect_windows_display_backend(qemu_binary: &Path) -> WindowsDisplayBackend {
    let Ok(output) = new_hidden_command(qemu_binary)
        .args(["-display", "help"])
        .output()
    else {
        return WindowsDisplayBackend::Vnc;
    };
    if !output.status.success() {
        return WindowsDisplayBackend::Vnc;
    }
    let combined = format!(
        "{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    select_windows_display_from_help(&combined)
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct HostInfo {
    pub cpu_cores: usize,
    pub total_memory_mb: u64,
    pub available_memory_mb: u64,
    #[serde(default)]
    pub storage_free_bytes: Option<u64>,
    #[serde(default)]
    pub storage_free_gb: Option<f64>,
    pub kvm_available: bool,
    pub kvm_accessible: bool,
    pub qemu_binary: Option<PathBuf>,
    pub qemu_img_binary: Option<PathBuf>,
    pub ovmf_code_paths: Vec<PathBuf>,
    pub ovmf_vars_paths: Vec<PathBuf>,
}

/// Find the nearest existing ancestor directory of `path` and return available free bytes on its
/// filesystem. Returns `None` if unavailable or on error (never fabricates a fallback number).
pub fn detect_storage_free_bytes(path: &Path) -> Option<u64> {
    let mut probe = path;
    while !probe.exists() {
        probe = probe.parent()?;
    }
    let dir = if probe.is_dir() {
        probe
    } else {
        probe.parent()?
    };
    detect_storage_free_bytes_os(dir)
}

#[cfg(unix)]
#[allow(clippy::useless_conversion)]
fn detect_storage_free_bytes_os(path: &Path) -> Option<u64> {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;

    let c_path = CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut stat: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: `c_path` is NUL-terminated and `stat` is a valid writable `libc::statvfs`.
    let rc = unsafe { libc::statvfs(c_path.as_ptr(), &mut stat) };
    if rc != 0 {
        return None;
    }
    let frsize = u64::try_from(stat.f_frsize).ok().unwrap_or(0);
    let bsize = u64::try_from(stat.f_bsize).ok().unwrap_or(0);
    let bavail = u64::try_from(stat.f_bavail).ok()?;
    let block_size = if frsize > 0 { frsize } else { bsize };
    Some(bavail.saturating_mul(block_size))
}

#[cfg(windows)]
fn detect_storage_free_bytes_os(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;

    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(
            lp_directory_name: *const u16,
            lp_free_bytes_available_to_caller: *mut u64,
            lp_total_number_of_bytes: *mut u64,
            lp_total_number_of_free_bytes: *mut u64,
        ) -> i32;
    }

    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut avail: u64 = 0;
    let mut total: u64 = 0;
    let mut total_free: u64 = 0;
    // SAFETY: `wide` is a valid NUL-terminated UTF-16 string and output pointers are valid.
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut avail, &mut total, &mut total_free) };
    if ok != 0 {
        Some(avail)
    } else {
        None
    }
}

#[cfg(not(any(unix, windows)))]
fn detect_storage_free_bytes_os(_path: &Path) -> Option<u64> {
    None
}

fn bytes_to_gb_rounded(bytes: u64) -> f64 {
    let gb = (bytes as f64) / (1024.0 * 1024.0 * 1024.0);
    (gb * 10.0).round() / 10.0
}

fn is_excluded_ovmf_path(path: &Path) -> bool {
    let lower = path.to_string_lossy().to_lowercase();
    let file_name = path
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();

    // QEMU/EDK2 uses `edk2-i386-vars.fd` as the shared writable variable store for x86_64 guests.
    if file_name == "edk2-i386-vars.fd" {
        return false;
    }

    let tokens: Vec<&str> = lower
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|s| !s.is_empty())
        .collect();
    let excluded = [
        "aarch64",
        "arm",
        "arm64",
        "armhf",
        "armvirt",
        "ia32",
        "i386",
        "riscv",
        "riscv64",
        "loongarch",
        "loongarch64",
        "ppc",
        "ppc64",
        "s390",
        "s390x",
        "amdsev",
        "inteltdx",
        "tdx",
        "sev",
        "csm",
    ];
    tokens.iter().any(|t| excluded.contains(t))
}

fn ovmf_priority_score(code: &Path, vars: &Path) -> (u8, u8, String) {
    let code_name = code
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let vars_name = vars
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();

    let is_secboot = code_name.contains("secboot")
        || vars_name.contains("secboot")
        || code_name.contains("secure");
    let is_special = code_name.contains("snakeoil")
        || vars_name.contains("snakeoil")
        || code_name.contains(".ms.")
        || vars_name.contains(".ms.")
        || code_name.contains("cc")
        || vars_name.contains("cc");

    let tier = if !is_secboot && !is_special {
        0
    } else if is_secboot && !code_name.contains("snakeoil") && !vars_name.contains("snakeoil") {
        1
    } else {
        2
    };

    let sub_tier = if code_name.contains("ovmf") && code_name.contains("4m") {
        0
    } else if code_name.contains("ovmf") {
        1
    } else if code_name.contains("edk2") {
        2
    } else {
        3
    };

    (tier, sub_tier, code.to_string_lossy().to_string())
}

fn matching_vars_candidates(code: &Path) -> Vec<PathBuf> {
    let Some(parent) = code.parent() else {
        return Vec::new();
    };
    let Some(file_name) = code.file_name().and_then(|n| n.to_str()) else {
        return Vec::new();
    };

    let mut candidates = Vec::new();

    if file_name.contains("CODE") {
        candidates.push(parent.join(file_name.replacen("CODE", "VARS", 1)));
    }
    if file_name.contains("code") {
        candidates.push(parent.join(file_name.replacen("code", "vars", 1)));
    }

    let lower = file_name.to_lowercase();
    if lower.contains("secboot") {
        let stripped = file_name
            .replace(".secboot", "")
            .replace("_secboot", "")
            .replace("-secboot", "");
        if stripped.contains("CODE") {
            candidates.push(parent.join(stripped.replacen("CODE", "VARS", 1)));
        }
        if stripped.contains("code") {
            candidates.push(parent.join(stripped.replacen("code", "vars", 1)));
        }
    }

    // QEMU's upstream/MSYS2 EDK2 x86_64 code pairs with `edk2-i386-vars.fd`
    if lower.starts_with("edk2-x86_64-") {
        candidates.push(parent.join("edk2-i386-vars.fd"));
    }

    candidates
}

#[cfg(windows)]
fn detect_windows_whpx() -> (bool, bool) {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;

    const WHV_CAPABILITY_CODE_HYPERVISOR_PRESENT: u32 = 0;
    const E_ACCESSDENIED: i32 = 0x8007_0005u32 as i32;

    type WhvGetCapabilityFn = unsafe extern "system" fn(
        capability_code: u32,
        capability_buffer: *mut core::ffi::c_void,
        capability_buffer_size_in_bytes: u32,
        written_size_in_bytes: *mut u32,
    ) -> i32;

    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryW(lp_lib_file_name: *const u16) -> *mut core::ffi::c_void;
        fn GetProcAddress(
            h_module: *mut core::ffi::c_void,
            lp_proc_name: *const u8,
        ) -> *const core::ffi::c_void;
        fn FreeLibrary(h_lib_module: *mut core::ffi::c_void) -> i32;
    }

    let dll_name: Vec<u16> = OsStr::new("WinHvPlatform.dll")
        .encode_wide()
        .chain(Some(0))
        .collect();
    // SAFETY: Null-terminated UTF-16 DLL name; handle is freed before returning.
    let module = unsafe { LoadLibraryW(dll_name.as_ptr()) };
    if module.is_null() {
        return (false, false);
    }

    let proc_ptr = unsafe { GetProcAddress(module, c"WHvGetCapability".as_ptr().cast::<u8>()) };
    let result = if proc_ptr.is_null() {
        (false, false)
    } else {
        // SAFETY: Signature matches WinHvPlatform.h `WHvGetCapability`.
        let whv_get_cap: WhvGetCapabilityFn = unsafe { std::mem::transmute(proc_ptr) };
        let mut present: u32 = 0;
        let mut written: u32 = 0;
        let hr = unsafe {
            whv_get_cap(
                WHV_CAPABILITY_CODE_HYPERVISOR_PRESENT,
                (&mut present as *mut u32).cast(),
                std::mem::size_of::<u32>() as u32,
                &mut written,
            )
        };
        if hr == 0 && present != 0 {
            (true, true)
        } else if hr == E_ACCESSDENIED {
            (true, false)
        } else {
            (false, false)
        }
    };

    unsafe {
        FreeLibrary(module);
    }
    result
}

pub fn binary_filename(base_name: &str) -> String {
    if cfg!(windows) && !base_name.to_lowercase().ends_with(".exe") {
        format!("{base_name}.exe")
    } else {
        base_name.to_string()
    }
}

/// Resolve a tool binary using strict priority:
/// 1. Explicit env override (`env_override`)
/// 2. Bundled app directories (`bundled_dirs`)
/// 3. Standard system directories (`system_dirs`)
/// 4. Optional `PATH` fallback via `which`
pub fn resolve_binary_with_priority(
    env_override: Option<&Path>,
    bundled_dirs: &[&Path],
    system_dirs: &[&Path],
    base_name: &str,
    allow_path_fallback: bool,
) -> Option<PathBuf> {
    if let Some(env_path) = env_override {
        if !env_path.as_os_str().is_empty() && env_path.is_file() {
            return Some(env_path.to_path_buf());
        }
    }

    let file_name = binary_filename(base_name);
    for dir in bundled_dirs.iter().chain(system_dirs.iter()) {
        let candidate = dir.join(&file_name);
        if candidate.is_file() {
            return Some(candidate);
        }
        // Also check bare name (useful in cross-platform unit tests)
        if file_name != base_name {
            let bare = dir.join(base_name);
            if bare.is_file() {
                return Some(bare);
            }
        }
    }

    if allow_path_fallback {
        if let Ok(found) = which::which(base_name) {
            return Some(found);
        }
    }

    None
}

fn bundled_binary_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            dirs.push(exe_dir.join("qemu"));
            dirs.push(exe_dir.join("runtime").join("bin"));
            dirs.push(exe_dir.to_path_buf());
            if let Some(repo_root) = exe_dir.parent().and_then(Path::parent) {
                dirs.push(
                    repo_root
                        .join("build")
                        .join("windows")
                        .join("runtime")
                        .join("bin"),
                );
            }
        }
    }
    #[cfg(unix)]
    {
        dirs.push(PathBuf::from("/opt/librevm/bin"));
    }
    dirs
}

fn system_binary_dirs() -> Vec<PathBuf> {
    #[cfg(windows)]
    {
        vec![
            PathBuf::from(r"C:\Program Files\qemu"),
            PathBuf::from(r"C:\Program Files (x86)\qemu"),
            PathBuf::from(r"C:\msys64\ucrt64\bin"),
            PathBuf::from(r"C:\msys64\mingw64\bin"),
        ]
    }
    #[cfg(not(windows))]
    {
        Vec::new()
    }
}

pub fn find_tool_binary(env_var: &str, base_name: &str) -> Option<PathBuf> {
    let env_override = std::env::var_os(env_var).map(PathBuf::from);
    let bundled = bundled_binary_dirs();
    let system = system_binary_dirs();
    let bundled_refs: Vec<&Path> = bundled.iter().map(PathBuf::as_path).collect();
    let system_refs: Vec<&Path> = system.iter().map(PathBuf::as_path).collect();
    resolve_binary_with_priority(
        env_override.as_deref(),
        &bundled_refs,
        &system_refs,
        base_name,
        true,
    )
}

pub fn find_xorriso_binary() -> Option<PathBuf> {
    find_tool_binary("LIBREVM_XORRISO_BIN", "xorriso")
}

impl HostInfo {
    pub fn detect() -> Result<Self> {
        let storage_path = StoragePaths::new().ok().map(|s| s.vms_dir);
        Self::detect_for_storage(storage_path.as_deref())
    }

    pub fn detect_for_storage(storage_path: Option<&Path>) -> Result<Self> {
        let mut sys = System::new_with_specifics(
            RefreshKind::new()
                .with_cpu(CpuRefreshKind::everything())
                .with_memory(MemoryRefreshKind::everything()),
        );
        sys.refresh_cpu_all();
        sys.refresh_memory();

        let cpu_cores = sys.cpus().len();
        let total_memory_mb = sys.total_memory() / (1024 * 1024);
        let available_memory_mb = sys.available_memory() / (1024 * 1024);
        let storage_free_bytes = storage_path.and_then(detect_storage_free_bytes);
        let storage_free_gb = storage_free_bytes.map(bytes_to_gb_rounded);

        let (kvm_available, kvm_accessible) = {
            #[cfg(target_family = "unix")]
            {
                let avail = Path::new("/dev/kvm").exists();
                let acc = avail
                    && access(
                        Path::new("/dev/kvm"),
                        nix::unistd::AccessFlags::R_OK | nix::unistd::AccessFlags::W_OK,
                    )
                    .is_ok();
                (avail, acc)
            }
            #[cfg(windows)]
            {
                detect_windows_whpx()
            }
            #[cfg(not(any(target_family = "unix", windows)))]
            {
                (false, false)
            }
        };

        let qemu_binary = find_tool_binary("LIBREVM_QEMU_BIN", "qemu-system-x86_64");
        let qemu_img_binary = find_tool_binary("LIBREVM_QEMU_IMG_BIN", "qemu-img");

        let (ovmf_code_paths, ovmf_vars_paths) = Self::find_ovmf_paths();

        Ok(Self {
            cpu_cores,
            total_memory_mb,
            available_memory_mb,
            storage_free_bytes,
            storage_free_gb,
            kvm_available,
            kvm_accessible,
            qemu_binary,
            qemu_img_binary,
            ovmf_code_paths,
            ovmf_vars_paths,
        })
    }

    pub fn preferred_accelerator(&self) -> &'static str {
        if self.kvm_available && self.kvm_accessible {
            if cfg!(target_os = "windows") {
                "whpx"
            } else if cfg!(target_os = "linux") {
                "kvm"
            } else {
                "tcg"
            }
        } else {
            "tcg"
        }
    }

    pub fn find_ovmf_paths_in_dirs(search_dirs: &[&Path]) -> (Vec<PathBuf>, Vec<PathBuf>) {
        let mut seen = HashSet::new();
        let mut raw_codes: Vec<(usize, PathBuf)> = Vec::new();
        let mut raw_vars: Vec<(usize, PathBuf)> = Vec::new();

        fn search_dir_recursive(
            dir: &Path,
            dir_idx: usize,
            seen: &mut HashSet<PathBuf>,
            code_paths: &mut Vec<(usize, PathBuf)>,
            vars_paths: &mut Vec<(usize, PathBuf)>,
        ) {
            if !dir.exists() || !dir.is_dir() {
                return;
            }
            if let Ok(entries) = fs::read_dir(dir) {
                for entry in entries.flatten() {
                    let full_path = entry.path();
                    if full_path.is_dir() {
                        if !is_excluded_ovmf_path(&full_path) {
                            search_dir_recursive(&full_path, dir_idx, seen, code_paths, vars_paths);
                        }
                        continue;
                    }

                    let file_name = entry.file_name().to_string_lossy().to_lowercase();
                    if !file_name.ends_with(".fd") || is_excluded_ovmf_path(&full_path) {
                        continue;
                    }

                    if !seen.insert(full_path.clone()) {
                        continue;
                    }

                    if file_name.contains("code") {
                        code_paths.push((dir_idx, full_path));
                    } else if file_name.contains("vars") {
                        vars_paths.push((dir_idx, full_path));
                    }
                }
            }
        }

        for (dir_idx, dir) in search_dirs.iter().enumerate() {
            search_dir_recursive(dir, dir_idx, &mut seen, &mut raw_codes, &mut raw_vars);
        }

        let vars_set: HashSet<PathBuf> = raw_vars.iter().map(|(_, p)| p.clone()).collect();
        let mut pairs: Vec<(usize, PathBuf, PathBuf)> = Vec::new();

        for (dir_idx, code) in &raw_codes {
            if let Some(matched_vars) = matching_vars_candidates(code)
                .into_iter()
                .find(|candidate| vars_set.contains(candidate) || candidate.is_file())
            {
                pairs.push((*dir_idx, code.clone(), matched_vars));
            }
        }

        pairs.sort_by_key(|(dir_idx, code, vars)| {
            let (tier, sub_tier, name) = ovmf_priority_score(code, vars);
            (*dir_idx, tier, sub_tier, name)
        });
        pairs.dedup_by(|a, b| a.1 == b.1 && a.2 == b.2);

        if !pairs.is_empty() {
            let (codes, vars): (Vec<PathBuf>, Vec<PathBuf>) =
                pairs.into_iter().map(|(_, c, v)| (c, v)).unzip();
            return (codes, vars);
        }

        raw_codes.sort();
        raw_vars.sort();
        (
            raw_codes.into_iter().map(|(_, p)| p).collect(),
            raw_vars.into_iter().map(|(_, p)| p).collect(),
        )
    }

    fn find_ovmf_paths() -> (Vec<PathBuf>, Vec<PathBuf>) {
        let mut owned_dirs: Vec<PathBuf> = Vec::new();

        // 1. Explicit environment override
        if let Some(env_dirs) = std::env::var_os("LIBREVM_OVMF_DIR") {
            for dir in std::env::split_paths(&env_dirs) {
                if !dir.as_os_str().is_empty() {
                    owned_dirs.push(dir);
                }
            }
        }

        // 2. Bundled application directories relative to exe
        if let Ok(exe) = std::env::current_exe() {
            if let Some(exe_dir) = exe.parent() {
                owned_dirs.push(exe_dir.join("share").join("OVMF"));
                owned_dirs.push(exe_dir.join("share").join("qemu"));
                owned_dirs.push(exe_dir.join("runtime").join("share").join("qemu"));
                owned_dirs.push(exe_dir.join("runtime").join("share").join("OVMF"));
                owned_dirs.push(exe_dir.join("qemu").join("share"));
                if let Some(repo_root) = exe_dir.parent().and_then(Path::parent) {
                    owned_dirs.push(
                        repo_root
                            .join("build")
                            .join("windows")
                            .join("runtime")
                            .join("share")
                            .join("qemu"),
                    );
                }
            }
        }

        // 3. Platform system directories
        #[cfg(windows)]
        {
            for dir in [
                r"C:\Program Files\qemu\share",
                r"C:\Program Files\qemu",
                r"C:\msys64\ucrt64\share\qemu",
                r"C:\msys64\mingw64\share\qemu",
            ] {
                owned_dirs.push(PathBuf::from(dir));
            }
        }

        #[cfg(not(windows))]
        {
            for dir in [
                "/opt/librevm/share/OVMF",
                "/opt/librevm/share/qemu",
                "/usr/share/OVMF",
                "/usr/share/edk2",
                "/usr/share/edk2/ovmf",
                "/usr/share/edk2/x64",
                "/usr/share/edk2-ovmf",
                "/usr/lib/edk2",
                "/usr/lib/edk2/ovmf",
                "/usr/share/qemu",
                "/usr/share/qemu/firmware",
            ] {
                owned_dirs.push(PathBuf::from(dir));
            }
        }

        let search_dirs: Vec<&Path> = owned_dirs.iter().map(PathBuf::as_path).collect();
        Self::find_ovmf_paths_in_dirs(&search_dirs)
    }

    pub fn validate_firmware(&self, firmware: FirmwareType) -> Result<PathBuf> {
        match firmware {
            FirmwareType::UEFI => {
                let code = self.ovmf_code_paths.first().cloned().context(
                    "UEFI firmware (OVMF_CODE.fd / edk2-x86_64-code.fd) not found. Install OVMF/EDK2 firmware.",
                )?;
                if self.ovmf_vars_paths.is_empty() {
                    anyhow::bail!(
                        "UEFI firmware variables (OVMF_VARS.fd / edk2-i386-vars.fd) not found. Install OVMF/EDK2 firmware."
                    );
                }
                Ok(code)
            }
            FirmwareType::BIOS => Ok(PathBuf::from("seabios")),
        }
    }
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct QemuVersion {
    pub version: String,
    pub major: u32,
    pub minor: u32,
    pub patch: u32,
}

impl QemuVersion {
    pub fn detect(qemu_binary: &Path) -> Result<Self> {
        let output = new_hidden_command(qemu_binary)
            .arg("--version")
            .output()
            .context("Failed to execute qemu-system-x86_64 --version")?;

        let version_str = String::from_utf8_lossy(&output.stdout);
        let version_line = version_str.lines().next().unwrap_or("");

        let version = version_line
            .split_whitespace()
            .nth(3)
            .or_else(|| version_line.split_whitespace().nth(2))
            .unwrap_or("unknown")
            .to_string();

        let (major, minor, patch) = Self::parse_version(&version);

        Ok(Self {
            version,
            major,
            minor,
            patch,
        })
    }

    fn parse_version(version: &str) -> (u32, u32, u32) {
        let parts: Vec<&str> = version.split('.').collect();
        let major = parts.first().and_then(|s| s.parse().ok()).unwrap_or(0);
        let minor = parts.get(1).and_then(|s| s.parse().ok()).unwrap_or(0);
        let patch = parts.get(2).and_then(|s| s.parse().ok()).unwrap_or(0);
        (major, minor, patch)
    }

    pub fn supports_feature(&self, feature: &str) -> bool {
        match feature {
            "virtiofs" => self.major > 5 || (self.major == 5 && self.minor >= 2),
            "iommu" => self.major >= 4,
            "sandbox" => self.major >= 6,
            _ => true,
        }
    }
}

pub fn get_kvm_info() -> Result<KvmInfo> {
    #[cfg(target_family = "unix")]
    {
        let path = Path::new("/dev/kvm");
        let metadata = match fs::metadata(path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                return Ok(KvmInfo {
                    exists: false,
                    is_char_device: false,
                    readable: false,
                    writable: false,
                    mode: "0".to_string(),
                });
            }
            Err(e) => return Err(e).context("Cannot stat /dev/kvm"),
        };
        let raw_mode = metadata.permissions().mode();
        let is_char_device = metadata.file_type().is_char_device();

        Ok(KvmInfo {
            exists: true,
            is_char_device,
            readable: access(path, nix::unistd::AccessFlags::R_OK).is_ok(),
            writable: access(path, nix::unistd::AccessFlags::W_OK).is_ok(),
            mode: format!("{:o}", raw_mode & 0o777),
        })
    }
    #[cfg(windows)]
    {
        let (avail, acc) = detect_windows_whpx();
        Ok(KvmInfo {
            exists: avail,
            is_char_device: false,
            readable: acc,
            writable: acc,
            mode: if acc {
                "whpx".to_string()
            } else {
                "tcg".to_string()
            },
        })
    }
    #[cfg(not(any(target_family = "unix", windows)))]
    {
        Ok(KvmInfo {
            exists: false,
            is_char_device: false,
            readable: false,
            writable: false,
            mode: "0".to_string(),
        })
    }
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct KvmInfo {
    pub exists: bool,
    pub is_char_device: bool,
    pub readable: bool,
    pub writable: bool,
    pub mode: String,
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_ovmf_search_dir_priority_and_arch_filtering() {
        let tmp = tempdir().unwrap();
        let bundled_dir = tmp.path().join("opt_ovmf");
        let system_dir = tmp.path().join("usr_ovmf");
        let arm_dir = bundled_dir.join("aarch64");
        fs::create_dir_all(&arm_dir).unwrap();
        fs::create_dir_all(&system_dir).unwrap();

        let bundled_code = bundled_dir.join("OVMF_CODE.fd");
        let bundled_vars = bundled_dir.join("OVMF_VARS.fd");
        fs::write(&bundled_code, b"code").unwrap();
        fs::write(&bundled_vars, b"vars").unwrap();

        fs::write(arm_dir.join("QEMU_CODE.fd"), b"arm").unwrap();
        fs::write(arm_dir.join("QEMU_VARS.fd"), b"arm").unwrap();

        let sys_code = system_dir.join("OVMF_CODE_4M.fd");
        let sys_vars = system_dir.join("OVMF_VARS_4M.fd");
        let sys_sb_code = system_dir.join("OVMF_CODE_4M.secboot.fd");
        let sys_sb_vars = system_dir.join("OVMF_VARS_4M.secboot.fd");
        fs::write(&sys_code, b"code4m").unwrap();
        fs::write(&sys_vars, b"vars4m").unwrap();
        fs::write(&sys_sb_code, b"codesb").unwrap();
        fs::write(&sys_sb_vars, b"varssb").unwrap();

        let (codes, vars) =
            HostInfo::find_ovmf_paths_in_dirs(&[bundled_dir.as_path(), system_dir.as_path()]);
        assert_eq!(codes.len(), 3);
        assert_eq!(vars.len(), 3);
        assert_eq!(codes[0], bundled_code);
        assert_eq!(vars[0], bundled_vars);
        assert_eq!(codes[1], sys_code);
        assert_eq!(vars[1], sys_vars);
        assert_eq!(codes[2], sys_sb_code);
        assert_eq!(vars[2], sys_sb_vars);
    }

    #[test]
    fn test_edk2_x86_64_pairs_with_edk2_i386_vars() {
        let tmp = tempdir().unwrap();
        let code = tmp.path().join("edk2-x86_64-code.fd");
        let vars = tmp.path().join("edk2-i386-vars.fd");
        fs::write(&code, b"edk2-code").unwrap();
        fs::write(&vars, b"edk2-vars").unwrap();
        // Ensure arm firmware is still excluded
        fs::write(tmp.path().join("edk2-aarch64-code.fd"), b"arm").unwrap();

        let (codes, matched_vars) = HostInfo::find_ovmf_paths_in_dirs(&[tmp.path()]);
        assert_eq!(codes, vec![code]);
        assert_eq!(matched_vars, vec![vars]);
    }

    #[test]
    fn test_binary_resolution_priority_env_then_bundled_then_system() {
        let tmp = tempdir().unwrap();
        let env_dir = tmp.path().join("env");
        let bundled_dir = tmp.path().join("bundled");
        let sys_dir = tmp.path().join("sys");
        fs::create_dir_all(&env_dir).unwrap();
        fs::create_dir_all(&bundled_dir).unwrap();
        fs::create_dir_all(&sys_dir).unwrap();

        let fname = binary_filename("qemu-system-x86_64");
        let env_bin = env_dir.join(&fname);
        let bundled_bin = bundled_dir.join(&fname);
        let sys_bin = sys_dir.join(&fname);
        fs::write(&env_bin, b"env").unwrap();
        fs::write(&bundled_bin, b"bundled").unwrap();
        fs::write(&sys_bin, b"sys").unwrap();

        // 1. Env override wins over bundled and system
        assert_eq!(
            resolve_binary_with_priority(
                Some(&env_bin),
                &[bundled_dir.as_path()],
                &[sys_dir.as_path()],
                "qemu-system-x86_64",
                false
            ),
            Some(env_bin)
        );
        // 2. Bundled wins over system
        assert_eq!(
            resolve_binary_with_priority(
                None,
                &[bundled_dir.as_path()],
                &[sys_dir.as_path()],
                "qemu-system-x86_64",
                false
            ),
            Some(bundled_bin)
        );
        // 3. System fallback when bundled absent
        let empty = tmp.path().join("empty");
        fs::create_dir_all(&empty).unwrap();
        assert_eq!(
            resolve_binary_with_priority(
                None,
                &[empty.as_path()],
                &[sys_dir.as_path()],
                "qemu-system-x86_64",
                false
            ),
            Some(sys_bin)
        );
    }

    #[test]
    fn test_select_windows_display_from_help() {
        assert_eq!(
            select_windows_display_from_help("Available display backend types:\nnone\ngtk\nsdl\n"),
            WindowsDisplayBackend::Gtk
        );
        assert_eq!(
            select_windows_display_from_help("Available display backend types:\nnone\nsdl\n"),
            WindowsDisplayBackend::Sdl
        );
        assert_eq!(
            select_windows_display_from_help("Available display backend types:\nnone\n"),
            WindowsDisplayBackend::Vnc
        );
    }
}
