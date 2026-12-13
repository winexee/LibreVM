use crate::model::{FirmwareType, NetworkMode, VmConfig, VmState};
use crate::storage::StoragePaths;
use crate::sys::{HostInfo, QemuVersion};
use anyhow::Result;
#[cfg(target_family = "unix")]
use nix::sys::signal::{self, Signal};
#[cfg(target_family = "unix")]
use nix::unistd::Pid;
use serde::{Deserialize, Serialize};
use std::fs;
#[cfg(target_family = "unix")]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
#[cfg(target_family = "unix")]
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
#[cfg(target_family = "unix")]
use tokio::net::UnixStream;

/// Escape QEMU keyval special characters: comma, equals, backslash, and at-sign
fn qemu_escape(s: &str) -> String {
    s.replace('\\', r"\\")
        .replace(',', r"\,")
        .replace('=', r"\=")
        .replace('@', r"\@")
}

/// QMP command IDs for tracking responses
#[allow(dead_code)]
static QMP_COMMAND_ID: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

#[allow(dead_code)]
fn next_qmp_id() -> u64 {
    QMP_COMMAND_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
}

/// Allocate a unique SPICE port per VM using a hash of the VM ID
/// Returns a port in the range 5900-5999
fn allocate_spice_port(vm_id: &str) -> u16 {
    use std::collections::hash_map::DefaultHasher;
    use std::hash::{Hash, Hasher};
    let mut hasher = DefaultHasher::new();
    vm_id.hash(&mut hasher);
    let hash = hasher.finish();
    5900 + (hash % 100) as u16
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QemuArgs {
    pub args: Vec<String>,
    pub pid: Option<u32>,
    pub qmp_socket: PathBuf,
    pub display: Option<DisplayInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DisplayInfo {
    pub protocol: String, // "spice" or "vnc"
    pub host: String,     // "127.0.0.1"
    pub port: u16,
    pub tls_port: Option<u16>,
}

// Unix-specific QEMU process management
#[cfg(target_family = "unix")]
pub struct QemuProcess {
    child: Arc<Mutex<Option<Child>>>,
    pid: Arc<Mutex<Option<u32>>>,
    qmp_socket: PathBuf,
    pid_path: PathBuf,
    vm_id: String,
}

#[cfg(target_family = "unix")]
impl QemuProcess {
    pub fn new(qmp_socket: PathBuf, pid_path: PathBuf, vm_id: String) -> Self {
        Self {
            child: Arc::new(Mutex::new(None)),
            pid: Arc::new(Mutex::new(None)),
            qmp_socket,
            pid_path,
            vm_id,
        }
    }

    pub async fn start(&self, qemu_binary: &Path, args: Vec<String>) -> Result<u32> {
        // Check for stale PID/socket from previous run
        if self.pid_path.exists() {
            if let Ok(pid_str) = fs::read_to_string(&self.pid_path) {
                if let Ok(old_pid) = pid_str.trim().parse::<u32>() {
                    if Self::is_process_alive(old_pid) {
                        if Self::verify_qemu_process_with_vm_id(old_pid, &args, &self.vm_id) {
                            anyhow::bail!("VM is already running with PID {}", old_pid);
                        }
                    }
                }
            }
        }

        // Clean up stale socket if exists
        if self.qmp_socket.exists() {
            let _ = fs::remove_file(&self.qmp_socket);
        }

        let mut cmd = Command::new(qemu_binary);
        cmd.args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .process_group(0);

        let mut child = cmd.spawn().context("Failed to spawn QEMU process")?;
        let pid = child.id().context("Failed to get QEMU PID")?;

        if !Self::verify_qemu_process_with_vm_id(pid, &args, &self.vm_id) {
            let _ = child.kill().await;
            let _ = child.wait().await;
            anyhow::bail!("QEMU process verification failed - command line mismatch");
        }

        // Write PID file atomically
        Self::write_pid_file_atomic(&self.pid_path, pid)?;

        *self.child.lock().await = Some(child);
        *self.pid.lock().await = Some(pid);

        if let Err(e) = self.wait_qmp_ready().await {
            // Rollback: kill QEMU process and clean up files
            let _ = self.force_kill().await;
            anyhow::bail!("QMP handshake failed: {}", e);
        }

        Ok(pid)
    }

    fn write_pid_file_atomic(pid_path: &Path, pid: u32) -> Result<()> {
        let temp_path = pid_path.with_extension("tmp");
        fs::write(&temp_path, pid.to_string()).context("Failed to write temporary PID file")?;
        fs::set_permissions(&temp_path, fs::Permissions::from_mode(0o600))
            .context("Failed to set PID file permissions")?;
        fs::rename(&temp_path, pid_path).context("Failed to rename PID file")?;
        Ok(())
    }

    pub fn verify_qemu_process_with_vm_id(pid: u32, expected_args: &[String], vm_id: &str) -> bool {
        let cmdline_path = format!("/proc/{}/cmdline", pid);
        let cmdline_bytes = match fs::read(&cmdline_path) {
            Ok(c) => c,
            Err(_) => return false,
        };

        // Parse NUL-separated arguments
        let args: Vec<&[u8]> = cmdline_bytes.split(|&b| b == 0).collect();
        if args.is_empty() {
            return false;
        }

        // First argument should be qemu-system
        let first_arg = String::from_utf8_lossy(args[0]);
        if !first_arg.contains("qemu-system") {
            return false;
        }

        // Reconstruct full command line for matching
        let cmdline = String::from_utf8_lossy(&cmdline_bytes);

        // Check for VM ID in process arguments
        if !cmdline.contains(vm_id) {
            return false;
        }

        // Check that expected args are present
        for arg in expected_args {
            if !cmdline.contains(arg) {
                return false;
            }
        }
        true
    }

    async fn wait_qmp_ready(&self) -> Result<()> {
        for _ in 0..100 {
            if self.qmp_socket.exists() {
                if let Ok(mut stream) = UnixStream::connect(&self.qmp_socket).await {
                    let mut reader = BufReader::new(&mut stream);
                    let mut line = String::new();
                    if reader.read_line(&mut line).await.is_ok() {
                        let line = line.trim();
                        if line.contains("QMP") {
                            // Send qmp_capabilities and wait for response
                            let id = next_qmp_id();
                            let cap_cmd =
                                format!("{{\"execute\":\"qmp_capabilities\",\"id\":{}}}\n", id);
                            stream.write_all(cap_cmd.as_bytes()).await?;
                            stream.flush().await?;

                            // Read response
                            let mut response = String::new();
                            let _ = reader.read_line(&mut response).await;
                            if response.contains("return") {
                                return Ok(());
                            }
                        }
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        anyhow::bail!("QMP socket not ready after timeout");
    }

    pub async fn shutdown(&self) -> Result<()> {
        let pid = *self.pid.lock().await;
        if pid.is_none() {
            return Ok(());
        }

        // Try graceful shutdown via QMP
        if let Ok(mut stream) = UnixStream::connect(&self.qmp_socket).await {
            let id = next_qmp_id();
            let shutdown_cmd = format!("{{\"execute\":\"system_powerdown\",\"id\":{}}}\n", id);
            if stream.write_all(shutdown_cmd.as_bytes()).await.is_ok()
                && stream.flush().await.is_ok()
            {
                // Read response
                let mut reader = BufReader::new(&mut stream);
                let mut response = String::new();
                let _ = reader.read_line(&mut response).await;

                // Wait for process to exit
                for _ in 0..60 {
                    if let Some(p) = *self.pid.lock().await {
                        if !Self::is_process_alive(p) {
                            break;
                        }
                    } else {
                        break;
                    }
                    tokio::time::sleep(Duration::from_millis(500)).await;
                }
            }
        }

        // Check if process exited gracefully
        if let Some(p) = *self.pid.lock().await {
            if Self::is_process_alive(p) {
                anyhow::bail!("VM did not shut down gracefully within timeout; use force stop");
            }
        }

        // Clean up files after process exits
        self.cleanup_files().await;
        Ok(())
    }

    pub async fn force_kill(&self) -> Result<()> {
        let pid = *self.pid.lock().await;
        if let Some(p) = pid {
            if Self::is_process_alive(p) {
                let _ = signal::kill(Pid::from_raw(p as i32), Signal::SIGKILL);
                // Wait a bit for process to die
                tokio::time::sleep(Duration::from_millis(100)).await;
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
    }

    fn is_process_alive(pid: u32) -> bool {
        std::path::Path::new(&format!("/proc/{}", pid)).exists()
    }
}

// Non-Unix stub implementation
#[cfg(not(target_family = "unix"))]
pub struct QemuProcess;

#[cfg(not(target_family = "unix"))]
impl QemuProcess {
    pub fn new(_qmp_socket: PathBuf, _pid_path: PathBuf, _vm_id: String) -> Self {
        Self
    }

    pub async fn start(&self, _qemu_binary: &Path, _args: Vec<String>) -> Result<u32> {
        anyhow::bail!("QEMU process management is only supported on Unix-like systems");
    }

    pub async fn shutdown(&self) -> Result<()> {
        Ok(())
    }

    pub async fn force_kill(&self) -> Result<()> {
        Ok(())
    }
}

impl QemuProcess {
    /// Get the QMP socket path
    pub fn qmp_socket(&self) -> &Path {
        #[cfg(target_family = "unix")]
        return &self.qmp_socket;
        #[cfg(not(target_family = "unix"))]
        return Path::new("");
    }

    /// Get the PID path
    pub fn pid_path(&self) -> &Path {
        #[cfg(target_family = "unix")]
        return &self.pid_path;
        #[cfg(not(target_family = "unix"))]
        return Path::new("");
    }

    /// Get the VM ID
    pub fn vm_id(&self) -> &str {
        #[cfg(target_family = "unix")]
        return &self.vm_id;
        #[cfg(not(target_family = "unix"))]
        return "";
    }

    /// Get current PID
    pub async fn pid(&self) -> Option<u32> {
        #[cfg(target_family = "unix")]
        return *self.pid.lock().await;
        #[cfg(not(target_family = "unix"))]
        return None;
    }

    /// Alias for pid() for compatibility
    pub async fn get_pid(&self) -> Option<u32> {
        self.pid().await
    }

    /// Query VM status via QMP
    pub async fn query_status(&self) -> Result<VmState> {
        #[cfg(target_family = "unix")]
        {
            use crate::hypervisor::get_vm_status;
            // We need the VM config and storage to call get_vm_status
            // For now, return the basic state based on PID
            if let Some(p) = *self.pid.lock().await {
                if Self::is_process_alive(p) {
                    return Ok(VmState::Running);
                }
            }
            if self.qmp_socket.exists() {
                return Ok(VmState::Unknown);
            }
            Ok(VmState::Stopped)
        }
        #[cfg(not(target_family = "unix"))]
        {
            Ok(VmState::Unknown)
        }
    }

    /// Check if a process is alive by checking /proc
    pub fn is_process_alive(_pid: u32) -> bool {
        #[cfg(target_family = "unix")]
        {
            std::path::Path::new(&format!("/proc/{}", _pid)).exists()
        }
        #[cfg(not(target_family = "unix"))]
        {
            false
        }
    }

    /// Verify QEMU process belongs to this VM by checking /proc/<pid>/cmdline
    pub fn verify_qemu_process_with_vm_id(
        _pid: u32,
        _expected_args: &[String],
        _vm_id: &str,
    ) -> bool {
        #[cfg(target_family = "unix")]
        {
            let cmdline_path = format!("/proc/{}/cmdline", _pid);
            let cmdline_bytes = match fs::read(&cmdline_path) {
                Ok(c) => c,
                Err(_) => return false,
            };

            // Parse NUL-separated arguments
            let args: Vec<&[u8]> = cmdline_bytes.split(|&b| b == 0).collect();
            if args.is_empty() {
                return false;
            }

            // First argument should be qemu-system
            let first_arg = String::from_utf8_lossy(args[0]);
            if !first_arg.contains("qemu-system") {
                return false;
            }

            // Check for VM ID in process arguments
            let cmdline = String::from_utf8_lossy(&cmdline_bytes);
            if !cmdline.contains(vm_id) {
                return false;
            }

            true
        }
        #[cfg(not(target_family = "unix"))]
        {
            false
        }
    }
}

pub fn build_qemu_args(
    config: &VmConfig,
    qemu_binary: &Path,
    storage: &StoragePaths,
    _qemu_version: &QemuVersion,
    host_info: &HostInfo,
) -> Result<QemuArgs> {
    let vm_dir = storage.vm_dir(&config.id)?;
    let disk_path = vm_dir.join("disk.qcow2");
    let qmp_socket = vm_dir.join("qmp.sock");
    let pid_path = vm_dir.join("qemu.pid");
    let seed_iso = vm_dir.join("seed.iso");
    let ovmf_code = host_info.ovmf_code_paths.first().cloned();
    let ovmf_vars = host_info.ovmf_vars_paths.first().cloned();

    // Determine if KVM acceleration is available
    let use_kvm = host_info.kvm_available && cfg!(target_os = "linux");

    // Allocate SPICE port for display
    let spice_port = allocate_spice_port(&config.id);

    // Build display configuration
    let display = Some(DisplayInfo {
        protocol: "spice".to_string(),
        host: "127.0.0.1".to_string(),
        port: spice_port,
        tls_port: None,
    });

    let mut args = Vec::new();

    // QEMU binary
    args.push(qemu_binary.to_string_lossy().to_string());

    // Machine type
    if use_kvm {
        args.push("-machine".to_string());
        args.push("q35,accel=kvm,kernel-irqchip=split".to_string());
    } else {
        args.push("-machine".to_string());
        args.push("q35".to_string());
    }

    // CPU
    args.push("-cpu".to_string());
    args.push("host".to_string());

    // SMP
    args.push("-smp".to_string());
    args.push(config.vcpus.to_string());

    // Memory
    args.push("-m".to_string());
    args.push(format!("{}M", config.memory_mb));

    // Dynamic maxmem (double the requested memory, up to 16G)
    let maxmem_mb = (config.memory_mb * 2).min(16384);
    args.push("-object".to_string());
    args.push(format!("memory-backend-ram,size={}M,id=ram", maxmem_mb));

    // Firmware
    match config.firmware {
        FirmwareType::UEFI => {
            if let (Some(code), Some(vars)) = (ovmf_code, ovmf_vars) {
                args.push("-drive".to_string());
                args.push(format!(
                    "if=pflash,format=raw,readonly=on,file={}",
                    qemu_escape(&code.to_string_lossy())
                ));
                args.push("-drive".to_string());
                args.push(format!(
                    "if=pflash,format=raw,file={}",
                    qemu_escape(&vars.to_string_lossy())
                ));
            } else {
                anyhow::bail!("UEFI firmware not found. Please install OVMF/edk2 package.");
            }
        }
        FirmwareType::BIOS => {
            // SeaBIOS is built into QEMU
        }
    }

    // Disk
    args.push("-drive".to_string());
    args.push(format!(
        "if=virtio,format=qcow2,file={}",
        qemu_escape(&disk_path.to_string_lossy())
    ));

    // Seed ISO (cloud-init)
    if seed_iso.exists() {
        args.push("-drive".to_string());
        args.push(format!(
            "if=virtio,format=raw,readonly=on,file={}",
            qemu_escape(&seed_iso.to_string_lossy())
        ));
    }

    // ISO (if provided)
    if let Some(iso) = &config.iso_path {
        args.push("-cdrom".to_string());
        args.push(qemu_escape(&iso.to_string_lossy()));
    }

    // Network
    match config.network_mode {
        NetworkMode::UserNat => {
            args.push("-nic".to_string());
            args.push("user,model=virtio-net-pci".to_string());
        }
        NetworkMode::Isolated => {
            // No network
        }
    }

    // SPICE display
    args.push("-spice".to_string());
    args.push(format!(
        "port={},addr=127.0.0.1,disable-ticketing=off",
        spice_port
    ));

    // SPICE agent channel
    args.push("-chardev".to_string());
    args.push("spicevmc,id=charspice0,name=vdagent".to_string());
    args.push("-device".to_string());
    args.push("virtio-serial-pci,id=virtio-serial0".to_string());
    args.push("-device".to_string());
    args.push("virtserialport,chardev=charspice0,name=com.redhat.spice.0".to_string());

    // QMP socket
    args.push("-qmp".to_string());
    args.push(format!(
        "unix:{},server,nowait",
        qemu_escape(&qmp_socket.to_string_lossy())
    ));

    // PID file
    args.push("-pidfile".to_string());
    args.push(pid_path.to_string_lossy().to_string());

    // No graphical output (headless)
    args.push("-display".to_string());
    args.push("none".to_string());

    // No serial/parallel
    args.push("-serial".to_string());
    args.push("none".to_string());
    args.push("-parallel".to_string());
    args.push("none".to_string());

    // RTC
    args.push("-rtc".to_string());
    args.push("base=utc,clock=host".to_string());

    // USB tablet for better mouse integration
    args.push("-device".to_string());
    args.push("usb-tablet".to_string());

    // Audio (none for headless)
    args.push("-audio".to_string());
    args.push("none".to_string());

    // Balloon for memory management
    args.push("-device".to_string());
    args.push("virtio-balloon-pci".to_string());

    Ok(QemuArgs {
        args,
        pid: None,
        qmp_socket,
        display,
    })
}

/// Handle telemetry command - query QEMU status via QMP
pub async fn handle_telemetry(_qmp_socket: &Path) -> Result<serde_json::Value> {
    #[cfg(target_family = "unix")]
    {
        if !qmp_socket.exists() {
            anyhow::bail!("QMP socket not found: {}", qmp_socket.display());
        }

        let mut stream = UnixStream::connect(qmp_socket).await?;
        let mut reader = BufReader::new(&mut stream);

        // Read QMP greeting
        let mut greeting = String::new();
        reader.read_line(&mut greeting).await?;
        if !greeting.contains("QMP") {
            anyhow::bail!("Invalid QMP greeting");
        }

        // Send qmp_capabilities
        let id = next_qmp_id();
        let cap_cmd = format!("{{\"execute\":\"qmp_capabilities\",\"id\":{}}}\n", id);
        stream.write_all(cap_cmd.as_bytes()).await?;
        stream.flush().await?;

        // Read qmp_capabilities response
        let mut response = String::new();
        reader.read_line(&mut response).await?;

        // Send query-status
        let id = next_qmp_id();
        let status_cmd = format!("{{\"execute\":\"query-status\",\"id\":{}}}\n", id);
        stream.write_all(status_cmd.as_bytes()).await?;
        stream.flush().await?;

        // Read query-status response
        let mut response = String::new();
        reader.read_line(&mut response).await?;

        // Parse JSON response
        let json: serde_json::Value = serde_json::from_str(response.trim())?;

        // Extract status
        let status = json
            .get("return")
            .and_then(|r| r.get("status"))
            .and_then(|s| s.as_str())
            .unwrap_or("unknown");

        Ok(serde_json::json!({
            "status": status,
            "qmp_socket": qmp_socket.to_string_lossy(),
        }))
    }
    #[cfg(not(target_family = "unix"))]
    {
        anyhow::bail!("QMP telemetry is only supported on Unix-like systems");
    }
}

/// Get VM status by querying QMP
pub async fn get_vm_status(vm: &VmConfig, storage: &StoragePaths) -> Result<VmState> {
    let vm_dir = storage.vm_dir(&vm.id)?;
    let qmp_socket = vm_dir.join("qmp.sock");
    let pid_path = vm_dir.join("qemu.pid");

    // First check if PID file exists and process is alive
    if pid_path.exists() {
        if let Ok(pid_str) = fs::read_to_string(&pid_path) {
            if let Ok(_pid) = pid_str.trim().parse::<u32>() {
                #[cfg(target_family = "unix")]
                {
                    if std::path::Path::new(&format!("/proc/{}", _pid)).exists() {
                        // Try to get status via QMP
                        if qmp_socket.exists() {
                            if let Ok(status) = query_qmp_status(&qmp_socket).await {
                                return Ok(status);
                            }
                        }
                        // Process exists but QMP not available, assume running
                        return Ok(VmState::Running);
                    }
                }
                #[cfg(not(target_family = "unix"))]
                {
                    // On non-Unix, we can't easily check /proc
                    return Ok(VmState::Unknown);
                }
            }
        }
    }

    // Check if QMP socket exists (stale)
    if qmp_socket.exists() {
        return Ok(VmState::Unknown);
    }

    Ok(VmState::Stopped)
}

#[cfg(target_family = "unix")]
#[allow(dead_code)]
async fn query_qmp_status(_qmp_socket: &Path) -> Result<VmState> {
    if !_qmp_socket.exists() {
        anyhow::bail!("QMP socket not found");
    }

    let mut stream = UnixStream::connect(_qmp_socket).await?;
    let mut reader = BufReader::new(&mut stream);

    // Read QMP greeting
    let mut greeting = String::new();
    reader.read_line(&mut greeting).await?;
    if !greeting.contains("QMP") {
        anyhow::bail!("Invalid QMP greeting");
    }

    // Send qmp_capabilities
    let id = next_qmp_id();
    let cap_cmd = format!("{{\"execute\":\"qmp_capabilities\",\"id\":{}}}\n", id);
    stream.write_all(cap_cmd.as_bytes()).await?;
    stream.flush().await?;

    // Read qmp_capabilities response
    let mut response = String::new();
    reader.read_line(&mut response).await?;

    // Send query-status
    let id = next_qmp_id();
    let status_cmd = format!("{{\"execute\":\"query-status\",\"id\":{}}}\n", id);
    stream.write_all(status_cmd.as_bytes()).await?;
    stream.flush().await?;

    // Read query-status response
    let mut response = String::new();
    reader.read_line(&mut response).await?;

    // Parse JSON response
    let json: serde_json::Value = serde_json::from_str(response.trim())?;

    // Extract status
    let status = json
        .get("return")
        .and_then(|r| r.get("status"))
        .and_then(|s| s.as_str())
        .unwrap_or("unknown");

    Ok(match status {
        "running" => VmState::Running,
        "paused" => VmState::Paused,
        "shutdown" | "shutting-down" | "postmigrate" => VmState::Stopped,
        "inmigrate" | "finish-migrate" => VmState::Unknown,
        _ => VmState::Unknown,
    })
}

#[cfg(not(target_family = "unix"))]
#[allow(dead_code)]
async fn query_qmp_status(_qmp_socket: &Path) -> Result<VmState> {
    Ok(VmState::Unknown)
}
