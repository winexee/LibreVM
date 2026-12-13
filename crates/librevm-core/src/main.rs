use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use librevm_core::{
    disk::{
        apply_snapshot, create_disk, create_snapshot, delete_snapshot, get_disk_info,
        list_snapshots,
    },
    hypervisor::{build_qemu_args, get_vm_status, QemuProcess},
    identity::{generate_password_hash, generate_seed_iso},
    model::{FirmwareType, IdentityProfile, NetworkMode, OsType, VmConfig, VmState},
    storage::{StoragePaths, VmLock},
    sys::{get_kvm_info, HostInfo, QemuVersion},
};
use serde_json::json;
use std::fs;
use std::io::{self, Read};
use std::path::Path;
use std::path::PathBuf;

#[derive(Parser)]
#[command(name = "librevm-core", version, about = "LibreVM Core CLI")]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    #[command(name = "host-info")]
    HostInfo,
    #[command(name = "list")]
    List,
    #[command(name = "create")]
    Create {
        #[arg(long)]
        name: String,
        #[arg(long, default_value = "linux")]
        os_type: String,
        #[arg(long, default_value = "2")]
        vcpus: u32,
        #[arg(long, default_value = "2048")]
        memory_mb: u64,
        #[arg(long, default_value = "20")]
        disk_size_gb: u64,
        #[arg(long, default_value = "user-nat")]
        network_mode: String,
        #[arg(long, default_value = "uefi")]
        firmware: String,
        #[arg(long)]
        iso_path: Option<PathBuf>,
        #[arg(long, default_value = "user")]
        username: String,
        #[arg(long, default_value = "false")]
        password_stdin: bool,
        #[arg(long, default_value = "librevm")]
        hostname: String,
    },
    #[command(name = "start")]
    Start {
        #[arg(long)]
        id: String,
    },
    #[command(name = "stop")]
    Stop {
        #[arg(long)]
        id: String,
        #[arg(long, default_value = "false")]
        force: bool,
    },
    #[command(name = "delete")]
    Delete {
        #[arg(long)]
        id: String,
    },
    #[command(name = "snapshot")]
    Snapshot {
        #[arg(long)]
        id: String,
        #[command(subcommand)]
        action: SnapshotAction,
    },
    #[command(name = "telemetry")]
    Telemetry {
        #[arg(long)]
        id: String,
    },
    #[command(name = "disk-info")]
    DiskInfo {
        #[arg(long)]
        id: String,
    },
}

#[derive(Subcommand)]
enum SnapshotAction {
    #[command(name = "create")]
    Create {
        #[arg(long)]
        name: String,
    },
    #[command(name = "list")]
    List,
    #[command(name = "apply")]
    Apply {
        #[arg(long)]
        name: String,
    },
    #[command(name = "delete")]
    Delete {
        #[arg(long)]
        name: String,
    },
}

