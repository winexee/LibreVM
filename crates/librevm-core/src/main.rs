use anyhow::{Context, Result};
use chrono::Utc;
use clap::{Parser, Subcommand};
use librevm_core::{
    disk::{
        apply_snapshot_with_tree, check_disk, clone_disk_full, clone_disk_linked, create_disk,
        create_snapshot_with_description, delete_snapshot_with_tree, edit_snapshot_description,
        get_disk_info, import_disk, list_snapshot_tree, resize_disk_grow_only,
    },
    hypervisor::{
        apply_windows_icon_to_pid, build_qemu_args, get_vm_status, read_display_info,
        validate_start_prerequisites, QemuProcess,
    },
    identity::{generate_password_hash, generate_seed_iso},
    model::{
        generate_random_mac, validate_mac_address, BootDevice, FirmwareType, IdentityProfile,
        NetworkMode, NicModel, OsType, PortForwardRule, VmConfig, VmState, VmUpdateSpec,
    },
    storage::{set_secure_permissions, StoragePaths, VmLock},
    sys::{find_xorriso_binary, get_kvm_info, HostInfo, QemuVersion},
};
use serde_json::json;
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};

#[derive(Parser)]
#[command(name = "librevm-core", version, about = "LibreVM Core CLI")]
struct Cli {
    /// Emit JSON output (accepted globally before or after subcommands)
    #[arg(long, global = true, default_value_t = false)]
    json: bool,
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
        #[arg(long)]
        os_profile: Option<String>,
        #[arg(long, default_value = "2")]
        vcpus: u32,
        #[arg(long, default_value = "2048")]
        memory_mb: u64,
        #[arg(long, default_value = "20")]
        disk_size_gb: u64,
        #[arg(long, default_value = "user-nat")]
        network_mode: String,
        #[arg(long, default_value = "virtio-net-pci")]
        nic_model: String,
        #[arg(long)]
        mac: Option<String>,
        #[arg(long = "port-forward")]
        port_forwards: Vec<String>,
        #[arg(long, default_value = "uefi")]
        firmware: String,
        #[arg(long)]
        boot_order: Option<String>,
        #[arg(long)]
        import_disk: Option<PathBuf>,
        #[arg(long)]
        iso_path: Option<PathBuf>,
        #[arg(long, default_value = "user")]
        username: String,
        #[arg(long, default_value_t = false)]
        password_stdin: bool,
        #[arg(long, default_value = "librevm")]
        hostname: String,
        #[arg(long, default_value_t = false)]
        passwordless_sudo: bool,
        #[arg(long = "authorized-key")]
        authorized_keys: Vec<String>,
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
        #[arg(long, default_value_t = false)]
        force: bool,
    },
    #[command(name = "reboot")]
    Reboot {
        #[arg(long)]
        id: String,
    },
    #[command(name = "pause")]
    Pause {
        #[arg(long)]
        id: String,
    },
    #[command(name = "resume")]
    Resume {
        #[arg(long)]
        id: String,
    },
    #[command(name = "set-link")]
    SetLink {
        #[arg(long)]
        id: String,
        #[arg(long, default_value_t = false)]
        up: bool,
        #[arg(long, default_value_t = false)]
        down: bool,
    },
    #[command(name = "delete")]
    Delete {
        #[arg(long)]
        id: String,
    },
    #[command(name = "clone")]
    Clone {
        #[arg(long)]
        id: String,
        #[arg(long)]
        name: String,
        #[arg(long, default_value_t = false)]
        linked: bool,
    },
    #[command(name = "import-disk")]
    ImportDisk {
        #[arg(long)]
        id: String,
        #[arg(long)]
        source: PathBuf,
    },
    #[command(name = "check-disk")]
    CheckDisk {
        #[arg(long)]
        id: String,
        #[arg(long)]
        repair: Option<String>,
    },
    #[command(name = "update")]
    Update {
        #[arg(long)]
        id: String,
        #[arg(long)]
        name: Option<String>,
        #[arg(long)]
        os_profile: Option<String>,
        #[arg(long)]
        vcpus: Option<u32>,
        #[arg(long)]
        memory_mb: Option<u64>,
        #[arg(long)]
        disk_size_gb: Option<u64>,
        #[arg(long)]
        firmware: Option<String>,
        #[arg(long)]
        network_mode: Option<String>,
        #[arg(long)]
        nic_model: Option<String>,
        /// Set MAC address (`auto` generates a random unicast MAC, `clear` removes custom MAC)
        #[arg(long)]
        mac: Option<String>,
        #[arg(long = "add-port-forward")]
        add_port_forwards: Vec<String>,
        #[arg(long = "remove-port-forward")]
        remove_port_forwards: Vec<String>,
        #[arg(long, default_value_t = false)]
        clear_port_forwards: bool,
        #[arg(long, default_value_t = false)]
        link_up: bool,
        #[arg(long, default_value_t = false)]
        link_down: bool,
        #[arg(long)]
        boot_order: Option<String>,
        #[arg(long, alias = "iso-path")]
        iso: Option<PathBuf>,
        #[arg(long, default_value_t = false)]
        eject_iso: bool,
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
    #[command(name = "screendump")]
    Screendump {
        #[arg(long)]
        id: String,
        #[arg(long)]
        output: PathBuf,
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
        #[arg(long, default_value = "")]
        description: String,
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
    #[command(name = "edit")]
    Edit {
        #[arg(long)]
        name: String,
        #[arg(long)]
        description: String,
    },
}

fn ensure_no_dependent_clones(
    storage: &StoragePaths,
    vm: &VmConfig,
    operation: &str,
) -> Result<()> {
    let dependents = VmConfig::dependent_linked_clones(storage, &vm.id)?;
    if !dependents.is_empty() {
        let list: Vec<String> = dependents
            .iter()
            .map(|c| format!("'{}' ({})", c.name, c.id))
            .collect();
        anyhow::bail!(
            "Cannot {} VM '{}' ({}) because linked clone(s) depend on its backing disk: {}. Delete or fully clone them first.",
            operation,
            vm.name,
            vm.id,
            list.join(", ")
        );
    }
    Ok(())
}

async fn handle_snapshot(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    action: SnapshotAction,
) -> Result<()> {
    let disk_path: PathBuf = VmConfig::disk_path(vm, storage);
    match action {
        SnapshotAction::Create { name, description } => {
            create_snapshot_with_description(
                vm,
                storage,
                qemu_img,
                &disk_path,
                &name,
                &description,
            )
            .await?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        SnapshotAction::List => {
            let (current_snapshot, snapshots) =
                list_snapshot_tree(vm, storage, qemu_img, &disk_path)?;
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "current_snapshot": current_snapshot,
                    "snapshots": snapshots,
                }))?
            );
        }
        SnapshotAction::Apply { name } => {
            ensure_no_dependent_clones(storage, vm, "apply snapshot on")?;
            apply_snapshot_with_tree(vm, storage, qemu_img, &disk_path, &name).await?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        SnapshotAction::Delete { name } => {
            delete_snapshot_with_tree(vm, storage, qemu_img, &disk_path, &name).await?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        SnapshotAction::Edit { name, description } => {
            edit_snapshot_description(vm, storage, qemu_img, &disk_path, &name, &description)?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
    }
    Ok(())
}

async fn handle_telemetry(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: Option<&Path>,
) -> Result<()> {
    let status = get_vm_status(vm, storage).await?;
    let disk_info =
        qemu_img.and_then(|bin| get_disk_info(bin, &VmConfig::disk_path(vm, storage)).ok());
    let display = match status {
        VmState::Running | VmState::Paused => read_display_info(&vm.display_path(storage)),
        _ => None,
    };
    let pid = match status {
        VmState::Running | VmState::Paused => {
            let process = QemuProcess::new(
                vm.qmp_socket_path(storage),
                vm.pid_path(storage),
                vm.id.clone(),
            );
            process.resolve_running_pid().await
        }
        _ => None,
    };
    println!(
        "{}",
        serde_json::to_string(&json!({
            "id": vm.id,
            "name": vm.name,
            "status": status,
            "pid": pid,
            "disk": disk_info,
            "display": display,
        }))?
    );
    Ok(())
}

fn vm_to_json(vm: &VmConfig, status: VmState) -> serde_json::Value {
    json!({
        "id": vm.id,
        "name": vm.name,
        "os_type": vm.os_type,
        "os_profile": vm.os_profile,
        "vcpus": vm.vcpus,
        "memory_mb": vm.memory_mb,
        "disk_size_gb": vm.disk_size_gb,
        "network_mode": vm.network_mode,
        "nic_model": vm.nic_model,
        "mac_address": vm.mac_address,
        "port_forwards": vm.port_forwards,
        "backing_vm_id": vm.backing_vm_id,
        "firmware": vm.firmware,
        "boot_order": vm.boot_order,
        "link_up": vm.link_up,
        "iso_path": vm.iso_path,
        "identity": {
            "username": vm.identity.username,
            "hostname": vm.identity.hostname,
            "authorized_keys": vm.identity.authorized_keys,
            "passwordless_sudo": vm.identity.passwordless_sudo,
        },
        "status": status,
        "created_at": vm.created_at,
        "updated_at": vm.updated_at,
    })
}

fn handle_disk_info(vm: &VmConfig, storage: &StoragePaths, qemu_img: &Path) -> Result<()> {
    let disk_info = get_disk_info(qemu_img, &VmConfig::disk_path(vm, storage))?;
    println!("{}", serde_json::to_string(&json!({ "disk": disk_info }))?);
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();
    let _json_mode = cli.json;

    let storage = StoragePaths::new()?;
    storage.ensure_dirs()?;

    let host_info = HostInfo::detect_for_storage(Some(&storage.vms_dir))?;
    let qemu_binary = host_info.qemu_binary.clone();
    let qemu_img_binary = host_info.qemu_img_binary.clone();
    let qemu_version = qemu_binary
        .as_ref()
        .map(|b| QemuVersion::detect(b))
        .transpose()?;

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
                "storage_free_bytes": host_info.storage_free_bytes,
                "storage_free_gb": host_info.storage_free_gb,
                "kvm_available": host_info.kvm_available,
                "kvm_accessible": host_info.kvm_accessible,
                "accelerator": host_info.preferred_accelerator(),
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
                list.push(vm_to_json(&vm, status));
            }
            println!("{}", serde_json::to_string(&json!({ "vms": list }))?);
        }
        Commands::Create {
            name,
            os_type,
            os_profile,
            vcpus,
            memory_mb,
            disk_size_gb,
            network_mode,
            nic_model,
            mac,
            port_forwards,
            firmware,
            boot_order,
            import_disk: import_disk_src,
            iso_path,
            username,
            password_stdin,
            hostname,
            passwordless_sudo,
            authorized_keys,
        } => {
            let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;

            let os_type = match os_type.to_lowercase().as_str() {
                "linux" => OsType::Linux,
                "windows" => OsType::Windows,
                "bsd" => OsType::Bsd,
                _ => OsType::Other,
            };
            let network_mode = NetworkMode::parse(&network_mode)?;
            let parsed_nic_model = NicModel::parse(&nic_model)?;
            let parsed_mac = match mac.as_deref().map(str::trim) {
                None | Some("") | Some("none") | Some("clear") => None,
                Some("auto") => Some(generate_random_mac()),
                Some(raw) => Some(validate_mac_address(raw)?),
            };
            let parsed_port_forwards: Vec<PortForwardRule> = port_forwards
                .iter()
                .map(|s| PortForwardRule::parse_spec(s))
                .collect::<Result<Vec<_>>>()?;
            let firmware = match firmware.to_lowercase().as_str() {
                "bios" => FirmwareType::BIOS,
                _ => FirmwareType::UEFI,
            };
            let parsed_boot_order = boot_order
                .as_deref()
                .map(BootDevice::parse_list)
                .transpose()?;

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
            vm.os_profile = os_profile
                .map(|p| p.trim().to_string())
                .filter(|p| !p.is_empty());
            vm.vcpus = vcpus;
            vm.memory_mb = memory_mb;
            vm.disk_size_gb = disk_size_gb;
            vm.network_mode = network_mode;
            vm.nic_model = parsed_nic_model;
            vm.mac_address = parsed_mac;
            vm.port_forwards = parsed_port_forwards;
            vm.firmware = firmware;
            if let Some(order) = parsed_boot_order {
                vm.boot_order = order;
            }
            vm.iso_path = iso_path;
            vm.identity = IdentityProfile {
                username,
                password_hash,
                hostname,
                authorized_keys,
                passwordless_sudo,
            };

            vm.validate_iso()?;
            vm.save(&storage)?;

            let vm_dir = storage.vm_dir(&vm.id)?;

            // Rollback cleanup on failure
            let result = (|| -> Result<()> {
                if let Some(ref src_disk) = import_disk_src {
                    let imported_gb =
                        import_disk(&qemu_img_binary, src_disk, &vm.disk_path(&storage))?;
                    vm.disk_size_gb = imported_gb;
                    vm.save(&storage)?;
                } else {
                    create_disk(&qemu_img_binary, &vm.disk_path(&storage), vm.disk_size_gb)?;
                }

                // Only generate cloud-init seed.iso for Linux VMs
                if vm.os_type == OsType::Linux {
                    let xorriso_path = find_xorriso_binary();
                    let genisoimage_path = which::which("genisoimage").ok();
                    let has_credentials = !vm.identity.password_hash.is_empty()
                        || !vm.identity.authorized_keys.is_empty();

                    if xorriso_path.is_some() || genisoimage_path.is_some() {
                        generate_seed_iso(
                            &vm,
                            &storage,
                            xorriso_path.as_deref(),
                            genisoimage_path.as_deref(),
                        )?;
                    } else if has_credentials {
                        anyhow::bail!(
                            "Cloud-init credentials or SSH keys were provided, but neither 'xorriso' nor 'genisoimage' is installed"
                        );
                    }
                }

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
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            let qemu_binary =
                validate_start_prerequisites(&vm, &storage, &host_info, qemu_binary.as_deref())?;
            let qemu_version = qemu_version.context(
                "QEMU emulator version could not be detected; verify qemu-system-x86_64 works.",
            )?;
            let qemu_args =
                build_qemu_args(&vm, &qemu_binary, &storage, &qemu_version, &host_info)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id);
            let pid = process
                .start(
                    &qemu_binary,
                    qemu_args.args,
                    qemu_args.display.as_ref(),
                    qemu_args.qmp_tcp_port,
                )
                .await?;
            if vm.network_mode == NetworkMode::UserNat && !vm.link_up {
                let _ = process.set_link("nic0", false).await;
            }
            let _ = apply_windows_icon_to_pid(pid);
            vm.last_state = Some(VmState::Running);
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "pid": pid,
                    "display": qemu_args.display,
                    "accelerator": qemu_args.accelerator,
                    "qmp_tcp_port": qemu_args.qmp_tcp_port,
                }))?
            );
        }
        Commands::Stop { id, force } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id);
            if force {
                process.force_kill().await?;
            } else {
                process.shutdown().await?;
            }
            vm.last_state = Some(VmState::Stopped);
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        Commands::Reboot { id } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id);
            process.reboot().await?;
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        Commands::Pause { id } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id);
            process.pause().await?;
            vm.last_state = Some(VmState::Paused);
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            println!(
                "{}",
                serde_json::to_string(&json!({ "success": true, "status": "paused" }))?
            );
        }
        Commands::Resume { id } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id);
            process.resume().await?;
            vm.last_state = Some(VmState::Running);
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            println!(
                "{}",
                serde_json::to_string(&json!({ "success": true, "status": "running" }))?
            );
        }
        Commands::SetLink { id, up, down } => {
            if up == down {
                anyhow::bail!("Specify exactly one of --up or --down");
            }
            let target_up = up;
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            if vm.network_mode == NetworkMode::Isolated {
                anyhow::bail!(
                    "Cannot change NIC link state on isolated VM '{}' (no network adapter attached)",
                    vm.name
                );
            }

            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id);
            let status = process.query_status().await?;
            let live_applied = if matches!(status, VmState::Running | VmState::Paused) {
                process.set_link("nic0", target_up).await?;
                true
            } else {
                false
            };

            vm.link_up = target_up;
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "success": true,
                    "link_up": target_up,
                    "live_applied": live_applied,
                }))?
            );
        }
        Commands::Delete { id } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let vm = VmConfig::load(&storage, &resolved_id)?;
            let qmp_socket = vm.qmp_socket_path(&storage);
            let pid_path = vm.pid_path(&storage);
            let process = QemuProcess::new(qmp_socket, pid_path, resolved_id.clone());

            // Check if process is still alive before attempting delete
            let status = process.query_status().await?;
            if status == VmState::Running || status == VmState::Paused {
                anyhow::bail!("VM is still running or paused; stop it first before deleting");
            }

            // Double-check with process verification to ensure no running PID
            if let Some(pid) = process.get_pid().await {
                if QemuProcess::is_process_alive(pid)
                    && QemuProcess::verify_qemu_process_with_vm_id(pid, &[], &resolved_id)
                {
                    anyhow::bail!(
                        "VM process is still running with PID {}; stop it first before deleting",
                        pid
                    );
                }
            }

            ensure_no_dependent_clones(&storage, &vm, "delete")?;

            let _ = process.force_kill().await;
            VmConfig::delete(&storage, &resolved_id)?;
            println!("{}", serde_json::to_string(&json!({ "success": true }))?);
        }
        Commands::Clone { id, name, linked } => {
            let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;
            let src_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _src_lock = VmLock::acquire(&storage, &src_id)?;

            let src_vm = VmConfig::load(&storage, &src_id)?;
            let src_status = get_vm_status(&src_vm, &storage).await?;
            match src_status {
                VmState::Running | VmState::Paused => {
                    anyhow::bail!(
                        "Cannot clone VM '{}' while it is running or paused; shut it down first",
                        src_vm.name
                    );
                }
                VmState::Unknown => {
                    anyhow::bail!(
                        "Cannot clone VM '{}' while its status is unknown; shut it down first",
                        src_vm.name
                    );
                }
                _ => {}
            }

            let now = Utc::now();
            let mut dst_vm = src_vm.clone();
            dst_vm.id = uuid::Uuid::new_v4().to_string();
            dst_vm.name = name;
            dst_vm.mac_address = if dst_vm.network_mode == NetworkMode::UserNat {
                Some(generate_random_mac())
            } else {
                None
            };
            dst_vm.backing_vm_id = if linked {
                Some(src_vm.id.clone())
            } else {
                None
            };
            dst_vm.created_at = now;
            dst_vm.updated_at = now;
            dst_vm.last_state = Some(VmState::Stopped);
            dst_vm.validate()?;

            let _dst_lock = VmLock::acquire(&storage, &dst_vm.id)?;
            let dst_dir = storage.vm_dir(&dst_vm.id)?;

            let result = (|| -> Result<()> {
                let src_disk = src_vm.disk_path(&storage);
                let dst_disk = dst_vm.disk_path(&storage);
                if linked {
                    clone_disk_linked(&qemu_img_binary, &src_disk, &dst_disk)?;
                } else {
                    clone_disk_full(&qemu_img_binary, &src_disk, &dst_disk)?;
                }

                // Copy per-VM UEFI NVRAM if present and ensure writable
                let src_vars = storage.vm_dir(&src_vm.id)?.join("OVMF_VARS.fd");
                if src_vars.is_file() {
                    let dst_vars = dst_dir.join("OVMF_VARS.fd");
                    fs::copy(&src_vars, &dst_vars).context("Failed to copy OVMF_VARS.fd")?;
                    if let Ok(meta) = fs::metadata(&dst_vars) {
                        let mut perms = meta.permissions();
                        if perms.readonly() {
                            #[allow(clippy::permissions_set_readonly_false)]
                            perms.set_readonly(false);
                            let _ = fs::set_permissions(&dst_vars, perms);
                        }
                    }
                    set_secure_permissions(&dst_vars, 0o600)?;
                }

                dst_vm.save(&storage)?;
                Ok(())
            })();

            if let Err(e) = result {
                let _ = fs::remove_dir_all(&dst_dir);
                return Err(e);
            }

            println!(
                "{}",
                serde_json::to_string(&json!({
                    "id": dst_vm.id,
                    "linked": linked,
                    "vm": vm_to_json(&dst_vm, VmState::Stopped),
                }))?
            );
        }
        Commands::ImportDisk { id, source } => {
            let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let mut vm = VmConfig::load(&storage, &resolved_id)?;
            let status = get_vm_status(&vm, &storage).await?;
            if matches!(
                status,
                VmState::Running | VmState::Paused | VmState::Unknown
            ) {
                anyhow::bail!(
                    "Cannot import disk while VM '{}' is active; shut it down first",
                    vm.name
                );
            }
            ensure_no_dependent_clones(&storage, &vm, "replace disk on")?;

            let imported_gb = import_disk(&qemu_img_binary, &source, &vm.disk_path(&storage))?;
            vm.disk_size_gb = imported_gb;
            vm.updated_at = Utc::now();
            vm.save(&storage)?;
            let disk_info = get_disk_info(&qemu_img_binary, &vm.disk_path(&storage))?;
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "success": true,
                    "disk_size_gb": imported_gb,
                    "disk": disk_info,
                    "vm": vm_to_json(&vm, VmState::Stopped),
                }))?
            );
        }
        Commands::CheckDisk { id, repair } => {
            let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let vm = VmConfig::load(&storage, &resolved_id)?;
            let status = get_vm_status(&vm, &storage).await?;
            if matches!(
                status,
                VmState::Running | VmState::Paused | VmState::Unknown
            ) {
                anyhow::bail!(
                    "Cannot run disk integrity check while VM '{}' is active; shut it down first",
                    vm.name
                );
            }
            if repair.as_deref().is_some_and(|r| !r.trim().is_empty()) {
                ensure_no_dependent_clones(&storage, &vm, "repair disk on")?;
            }
            let check = check_disk(&qemu_img_binary, &vm.disk_path(&storage), repair.as_deref())?;
            println!("{}", serde_json::to_string(&json!({ "check": check }))?);
        }
        Commands::Update {
            id,
            name,
            os_profile,
            vcpus,
            memory_mb,
            disk_size_gb,
            firmware,
            network_mode,
            nic_model,
            mac,
            add_port_forwards,
            remove_port_forwards,
            clear_port_forwards,
            link_up,
            link_down,
            boot_order,
            iso,
            eject_iso,
        } => {
            if link_up && link_down {
                anyhow::bail!("Cannot specify both --link-up and --link-down");
            }
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let vm = VmConfig::load(&storage, &resolved_id)?;
            let status = get_vm_status(&vm, &storage).await?;
            match status {
                VmState::Running | VmState::Paused => {
                    anyhow::bail!(
                        "Cannot modify hardware settings while VM '{}' is running or paused; shut it down first",
                        vm.name
                    );
                }
                VmState::Unknown => {
                    anyhow::bail!(
                        "Cannot modify hardware settings while VM '{}' status is unknown (process may still be active); shut it down first",
                        vm.name
                    );
                }
                _ => {}
            }

            let parsed_firmware = firmware.as_deref().map(FirmwareType::parse).transpose()?;
            let parsed_network = network_mode
                .as_deref()
                .map(NetworkMode::parse)
                .transpose()?;
            let parsed_nic_model = nic_model.as_deref().map(NicModel::parse).transpose()?;
            let parsed_mac = match mac.as_deref() {
                None => None,
                Some(raw) => {
                    let trimmed = raw.trim();
                    if trimmed.is_empty()
                        || trimmed.eq_ignore_ascii_case("clear")
                        || trimmed.eq_ignore_ascii_case("none")
                    {
                        Some(None)
                    } else if trimmed.eq_ignore_ascii_case("auto") {
                        Some(Some(generate_random_mac()))
                    } else {
                        Some(Some(validate_mac_address(trimmed)?))
                    }
                }
            };
            let parsed_add_pf: Vec<PortForwardRule> = add_port_forwards
                .iter()
                .map(|s| PortForwardRule::parse_spec(s))
                .collect::<Result<Vec<_>>>()?;
            let parsed_boot_order = boot_order
                .as_deref()
                .map(BootDevice::parse_list)
                .transpose()?;
            let parsed_link_up = if link_up {
                Some(true)
            } else if link_down {
                Some(false)
            } else {
                None
            };

            let spec = VmUpdateSpec {
                name,
                os_profile,
                vcpus,
                memory_mb,
                disk_size_gb,
                firmware: parsed_firmware,
                network_mode: parsed_network,
                nic_model: parsed_nic_model,
                mac_address: parsed_mac,
                add_port_forwards: parsed_add_pf,
                remove_port_forwards,
                clear_port_forwards,
                boot_order: parsed_boot_order,
                link_up: parsed_link_up,
                iso_path: iso,
                eject_iso,
            };

            let updated_vm = vm.with_update(&spec)?;

            if updated_vm.disk_size_gb > vm.disk_size_gb {
                ensure_no_dependent_clones(&storage, &vm, "resize disk on")?;
                let qemu_img_binary = qemu_img_binary
                    .context("qemu-img not found in PATH; required to resize disk")?;
                resize_disk_grow_only(
                    &qemu_img_binary,
                    &updated_vm.disk_path(&storage),
                    vm.disk_size_gb,
                    updated_vm.disk_size_gb,
                )?;
            }

            updated_vm.save(&storage)?;
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "success": true,
                    "vm": vm_to_json(&updated_vm, VmState::Stopped),
                }))?
            );
        }
        Commands::Snapshot { id, action } => {
            let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            // Acquire VM lock to prevent concurrent operations
            let _lock = VmLock::acquire(&storage, &resolved_id)?;

            let vm: VmConfig = VmConfig::load(&storage, &resolved_id)?;
            handle_snapshot(&vm, &storage, &qemu_img_binary, action).await?;
        }
        Commands::Telemetry { id } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let vm: VmConfig = VmConfig::load(&storage, &resolved_id)?;
            handle_telemetry(&vm, &storage, qemu_img_binary.as_deref()).await?;
        }
        Commands::Screendump { id, output } => {
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let vm: VmConfig = VmConfig::load(&storage, &resolved_id)?;
            let process = QemuProcess::new(
                vm.qmp_socket_path(&storage),
                vm.pid_path(&storage),
                resolved_id,
            );
            process.screendump(&output).await?;
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "success": true,
                    "path": output.to_string_lossy(),
                }))?
            );
        }
        Commands::DiskInfo { id } => {
            let qemu_img_binary = qemu_img_binary.context("qemu-img not found in PATH")?;
            let resolved_id = VmConfig::resolve_vm_id(&storage, &id)?;
            let vm: VmConfig = VmConfig::load(&storage, &resolved_id)?;
            handle_disk_info(&vm, &storage, &qemu_img_binary)?;
        }
    }

    Ok(())
}
