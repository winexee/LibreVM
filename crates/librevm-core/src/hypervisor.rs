use crate::model::{FirmwareType, NetworkMode, VmConfig, VmState};
use crate::storage::StoragePaths;
use crate::sys::{HostInfo, QemuVersion};
use anyhow::{Context, Result};
use nix::sys::signal::{self, Signal};
use nix::unistd::Pid;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::process::{Child, Command};
use tokio::sync::Mutex;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QemuArgs {
    pub args: Vec<String>,
    pub pid: Option<u32>,
    pub qmp_socket: PathBuf,
}

pub struct QemuProcess {
    child: Arc<Mutex<Option<Child>>>,
    pid: Arc<Mutex<Option<u32>>>,
    qmp_socket: PathBuf,
}

impl QemuProcess {
    pub fn new(qmp_socket: PathBuf) -> Self {
        Self {
            child: Arc::new(Mutex::new(None)),
            pid: Arc::new(Mutex::new(None)),
            qmp_socket,
        }
    }

    pub async fn start(
        &self,
        qemu_binary: &Path,
        args: Vec<String>,
        pid_path: &Path,
    ) -> Result<u32> {
        let mut cmd = Command::new(qemu_binary);
        cmd.args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let child = cmd.spawn().context("Failed to spawn QEMU process")?;
        let pid = child.id().context("Failed to get QEMU PID")?;

        fs::write(pid_path, pid.to_string()).context("Failed to write PID file")?;

        *self.child.lock().await = Some(child);
        *self.pid.lock().await = Some(pid);

        self.wait_qmp_ready().await?;

        Ok(pid)
    }