async fn handle_snapshot(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    action: SnapshotAction,
) -> Result<()> {
    let disk_path: PathBuf = VmConfig::disk_path(vm, storage);
    match action {
        SnapshotAction::Create { name } => {
            create_snapshot(vm, storage, qemu_img, &disk_path, &name).await?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        SnapshotAction::List => {
            let snapshots = list_snapshots(qemu_img, &disk_path)?;
            println!(
                "{}",
                serde_json::to_string(&json!({ "snapshots": snapshots }))?
            );
        }
        SnapshotAction::Apply { name } => {
            apply_snapshot(vm, storage, qemu_img, &disk_path, &name).await?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        SnapshotAction::Delete { name } => {
            delete_snapshot(vm, storage, qemu_img, &disk_path, &name).await?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
    }
    Ok(())
}

async fn handle_telemetry(vm: &VmConfig, storage: &StoragePaths, qemu_img: &Path) -> Result<()> {
    let status = get_vm_status(vm, storage).await?;
    let disk_info = get_disk_info(qemu_img, &VmConfig::disk_path(vm, storage)).ok();
    println!(
        "{}",
        serde_json::to_string(&json!({
            "id": vm.id,
            "name": vm.name,
            "status": status,
            "disk": disk_info,
        }))?
    );
    Ok(())
}

fn handle_disk_info(vm: &VmConfig, storage: &StoragePaths, qemu_img: &Path) -> Result<()> {
    let disk_info = get_disk_info(qemu_img, &VmConfig::disk_path(vm, storage))?;
    println!("{}", serde_json::to_string(&json!({ "disk": disk_info }))?);
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    let storage = StoragePaths::new()?;
    storage.ensure_dirs()?;

    let host_info = HostInfo::detect()?;
    let qemu_binary = host_info.qemu_binary.clone();
    let qemu_img_binary = host_info.qemu_img_binary.clone();
    let qemu_version = qemu_binary
        .as_ref()
        .map(|b| QemuVersion::detect(b))
        .transpose()?;

    let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;

    match cli.command {
        Commands::HostInfo => {
            let kvm_info = get_kvm_info()?;
            let qemu_version_info = qemu_version.as_ref().map(|v| {
                json!({
                    "version": v.version,
                    "major": v.major,
                    "minor": v.minor,
                    "patch": v.patch,
                })
            });
            let output = json!({
                "cpu_cores": host_info.cpu_cores,
                "total_memory_mb": host_info.total_memory_mb,
                "available_memory_mb": host_info.available_memory_mb,
                "kvm_available": host_info.kvm_available,
                "kvm_accessible": host_info.kvm_accessible,
                "kvm_info": kvm_info,
                "qemu_binary": host_info.qemu_binary,
                "qemu_img_binary": host_info.qemu_img_binary,
                "qemu_version": qemu_version_info,
                "ovmf_code_paths": host_info.ovmf_code_paths,
                "ovmf_vars_paths": host_info.ovmf_vars_paths,
            });
            println!("{}", serde_json::to_string(&output)?);
        }
        Commands::List => {
            let vms = VmConfig::list_all(&storage)?;
            let mut list = Vec::new();
            for vm in vms {
                let status = get_vm_status(&vm, &storage)
                    .await
                    .unwrap_or(VmState::Stopped);
                list.push(json!({
                    "id": vm.id,
                    "name": vm.name,
                    "os_type": vm.os_type,
                    "vcpus": vm.vcpus,
                    "memory_mb": vm.memory_mb,
                    "disk_size_gb": vm.disk_size_gb,
                    "network_mode": vm.network_mode,
                    "firmware": vm.firmware,
                    "status": status,
                    "created_at": vm.created_at,
                }));
            }
            println!("{}", serde_json::to_string(&json!({ "vms": list }))?);
        }
        Commands::Create {
            name,
            os_type,
            vcpus,
            memory_mb,
            disk_size_gb,
            network_mode,
            firmware,
            iso_path,
            username,
            password_stdin,
            hostname,
        } => {
            let os_type = match os_type.to_lowercase().as_str() {
                "linux" => OsType::Linux,
                "windows" => OsType::Windows,
                "bsd" => OsType::Bsd,
                _ => OsType::Other,
            };
            let network_mode = match network_mode.to_lowercase().as_str() {
                "isolated" => NetworkMode::Isolated,
                _ => NetworkMode::UserNat,
            };
            let firmware = match firmware.to_lowercase().as_str() {
                "bios" => FirmwareType::BIOS,
                _ => FirmwareType::UEFI,
            };

            let password = if password_stdin {
                let mut buffer = String::new();
                io::stdin()
                    .read_to_string(&mut buffer)
                    .context("Failed to read password from stdin")?;
                buffer.trim_end().to_string()
            } else {
                String::new()
            };

            let password_hash = if password.is_empty() {
                String::new()
            } else {
                generate_password_hash(&password)?
            };

            let mut vm = VmConfig::new(name);
            vm.os_type = os_type;
            vm.vcpus = vcpus;
            vm.memory_mb = memory_mb;
            vm.disk_size_gb = disk_size_gb;
            vm.network_mode = network_mode;
            vm.firmware = firmware;
            vm.iso_path = iso_path;
            vm.identity = IdentityProfile {
                username,
                password_hash,
                hostname,
                authorized_keys: Vec::new(),
                passwordless_sudo: true,
            };

            vm.save(&storage)?;

            let vm_dir = storage.vm_dir(&vm.id)?;

            // Rollback cleanup on failure
            let result = (|| -> Result<()> {
                create_disk(&qemu_img_binary, &vm.disk_path(&storage), vm.disk_size_gb)?;

                let xorriso_path = which::which("xorriso").ok();
                let genisoimage_path = which::which("genisoimage").ok();
                generate_seed_iso(
                    &vm,
                    &storage,
                    xorriso_path.as_deref(),
                    genisoimage_path.as_deref(),
                )?;

                Ok(())
            })();

            if let Err(e) = result {
                // Rollback: delete the VM directory if creation failed
                let _ = fs::remove_dir_all(&vm_dir);
                return Err(e);
            }

            println!("{}", serde_json::to_string(&json!({ "id": vm.id }))?);
        }
        Commands::Start { id } => {
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &id)?;

            let qemu_binary = qemu_binary.context("qemu-system-x86_64 not found in PATH")?;
            let qemu_version = qemu_version.context("qemu-system-x86_64 not found in PATH")?;
            let mut vm = VmConfig::load(&storage, &id)?;
            let qemu_args =
                build_qemu_args(&vm, &qemu_binary, &storage, &qemu_version, &host_info)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path.clone(), id.clone());
            let pid = process.start(&qemu_binary, qemu_args.args).await?;
            vm.last_state = Some(VmState::Running);
            vm.save(&storage)?;
            println!("{}", serde_json::to_string(&json!({ "pid": pid }))?);
        }
        Commands::Stop { id, force } => {
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &id)?;

            let mut vm = VmConfig::load(&storage, &id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path.clone(), id.clone());
            if force {
                process.force_kill().await?;
            } else {
                process.shutdown().await?;
            }
            vm.last_state = Some(VmState::Stopped);
            vm.save(&storage)?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        Commands::Delete { id } => {
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &id)?;

            let vm = VmConfig::load(&storage, &id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path.clone(), id.clone());

            // Check if process is still alive before attempting delete
            let status = process.query_status().await?;
            if status == VmState::Running || status == VmState::Paused {
                anyhow::bail!("VM is still running or paused; stop it first before deleting");
            }

            // Double-check with process verification to ensure no stale PID
            if let Some(pid) = process.get_pid().await {
                if QemuProcess::is_process_alive(pid)
                    && QemuProcess::verify_qemu_process_with_vm_id(pid, &[], &id)
                {
                    anyhow::bail!(
                        "VM process is still running with PID {}; stop it first before deleting",
                        pid
                    );
                }
            }

            let _ = process.force_kill().await;
            VmConfig::delete(&storage, &id)?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        Commands::Snapshot { id, action } => {
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &id)?;

            let vm: VmConfig = VmConfig::load(&storage, &id)?;
            handle_snapshot(&vm, &storage, &qemu_img_binary, action).await?;
        }
        Commands::Telemetry { id } => {
            let vm: VmConfig = VmConfig::load(&storage, &id)?;
            handle_telemetry(&vm, &storage, &qemu_img_binary).await?;
        }
        Commands::DiskInfo { id } => {
            let vm: VmConfig = VmConfig::load(&storage, &id)?;
            handle_disk_info(&vm, &storage, &qemu_img_binary)?;
        }
    }

    Ok(())
}
