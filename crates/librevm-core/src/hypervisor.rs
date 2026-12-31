use crate::model::{FirmwareType, NetworkMode, VmConfig, VmState};
use crate::storage::{atomic_write, set_secure_permissions, StoragePaths};
use crate::sys::{HostInfo, QemuVersion};
use anyhow::{Context, Result};
#[cfg(target_family = "unix")]
use nix::sys::signal::{self, Signal};
#[cfg(target_family = "unix")]
use nix::unistd::Pid;
use serde::{Deserialize, Serialize};
use std::fs;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
#[cfg(target_family = "unix")]
use std::process::Stdio;
#[cfg(target_family = "unix")]
use std::sync::Arc;
#[cfg(target_family = "unix")]
use std::time::Duration;
#[cfg(target_family = "unix")]
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
#[cfg(target_family = "unix")]
use tokio::net::unix::{OwnedReadHalf, OwnedWriteHalf};
#[cfg(target_family = "unix")]
use tokio::net::UnixStream;
#[cfg(target_family = "unix")]
use tokio::process::{Child, Command};
#[cfg(target_family = "unix")]
use tokio::sync::Mutex;

/// Escape commas for QEMU keyval / QemuOpts arguments (`,` -> `,,`).
/// Do NOT apply to standalone raw path options like `-cdrom`.
fn qemu_escape(s: &str) -> String {
    s.replace(',', ",,")
}

/// QMP command IDs for tracking responses
#[cfg(target_family = "unix")]
static QMP_COMMAND_ID: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

#[cfg(target_family = "unix")]
fn next_qmp_id() -> u64 {
    QMP_COMMAND_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
}

