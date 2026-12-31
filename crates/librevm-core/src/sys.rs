use crate::model::FirmwareType;
use anyhow::{Context, Result};
#[cfg(target_family = "unix")]
use nix::unistd::access;
use std::collections::HashSet;
use std::fs;
#[cfg(target_family = "unix")]
use std::os::unix::fs::{FileTypeExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;
use sysinfo::{CpuRefreshKind, MemoryRefreshKind, RefreshKind, System};

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct HostInfo {
    pub cpu_cores: usize,
    pub total_memory_mb: u64,
    pub available_memory_mb: u64,
    pub kvm_available: bool,
    pub kvm_accessible: bool,
    pub qemu_binary: Option<PathBuf>,
    pub qemu_img_binary: Option<PathBuf>,
    pub ovmf_code_paths: Vec<PathBuf>,
    pub ovmf_vars_paths: Vec<PathBuf>,
}

fn is_excluded_ovmf_path(path: &Path) -> bool {
    let lower = path.to_string_lossy().to_lowercase();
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

    let is_secboot = code_name.contains("secboot") || vars_name.contains("secboot");
    let is_special = code_name.contains("snakeoil")
        || vars_name.contains("snakeoil")
        || code_name.contains(".ms.")
        || vars_name.contains(".ms.")
        || code_name.contains("cc")
        || vars_name.contains("cc");

    // Prefer standard non-secboot x86_64 OVMF pairs first
    let tier = if !is_secboot && !is_special {
        0
    } else if is_secboot && !code_name.contains("snakeoil") && !vars_name.contains("snakeoil") {
        1
    } else {
        2
    };

    // Within the same tier, prefer 4M variants (modern standard) and filenames containing "ovmf"
    let sub_tier = if code_name.contains("ovmf") && code_name.contains("4m") {
        0
    } else if code_name.contains("ovmf") {
        1
    } else {
        2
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

    // Direct case-preserving replacements: CODE -> VARS, code -> vars
    if file_name.contains("CODE") {
        candidates.push(parent.join(file_name.replacen("CODE", "VARS", 1)));
    }
    if file_name.contains("code") {
        candidates.push(parent.join(file_name.replacen("code", "vars", 1)));
    }

    // Secboot variants sometimes pair with `.ms.fd` or plain VARS in the same directory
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

    candidates
}

impl HostInfo {
    pub fn detect() -> Result<Self> {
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

        let kvm_available = Path::new("/dev/kvm").exists();
        let kvm_accessible = {
            #[cfg(target_family = "unix")]
            {
                kvm_available
                    && access(
                        Path::new("/dev/kvm"),
                        nix::unistd::AccessFlags::R_OK | nix::unistd::AccessFlags::W_OK,
                    )
                    .is_ok()
            }
            #[cfg(not(target_family = "unix"))]
            {
                false
            }
        };

        let qemu_binary = Self::find_binary("qemu-system-x86_64");
        let qemu_img_binary = Self::find_binary("qemu-img");

        let (ovmf_code_paths, ovmf_vars_paths) = Self::find_ovmf_paths();

        Ok(Self {
            cpu_cores,
            total_memory_mb,
            available_memory_mb,
            kvm_available,
            kvm_accessible,
            qemu_binary,
            qemu_img_binary,
            ovmf_code_paths,
            ovmf_vars_paths,
        })
    }

    fn find_binary(name: &str) -> Option<PathBuf> {
        which::which(name).ok()
    }

    pub(crate) fn find_ovmf_paths_in_dirs(search_dirs: &[&Path]) -> (Vec<PathBuf>, Vec<PathBuf>) {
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

        // Preserve search directory priority first (e.g. LIBREVM_OVMF_DIR, /opt/librevm before /usr),
        // then prefer standard non-secboot x86_64 OVMF CODE/VARS pairs within the same directory.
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

        // Fallback if no same-directory pair was matched: keep search-dir priority then path order
        raw_codes.sort();
        raw_vars.sort();
        (
            raw_codes.into_iter().map(|(_, p)| p).collect(),
            raw_vars.into_iter().map(|(_, p)| p).collect(),
        )
    }

    fn find_ovmf_paths() -> (Vec<PathBuf>, Vec<PathBuf>) {
        let mut owned_dirs: Vec<PathBuf> = Vec::new();

        if let Some(env_dirs) = std::env::var_os("LIBREVM_OVMF_DIR") {
            for dir in std::env::split_paths(&env_dirs) {
                if !dir.as_os_str().is_empty() {
                    owned_dirs.push(dir);
                }
            }
        }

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

        let search_dirs: Vec<&Path> = owned_dirs.iter().map(PathBuf::as_path).collect();
        Self::find_ovmf_paths_in_dirs(&search_dirs)
    }

    pub fn validate_firmware(&self, firmware: FirmwareType) -> Result<PathBuf> {
        match firmware {
            FirmwareType::UEFI => {
                let code = self.ovmf_code_paths.first().cloned().context(
                    "UEFI firmware (OVMF_CODE.fd) not found. Install 'ovmf' or 'edk2-ovmf' package.",
                )?;
                if self.ovmf_vars_paths.is_empty() {
                    anyhow::bail!(
                        "UEFI firmware variables (OVMF_VARS.fd) not found. Install 'ovmf' or 'edk2-ovmf' package."
                    );
                }
                Ok(code)
            }
            FirmwareType::BIOS => {
                // SeaBIOS is built into QEMU; OVMF files are not required for BIOS boot
                Ok(PathBuf::from("seabios"))
            }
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
        let output = Command::new(qemu_binary)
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
    #[cfg(not(target_family = "unix"))]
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

        // Bundled standard pair (non-4M) should still take priority over system 4M pair
        let bundled_code = bundled_dir.join("OVMF_CODE.fd");
        let bundled_vars = bundled_dir.join("OVMF_VARS.fd");
        fs::write(&bundled_code, b"code").unwrap();
        fs::write(&bundled_vars, b"vars").unwrap();

        // Non-x86_64 firmware should be excluded
        fs::write(arm_dir.join("QEMU_CODE.fd"), b"arm").unwrap();
        fs::write(arm_dir.join("QEMU_VARS.fd"), b"arm").unwrap();

        // System dir has both secboot and 4M standard pairs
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
}