    async fn wait_qmp_ready(&self) -> Result<()> {
        for _ in 0..50 {
            if self.qmp_socket.exists() {
                if let Ok(mut stream) = UnixStream::connect(&self.qmp_socket).await {
                    let _ = stream
                        .write_all(b"{ \"execute\": \"qmp_capabilities\" }\n")
                        .await;
                    return Ok(());
                }
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        anyhow::bail!("QMP socket not ready after timeout");
    }

    pub async fn shutdown(&self) -> Result<()> {
        if let Ok(mut stream) = UnixStream::connect(&self.qmp_socket).await {
            let _ = stream
                .write_all(b"{ \"execute\": \"system_powerdown\" }\n")
                .await;
            let _ = stream.flush().await;

            for _ in 0..60 {
                if let Some(pid) = *self.pid.lock().await {
                    if !Self::is_process_alive(pid) {
                        break;
                    }
                }
                tokio::time::sleep(Duration::from_millis(500)).await;
            }
        }
        self.force_kill().await
    }

    pub async fn force_kill(&self) -> Result<()> {
        if let Some(pid) = *self.pid.lock().await {
            if Self::is_process_alive(pid) {
                let _ = signal::kill(Pid::from_raw(pid as i32), Signal::SIGKILL);
            }
        }
        if let Some(mut child) = self.child.lock().await.take() {
            let _ = child.kill().await;
        }
        *self.pid.lock().await = None;
        Ok(())
    }

    pub async fn query_status(&self) -> Result<VmState> {
        let stream = UnixStream::connect(&self.qmp_socket)
            .await
            .context("Failed to connect to QMP socket")?;

        let mut stream = stream;
        let _ = stream
            .write_all(b"{ \"execute\": \"qmp_capabilities\" }\n")
            .await;
        let _ = stream.flush().await;

        let _ = stream
            .write_all(b"{ \"execute\": \"query-status\" }\n")
            .await;
        let _ = stream.flush().await;

        let mut reader = BufReader::new(stream);
        let mut buffer = String::new();
        let mut brace_count = 0;
        let mut found_first_brace = false;

        loop {
            let mut line = String::new();
            let bytes_read = reader.read_line(&mut line).await?;
            if bytes_read == 0 {
                break;
            }
            for ch in line.chars() {
                if ch == '{' {
                    brace_count += 1;
                    found_first_brace = true;
                } else if ch == '}' {
                    brace_count -= 1;
                }
                if found_first_brace {
                    buffer.push(ch);
                }
                if found_first_brace && brace_count == 0 {
                    break;
                }
            }
            if found_first_brace && brace_count == 0 {
                break;
            }
        }

        let response: serde_json::Value = serde_json::from_str(&buffer)?;
        let status = response["return"]["status"].as_str().unwrap_or("unknown");

        // If QMP returns empty status but process is alive, consider it running
        if status == "unknown" || status.is_empty() {
            if let Some(pid) = *self.pid.lock().await {
                if Self::is_process_alive(pid) {
                    return Ok(VmState::Running);
                }
            }
        }

        Ok(match status {
            "running" => VmState::Running,
            "paused" => VmState::Paused,
            "shutdown" | "crashed" | "watchdog" => VmState::Error,
            _ => VmState::Stopped,
        })
    }

    pub fn is_process_alive(pid: u32) -> bool {
        Path::new(&format!("/proc/{}", pid)).exists()
    }

    pub async fn get_pid(&self) -> Option<u32> {
        *self.pid.lock().await
    }

    pub async fn set_pid(&self, pid: u32) {
        *self.pid.lock().await = Some(pid);
    }
}

pub fn build_qemu_args(
    vm: &VmConfig,
    storage: &StoragePaths,
    host_info: &HostInfo,
    _qemu_version: &QemuVersion,
) -> Result<QemuArgs> {
    let mut args = Vec::new();

    args.push("-name".to_string());
    args.push(format!("{},process={}", vm.name, vm.id));

    args.push("-machine".to_string());
    let machine_type = if cfg!(target_arch = "x86_64") {
        "pc-q35-6.2"
    } else {
        "virt"
    };
    args.push(format!(
        "{},accel=kvm:tcg,kernel-irqchip=split",
        machine_type
    ));

    args.push("-cpu".to_string());
    args.push("host,migratable=no".to_string());

    args.push("-smp".to_string());
    args.push(format!(
        "{},cores={},threads=1,sockets=1",
        vm.vcpus, vm.vcpus
    ));

    args.push("-m".to_string());
    args.push(format!("{}M,slots=4,maxmem=16G", vm.memory_mb));

    let disk_path = vm.disk_path(storage);
    args.push("-drive".to_string());
    args.push(format!(
        "file={},format=qcow2,if=virtio,aio=io_uring,cache=none,media=disk,id=disk0",
        disk_path.display()
    ));

    if let Some(iso_path) = &vm.iso_path {
        args.push("-drive".to_string());
        args.push(format!(
            "file={},format=raw,if=virtio,media=cdrom,readonly=on",
            iso_path.display()
        ));
    }

    let seed_iso = vm.seed_iso_path(storage);
    if seed_iso.exists() {
        args.push("-drive".to_string());
        args.push(format!(
            "file={},format=raw,if=virtio,media=cdrom,readonly=on",
            seed_iso.display()
        ));
    }

    match vm.firmware {
        FirmwareType::UEFI => {
            if let Some(code_path) = host_info.ovmf_code_paths.first() {
                args.push("-drive".to_string());
                args.push(format!(
                    "if=pflash,format=raw,readonly=on,file={}",
                    code_path.display()
                ));
                if let Some(vars_path) = host_info.ovmf_vars_paths.first() {
                    let vars_copy = storage.vms_dir.join(&vm.id).join("OVMF_VARS.fd");
                    if !vars_copy.exists() {
                        fs::copy(vars_path, &vars_copy)?;
                    }
                    args.push("-drive".to_string());
                    args.push(format!("if=pflash,format=raw,file={}", vars_copy.display()));
                }
            }
        }
        FirmwareType::BIOS => {}
    }

    match vm.network_mode {
        NetworkMode::UserNat => {
            args.push("-netdev".to_string());
            args.push(
                "user,id=net0,hostfwd=tcp::0-:22,hostfwd=tcp::0-:80,hostfwd=tcp::0-:443"
                    .to_string(),
            );
            args.push("-device".to_string());
            args.push("virtio-net-pci,netdev=net0,romfile=".to_string());
        }
        NetworkMode::Isolated => {
            args.push("-netdev".to_string());
            args.push("user,id=net0,restrict=on".to_string());
            args.push("-device".to_string());
            args.push("virtio-net-pci,netdev=net0,romfile=".to_string());
        }
    }

    args.push("-display".to_string());
    args.push("none".to_string());

    args.push("-vga".to_string());
    args.push("virtio".to_string());

    args.push("-device".to_string());
    args.push("virtio-rng-pci".to_string());

    args.push("-qmp".to_string());
    let qmp_socket = vm.qmp_socket_path(storage);
    args.push(format!("unix:{},server=on,wait=off", qmp_socket.display()));

    args.push("-pidfile".to_string());
    let pid_path = vm.pid_path(storage);
    args.push(pid_path.display().to_string());

    args.push("-daemonize".to_string());

    Ok(QemuArgs {
        args,
        pid: None,
        qmp_socket,
    })
}

pub async fn get_vm_status(vm: &VmConfig, storage: &StoragePaths) -> Result<VmState> {
    let qmp_socket = vm.qmp_socket_path(storage);
    if !qmp_socket.exists() {
        return Ok(VmState::Stopped);
    }

    let pid_path = vm.pid_path(storage);
    let process = QemuProcess::new(qmp_socket);

    // Try to read PID from file for fallback status check
    if pid_path.exists() {
        if let Ok(pid_str) = std::fs::read_to_string(&pid_path) {
            if let Ok(pid) = pid_str.trim().parse::<u32>() {
                *process.pid.lock().await = Some(pid);
            }
        }
    }

    process.query_status().await
}
