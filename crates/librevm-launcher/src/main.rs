#![cfg_attr(windows, windows_subsystem = "windows")]

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

#[cfg(windows)]
use std::fs::OpenOptions;
#[cfg(windows)]
use std::io::Write;
#[cfg(windows)]
use std::os::windows::process::CommandExt;
#[cfg(windows)]
use std::process::{Command, Stdio};

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Clone)]
#[cfg_attr(not(windows), allow(dead_code))]
struct AppLayout {
    app_dir: PathBuf,
    core_bin: Option<PathBuf>,
    share_dir: PathBuf,
    gui_script: PathBuf,
    locale_dir: Option<PathBuf>,
    bundled_runtime_dir: Option<PathBuf>,
}

impl AppLayout {
    fn discover(exe_dir: &Path) -> Self {
        let core_name = if cfg!(windows) {
            "librevm-core.exe"
        } else {
            "librevm-core"
        };

        let mut core_candidates = vec![exe_dir.join(core_name)];
        if let Some(repo_root) = exe_dir.parent().and_then(Path::parent) {
            core_candidates.push(repo_root.join("target").join("release").join(core_name));
            core_candidates.push(repo_root.join("target").join("debug").join(core_name));
        }
        let core_bin = core_candidates.into_iter().find(|p| p.is_file());

        let installed_share = exe_dir.join("share").join("librevm");
        let share_dir = if installed_share.join("librevm_gui.py").is_file() {
            installed_share
        } else if let Some(repo_share) = exe_dir
            .parent()
            .and_then(Path::parent)
            .map(|root| root.join("usr").join("share").join("librevm"))
            .filter(|p| p.join("librevm_gui.py").is_file())
        {
            repo_share
        } else {
            installed_share
        };

        let gui_script = share_dir.join("librevm_gui.py");

        let installed_locale = exe_dir.join("share").join("locale");
        let locale_dir = if installed_locale.is_dir() {
            Some(installed_locale)
        } else {
            exe_dir
                .parent()
                .and_then(Path::parent)
                .map(|root| root.join("build").join("windows").join("locale"))
                .filter(|p| p.is_dir())
        };

        let installed_runtime = exe_dir.join("runtime");
        let bundled_runtime_dir = if installed_runtime.join("bin").join("python.exe").is_file() {
            Some(installed_runtime)
        } else {
            exe_dir
                .parent()
                .and_then(Path::parent)
                .map(|root| root.join("build").join("windows").join("runtime"))
                .filter(|p| p.join("bin").join("python.exe").is_file())
        };

        Self {
            app_dir: exe_dir.to_path_buf(),
            core_bin,
            share_dir,
            gui_script,
            locale_dir,
            bundled_runtime_dir,
        }
    }
}

