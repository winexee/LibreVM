use crate::model::{
    validate_mac_address, BootDevice, FirmwareType, NetworkMode, VmConfig, VmState,
};
use crate::qmp::{
    read_qmp_tcp_info, resolve_qmp_endpoint, write_qmp_tcp_info, QmpClient, QmpEndpoint,
};
use crate::storage::{atomic_write, set_secure_permissions, StoragePaths};
use crate::sys::{detect_windows_display_backend, HostInfo, QemuVersion, WindowsDisplayBackend};
use anyhow::{Context, Result};
#[cfg(target_family = "unix")]
use nix::sys::signal::{self, Signal};
#[cfg(target_family = "unix")]
use nix::unistd::Pid;
use serde::{Deserialize, Serialize};
use std::fs;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpListener};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;
use tokio::process::{Child, Command};
use tokio::sync::Mutex;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Escape commas for QEMU keyval / QemuOpts arguments (`,` -> `,,`).
/// Do NOT apply to standalone raw path options like `-cdrom`.
fn qemu_escape(s: &str) -> String {
    s.replace(',', ",,")
}

/// Dynamically allocate a free localhost TCP port on 127.0.0.1, falling back to a hash of `seed`.
fn allocate_localhost_port(seed: &str, fallback_base: u16) -> u16 {
    if let Ok(listener) = TcpListener::bind("127.0.0.1:0") {
        if let Ok(addr) = listener.local_addr() {
            return addr.port();
        }
    }

    use std::collections::hash_map::DefaultHasher;
    use std::hash::{Hash, Hasher};
    let mut hasher = DefaultHasher::new();
    seed.hash(&mut hasher);
    let hash = hasher.finish();
    fallback_base + (hash % 100) as u16
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QemuArgs {
    pub args: Vec<String>,
    pub pid: Option<u32>,
    pub qmp_socket: PathBuf,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub qmp_tcp_port: Option<u16>,
    pub display: Option<DisplayInfo>,
    pub accelerator: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DisplayInfo {
    pub protocol: String, // "spice", "vnc", "gtk", or "sdl"
    pub host: String,     // "127.0.0.1"
    pub port: u16,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tls_port: Option<u16>,
}

pub fn write_display_info(display_path: &Path, display: &DisplayInfo) -> Result<()> {
    let content = serde_json::to_vec_pretty(display).context("Failed to serialize display info")?;
    atomic_write(display_path, &content).context("Failed to write display.json")
}

pub fn read_display_info(display_path: &Path) -> Option<DisplayInfo> {
    let content = fs::read_to_string(display_path).ok()?;
    serde_json::from_str(&content).ok()
}

/// Selected accelerator settings for QEMU `-machine` and `-cpu`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AcceleratorConfig {
    pub name: &'static str,
    pub machine_arg: String,
    pub cpu_arg: &'static str,
    pub fallback_warning: Option<&'static str>,
}

fn build_whpx_machine_arg(
    qemu_version: Option<&QemuVersion>,
    whpx_irqchip_override: Option<&str>,
) -> String {
    if let Some(raw) = whpx_irqchip_override {
        let mode = raw.trim().to_ascii_lowercase();
        match mode.as_str() {
            "off" | "on" | "split" => return format!("q35,accel=whpx,kernel-irqchip={mode}"),
            "default" | "auto" | "" => return "q35,accel=whpx".to_string(),
            _ => {
                eprintln!(
                    "Warning: ignoring invalid LIBREVM_WHPX_IRQCHIP='{}' (expected off|on|split|default)",
                    raw
                );
            }
        }
    }

    // QEMU 11.0+ on Windows 11 handles WHPX APIC/interrupt controller natively; forcing
    // `kernel-irqchip=off` is primarily needed for older QEMU (< 11) / Windows 10 hosts
    // and remains available via `LIBREVM_WHPX_IRQCHIP=off`.
    if qemu_version.is_some_and(|v| v.major >= 11) {
        "q35,accel=whpx".to_string()
    } else {
        "q35,accel=whpx,kernel-irqchip=off".to_string()
    }
}

/// Select the machine accelerator and CPU model for the target platform with optional QEMU version
/// and `LIBREVM_WHPX_IRQCHIP` override (`off` | `on` | `split` | `default`).
pub fn select_accelerator_for_platform_with_options(
    host_info: &HostInfo,
    qemu_version: Option<&QemuVersion>,
    whpx_irqchip_override: Option<&str>,
    is_linux: bool,
    is_windows: bool,
) -> AcceleratorConfig {
    let accel_ready = host_info.kvm_available && host_info.kvm_accessible;
    if is_linux {
        if accel_ready {
            AcceleratorConfig {
                name: "kvm",
                machine_arg: "q35,accel=kvm,kernel-irqchip=split".to_string(),
                cpu_arg: "host",
                fallback_warning: None,
            }
        } else {
            AcceleratorConfig {
                name: "tcg",
                machine_arg: "q35".to_string(),
                cpu_arg: "max",
                fallback_warning: None,
            }
        }
    } else if is_windows {
        if accel_ready {
            AcceleratorConfig {
                name: "whpx",
                machine_arg: build_whpx_machine_arg(qemu_version, whpx_irqchip_override),
                cpu_arg: "max",
                fallback_warning: None,
            }
        } else {
            AcceleratorConfig {
                name: "tcg",
                machine_arg: "q35,accel=tcg,thread=multi".to_string(),
                cpu_arg: "max",
                fallback_warning: Some(
                    "WHPX hardware acceleration is unavailable; falling back to TCG multi-threaded software emulation. Enable Windows Hypervisor Platform via optionalfeatures.exe or `DISM /online /Enable-Feature /FeatureName:HypervisorPlatform /All` and reboot.",
                ),
            }
        }
    } else {
        AcceleratorConfig {
            name: "tcg",
            machine_arg: "q35".to_string(),
            cpu_arg: "max",
            fallback_warning: None,
        }
    }
}

/// Select the machine accelerator and CPU model for the target platform (reads `LIBREVM_WHPX_IRQCHIP` if set).
pub fn select_accelerator_for_platform(
    host_info: &HostInfo,
    is_linux: bool,
    is_windows: bool,
) -> AcceleratorConfig {
    let irqchip = std::env::var("LIBREVM_WHPX_IRQCHIP").ok();
    select_accelerator_for_platform_with_options(
        host_info,
        None,
        irqchip.as_deref(),
        is_linux,
        is_windows,
    )
}

/// Pre-flight check before launching a VM: verifies QEMU binary, VM disk read/write access,
/// UEFI firmware templates (if UEFI), and attached ISO readability.
pub fn validate_start_prerequisites(
    config: &VmConfig,
    storage: &StoragePaths,
    host_info: &HostInfo,
    qemu_binary: Option<&Path>,
) -> Result<PathBuf> {
    let qemu_bin = qemu_binary.context(
        "QEMU emulator (qemu-system-x86_64) was not found. Reinstall LibreVM, install QEMU, or set LIBREVM_QEMU_BIN.",
    )?;
    if !qemu_bin.is_file() {
        anyhow::bail!(
            "QEMU emulator binary does not exist or is not a file: {}",
            qemu_bin.display()
        );
    }

    let disk_path = config.disk_path(storage);
    if !disk_path.is_file() {
        anyhow::bail!(
            "VM disk image is missing: {} (recreate the VM or restore disk.qcow2)",
            disk_path.display()
        );
    }
    fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(&disk_path)
        .with_context(|| {
            format!(
                "VM disk image is not readable/writable: {} (check permissions or whether another process holds it)",
                disk_path.display()
            )
        })?;

    if config.firmware == FirmwareType::UEFI {
        let code = host_info.validate_firmware(FirmwareType::UEFI)?;
        let vars = host_info.ovmf_vars_paths.first().context(
            "UEFI firmware variables template (OVMF_VARS.fd / edk2-i386-vars.fd) not found. Install OVMF/EDK2 or set LIBREVM_OVMF_DIR.",
        )?;
        fs::File::open(&code).with_context(|| {
            format!(
                "UEFI firmware code file is not readable: {}",
                code.display()
            )
        })?;
        fs::File::open(vars).with_context(|| {
            format!(
                "UEFI firmware variables template is not readable: {}",
                vars.display()
            )
        })?;
    }

    config.validate_iso()?;
    Ok(qemu_bin.to_path_buf())
}

pub struct QemuProcess {
    child: Arc<Mutex<Option<Child>>>,
    pid: Arc<Mutex<Option<u32>>>,
    qmp_socket: PathBuf,
    qmp_tcp_path: PathBuf,
    pid_path: PathBuf,
    display_path: PathBuf,
    vm_id: String,
}

impl QemuProcess {
    pub fn new(qmp_socket: PathBuf, pid_path: PathBuf, vm_id: String) -> Self {
        let display_path = pid_path.with_file_name("display.json");
        let qmp_tcp_path = pid_path.with_file_name("qmp.json");
        Self {
            child: Arc::new(Mutex::new(None)),
            pid: Arc::new(Mutex::new(None)),
            qmp_socket,
            qmp_tcp_path,
            pid_path,
            display_path,
            vm_id,
        }
    }

    fn read_pid_file(&self) -> Option<u32> {
        let pid_str = fs::read_to_string(&self.pid_path).ok()?;
        pid_str.trim().parse::<u32>().ok()
    }

    fn write_pid_file_atomic(pid_path: &Path, pid: u32) -> Result<()> {
        atomic_write(pid_path, pid.to_string().as_bytes()).context("Failed to write PID file")
    }

    /// Resolve a verified running PID from in-memory state or `pid_path` on disk.
    pub async fn resolve_running_pid(&self) -> Option<u32> {
        if let Some(p) = *self.pid.lock().await {
            if Self::is_process_alive(p)
                && Self::verify_qemu_process_with_vm_id(p, &[], &self.vm_id)
            {
                return Some(p);
            }
        }
        if let Some(p) = self.read_pid_file() {
            if Self::is_process_alive(p)
                && Self::verify_qemu_process_with_vm_id(p, &[], &self.vm_id)
            {
                return Some(p);
            }
        }
        None
    }

    fn active_qmp_endpoint(&self) -> Option<QmpEndpoint> {
        resolve_qmp_endpoint(&self.qmp_socket, &self.qmp_tcp_path)
    }

    pub async fn start(
        &self,
        qemu_binary: &Path,
        args: Vec<String>,
        display: Option<&DisplayInfo>,
        qmp_tcp_port: Option<u16>,
    ) -> Result<u32> {
        if let Some(old_pid) = self.resolve_running_pid().await {
            anyhow::bail!("VM is already running with PID {}", old_pid);
        }

        self.cleanup_files().await;

        let stderr_log_path = self.pid_path.with_file_name("qemu-stderr.log");
        let stderr_stdio = fs::OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&stderr_log_path)
            .map(Stdio::from)
            .unwrap_or_else(|_| Stdio::null());

        let mut cmd = Command::new(qemu_binary);
        cmd.args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(stderr_stdio);

        #[cfg(target_family = "unix")]
        {
            cmd.process_group(0);
        }

        #[cfg(windows)]
        {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let child = cmd.spawn().context("Failed to spawn QEMU process")?;
        let pid = child.id().context("Failed to get QEMU PID")?;

        *self.child.lock().await = Some(child);
        *self.pid.lock().await = Some(pid);

        if let Err(e) = Self::write_pid_file_atomic(&self.pid_path, pid) {
            let _ = self.force_kill().await;
            return Err(e);
        }

        if let Some(port) = qmp_tcp_port {
            if let Err(e) = write_qmp_tcp_info(&self.qmp_tcp_path, port) {
                let _ = self.force_kill().await;
                return Err(e);
            }
        }

        let endpoint = if let Some(port) = qmp_tcp_port {
            QmpEndpoint::Tcp(SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), port))
        } else {
            #[cfg(unix)]
            {
                QmpEndpoint::Unix(self.qmp_socket.clone())
            }
            #[cfg(not(unix))]
            {
                let _ = self.force_kill().await;
                anyhow::bail!("TCP QMP port is required on non-Unix platforms");
            }
        };

        if let Err(e) = self.wait_qmp_ready(&endpoint).await {
            let _ = self.force_kill().await;
            let stderr_excerpt = fs::read_to_string(&stderr_log_path)
                .ok()
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty());
            if let Some(excerpt) = stderr_excerpt {
                anyhow::bail!("QMP handshake failed: {} (QEMU stderr: {})", e, excerpt);
            }
            anyhow::bail!("QMP handshake failed: {}", e);
        }

        if !Self::verify_qemu_process_with_vm_id(pid, &[], &self.vm_id) {
            let _ = self.force_kill().await;
            anyhow::bail!("QEMU process verification failed - command line mismatch");
        }

        if let Some(display_info) = display {
            if let Err(e) = write_display_info(&self.display_path, display_info) {
                let _ = self.force_kill().await;
                return Err(e);
            }
        }

        Ok(pid)
    }

    async fn wait_qmp_ready(&self, endpoint: &QmpEndpoint) -> Result<()> {
        for _ in 0..100 {
            if let Some(child) = self.child.lock().await.as_mut() {
                if let Ok(Some(status)) = child.try_wait() {
                    anyhow::bail!("QEMU process exited early with status: {}", status);
                }
            }

            let can_try = match endpoint {
                #[cfg(unix)]
                QmpEndpoint::Unix(p) => p.exists(),
                QmpEndpoint::Tcp(_) => true,
            };

            if can_try && QmpClient::connect(endpoint).await.is_ok() {
                return Ok(());
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        anyhow::bail!(
            "QMP endpoint {} not ready after timeout",
            endpoint.display_label()
        );
    }

    pub async fn shutdown(&self) -> Result<()> {
        let running_pid = self.resolve_running_pid().await;
        let endpoint = self.active_qmp_endpoint();

        if running_pid.is_none() && endpoint.is_none() {
            self.cleanup_files().await;
            return Ok(());
        }

        if let Some(ep) = &endpoint {
            if let Ok(mut qmp) = QmpClient::connect(ep).await {
                let _ = qmp.system_powerdown().await;
            }
        }

        for _ in 0..60 {
            if let Some(child) = self.child.lock().await.as_mut() {
                let _ = child.try_wait();
            }
            let alive = match running_pid {
                Some(pid) => {
                    Self::is_process_alive(pid)
                        && Self::verify_qemu_process_with_vm_id(pid, &[], &self.vm_id)
                }
                None => {
                    if let Some(ep) = &endpoint {
                        QmpClient::connect(ep).await.is_ok()
                    } else {
                        false
                    }
                }
            };
            if !alive {
                break;
            }
            tokio::time::sleep(Duration::from_millis(500)).await;
        }

        let still_alive = match running_pid {
            Some(pid) => {
                Self::is_process_alive(pid)
                    && Self::verify_qemu_process_with_vm_id(pid, &[], &self.vm_id)
            }
            None => false,
        };

        if still_alive {
            // Try clean QMP `quit` on Windows before failing / requiring force stop
            #[cfg(windows)]
            {
                if let Some(ep) = &endpoint {
                    if let Ok(mut qmp) = QmpClient::connect(ep).await {
                        let _ = qmp.quit().await;
                        tokio::time::sleep(Duration::from_millis(500)).await;
                    }
                }
                if let Some(pid) = running_pid {
                    if Self::is_process_alive(pid) {
                        anyhow::bail!(
                            "VM did not shut down gracefully within timeout; use force stop"
                        );
                    }
                }
            }
            #[cfg(not(windows))]
            {
                anyhow::bail!("VM did not shut down gracefully within timeout; use force stop");
            }
        }

        if let Some(mut child) = self.child.lock().await.take() {
            let _ = child.wait().await;
        }
        *self.pid.lock().await = None;
        self.cleanup_files().await;
        Ok(())
    }

    pub async fn reboot(&self) -> Result<()> {
        let Some(ep) = self.active_qmp_endpoint() else {
            anyhow::bail!("VM is not running or QMP endpoint is unavailable");
        };
        let mut qmp = QmpClient::connect(&ep).await?;
        qmp.system_reset().await?;
        Ok(())
    }

    pub async fn pause(&self) -> Result<()> {
        let Some(ep) = self.active_qmp_endpoint() else {
            anyhow::bail!("VM is not running or QMP endpoint is unavailable");
        };
        let mut qmp = QmpClient::connect(&ep).await?;
        qmp.pause().await?;
        Ok(())
    }

    pub async fn resume(&self) -> Result<()> {
        let Some(ep) = self.active_qmp_endpoint() else {
            anyhow::bail!("VM is not running or QMP endpoint is unavailable");
        };
        let mut qmp = QmpClient::connect(&ep).await?;
        qmp.resume().await?;
        Ok(())
    }

    pub async fn set_link(&self, device_name: &str, up: bool) -> Result<()> {
        let Some(ep) = self.active_qmp_endpoint() else {
            anyhow::bail!("VM is not running or QMP endpoint is unavailable");
        };
        let mut qmp = QmpClient::connect(&ep).await?;
        qmp.set_link(device_name, up).await?;
        Ok(())
    }

    pub async fn force_kill(&self) -> Result<()> {
        if let Some(ep) = self.active_qmp_endpoint() {
            if let Ok(mut qmp) = QmpClient::connect(&ep).await {
                let _ = qmp.quit().await;
                tokio::time::sleep(Duration::from_millis(150)).await;
            }
        }

        if let Some(p) = self.resolve_running_pid().await {
            if Self::is_process_alive(p)
                && Self::verify_qemu_process_with_vm_id(p, &[], &self.vm_id)
            {
                #[cfg(target_family = "unix")]
                {
                    let _ = signal::kill(Pid::from_raw(p as i32), Signal::SIGKILL);
                }
                #[cfg(windows)]
                {
                    terminate_windows_process(p);
                }
                for _ in 0..40 {
                    if let Some(child) = self.child.lock().await.as_mut() {
                        let _ = child.try_wait();
                    }
                    if !Self::is_process_alive(p) {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            }
        }

        if let Some(mut child) = self.child.lock().await.take() {
            let _ = child.kill().await;
            let _ = child.wait().await;
        }

        *self.pid.lock().await = None;
        self.cleanup_files().await;
        Ok(())
    }

    async fn cleanup_files(&self) {
        let _ = fs::remove_file(&self.pid_path);
        let _ = fs::remove_file(&self.qmp_socket);
        let _ = fs::remove_file(&self.qmp_tcp_path);
        let _ = fs::remove_file(&self.display_path);
    }

    pub fn qmp_socket(&self) -> &Path {
        &self.qmp_socket
    }

    pub fn qmp_tcp_path(&self) -> &Path {
        &self.qmp_tcp_path
    }

    pub fn pid_path(&self) -> &Path {
        &self.pid_path
    }

    pub fn display_path(&self) -> &Path {
        &self.display_path
    }

    pub fn vm_id(&self) -> &str {
        &self.vm_id
    }

    pub async fn pid(&self) -> Option<u32> {
        self.resolve_running_pid().await
    }

    pub async fn get_pid(&self) -> Option<u32> {
        self.pid().await
    }

    /// Capture the VM framebuffer to a PPM file via QMP `screendump`.
    pub async fn screendump(&self, output_path: &Path) -> Result<()> {
        let endpoint = self
            .active_qmp_endpoint()
            .context("QMP endpoint not available; VM does not appear to be running")?;
        let mut qmp = QmpClient::connect(&endpoint).await?;
        qmp.screendump(output_path).await
    }

    /// Query VM status using verified PID and QMP (Unix socket on Linux, localhost TCP on Windows).
    pub async fn query_status(&self) -> Result<VmState> {
        if self.resolve_running_pid().await.is_some() {
            if let Some(ep) = self.active_qmp_endpoint() {
                if let Ok(mut qmp) = QmpClient::connect(&ep).await {
                    if let Ok(state) = qmp.query_status().await {
                        return Ok(state);
                    }
                }
            }
            return Ok(VmState::Running);
        }

        if let Some(ep) = self.active_qmp_endpoint() {
            if let Ok(mut qmp) = QmpClient::connect(&ep).await {
                if let Ok(state) = qmp.query_status().await {
                    return Ok(state);
                }
            }
        }

        // If a stale PID/QMP file exists for a dead process, treat VM as stopped.
        if self.pid_path.exists() || self.qmp_tcp_path.exists() {
            let pid_alive = self
                .read_pid_file()
                .map(Self::is_process_alive)
                .unwrap_or(false);
            if !pid_alive {
                self.cleanup_files().await;
            }
        }

        Ok(VmState::Stopped)
    }

    /// Check whether a process is alive (Unix `/proc` zombie-aware, Windows `GetExitCodeProcess`).
    pub fn is_process_alive(pid: u32) -> bool {
        #[cfg(target_family = "unix")]
        {
            let proc_dir = PathBuf::from(format!("/proc/{}", pid));
            if !proc_dir.exists() {
                return false;
            }
            if let Ok(stat) = fs::read_to_string(proc_dir.join("stat")) {
                if let Some(after_comm) = stat.rsplit_once(')') {
                    if let Some(state_char) = after_comm.1.trim_start().chars().next() {
                        if state_char == 'Z' || state_char == 'X' {
                            return false;
                        }
                    }
                }
            }
            true
        }
        #[cfg(windows)]
        {
            is_windows_process_alive(pid)
        }
        #[cfg(not(any(target_family = "unix", windows)))]
        {
            let _ = pid;
            false
        }
    }

    /// Verify QEMU process belongs to this VM.
    pub fn verify_qemu_process_with_vm_id(pid: u32, expected_args: &[String], vm_id: &str) -> bool {
        #[cfg(target_family = "unix")]
        {
            let cmdline_path = format!("/proc/{}/cmdline", pid);
            let cmdline_bytes = match fs::read(&cmdline_path) {
                Ok(c) => c,
                Err(_) => return false,
            };

            let args: Vec<&[u8]> = cmdline_bytes.split(|&b| b == 0).collect();
            if args.is_empty() {
                return false;
            }

            let first_arg = String::from_utf8_lossy(args[0]);
            if !first_arg.contains("qemu-system") {
                return false;
            }

            let cmdline = String::from_utf8_lossy(&cmdline_bytes);
            if !cmdline.contains(vm_id) {
                return false;
            }

            for arg in expected_args {
                if !cmdline.contains(arg) {
                    return false;
                }
            }

            true
        }
        #[cfg(windows)]
        {
            use sysinfo::{
                Pid as SysPid, ProcessRefreshKind, ProcessesToUpdate, System, UpdateKind,
            };

            let mut sys = System::new();
            let sys_pid = SysPid::from_u32(pid);
            let refresh = ProcessRefreshKind::new()
                .with_cmd(UpdateKind::Always)
                .with_exe(UpdateKind::Always);
            sys.refresh_processes_specifics(ProcessesToUpdate::Some(&[sys_pid]), true, refresh);

            let Some(proc_info) = sys.process(sys_pid) else {
                return false;
            };
            let proc_name = proc_info.name().to_string_lossy().to_lowercase();
            let exe_str = proc_info
                .exe()
                .map(|p| p.to_string_lossy().to_lowercase())
                .unwrap_or_default();
            if !proc_name.contains("qemu") && !exe_str.contains("qemu") {
                return false;
            }

            let cmd_joined = proc_info
                .cmd()
                .iter()
                .map(|s| s.to_string_lossy())
                .collect::<Vec<_>>()
                .join(" ");
            if !cmd_joined.is_empty() {
                if !cmd_joined.contains(vm_id) {
                    return false;
                }
                for arg in expected_args {
                    if !cmd_joined.contains(arg) {
                        return false;
                    }
                }
            }
            true
        }
        #[cfg(not(any(target_family = "unix", windows)))]
        {
            let _ = (pid, expected_args, vm_id);
            false
        }
    }
}

#[cfg(windows)]
fn is_windows_process_alive(pid: u32) -> bool {
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    const STILL_ACTIVE: u32 = 259;

    #[link(name = "kernel32")]
    extern "system" {
        fn OpenProcess(access: u32, inherit_handle: i32, process_id: u32)
            -> *mut core::ffi::c_void;
        fn GetExitCodeProcess(process: *mut core::ffi::c_void, exit_code: *mut u32) -> i32;
        fn CloseHandle(handle: *mut core::ffi::c_void) -> i32;
    }

    // SAFETY: OpenProcess returns null on error; handle is closed before returning.
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    if handle.is_null() {
        return false;
    }
    let mut exit_code: u32 = 0;
    let ok = unsafe { GetExitCodeProcess(handle, &mut exit_code) };
    unsafe {
        CloseHandle(handle);
    }
    ok != 0 && exit_code == STILL_ACTIVE
}

#[cfg(windows)]
fn terminate_windows_process(pid: u32) {
    const PROCESS_TERMINATE: u32 = 0x0001;

    #[link(name = "kernel32")]
    extern "system" {
        fn OpenProcess(access: u32, inherit_handle: i32, process_id: u32)
            -> *mut core::ffi::c_void;
        fn TerminateProcess(process: *mut core::ffi::c_void, exit_code: u32) -> i32;
        fn CloseHandle(handle: *mut core::ffi::c_void) -> i32;
    }

    // SAFETY: OpenProcess returns null on error; handle is closed before returning.
    let handle = unsafe { OpenProcess(PROCESS_TERMINATE, 0, pid) };
    if !handle.is_null() {
        unsafe {
            let _ = TerminateProcess(handle, 1);
            CloseHandle(handle);
        }
    }
}

/// Sanitize a VM name for QEMU's `-name` option so commas/quotes/control chars cannot inject options.
pub fn sanitize_qemu_window_title(vm_name: &str) -> String {
    let cleaned: String = vm_name
        .chars()
        .filter(|c| !c.is_control() && !matches!(c, ',' | '"' | '\\' | '='))
        .collect();
    let collapsed = cleaned.split_whitespace().collect::<Vec<_>>().join(" ");
    let base = if collapsed.is_empty() {
        "VM".to_string()
    } else {
        collapsed.chars().take(80).collect()
    };
    format!("{base} - LibreVM")
}

/// Best-effort attach `librevm.ico` and size/center small initial QEMU windows (~1280x760)
/// belonging to `pid` on Windows so low-res BIOS/UEFI GOP boot does not stay tiny.
#[cfg(windows)]
pub fn apply_windows_icon_to_pid(pid: u32) -> bool {
    use std::os::windows::ffi::OsStrExt;

    const IMAGE_ICON: u32 = 1;
    const LR_LOADFROMFILE: u32 = 0x0010;
    const WM_SETICON: u32 = 0x0080;
    const ICON_SMALL: usize = 0;
    const ICON_BIG: usize = 1;
    const SPI_GETWORKAREA: u32 = 0x0030;
    const SWP_NOZORDER: u32 = 0x0004;
    const SWP_NOACTIVATE: u32 = 0x0010;
    const TARGET_W: i32 = 1280;
    const TARGET_H: i32 = 760;

    #[repr(C)]
    #[derive(Default)]
    struct Rect {
        left: i32,
        top: i32,
        right: i32,
        bottom: i32,
    }

    #[link(name = "user32")]
    extern "system" {
        fn LoadImageW(
            hinst: *mut core::ffi::c_void,
            name: *const u16,
            img_type: u32,
            cx: i32,
            cy: i32,
            fu_load: u32,
        ) -> *mut core::ffi::c_void;
        fn EnumWindows(
            cb: extern "system" fn(*mut core::ffi::c_void, isize) -> i32,
            lparam: isize,
        ) -> i32;
        fn GetWindowThreadProcessId(hwnd: *mut core::ffi::c_void, pid: *mut u32) -> u32;
        fn IsWindowVisible(hwnd: *mut core::ffi::c_void) -> i32;
        fn GetWindowRect(hwnd: *mut core::ffi::c_void, rect: *mut Rect) -> i32;
        fn SystemParametersInfoW(
            ui_action: u32,
            ui_param: u32,
            pv_param: *mut core::ffi::c_void,
            f_win_ini: u32,
        ) -> i32;
        fn SetWindowPos(
            hwnd: *mut core::ffi::c_void,
            hwnd_insert_after: *mut core::ffi::c_void,
            x: i32,
            y: i32,
            cx: i32,
            cy: i32,
            u_flags: u32,
        ) -> i32;
        fn SendMessageW(
            hwnd: *mut core::ffi::c_void,
            msg: u32,
            wparam: usize,
            lparam: isize,
        ) -> isize;
    }

    struct EnumCtx {
        target_pid: u32,
        icon_small: *mut core::ffi::c_void,
        icon_big: *mut core::ffi::c_void,
        work_area: Rect,
        has_work_area: bool,
        applied: bool,
    }

    extern "system" fn enum_proc(hwnd: *mut core::ffi::c_void, lparam: isize) -> i32 {
        // SAFETY: `lparam` points to `EnumCtx` alive for the entire duration of `EnumWindows`.
        let ctx = unsafe { &mut *(lparam as *mut EnumCtx) };
        let mut win_pid: u32 = 0;
        unsafe {
            GetWindowThreadProcessId(hwnd, &mut win_pid);
        }
        if win_pid == ctx.target_pid {
            unsafe {
                if !ctx.icon_small.is_null() {
                    SendMessageW(hwnd, WM_SETICON, ICON_SMALL, ctx.icon_small as isize);
                }
                if !ctx.icon_big.is_null() {
                    SendMessageW(hwnd, WM_SETICON, ICON_BIG, ctx.icon_big as isize);
                }
                if IsWindowVisible(hwnd) != 0 {
                    let mut rect = Rect::default();
                    if GetWindowRect(hwnd, &mut rect) != 0 {
                        let cur_w = rect.right - rect.left;
                        let cur_h = rect.bottom - rect.top;
                        if cur_w > 0 && cur_h > 0 && (cur_w < 1000 || cur_h < 640) {
                            let (wa_l, wa_t, wa_w, wa_h) = if ctx.has_work_area {
                                (
                                    ctx.work_area.left,
                                    ctx.work_area.top,
                                    (ctx.work_area.right - ctx.work_area.left).max(640),
                                    (ctx.work_area.bottom - ctx.work_area.top).max(480),
                                )
                            } else {
                                (0, 0, 1920, 1080)
                            };
                            let new_w = TARGET_W.min((wa_w - 40).max(640));
                            let new_h = TARGET_H.min((wa_h - 40).max(480));
                            let new_x = wa_l + ((wa_w - new_w) / 2).max(0);
                            let new_y = wa_t + ((wa_h - new_h) / 2).max(0);
                            let _ = SetWindowPos(
                                hwnd,
                                std::ptr::null_mut(),
                                new_x,
                                new_y,
                                new_w,
                                new_h,
                                SWP_NOZORDER | SWP_NOACTIVATE,
                            );
                        }
                    }
                }
            }
            ctx.applied = true;
        }
        1
    }

    let ico_path = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(|p| p.join("librevm.ico")))
        .filter(|p| p.is_file());

    let (icon_small, icon_big) = if let Some(ico_path) = ico_path {
        let wide: Vec<u16> = ico_path.as_os_str().encode_wide().chain(Some(0)).collect();
        // SAFETY: `wide` is NUL-terminated; handles are intentionally left for the target window's lifetime.
        unsafe {
            (
                LoadImageW(
                    std::ptr::null_mut(),
                    wide.as_ptr(),
                    IMAGE_ICON,
                    16,
                    16,
                    LR_LOADFROMFILE,
                ),
                LoadImageW(
                    std::ptr::null_mut(),
                    wide.as_ptr(),
                    IMAGE_ICON,
                    32,
                    32,
                    LR_LOADFROMFILE,
                ),
            )
        }
    } else {
        (std::ptr::null_mut(), std::ptr::null_mut())
    };

    let mut work_area = Rect::default();
    let has_work_area = unsafe {
        SystemParametersInfoW(
            SPI_GETWORKAREA,
            0,
            (&mut work_area as *mut Rect) as *mut core::ffi::c_void,
            0,
        ) != 0
    };

    let mut ctx = EnumCtx {
        target_pid: pid,
        icon_small,
        icon_big,
        work_area,
        has_work_area,
        applied: false,
    };
    unsafe {
        EnumWindows(enum_proc, (&mut ctx as *mut EnumCtx) as isize);
    }
    ctx.applied
}

#[cfg(not(windows))]
pub fn apply_windows_icon_to_pid(_pid: u32) -> bool {
    false
}

pub fn build_qemu_args(
    config: &VmConfig,
    qemu_binary: &Path,
    storage: &StoragePaths,
    qemu_version: &QemuVersion,
    host_info: &HostInfo,
) -> Result<QemuArgs> {
    let win_display = if cfg!(target_os = "windows") {
        Some(detect_windows_display_backend(qemu_binary))
    } else {
        None
    };

    build_qemu_args_with_version_and_options(
        config,
        storage,
        host_info,
        Some(qemu_version),
        cfg!(target_os = "linux"),
        cfg!(target_os = "windows"),
        win_display,
    )
}

pub fn build_qemu_args_with_options(
    config: &VmConfig,
    storage: &StoragePaths,
    host_info: &HostInfo,
    is_linux: bool,
    is_windows: bool,
    windows_display: Option<WindowsDisplayBackend>,
) -> Result<QemuArgs> {
    build_qemu_args_with_version_and_options(
        config,
        storage,
        host_info,
        None,
        is_linux,
        is_windows,
        windows_display,
    )
}

pub fn build_qemu_args_with_version_and_options(
    config: &VmConfig,
    storage: &StoragePaths,
    host_info: &HostInfo,
    qemu_version: Option<&QemuVersion>,
    is_linux: bool,
    is_windows: bool,
    windows_display: Option<WindowsDisplayBackend>,
) -> Result<QemuArgs> {
    let vm_dir = storage.vm_dir(&config.id)?;
    let disk_path = vm_dir.join("disk.qcow2");
    let qmp_socket = vm_dir.join("qmp.sock");
    let seed_iso = vm_dir.join("seed.iso");
    let ovmf_code = host_info.ovmf_code_paths.first().cloned();
    let ovmf_vars = host_info.ovmf_vars_paths.first().cloned();

    let whpx_irqchip_override = std::env::var("LIBREVM_WHPX_IRQCHIP").ok();
    let accel = select_accelerator_for_platform_with_options(
        host_info,
        qemu_version,
        whpx_irqchip_override.as_deref(),
        is_linux,
        is_windows,
    );
    if let Some(warning) = accel.fallback_warning {
        eprintln!("Warning: {warning}");
    }

    let mut args = Vec::new();

    // Window / process title branded with LibreVM (injection-safe)
    args.push("-name".to_string());
    args.push(sanitize_qemu_window_title(&config.name));

    // Machine & CPU
    args.push("-machine".to_string());
    args.push(accel.machine_arg);

    args.push("-cpu".to_string());
    args.push(accel.cpu_arg.to_string());

    // SMP
    args.push("-smp".to_string());
    args.push(config.vcpus.to_string());

    // Memory
    args.push("-m".to_string());
    args.push(format!("{}M", config.memory_mb));

    // Firmware
    match config.firmware {
        FirmwareType::UEFI => {
            if let (Some(code), Some(vars)) = (ovmf_code, ovmf_vars) {
                let vm_ovmf_vars = vm_dir.join("OVMF_VARS.fd");
                if !vm_ovmf_vars.exists() {
                    fs::copy(&vars, &vm_ovmf_vars).with_context(|| {
                        format!(
                            "Failed to copy OVMF_VARS from {} to {}",
                            vars.display(),
                            vm_ovmf_vars.display()
                        )
                    })?;
                    // Clear any read-only bit inherited from a shared Program Files / system template
                    if let Ok(meta) = fs::metadata(&vm_ovmf_vars) {
                        let mut perms = meta.permissions();
                        if perms.readonly() {
                            #[allow(clippy::permissions_set_readonly_false)]
                            perms.set_readonly(false);
                            let _ = fs::set_permissions(&vm_ovmf_vars, perms);
                        }
                    }
                    set_secure_permissions(&vm_ovmf_vars, 0o600)?;
                }

                args.push("-drive".to_string());
                args.push(format!(
                    "if=pflash,format=raw,readonly=on,file={}",
                    qemu_escape(&code.to_string_lossy())
                ));
                args.push("-drive".to_string());
                args.push(format!(
                    "if=pflash,format=raw,file={}",
                    qemu_escape(&vm_ovmf_vars.to_string_lossy())
                ));
            } else {
                anyhow::bail!("UEFI firmware not found. Please install OVMF/edk2 package.");
            }
        }
        FirmwareType::BIOS => {
            // SeaBIOS is built into QEMU
        }
    }

    let effective_boot_order: Vec<BootDevice> = if config.boot_order.is_empty() {
        vec![BootDevice::Cdrom, BootDevice::Disk]
    } else {
        config.boot_order.clone()
    };
    let boot_index = |dev: BootDevice| -> Option<usize> {
        effective_boot_order
            .iter()
            .position(|&d| d == dev)
            .map(|idx| idx + 1)
    };

    // Disk (explicit virtio-blk-pci with deterministic bootindex)
    args.push("-drive".to_string());
    args.push(format!(
        "id=hd0,if=none,format=qcow2,file={}",
        qemu_escape(&disk_path.to_string_lossy())
    ));
    let mut disk_dev = "virtio-blk-pci,drive=hd0".to_string();
    if let Some(idx) = boot_index(BootDevice::Disk) {
        disk_dev.push_str(&format!(",bootindex={idx}"));
    }
    args.push("-device".to_string());
    args.push(disk_dev);

    // Seed ISO (cloud-init)
    if seed_iso.exists() {
        args.push("-drive".to_string());
        args.push(format!(
            "if=virtio,format=raw,readonly=on,file={}",
            qemu_escape(&seed_iso.to_string_lossy())
        ));
    }

    // ISO (CD-ROM with deterministic bootindex; q35 AHCI/IDE bus compatible)
    if let Some(iso) = &config.iso_path {
        args.push("-drive".to_string());
        args.push(format!(
            "id=cd0,if=none,media=cdrom,readonly=on,file={}",
            qemu_escape(&iso.to_string_lossy())
        ));
        let mut cd_dev = "ide-cd,drive=cd0".to_string();
        if let Some(idx) = boot_index(BootDevice::Cdrom) {
            cd_dev.push_str(&format!(",bootindex={idx}"));
        }
        args.push("-device".to_string());
        args.push(cd_dev);
    }

    // Network (explicit netdev + device id=nic0 for live QMP `set_link`, NIC model, MAC, hostfwd, bootindex)
    match config.network_mode {
        NetworkMode::UserNat => {
            let mut netdev = "user,id=net0".to_string();
            for rule in &config.port_forwards {
                rule.validate()?;
                netdev.push_str(",hostfwd=");
                netdev.push_str(&qemu_escape(&rule.to_qemu_hostfwd()));
            }
            args.push("-netdev".to_string());
            args.push(netdev);

            let mut nic_dev = format!("{},netdev=net0,id=nic0", config.nic_model.qemu_device());
            if let Some(mac) = &config.mac_address {
                let normalized = validate_mac_address(mac)?;
                nic_dev.push_str(&format!(",mac={normalized}"));
            }
            if let Some(idx) = boot_index(BootDevice::Network) {
                nic_dev.push_str(&format!(",bootindex={idx}"));
            }
            args.push("-device".to_string());
            args.push(nic_dev);
        }
        NetworkMode::Isolated => {
            if !config.port_forwards.is_empty() {
                anyhow::bail!("Port forwarding rules cannot be used in 'isolated' network mode");
            }
        }
    }

    // Graphics device with crisp default guest resolution (1280x800) for modern Linux/Windows ISOs
    args.push("-device".to_string());
    args.push("virtio-vga,xres=1280,yres=800".to_string());

    // Platform-specific display & QMP
    let (display, qmp_tcp_port) = if is_windows {
        let qmp_port = allocate_localhost_port(&format!("qmp-{}", config.id), 44000);
        args.push("-qmp".to_string());
        args.push(format!("tcp:127.0.0.1:{qmp_port},server=on,wait=off"));

        let backend = windows_display.unwrap_or(WindowsDisplayBackend::Vnc);
        let disp = match backend {
            WindowsDisplayBackend::Gtk => {
                args.push("-display".to_string());
                args.push("gtk,gl=off,zoom-to-fit=on".to_string());
                DisplayInfo {
                    protocol: "gtk".to_string(),
                    host: "127.0.0.1".to_string(),
                    port: 0,
                    tls_port: None,
                }
            }
            WindowsDisplayBackend::Sdl => {
                args.push("-display".to_string());
                args.push("sdl".to_string());
                DisplayInfo {
                    protocol: "sdl".to_string(),
                    host: "127.0.0.1".to_string(),
                    port: 0,
                    tls_port: None,
                }
            }
            WindowsDisplayBackend::Vnc => {
                let vnc_port = allocate_localhost_port(&format!("vnc-{}", config.id), 5900);
                let vnc_display = vnc_port.saturating_sub(5900);
                args.push("-vnc".to_string());
                args.push(format!("127.0.0.1:{vnc_display}"));
                args.push("-display".to_string());
                args.push("none".to_string());
                DisplayInfo {
                    protocol: "vnc".to_string(),
                    host: "127.0.0.1".to_string(),
                    port: vnc_port,
                    tls_port: None,
                }
            }
        };
        (Some(disp), Some(qmp_port))
    } else {
        let spice_port = allocate_localhost_port(&config.id, 5900);
        let disp = DisplayInfo {
            protocol: "spice".to_string(),
            host: "127.0.0.1".to_string(),
            port: spice_port,
            tls_port: None,
        };

        args.push("-spice".to_string());
        args.push(format!(
            "port={},addr=127.0.0.1,disable-ticketing=on",
            spice_port
        ));
        args.push("-chardev".to_string());
        args.push("spicevmc,id=charspice0,name=vdagent".to_string());
        args.push("-device".to_string());
        args.push("virtio-serial-pci,id=virtio-serial0".to_string());
        args.push("-device".to_string());
        args.push("virtserialport,chardev=charspice0,name=com.redhat.spice.0".to_string());

        args.push("-qmp".to_string());
        args.push(format!(
            "unix:{},server,nowait",
            qemu_escape(&qmp_socket.to_string_lossy())
        ));
        args.push("-display".to_string());
        args.push("none".to_string());

        (Some(disp), None)
    };

    // No serial/parallel
    args.push("-serial".to_string());
    args.push("none".to_string());
    args.push("-parallel".to_string());
    args.push("none".to_string());

    // RTC
    args.push("-rtc".to_string());
    args.push("base=utc,clock=host".to_string());

    // USB controller + USB tablet for better mouse integration
    args.push("-device".to_string());
    args.push("qemu-xhci".to_string());
    args.push("-device".to_string());
    args.push("usb-tablet".to_string());

    // Audio (none for headless/default)
    args.push("-audio".to_string());
    args.push("none".to_string());

    // Balloon for memory management
    args.push("-device".to_string());
    args.push("virtio-balloon-pci".to_string());

    Ok(QemuArgs {
        args,
        pid: None,
        qmp_socket,
        qmp_tcp_port,
        display,
        accelerator: accel.name.to_string(),
    })
}

/// Handle telemetry command - query QEMU status via QMP (Unix socket or localhost TCP).
pub async fn handle_telemetry(qmp_socket: &Path) -> Result<serde_json::Value> {
    let qmp_tcp_path = qmp_socket.with_file_name("qmp.json");
    let Some(endpoint) = resolve_qmp_endpoint(qmp_socket, &qmp_tcp_path) else {
        anyhow::bail!(
            "QMP endpoint not found (checked {} and {})",
            qmp_socket.display(),
            qmp_tcp_path.display()
        );
    };

    let mut qmp = QmpClient::connect(&endpoint).await?;
    let json = qmp.execute("query-status").await?;
    let status = json
        .get("return")
        .and_then(|r| r.get("status"))
        .and_then(|s| s.as_str())
        .unwrap_or("unknown");

    Ok(serde_json::json!({
        "status": status,
        "qmp_endpoint": endpoint.display_label(),
        "qmp_tcp": read_qmp_tcp_info(&qmp_tcp_path),
    }))
}

/// Get VM status by checking verified PID and querying QMP.
pub async fn get_vm_status(vm: &VmConfig, storage: &StoragePaths) -> Result<VmState> {
    let qmp_socket = vm.qmp_socket_path(storage);
    let pid_path = vm.pid_path(storage);
    let process = QemuProcess::new(qmp_socket, pid_path, vm.id.clone());
    process.query_status().await
}