/// Dynamically allocate a free local TCP port for SPICE, falling back to a hash of `vm_id`.
fn allocate_spice_port(vm_id: &str) -> u16 {
    if let Ok(listener) = TcpListener::bind("127.0.0.1:0") {
        if let Ok(addr) = listener.local_addr() {
            return addr.port();
        }
    }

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

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DisplayInfo {
    pub protocol: String, // "spice" or "vnc"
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

#[cfg(target_family = "unix")]
async fn qmp_read_response(
    reader: &mut BufReader<OwnedReadHalf>,
    expected_id: u64,
) -> Result<serde_json::Value> {
    for _ in 0..32 {
        let mut line = String::new();
        let bytes = tokio::time::timeout(Duration::from_secs(5), reader.read_line(&mut line))
            .await
            .context("Timed out waiting for QMP response")?
            .context("Failed to read QMP response")?;
        if bytes == 0 {
            anyhow::bail!("QMP socket closed unexpectedly");
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let value: serde_json::Value =
            serde_json::from_str(trimmed).context("Failed to parse QMP JSON response")?;
        // Skip asynchronous QMP events
        if value.get("event").is_some() {
            continue;
        }
        if value.get("id").and_then(|v| v.as_u64()) == Some(expected_id)
            || value.get("return").is_some()
            || value.get("error").is_some()
        {
            if let Some(err) = value.get("error") {
                anyhow::bail!("QMP command returned error: {}", err);
            }
            return Ok(value);
        }
    }
    anyhow::bail!("Exceeded maximum QMP messages without matching response")
}

#[cfg(target_family = "unix")]
async fn qmp_connect_and_handshake(
    qmp_socket: &Path,
) -> Result<(BufReader<OwnedReadHalf>, OwnedWriteHalf)> {
    let stream = tokio::time::timeout(Duration::from_secs(5), UnixStream::connect(qmp_socket))
        .await
        .context("Timed out connecting to QMP socket")?
        .with_context(|| format!("Failed to connect to QMP socket {}", qmp_socket.display()))?;

    let (read_half, mut write_half) = stream.into_split();
    let mut reader = BufReader::new(read_half);

    // Read QMP greeting
    let mut greeting = String::new();
    tokio::time::timeout(Duration::from_secs(5), reader.read_line(&mut greeting))
        .await
        .context("Timed out waiting for QMP greeting")?
        .context("Failed to read QMP greeting")?;
    if !greeting.contains("QMP") {
        anyhow::bail!("Invalid QMP greeting: {}", greeting.trim());
    }

    // Send qmp_capabilities handshake
    let id = next_qmp_id();
    let cap_cmd = format!("{{\"execute\":\"qmp_capabilities\",\"id\":{}}}\n", id);
    write_half
        .write_all(cap_cmd.as_bytes())
        .await
        .context("Failed to write qmp_capabilities")?;
    write_half
        .flush()
        .await
        .context("Failed to flush qmp_capabilities")?;

    let _ = qmp_read_response(&mut reader, id).await?;

    Ok((reader, write_half))
}

#[cfg(target_family = "unix")]
async fn qmp_execute(
    reader: &mut BufReader<OwnedReadHalf>,
    write_half: &mut OwnedWriteHalf,
    command: &str,
) -> Result<serde_json::Value> {
    let id = next_qmp_id();
    let payload = format!("{{\"execute\":\"{}\",\"id\":{}}}\n", command, id);
    write_half
        .write_all(payload.as_bytes())
        .await
        .with_context(|| format!("Failed to send QMP command '{}'", command))?;
    write_half
        .flush()
        .await
        .with_context(|| format!("Failed to flush QMP command '{}'", command))?;
    qmp_read_response(reader, id).await
}

// Unix-specific QEMU process management
#[cfg(target_family = "unix")]
pub struct QemuProcess {
    child: Arc<Mutex<Option<Child>>>,
    pid: Arc<Mutex<Option<u32>>>,
    qmp_socket: PathBuf,
    pid_path: PathBuf,
    display_path: PathBuf,
    vm_id: String,
}

#[cfg(target_family = "unix")]
impl QemuProcess {
    pub fn new(qmp_socket: PathBuf, pid_path: PathBuf, vm_id: String) -> Self {
        let display_path = pid_path.with_file_name("display.json");
        Self {
            child: Arc::new(Mutex::new(None)),
            pid: Arc::new(Mutex::new(None)),
            qmp_socket,
            pid_path,
            display_path,
            vm_id,
        }
    }

    fn read_pid_file(&self) -> Option<u32> {
        let pid_str = fs::read_to_string(&self.pid_path).ok()?;
        pid_str.trim().parse::<u32>().ok()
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

    pub async fn start(
        &self,
        qemu_binary: &Path,
        args: Vec<String>,
        display: Option<&DisplayInfo>,
    ) -> Result<u32> {
        // Check if this VM is already running across invocations
        if let Some(old_pid) = self.resolve_running_pid().await {
            anyhow::bail!("VM is already running with PID {}", old_pid);
        }

        // Clean up stale runtime files from a previous crashed run
        self.cleanup_files().await;

        let mut cmd = Command::new(qemu_binary);
        cmd.args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .process_group(0);

        let child = cmd.spawn().context("Failed to spawn QEMU process")?;
        let pid = child.id().context("Failed to get QEMU PID")?;

        *self.child.lock().await = Some(child);
        *self.pid.lock().await = Some(pid);

        // Write PID file atomically (Rust is the single writer; -pidfile is not passed to QEMU)
        if let Err(e) = Self::write_pid_file_atomic(&self.pid_path, pid) {
            let _ = self.force_kill().await;
            return Err(e);
        }

        if let Err(e) = self.wait_qmp_ready().await {
            let _ = self.force_kill().await;
            anyhow::bail!("QMP handshake failed: {}", e);
        }

        // Verify /proc/<pid>/cmdline AFTER QMP handshake so there is no fork/exec race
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

    fn write_pid_file_atomic(pid_path: &Path, pid: u32) -> Result<()> {
        atomic_write(pid_path, pid.to_string().as_bytes()).context("Failed to write PID file")
    }

    async fn wait_qmp_ready(&self) -> Result<()> {
        for _ in 0..100 {
            // Check if the child process exited early
            if let Some(child) = self.child.lock().await.as_mut() {
                if let Ok(Some(status)) = child.try_wait() {
                    anyhow::bail!("QEMU process exited early with status: {}", status);
                }
            }

            if self.qmp_socket.exists() && qmp_connect_and_handshake(&self.qmp_socket).await.is_ok()
            {
                return Ok(());
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        anyhow::bail!("QMP socket not ready after timeout");
    }

    pub async fn shutdown(&self) -> Result<()> {
        let Some(pid) = self.resolve_running_pid().await else {
            self.cleanup_files().await;
            return Ok(());
        };

        // Try graceful shutdown via QMP (qmp_capabilities handshake BEFORE system_powerdown)
        if self.qmp_socket.exists() {
            if let Ok((mut reader, mut write_half)) =
                qmp_connect_and_handshake(&self.qmp_socket).await
            {
                let _ = qmp_execute(&mut reader, &mut write_half, "system_powerdown").await;
            }
        }

        // Wait for process to exit
        for _ in 0..60 {
            if let Some(child) = self.child.lock().await.as_mut() {
                let _ = child.try_wait();
            }
            if !Self::is_process_alive(pid)
                || !Self::verify_qemu_process_with_vm_id(pid, &[], &self.vm_id)
            {
                break;
            }
            tokio::time::sleep(Duration::from_millis(500)).await;
        }

        if Self::is_process_alive(pid)
            && Self::verify_qemu_process_with_vm_id(pid, &[], &self.vm_id)
        {
            anyhow::bail!("VM did not shut down gracefully within timeout; use force stop");
        }

        if let Some(mut child) = self.child.lock().await.take() {
            let _ = child.wait().await;
        }
        *self.pid.lock().await = None;
        self.cleanup_files().await;
        Ok(())
    }

    pub async fn force_kill(&self) -> Result<()> {
        // Resolve PID from memory or pid_path and verify /proc/<pid>/cmdline belongs to this VM BEFORE SIGKILL
        if let Some(p) = self.resolve_running_pid().await {
            if Self::is_process_alive(p)
                && Self::verify_qemu_process_with_vm_id(p, &[], &self.vm_id)
            {
                let _ = signal::kill(Pid::from_raw(p as i32), Signal::SIGKILL);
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
        let _ = fs::remove_file(&self.display_path);
    }
}

// Non-Unix stub implementation
#[cfg(not(target_family = "unix"))]
pub struct QemuProcess {
    qmp_socket: PathBuf,
    pid_path: PathBuf,
    display_path: PathBuf,
    vm_id: String,
}

#[cfg(not(target_family = "unix"))]
impl QemuProcess {
    pub fn new(qmp_socket: PathBuf, pid_path: PathBuf, vm_id: String) -> Self {
        let display_path = pid_path.with_file_name("display.json");
        Self {
            qmp_socket,
            pid_path,
            display_path,
            vm_id,
        }
    }

    pub async fn resolve_running_pid(&self) -> Option<u32> {
        None
    }

    pub async fn start(
        &self,
        _qemu_binary: &Path,
        _args: Vec<String>,
        _display: Option<&DisplayInfo>,
    ) -> Result<u32> {
        anyhow::bail!("QEMU process management is only supported on Unix-like systems");
    }

    pub async fn shutdown(&self) -> Result<()> {
        let _ = fs::remove_file(&self.pid_path);
        let _ = fs::remove_file(&self.qmp_socket);
        let _ = fs::remove_file(&self.display_path);
        Ok(())
    }

    pub async fn force_kill(&self) -> Result<()> {
        let _ = fs::remove_file(&self.pid_path);
        let _ = fs::remove_file(&self.qmp_socket);
        let _ = fs::remove_file(&self.display_path);
        Ok(())
    }
}

impl QemuProcess {
    /// Get the QMP socket path
    pub fn qmp_socket(&self) -> &Path {
        &self.qmp_socket
    }

    /// Get the PID path
    pub fn pid_path(&self) -> &Path {
        &self.pid_path
    }

    /// Get the display info path
    pub fn display_path(&self) -> &Path {
        &self.display_path
    }

    /// Get the VM ID
    pub fn vm_id(&self) -> &str {
        &self.vm_id
    }

    /// Get current verified running PID (checks memory and `pid_path`)
    pub async fn pid(&self) -> Option<u32> {
        self.resolve_running_pid().await
    }

    /// Alias for pid() for compatibility
    pub async fn get_pid(&self) -> Option<u32> {
        self.pid().await
    }

    /// Query VM status using PID verification and QMP
    pub async fn query_status(&self) -> Result<VmState> {
        #[cfg(target_family = "unix")]
        {
            if self.resolve_running_pid().await.is_some() {
                if self.qmp_socket.exists() {
                    if let Ok(state) = query_qmp_status(&self.qmp_socket).await {
                        return Ok(state);
                    }
                }
                return Ok(VmState::Running);
            }

            if self.qmp_socket.exists() {
                if let Ok(state) = query_qmp_status(&self.qmp_socket).await {
                    return Ok(state);
                }
            }

            Ok(VmState::Stopped)
        }
        #[cfg(not(target_family = "unix"))]
        {
            if self.pid_path.exists() || self.qmp_socket.exists() {
                Ok(VmState::Unknown)
            } else {
                Ok(VmState::Stopped)
            }
        }
    }

    /// Check if a process is alive by checking /proc (treating zombie processes as dead)
    pub fn is_process_alive(pid: u32) -> bool {
        #[cfg(target_family = "unix")]
        {
            let proc_dir = PathBuf::from(format!("/proc/{}", pid));
            if !proc_dir.exists() {
                return false;
            }
            if let Ok(stat) = fs::read_to_string(proc_dir.join("stat")) {
                // Process state is the first token after the closing ')' of comm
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
        #[cfg(not(target_family = "unix"))]
        {
            let _ = pid;
            false
        }
    }

    /// Verify QEMU process belongs to this VM by checking /proc/<pid>/cmdline
    pub fn verify_qemu_process_with_vm_id(pid: u32, expected_args: &[String], vm_id: &str) -> bool {
        #[cfg(target_family = "unix")]
        {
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

            let cmdline = String::from_utf8_lossy(&cmdline_bytes);

            // Check for VM ID in process arguments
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
        #[cfg(not(target_family = "unix"))]
        {
            let _ = (pid, expected_args, vm_id);
            false
        }
    }
}

pub fn build_qemu_args(
    config: &VmConfig,
    _qemu_binary: &Path,
    storage: &StoragePaths,
    _qemu_version: &QemuVersion,
    host_info: &HostInfo,
) -> Result<QemuArgs> {
    let vm_dir = storage.vm_dir(&config.id)?;
    let disk_path = vm_dir.join("disk.qcow2");
    let qmp_socket = vm_dir.join("qmp.sock");
    let seed_iso = vm_dir.join("seed.iso");
    let ovmf_code = host_info.ovmf_code_paths.first().cloned();
    let ovmf_vars = host_info.ovmf_vars_paths.first().cloned();

    // Determine if KVM acceleration is available and accessible
    let use_kvm = host_info.kvm_available && host_info.kvm_accessible && cfg!(target_os = "linux");

    // Dynamically allocate a free SPICE port for display
    let spice_port = allocate_spice_port(&config.id);

    let display = Some(DisplayInfo {
        protocol: "spice".to_string(),
        host: "127.0.0.1".to_string(),
        port: spice_port,
        tls_port: None,
    });

    let mut args = Vec::new();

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
    if use_kvm {
        args.push("host".to_string());
    } else {
        args.push("max".to_string());
    }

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
                // Copy host OVMF_VARS.fd to a per-VM writable copy inside vm_dir if not present
                let vm_ovmf_vars = vm_dir.join("OVMF_VARS.fd");
                if !vm_ovmf_vars.exists() {
                    fs::copy(&vars, &vm_ovmf_vars).with_context(|| {
                        format!(
                            "Failed to copy OVMF_VARS from {} to {}",
                            vars.display(),
                            vm_ovmf_vars.display()
                        )
                    })?;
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

    // ISO (if provided) - raw path option, do NOT apply qemu_escape
    if let Some(iso) = &config.iso_path {
        args.push("-cdrom".to_string());
        args.push(iso.to_string_lossy().to_string());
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

    // Graphics device for SPICE
    args.push("-device".to_string());
    args.push("virtio-vga".to_string());

    // SPICE display (localhost only)
    args.push("-spice".to_string());
    args.push(format!(
        "port={},addr=127.0.0.1,disable-ticketing=on",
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

    // No local GUI window (SPICE provides remote display)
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

    // USB controller + USB tablet for better mouse integration
    args.push("-device".to_string());
    args.push("qemu-xhci".to_string());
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
pub async fn handle_telemetry(qmp_socket: &Path) -> Result<serde_json::Value> {
    #[cfg(target_family = "unix")]
    {
        if !qmp_socket.exists() {
            anyhow::bail!("QMP socket not found: {}", qmp_socket.display());
        }

        let (mut reader, mut write_half) = qmp_connect_and_handshake(qmp_socket).await?;
        let json = qmp_execute(&mut reader, &mut write_half, "query-status").await?;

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
        let _ = qmp_socket;
        anyhow::bail!("QMP telemetry is only supported on Unix-like systems");
    }
}

/// Get VM status by checking verified PID and querying QMP
pub async fn get_vm_status(vm: &VmConfig, storage: &StoragePaths) -> Result<VmState> {
    let qmp_socket = vm.qmp_socket_path(storage);
    let pid_path = vm.pid_path(storage);
    let process = QemuProcess::new(qmp_socket, pid_path, vm.id.clone());
    process.query_status().await
}

#[cfg(target_family = "unix")]
async fn query_qmp_status(qmp_socket: &Path) -> Result<VmState> {
    if !qmp_socket.exists() {
        anyhow::bail!("QMP socket not found");
    }

    let (mut reader, mut write_half) = qmp_connect_and_handshake(qmp_socket).await?;
    let json = qmp_execute(&mut reader, &mut write_half, "query-status").await?;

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