#[allow(dead_code)]
fn find_loaders_cache(runtime_dir: &Path) -> Option<PathBuf> {
    let pixbuf_root = runtime_dir.join("lib").join("gdk-pixbuf-2.0");
    let entries = fs::read_dir(pixbuf_root).ok()?;
    for entry in entries.flatten() {
        let candidate = entry.path().join("loaders.cache");
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

#[allow(dead_code)]
fn is_windows_apps_stub(path: &Path) -> bool {
    let lower = path.to_string_lossy().to_lowercase();
    lower.contains(r"\windowsapps\") || lower.contains("/windowsapps/")
}

#[allow(dead_code)]
fn prepend_path_entries(prefix_dirs: &[PathBuf], existing: Option<&str>) -> String {
    let sep = if cfg!(windows) { ";" } else { ":" };
    let mut parts: Vec<String> = prefix_dirs
        .iter()
        .filter(|p| !p.as_os_str().is_empty())
        .map(|p| p.to_string_lossy().to_string())
        .collect();
    if let Some(old) = existing {
        if !old.is_empty() {
            parts.push(old.to_string());
        }
    }
    parts.join(sep)
}

#[allow(dead_code)]
const RUNTIME_PROBE_SCRIPT: &str = concat!(
    "import gi\n",
    "gi.require_version('Gtk', '4.0')\n",
    "gi.require_version('Adw', '1')\n",
    "chosen = 'gl'\n",
    "try:\n",
    "    from gi.repository import Gtk, Gdk, Gsk\n",
    "    if Gtk.init_check():\n",
    "        display = Gdk.Display.get_default()\n",
    "        if display is not None:\n",
    "            surf = Gdk.Surface.new_toplevel(display)\n",
    "            try:\n",
    "                chosen = 'cairo'\n",
    "                for name, cls_name in (('gl', 'GLRenderer'), ('vulkan', 'VulkanRenderer')):\n",
    "                    cls = getattr(Gsk, cls_name, None)\n",
    "                    if cls is None:\n",
    "                        continue\n",
    "                    try:\n",
    "                        r = cls()\n",
    "                        if r.realize(surf):\n",
    "                            r.unrealize()\n",
    "                            chosen = name\n",
    "                            break\n",
    "                    except Exception:\n",
    "                        continue\n",
    "            finally:\n",
    "                surf.destroy()\n",
    "except Exception as exc:\n",
    "    print('LIBREVM_GSK_PROBE_WARN=' + str(exc))\n",
    "print('LIBREVM_GSK_RENDERER=' + chosen)\n",
);

#[allow(dead_code)]
fn resolve_gsk_renderer_override(
    existing_env: Option<&str>,
    probed_renderer: Option<&str>,
) -> Option<String> {
    if let Some(val) = existing_env {
        let trimmed = val.trim();
        if !trimmed.is_empty() {
            return None;
        }
    }
    let chosen = probed_renderer
        .map(str::trim)
        .filter(|s| matches!(*s, "gl" | "ngl" | "vulkan" | "cairo"))
        .unwrap_or("gl");
    Some(chosen.to_string())
}

#[allow(dead_code)]
fn parse_probed_gsk_renderer(stdout: &str) -> Option<String> {
    for line in stdout.lines() {
        if let Some(rest) = line.trim().strip_prefix("LIBREVM_GSK_RENDERER=") {
            let val = rest.trim().to_ascii_lowercase();
            if matches!(val.as_str(), "ngl" | "gl" | "vulkan" | "cairo") {
                return Some(val);
            }
        }
    }
    None
}

#[cfg(windows)]
mod win {
    use super::*;
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::time::{SystemTime, UNIX_EPOCH};

    const MB_OK: u32 = 0x0000_0000;
    const MB_ICONERROR: u32 = 0x0000_0010;
    const MB_ICONINFORMATION: u32 = 0x0000_0040;
    const ATTACH_PARENT_PROCESS: u32 = u32::MAX;
    const LANG_TURKISH: u16 = 0x1F;
    const ERROR_ALREADY_EXISTS: u32 = 183;
    const SW_RESTORE: i32 = 9;
    const DEFAULT_MUTEX_NAME: &str = r"Local\winexee.LibreVM.SingleInstance";

    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(
            hwnd: *mut core::ffi::c_void,
            text: *const u16,
            caption: *const u16,
            flags: u32,
        ) -> i32;
        fn EnumWindows(
            lp_enum_func: unsafe extern "system" fn(*mut core::ffi::c_void, isize) -> i32,
            l_param: isize,
        ) -> i32;
        fn IsWindowVisible(hwnd: *mut core::ffi::c_void) -> i32;
        fn GetWindowTextW(hwnd: *mut core::ffi::c_void, lp_string: *mut u16, max_count: i32)
            -> i32;
        fn IsIconic(hwnd: *mut core::ffi::c_void) -> i32;
        fn ShowWindow(hwnd: *mut core::ffi::c_void, cmd_show: i32) -> i32;
        fn SetForegroundWindow(hwnd: *mut core::ffi::c_void) -> i32;
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn AttachConsole(process_id: u32) -> i32;
        fn GetUserDefaultUILanguage() -> u16;
        fn CreateMutexW(
            attrs: *mut core::ffi::c_void,
            initial_owner: i32,
            name: *const u16,
        ) -> *mut core::ffi::c_void;
        fn GetLastError() -> u32;
        fn CloseHandle(handle: *mut core::ffi::c_void) -> i32;
    }

    struct SingleInstanceGuard {
        handle: *mut core::ffi::c_void,
    }

    impl Drop for SingleInstanceGuard {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                // SAFETY: `self.handle` was returned by CreateMutexW and has not yet been closed.
                unsafe {
                    CloseHandle(self.handle);
                }
            }
        }
    }

    unsafe extern "system" fn focus_librevm_window_cb(
        hwnd: *mut core::ffi::c_void,
        l_param: isize,
    ) -> i32 {
        if IsWindowVisible(hwnd) == 0 {
            return 1;
        }
        let mut buf = [0u16; 128];
        let len = GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32);
        if len > 0 {
            let title = String::from_utf16_lossy(&buf[..len as usize]);
            if title == "LibreVM" {
                if IsIconic(hwnd) != 0 {
                    ShowWindow(hwnd, SW_RESTORE);
                }
                SetForegroundWindow(hwnd);
                if l_param != 0 {
                    *(l_param as *mut bool) = true;
                }
                return 0;
            }
        }
        1
    }

    fn focus_existing_librevm_window() -> bool {
        let mut focused = false;
        let ptr = (&mut focused as *mut bool) as isize;
        // SAFETY: `focused` remains valid on the stack for the synchronous EnumWindows call.
        unsafe {
            EnumWindows(focus_librevm_window_cb, ptr);
        }
        focused
    }

    fn acquire_single_instance() -> Option<SingleInstanceGuard> {
        let mutex_name = env::var("LIBREVM_MUTEX_NAME")
            .ok()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| DEFAULT_MUTEX_NAME.to_string());
        let w_name = to_wide(&mutex_name);
        // SAFETY: `w_name` is a valid null-terminated UTF-16 string.
        let handle = unsafe { CreateMutexW(std::ptr::null_mut(), 0, w_name.as_ptr()) };
        if handle.is_null() {
            // Fail open if mutex creation fails so startup is never blocked unexpectedly.
            return Some(SingleInstanceGuard {
                handle: std::ptr::null_mut(),
            });
        }
        // SAFETY: GetLastError has no safety preconditions.
        let last_err = unsafe { GetLastError() };
        if last_err == ERROR_ALREADY_EXISTS {
            // SAFETY: Close duplicate handle before returning.
            unsafe {
                CloseHandle(handle);
            }
            return None;
        }
        Some(SingleInstanceGuard { handle })
    }

    fn to_wide(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    fn is_turkish_ui() -> bool {
        // SAFETY: Win32 GetUserDefaultUILanguage takes no pointers and has no preconditions.
        let lang_id = unsafe { GetUserDefaultUILanguage() };
        (lang_id & 0x03FF) == LANG_TURKISH
    }

    fn show_message_box(title: &str, body: &str, is_error: bool, log_file: Option<&mut fs::File>) {
        if env::var("LIBREVM_NO_MSGBOX").as_deref() == Ok("1") {
            if let Some(f) = log_file {
                let _ = writeln!(
                    f,
                    "[MessageBoxW suppressed by LIBREVM_NO_MSGBOX=1] title={title:?} body={body:?}"
                );
                let _ = f.flush();
            }
            return;
        }
        let w_title = to_wide(title);
        let w_body = to_wide(body);
        let flags = MB_OK
            | if is_error {
                MB_ICONERROR
            } else {
                MB_ICONINFORMATION
            };
        // SAFETY: Both strings are valid null-terminated UTF-16 buffers alive for the call.
        unsafe {
            MessageBoxW(
                std::ptr::null_mut(),
                w_body.as_ptr(),
                w_title.as_ptr(),
                flags,
            );
        }
    }

    fn startup_log_path() -> PathBuf {
        if let Ok(override_path) = env::var("LIBREVM_STARTUP_LOG") {
            if !override_path.is_empty() {
                return PathBuf::from(override_path);
            }
        }
        let base = env::var_os("LOCALAPPDATA")
            .or_else(|| env::var_os("TEMP"))
            .map(PathBuf::from)
            .unwrap_or_else(env::temp_dir);
        base.join("LibreVM").join("logs").join("startup.log")
    }

    fn open_startup_log() -> (PathBuf, Option<fs::File>) {
        let log_path = startup_log_path();
        if let Some(parent) = log_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let mut file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
            .ok();
        if let Some(f) = file.as_mut() {
            let epoch_secs = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            let _ = writeln!(
                f,
                "--- [unix:{epoch_secs}] LibreVM {APP_VERSION} launcher start ---"
            );
            let _ = f.flush();
        }
        (log_path, file)
    }

    struct PythonCandidate {
        program: PathBuf,
        prefix_args: Vec<String>,
        envs: Vec<(String, String)>,
        remove_envs: Vec<String>,
        description: String,
    }

    fn base_gui_envs(layout: &AppLayout) -> Vec<(String, String)> {
        let mut envs = Vec::new();
        let existing_pypath = env::var("PYTHONPATH").ok();
        let pypath = prepend_path_entries(
            std::slice::from_ref(&layout.share_dir),
            existing_pypath.as_deref(),
        );
        envs.push(("PYTHONPATH".to_string(), pypath));

        if let Some(locale_dir) = &layout.locale_dir {
            envs.push((
                "LIBREVM_LOCALE_DIR".to_string(),
                locale_dir.to_string_lossy().to_string(),
            ));
        }
        if let Some(core_bin) = &layout.core_bin {
            envs.push((
                "LIBREVM_CORE_BIN".to_string(),
                core_bin.to_string_lossy().to_string(),
            ));
        }
        envs
    }

    fn make_prefix_runtime_candidate(
        prefix: &Path,
        layout: &AppLayout,
        isolated: bool,
    ) -> Option<PythonCandidate> {
        let py_bin = prefix.join("bin").join("python.exe");
        if !py_bin.is_file() {
            return None;
        }

        let mut path_prefixes = vec![prefix.join("bin"), layout.app_dir.clone()];
        if let Some(core_dir) = layout.core_bin.as_deref().and_then(Path::parent) {
            if core_dir != layout.app_dir {
                path_prefixes.push(core_dir.to_path_buf());
            }
        }
        let existing_path = env::var("PATH").ok();
        let full_path = prepend_path_entries(&path_prefixes, existing_path.as_deref());

        let mut envs = base_gui_envs(layout);
        envs.push(("PATH".to_string(), full_path));
        envs.push((
            "GI_TYPELIB_PATH".to_string(),
            prefix
                .join("lib")
                .join("girepository-1.0")
                .to_string_lossy()
                .to_string(),
        ));
        envs.push((
            "GSETTINGS_SCHEMA_DIR".to_string(),
            prefix
                .join("share")
                .join("glib-2.0")
                .join("schemas")
                .to_string_lossy()
                .to_string(),
        ));
        envs.push((
            "XDG_DATA_DIRS".to_string(),
            prefix.join("share").to_string_lossy().to_string(),
        ));

        let fonts_dir = prefix.join("etc").join("fonts");
        if fonts_dir.is_dir() {
            envs.push((
                "FONTCONFIG_PATH".to_string(),
                fonts_dir.to_string_lossy().to_string(),
            ));
        }
        if let Some(loaders_cache) = find_loaders_cache(prefix) {
            envs.push((
                "GDK_PIXBUF_MODULE_FILE".to_string(),
                loaders_cache.to_string_lossy().to_string(),
            ));
        }

        // Pin bundled QEMU & UEFI firmware paths ahead of any host/Multipass binaries
        // unless the user explicitly provided an environment override.
        if env::var_os("LIBREVM_QEMU_BIN").is_none() {
            let qemu_candidates = [
                layout.app_dir.join("qemu").join("qemu-system-x86_64.exe"),
                prefix.join("bin").join("qemu-system-x86_64.exe"),
            ];
            if let Some(qemu_bin) = qemu_candidates.into_iter().find(|p| p.is_file()) {
                envs.push((
                    "LIBREVM_QEMU_BIN".to_string(),
                    qemu_bin.to_string_lossy().to_string(),
                ));
            }
        }
        if env::var_os("LIBREVM_QEMU_IMG_BIN").is_none() {
            let qemu_img_candidates = [
                layout.app_dir.join("qemu").join("qemu-img.exe"),
                prefix.join("bin").join("qemu-img.exe"),
            ];
            if let Some(qemu_img) = qemu_img_candidates.into_iter().find(|p| p.is_file()) {
                envs.push((
                    "LIBREVM_QEMU_IMG_BIN".to_string(),
                    qemu_img.to_string_lossy().to_string(),
                ));
            }
        }
        if env::var_os("LIBREVM_OVMF_DIR").is_none() {
            let ovmf_candidates = [
                layout.app_dir.join("share").join("OVMF"),
                layout.app_dir.join("share").join("qemu"),
                prefix.join("share").join("qemu"),
                prefix.join("share").join("OVMF"),
            ];
            if let Some(ovmf_dir) = ovmf_candidates.into_iter().find(|p| p.is_dir()) {
                envs.push((
                    "LIBREVM_OVMF_DIR".to_string(),
                    ovmf_dir.to_string_lossy().to_string(),
                ));
            }
        }

        let mut remove_envs = Vec::new();
        if isolated {
            envs.push((
                "PYTHONHOME".to_string(),
                prefix.to_string_lossy().to_string(),
            ));
            envs.push(("PYTHONNOUSERSITE".to_string(), "1".to_string()));
        } else {
            remove_envs.push("PYTHONHOME".to_string());
        }

        Some(PythonCandidate {
            description: py_bin.to_string_lossy().to_string(),
            program: py_bin,
            prefix_args: Vec::new(),
            envs,
            remove_envs,
        })
    }

    fn find_path_python_bins() -> Vec<PathBuf> {
        let mut found = Vec::new();
        if let Some(path_var) = env::var_os("PATH") {
            for dir in env::split_paths(&path_var) {
                let candidate = dir.join("python.exe");
                if candidate.is_file() && !is_windows_apps_stub(&candidate) {
                    found.push(candidate);
                }
            }
        }
        found
    }

    fn find_py_launcher() -> Option<PathBuf> {
        let path_var = env::var_os("PATH")?;
        for dir in env::split_paths(&path_var) {
            let candidate = dir.join("py.exe");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        None
    }

    fn probe_candidate(
        candidate: &PythonCandidate,
        work_dir: &Path,
    ) -> Result<Option<String>, String> {
        let mut cmd = Command::new(&candidate.program);
        cmd.args(&candidate.prefix_args)
            .args(["-c", RUNTIME_PROBE_SCRIPT])
            .current_dir(work_dir)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .creation_flags(CREATE_NO_WINDOW);

        for key in &candidate.remove_envs {
            cmd.env_remove(key);
        }
        for (k, v) in &candidate.envs {
            cmd.env(k, v);
        }

        let output = cmd
            .output()
            .map_err(|e| format!("spawn failed for {}: {e}", candidate.description))?;
        if output.status.success() {
            let stdout = String::from_utf8_lossy(&output.stdout);
            Ok(parse_probed_gsk_renderer(&stdout))
        } else {
            let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
            Err(if stderr.is_empty() {
                format!("probe exited with {:?}", output.status.code())
            } else {
                stderr
            })
        }
    }

    fn resolve_python_runtime(
        layout: &AppLayout,
        log_file: Option<&mut fs::File>,
    ) -> Result<PythonCandidate, String> {
        let mut candidates: Vec<PythonCandidate> = Vec::new();

        // 0. Bundled self-contained runtime next to librevm.exe
        if let Some(rt_dir) = &layout.bundled_runtime_dir {
            if let Some(cand) = make_prefix_runtime_candidate(rt_dir, layout, true) {
                candidates.push(cand);
            }
        }

        // 1 & 2. MSYS2 UCRT64 and MINGW64
        for msys_root in [r"C:\msys64\ucrt64", r"C:\msys64\mingw64"] {
            if let Some(cand) = make_prefix_runtime_candidate(Path::new(msys_root), layout, false) {
                candidates.push(cand);
            }
        }

        // Build base PATH for system Python candidates
        let mut sys_path_prefixes = vec![layout.app_dir.clone()];
        if let Some(core_dir) = layout.core_bin.as_deref().and_then(Path::parent) {
            if core_dir != layout.app_dir {
                sys_path_prefixes.push(core_dir.to_path_buf());
            }
        }
        let sys_path = prepend_path_entries(&sys_path_prefixes, env::var("PATH").ok().as_deref());

        // 3. Python Launcher (py -3)
        if let Some(py_exe) = find_py_launcher() {
            let mut envs = base_gui_envs(layout);
            envs.push(("PATH".to_string(), sys_path.clone()));
            candidates.push(PythonCandidate {
                description: format!("{} -3", py_exe.display()),
                program: py_exe,
                prefix_args: vec!["-3".to_string()],
                envs,
                remove_envs: Vec::new(),
            });
        }

        // 4. Real python.exe on PATH (skipping Microsoft Store WindowsApps stub)
        for py_bin in find_path_python_bins() {
            let mut envs = base_gui_envs(layout);
            envs.push(("PATH".to_string(), sys_path.clone()));
            candidates.push(PythonCandidate {
                description: py_bin.to_string_lossy().to_string(),
                program: py_bin,
                prefix_args: Vec::new(),
                envs,
                remove_envs: Vec::new(),
            });
        }

        let existing_renderer = env::var("GSK_RENDERER").ok();
        let mut last_err = String::from("No Python 3 + GTK4/Libadwaita runtime found");
        if let Some(f) = log_file {
            for mut cand in candidates {
                match probe_candidate(&cand, &layout.app_dir) {
                    Ok(probed) => {
                        if let Some(chosen) = resolve_gsk_renderer_override(
                            existing_renderer.as_deref(),
                            probed.as_deref(),
                        ) {
                            let _ =
                                writeln!(f, "Selected GSK_RENDERER={chosen} (probed={probed:?})");
                            cand.envs.push(("GSK_RENDERER".to_string(), chosen));
                        } else if let Some(ref user_ren) = existing_renderer {
                            let _ = writeln!(f, "Using user GSK_RENDERER={user_ren}");
                        }
                        let _ = writeln!(f, "Selected Python runtime: {}", cand.description);
                        let _ = f.flush();
                        return Ok(cand);
                    }
                    Err(err) => {
                        let _ = writeln!(f, "Probe failed ({}): {}", cand.description, err);
                        last_err = err;
                    }
                }
            }
            let _ = f.flush();
        } else {
            for mut cand in candidates {
                match probe_candidate(&cand, &layout.app_dir) {
                    Ok(probed) => {
                        if let Some(chosen) = resolve_gsk_renderer_override(
                            existing_renderer.as_deref(),
                            probed.as_deref(),
                        ) {
                            cand.envs.push(("GSK_RENDERER".to_string(), chosen));
                        }
                        return Ok(cand);
                    }
                    Err(err) => last_err = err,
                }
            }
        }

        Err(last_err)
    }

    fn format_missing_runtime_message(log_path: &Path) -> (String, String) {
        if is_turkish_ui() {
            (
                "LibreVM Başlatılamadı".to_string(),
                format!(
                    "Python 3 / GTK4 / Libadwaita çalışma zamanı bulunamadı.\n\n\
                     LibreVM Windows kurulumunu yeniden yükleyin veya MSYS2 UCRT64 GTK4 paketlerini kurun.\n\n\
                     Günlük dosyası:\n{}",
                    log_path.display()
                ),
            )
        } else {
            (
                "LibreVM Could Not Start".to_string(),
                format!(
                    "Python 3 with GTK4 / Libadwaita runtime was not found.\n\n\
                     Please reinstall the LibreVM Windows installer or install MSYS2 UCRT64 GTK4 packages.\n\n\
                     Startup log:\n{}",
                    log_path.display()
                ),
            )
        }
    }

    fn format_missing_gui_message(gui_script: &Path, log_path: &Path) -> (String, String) {
        if is_turkish_ui() {
            (
                "LibreVM Başlatılamadı".to_string(),
                format!(
                    "LibreVM arayüz modülü bulunamadı:\n{}\n\nGünlük dosyası:\n{}",
                    gui_script.display(),
                    log_path.display()
                ),
            )
        } else {
            (
                "LibreVM Could Not Start".to_string(),
                format!(
                    "LibreVM GUI module was not found:\n{}\n\nStartup log:\n{}",
                    gui_script.display(),
                    log_path.display()
                ),
            )
        }
    }

    fn format_exit_error_message(code: i32, log_path: &Path) -> (String, String) {
        if is_turkish_ui() {
            (
                "LibreVM Hatayla Kapandı".to_string(),
                format!(
                    "LibreVM beklenmeyen bir hata ile kapandı (çıkış kodu: {code}).\n\n\
                     Ayrıntılar için günlük dosyasına bakın:\n{}",
                    log_path.display()
                ),
            )
        } else {
            (
                "LibreVM Exited With Error".to_string(),
                format!(
                    "LibreVM exited unexpectedly (exit code: {code}).\n\n\
                     See startup log for details:\n{}",
                    log_path.display()
                ),
            )
        }
    }

    pub fn run() -> ExitCode {
        let exe_path = match env::current_exe() {
            Ok(p) => p,
            Err(e) => {
                show_message_box(
                    "LibreVM Error",
                    &format!("Cannot determine exe path: {e}"),
                    true,
                    None,
                );
                return ExitCode::from(1);
            }
        };
        let exe_dir = exe_path.parent().unwrap_or_else(|| Path::new("."));
        let layout = AppLayout::discover(exe_dir);
        let args: Vec<String> = env::args().skip(1).collect();

        if let Some(first) = args.first().map(String::as_str) {
            if first.eq_ignore_ascii_case("--version") || first.eq_ignore_ascii_case("-v") {
                // SAFETY: AttachConsole returns 0 if there is no parent console, which is harmless.
                let attached = unsafe { AttachConsole(ATTACH_PARENT_PROCESS) } != 0;
                if attached {
                    println!("LibreVM {APP_VERSION}");
                } else {
                    show_message_box("LibreVM", &format!("LibreVM {APP_VERSION}"), false, None);
                }
                return ExitCode::SUCCESS;
            }
            if first.eq_ignore_ascii_case("--cli") {
                // SAFETY: Best-effort attach to parent console when invoked from a terminal.
                let _ = unsafe { AttachConsole(ATTACH_PARENT_PROCESS) };
                let Some(core_bin) = &layout.core_bin else {
                    eprintln!("Error: librevm-core.exe not found next to librevm.exe");
                    return ExitCode::from(1);
                };
                match Command::new(core_bin).args(&args[1..]).status() {
                    Ok(status) => {
                        let code = status.code().unwrap_or(1) as u8;
                        return ExitCode::from(code);
                    }
                    Err(e) => {
                        eprintln!("Error executing librevm-core.exe: {e}");
                        return ExitCode::from(1);
                    }
                }
            }
        }

        let gui_args: &[String] = match args.first().map(String::as_str) {
            Some(a) if a.eq_ignore_ascii_case("--gui") => &args[1..],
            _ => &args[..],
        };

        let (log_path, mut log_file) = open_startup_log();

        // Single-instance check: focus existing window and exit cleanly if already running
        let Some(_instance_guard) = acquire_single_instance() else {
            let focused = focus_existing_librevm_window();
            if let Some(f) = log_file.as_mut() {
                let _ = writeln!(
                    f,
                    "Existing LibreVM instance detected (window_focused={focused}); exiting cleanly."
                );
                let _ = f.flush();
            }
            return ExitCode::SUCCESS;
        };

        if let Some(f) = log_file.as_mut() {
            let _ = writeln!(f, "App dir: {}", layout.app_dir.display());
            let _ = writeln!(f, "GUI script: {}", layout.gui_script.display());
            let _ = f.flush();
        }

        if !layout.gui_script.is_file() {
            if let Some(f) = log_file.as_mut() {
                let _ = writeln!(
                    f,
                    "ERROR: GUI script not found at {}",
                    layout.gui_script.display()
                );
                let _ = f.flush();
            }
            let (title, body) = format_missing_gui_message(&layout.gui_script, &log_path);
            show_message_box(&title, &body, true, log_file.as_mut());
            return ExitCode::from(1);
        }

        let runtime = match resolve_python_runtime(&layout, log_file.as_mut()) {
            Ok(rt) => rt,
            Err(err) => {
                if let Some(f) = log_file.as_mut() {
                    let _ = writeln!(f, "ERROR: No suitable Python/GTK4 runtime found: {err}");
                    let _ = f.flush();
                }
                let (title, body) = format_missing_runtime_message(&log_path);
                show_message_box(&title, &body, true, log_file.as_mut());
                return ExitCode::from(1);
            }
        };

        let mut cmd = Command::new(&runtime.program);
        cmd.args(&runtime.prefix_args)
            .arg(&layout.gui_script)
            .args(gui_args)
            .current_dir(&layout.app_dir)
            .stdin(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW);

        for key in &runtime.remove_envs {
            cmd.env_remove(key);
        }
        for (k, v) in &runtime.envs {
            cmd.env(k, v);
        }

        // Redirect stdout & stderr directly to startup.log file handle (no pipes -> no deadlock)
        if let Some(f) = log_file.as_ref() {
            if let Ok(out_handle) = f.try_clone() {
                cmd.stdout(Stdio::from(out_handle));
            } else {
                cmd.stdout(Stdio::null());
            }
            if let Ok(err_handle) = f.try_clone() {
                cmd.stderr(Stdio::from(err_handle));
            } else {
                cmd.stderr(Stdio::null());
            }
        } else {
            cmd.stdout(Stdio::null()).stderr(Stdio::null());
        }

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                if let Some(f) = log_file.as_mut() {
                    let _ = writeln!(f, "ERROR: Failed to launch GUI process: {e}");
                    let _ = f.flush();
                }
                let (title, body) = format_exit_error_message(1, &log_path);
                show_message_box(&title, &body, true, log_file.as_mut());
                return ExitCode::from(1);
            }
        };

        match child.wait() {
            Ok(status) if status.success() => ExitCode::SUCCESS,
            Ok(status) => {
                let code = status.code().unwrap_or(1);
                if let Some(f) = log_file.as_mut() {
                    let _ = writeln!(f, "ERROR: LibreVM GUI exited with code {code}");
                    let _ = f.flush();
                }
                let (title, body) = format_exit_error_message(code, &log_path);
                show_message_box(&title, &body, true, log_file.as_mut());
                ExitCode::from((code & 0xFF).max(1) as u8)
            }
            Err(e) => {
                if let Some(f) = log_file.as_mut() {
                    let _ = writeln!(f, "ERROR: Failed waiting for GUI process: {e}");
                    let _ = f.flush();
                }
                let (title, body) = format_exit_error_message(1, &log_path);
                show_message_box(&title, &body, true, log_file.as_mut());
                ExitCode::from(1)
            }
        }
    }
}

#[cfg(not(windows))]
mod unix {
    use super::*;
    use std::process::Command;

    pub fn run() -> ExitCode {
        let args: Vec<String> = env::args().skip(1).collect();
        if let Some(first) = args.first().map(String::as_str) {
            if first == "--version" || first == "-v" {
                println!("LibreVM {APP_VERSION}");
                return ExitCode::SUCCESS;
            }
            if first == "--cli" {
                let exe_dir = env::current_exe()
                    .ok()
                    .and_then(|p| p.parent().map(Path::to_path_buf))
                    .unwrap_or_else(|| PathBuf::from("."));
                let layout = AppLayout::discover(&exe_dir);
                let core = layout
                    .core_bin
                    .unwrap_or_else(|| PathBuf::from("librevm-core"));
                return match Command::new(core).args(&args[1..]).status() {
                    Ok(s) => ExitCode::from(s.code().unwrap_or(1) as u8),
                    Err(e) => {
                        eprintln!("Failed to execute librevm-core: {e}");
                        ExitCode::from(1)
                    }
                };
            }
        }

        let exe_dir = env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(Path::to_path_buf))
            .unwrap_or_else(|| PathBuf::from("."));
        let layout = AppLayout::discover(&exe_dir);
        let gui_args: &[String] = match args.first().map(String::as_str) {
            Some("--gui") => &args[1..],
            _ => &args[..],
        };
        let mut cmd = Command::new("python3");
        cmd.arg(&layout.gui_script).args(gui_args);
        if layout.share_dir.is_dir() {
            let pypath = prepend_path_entries(
                std::slice::from_ref(&layout.share_dir),
                env::var("PYTHONPATH").ok().as_deref(),
            );
            cmd.env("PYTHONPATH", pypath);
        }
        match cmd.status() {
            Ok(s) => ExitCode::from(s.code().unwrap_or(1) as u8),
            Err(e) => {
                eprintln!("Failed to launch LibreVM GUI: {e}");
                ExitCode::from(1)
            }
        }
    }
}

fn main() -> ExitCode {
    #[cfg(windows)]
    {
        win::run()
    }
    #[cfg(not(windows))]
    {
        unix::run()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_windows_apps_stub_detection() {
        assert!(is_windows_apps_stub(Path::new(
            r"C:\Users\Test\AppData\Local\Microsoft\WindowsApps\python.exe"
        )));
        assert!(is_windows_apps_stub(Path::new(
            "/c/Users/Test/AppData/Local/Microsoft/WindowsApps/python.exe"
        )));
        assert!(!is_windows_apps_stub(Path::new(
            r"C:\Program Files\LibreVM\runtime\bin\python.exe"
        )));
        assert!(!is_windows_apps_stub(Path::new(
            r"C:\msys64\ucrt64\bin\python.exe"
        )));
    }

    #[test]
    fn test_discover_installed_layout_and_loaders_cache() {
        let base = env::temp_dir().join(format!("librevm-launcher-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(base.join("share").join("librevm")).unwrap();
        fs::create_dir_all(base.join("share").join("locale")).unwrap();
        fs::create_dir_all(base.join("runtime").join("bin")).unwrap();
        fs::create_dir_all(
            base.join("runtime")
                .join("lib")
                .join("gdk-pixbuf-2.0")
                .join("2.10.0"),
        )
        .unwrap();

        let core_name = if cfg!(windows) {
            "librevm-core.exe"
        } else {
            "librevm-core"
        };
        fs::write(base.join(core_name), b"").unwrap();
        fs::write(
            base.join("share").join("librevm").join("librevm_gui.py"),
            b"",
        )
        .unwrap();
        fs::write(base.join("runtime").join("bin").join("python.exe"), b"").unwrap();
        let cache = base
            .join("runtime")
            .join("lib")
            .join("gdk-pixbuf-2.0")
            .join("2.10.0")
            .join("loaders.cache");
        fs::write(&cache, b"# cache\n").unwrap();

        let layout = AppLayout::discover(&base);
        assert_eq!(layout.app_dir, base);
        assert_eq!(layout.core_bin, Some(base.join(core_name)));
        assert_eq!(
            layout.gui_script,
            base.join("share").join("librevm").join("librevm_gui.py")
        );
        assert_eq!(layout.locale_dir, Some(base.join("share").join("locale")));
        assert_eq!(layout.bundled_runtime_dir, Some(base.join("runtime")));
        assert_eq!(find_loaders_cache(&base.join("runtime")), Some(cache));

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn test_prepend_path_entries() {
        let joined = prepend_path_entries(
            &[PathBuf::from("/a"), PathBuf::from("/b")],
            Some("/existing"),
        );
        let sep = if cfg!(windows) { ";" } else { ":" };
        assert_eq!(joined, format!("/a{sep}/b{sep}/existing"));
    }

    #[test]
    fn test_gsk_renderer_resolution_and_parsing() {
        // Explicit user override is always preserved
        assert_eq!(
            resolve_gsk_renderer_override(Some("vulkan"), Some("ngl")),
            None
        );
        assert_eq!(
            resolve_gsk_renderer_override(Some("cairo"), Some("gl")),
            None
        );

        // When unset or blank, probed hardware renderer is selected (defaulting to ngl)
        assert_eq!(
            resolve_gsk_renderer_override(None, Some("ngl")),
            Some("ngl".to_string())
        );
        assert_eq!(
            resolve_gsk_renderer_override(Some("  "), Some("gl")),
            Some("gl".to_string())
        );
        assert_eq!(
            resolve_gsk_renderer_override(None, Some("cairo")),
            Some("cairo".to_string())
        );
        assert_eq!(
            resolve_gsk_renderer_override(None, None),
            Some("gl".to_string())
        );

        assert_eq!(
            parse_probed_gsk_renderer("warn\nLIBREVM_GSK_RENDERER=ngl\n"),
            Some("ngl".to_string())
        );
        assert_eq!(parse_probed_gsk_renderer("LIBREVM_GSK_RENDERER=bad"), None);
    }

    #[test]
    fn test_runtime_probe_script_valid_python_syntax() {
        use std::io::Write;
        use std::process::{Command, Stdio};

        let candidates: &[(&str, &[&str])] = if cfg!(windows) {
            &[("py", &["-3"]), ("python", &[]), ("python3", &[])]
        } else {
            &[("python3", &[]), ("python", &[])]
        };

        let mut ran = false;
        for (bin, prefix) in candidates {
            let mut child = match Command::new(bin)
                .args(*prefix)
                .args(["-c", "import ast, sys; ast.parse(sys.stdin.read())"])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
            {
                Ok(c) => c,
                Err(_) => continue,
            };
            if let Some(mut stdin) = child.stdin.take() {
                stdin
                    .write_all(RUNTIME_PROBE_SCRIPT.as_bytes())
                    .expect("failed to write probe script to python stdin");
            }
            let output = child
                .wait_with_output()
                .expect("failed waiting for python ast.parse");
            if !output.status.success() {
                let stderr = String::from_utf8_lossy(&output.stderr);
                // Skip WindowsApps stub if it fails to run python itself
                if stderr.contains("Microsoft Store") || stderr.contains("WindowsApps") {
                    continue;
                }
                panic!(
                    "RUNTIME_PROBE_SCRIPT failed Python ast.parse() via {bin}: {stderr}\nScript:\n{RUNTIME_PROBE_SCRIPT}"
                );
            }
            ran = true;
            break;
        }
        assert!(
            ran,
            "Expected a Python 3 interpreter to validate RUNTIME_PROBE_SCRIPT syntax"
        );
    }
}
