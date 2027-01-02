use chrono::Utc;
use librevm_core::{
    disk::{
        create_disk, get_disk_info, resize_disk_grow_only, validate_import_source,
        validate_snapshot_name,
    },
    hypervisor::{
        build_qemu_args, build_qemu_args_with_options, select_accelerator_for_platform,
        select_accelerator_for_platform_with_options, validate_start_prerequisites, DisplayInfo,
    },
    identity::{generate_cloud_init_data, generate_password_hash},
    model::{
        generate_random_mac, validate_mac_address, BootDevice, FirmwareType, IdentityProfile,
        NetworkMode, NicModel, PortForwardRule, VmConfig, VmState, VmUpdateSpec,
    },
    qmp::{QmpClient, QmpEndpoint},
    storage::{atomic_write, check_path_safety, StoragePaths, VmLock},
    sys::{HostInfo, QemuVersion, WindowsDisplayBackend},
};
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use tempfile::TempDir;
use uuid::Uuid;

fn make_storage(temp: &TempDir) -> StoragePaths {
    let storage = StoragePaths {
        data_dir: temp.path().join("data"),
        config_dir: temp.path().join("config"),
        vms_dir: temp.path().join("vms"),
    };
    storage.ensure_dirs().unwrap();
    storage
}

fn make_test_vm(id: &str) -> VmConfig {
    let now = Utc::now();
    VmConfig {
        id: id.to_string(),
        name: "Test VM".to_string(),
        os_type: librevm_core::model::OsType::Linux,
        os_profile: None,
        vcpus: 2,
        memory_mb: 2048,
        disk_size_gb: 20,
        network_mode: NetworkMode::UserNat,
        nic_model: NicModel::VirtioNet,
        mac_address: None,
        port_forwards: Vec::new(),
        backing_vm_id: None,
        firmware: FirmwareType::BIOS,
        boot_order: vec![BootDevice::Cdrom, BootDevice::Disk],
        link_up: true,
        iso_path: None,
        identity: IdentityProfile::default(),
        created_at: now,
        updated_at: now,
        last_state: Some(librevm_core::model::VmState::Stopped),
    }
}

fn make_host_info(
    kvm_available: bool,
    kvm_accessible: bool,
    ovmf_code_paths: Vec<PathBuf>,
    ovmf_vars_paths: Vec<PathBuf>,
) -> HostInfo {
    HostInfo {
        cpu_cores: 4,
        total_memory_mb: 16384,
        available_memory_mb: 8192,
        storage_free_bytes: Some(200 * 1024 * 1024 * 1024),
        storage_free_gb: Some(200.0),
        kvm_available,
        kvm_accessible,
        qemu_binary: Some(PathBuf::from("/usr/bin/qemu-system-x86_64")),
        qemu_img_binary: Some(PathBuf::from("/usr/bin/qemu-img")),
        ovmf_code_paths,
        ovmf_vars_paths,
    }
}

fn make_qemu_version() -> QemuVersion {
    QemuVersion {
        version: "8.0.0".to_string(),
        major: 8,
        minor: 0,
        patch: 0,
    }
}

fn find_flag_value<'a>(args: &'a [String], flag: &str) -> Option<&'a str> {
    args.windows(2)
        .find(|pair| pair[0] == flag)
        .map(|pair| pair[1].as_str())
}

fn find_all_flag_values<'a>(args: &'a [String], flag: &str) -> Vec<&'a str> {
    args.windows(2)
        .filter(|pair| pair[0] == flag)
        .map(|pair| pair[1].as_str())
        .collect()
}

fn cli_command(temp: &TempDir) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_librevm-core"));
    cmd.env("XDG_DATA_HOME", temp.path().join("xdg_data"))
        .env("XDG_CONFIG_HOME", temp.path().join("xdg_config"))
        .env(
            "LIBREVM_DATA_DIR",
            temp.path().join("xdg_data").join("librevm"),
        )
        .env(
            "LIBREVM_CONFIG_DIR",
            temp.path().join("xdg_config").join("librevm"),
        )
        .env("HOME", temp.path());
    cmd
}

fn cli_storage(temp: &TempDir) -> StoragePaths {
    let data_dir = temp.path().join("xdg_data").join("librevm");
    let config_dir = temp.path().join("xdg_config").join("librevm");
    let vms_dir = data_dir.join("vms");
    let storage = StoragePaths {
        data_dir,
        config_dir,
        vms_dir,
    };
    storage.ensure_dirs().unwrap();
    storage
}

// ---------------------------------------------------------------------------
// CLI integration tests
// ---------------------------------------------------------------------------

#[test]
fn test_cli_version() {
    let temp = TempDir::new().unwrap();
    let output = cli_command(&temp).arg("--version").output().unwrap();
    assert!(
        output.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(
        stdout.contains("1.4.2"),
        "expected version 1.4.2 in stdout, got: {}",
        stdout
    );
}

#[test]
fn test_cli_json_host_info_and_host_info() {
    let temp = TempDir::new().unwrap();

    for cli_args in [vec!["--json", "host-info"], vec!["host-info"]] {
        let output = cli_command(&temp).args(&cli_args).output().unwrap();
        assert!(
            output.status.success(),
            "args={:?} stderr={}",
            cli_args,
            String::from_utf8_lossy(&output.stderr)
        );
        let parsed: serde_json::Value =
            serde_json::from_slice(&output.stdout).expect("stdout must be valid JSON");
        assert!(parsed.get("cpu_cores").and_then(|v| v.as_u64()).is_some());
        assert!(parsed
            .get("total_memory_mb")
            .and_then(|v| v.as_u64())
            .is_some());
        assert!(parsed
            .get("available_memory_mb")
            .and_then(|v| v.as_u64())
            .is_some());
        assert!(parsed
            .get("kvm_available")
            .and_then(|v| v.as_bool())
            .is_some());
        assert!(parsed
            .get("kvm_accessible")
            .and_then(|v| v.as_bool())
            .is_some());
        assert!(parsed.get("qemu_version").is_some());
        assert!(parsed
            .get("ovmf_code_paths")
            .and_then(|v| v.as_array())
            .is_some());
        assert!(parsed
            .get("ovmf_vars_paths")
            .and_then(|v| v.as_array())
            .is_some());
    }
}

#[test]
fn test_cli_json_list() {
    let temp = TempDir::new().unwrap();
    let output = cli_command(&temp)
        .args(["--json", "list"])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let parsed: serde_json::Value =
        serde_json::from_slice(&output.stdout).expect("stdout must be valid JSON");
    let vms = parsed
        .get("vms")
        .and_then(|v| v.as_array())
        .expect("list output must contain 'vms' array");
    #[cfg(unix)]
    assert!(
        vms.is_empty(),
        "isolated XDG_DATA_HOME should have no VMs, got {:?}",
        vms
    );
    #[cfg(not(unix))]
    let _ = vms;
}

#[test]
fn test_cli_invalid_id_rejected_without_creating_vm_dir() {
    let temp = TempDir::new().unwrap();
    for subcmd in ["stop", "delete", "start"] {
        let output = cli_command(&temp)
            .args([subcmd, "--id", "../evil"])
            .output()
            .unwrap();
        assert!(
            !output.status.success(),
            "subcommand '{}' should reject '../evil'",
            subcmd
        );
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(
            stderr.contains("VM ID") || stderr.contains("invalid"),
            "unexpected stderr for '{}': {}",
            subcmd,
            stderr
        );
    }

    // Verify no escaped 'evil' directory or VM subdirectory was created
    #[cfg(unix)]
    {
        let data_root = temp.path().join("xdg_data").join("librevm");
        assert!(!data_root.join("evil").exists());
        assert!(!temp.path().join("xdg_data").join("evil").exists());
        let vms_dir = data_root.join("vms");
        if vms_dir.exists() {
            let entries: Vec<_> = fs::read_dir(&vms_dir).unwrap().collect();
            assert!(
                entries.is_empty(),
                "no VM directories should be created under vms/"
            );
        }
        let locks_dir = data_root.join("locks");
        if locks_dir.exists() {
            let entries: Vec<_> = fs::read_dir(&locks_dir).unwrap().collect();
            assert!(
                entries.is_empty(),
                "no lock files should be created for invalid VM IDs"
            );
        }
    }
}

// ---------------------------------------------------------------------------
// build_qemu_args tests
// ---------------------------------------------------------------------------

#[test]
fn test_qemu_args_building() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    let vm = make_test_vm("test-vm");
    vm.save(&storage).unwrap();
    create_disk(Path::new("/usr/bin/qemu-img"), &vm.disk_path(&storage), 20).ok();

    let host_info = make_host_info(true, true, vec![], vec![]);
    let qemu_version = make_qemu_version();

    let args = build_qemu_args(
        &vm,
        Path::new("/usr/bin/qemu-system-x86_64"),
        &storage,
        &qemu_version,
        &host_info,
    )
    .unwrap();

    let args_str = args.args.join(" ");
    #[cfg(target_os = "linux")]
    assert!(args_str.contains("-enable-kvm") || args_str.contains("accel=kvm"));
    assert!(args_str.contains("virtio-net-pci"));
    assert!(args_str.contains("qcow2"));
    assert!(args_str.contains("qmp"));
}

#[test]
fn test_build_qemu_args_bios_devices_spice_and_cpu() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);
    let vm = make_test_vm("bios-vm");
    vm.save(&storage).unwrap();

    let qemu_binary = Path::new("/usr/bin/qemu-system-x86_64");
    let qemu_version = make_qemu_version();

    // Case 1: KVM unavailable -> -cpu max, no accel=kvm
    let no_kvm_host = make_host_info(false, false, vec![], vec![]);
    let no_kvm_args =
        build_qemu_args(&vm, qemu_binary, &storage, &qemu_version, &no_kvm_host).unwrap();

    assert_ne!(
        no_kvm_args.args.first().map(String::as_str),
        Some("/usr/bin/qemu-system-x86_64"),
        "args[0] must not be the qemu binary path"
    );
    assert_eq!(find_flag_value(&no_kvm_args.args, "-cpu"), Some("max"));
    #[cfg(target_os = "windows")]
    assert_eq!(
        find_flag_value(&no_kvm_args.args, "-machine"),
        Some("q35,accel=tcg,thread=multi")
    );
    #[cfg(not(target_os = "windows"))]
    assert_eq!(find_flag_value(&no_kvm_args.args, "-machine"), Some("q35"));

    // Case 2: KVM/WHPX available but inaccessible -> still -cpu max / TCG fallback
    let inaccessible_kvm_host = make_host_info(true, false, vec![], vec![]);
    let inaccessible_args = build_qemu_args(
        &vm,
        qemu_binary,
        &storage,
        &qemu_version,
        &inaccessible_kvm_host,
    )
    .unwrap();
    assert_eq!(
        find_flag_value(&inaccessible_args.args, "-cpu"),
        Some("max")
    );
    #[cfg(target_os = "windows")]
    assert_eq!(
        find_flag_value(&inaccessible_args.args, "-machine"),
        Some("q35,accel=tcg,thread=multi")
    );
    #[cfg(not(target_os = "windows"))]
    assert_eq!(
        find_flag_value(&inaccessible_args.args, "-machine"),
        Some("q35")
    );

    // Case 3: Hardware acceleration available AND accessible
    let kvm_host = make_host_info(true, true, vec![], vec![]);
    let kvm_args = build_qemu_args(&vm, qemu_binary, &storage, &qemu_version, &kvm_host).unwrap();
    #[cfg(target_os = "linux")]
    {
        assert_eq!(find_flag_value(&kvm_args.args, "-cpu"), Some("host"));
        assert!(find_flag_value(&kvm_args.args, "-machine")
            .unwrap()
            .contains("accel=kvm"));
    }
    #[cfg(target_os = "windows")]
    {
        assert_eq!(find_flag_value(&kvm_args.args, "-cpu"), Some("max"));
        assert_eq!(
            find_flag_value(&kvm_args.args, "-machine"),
            Some("q35,accel=whpx,kernel-irqchip=off")
        );
    }
    #[cfg(not(any(target_os = "linux", target_os = "windows")))]
    {
        assert_eq!(find_flag_value(&kvm_args.args, "-cpu"), Some("max"));
        assert_eq!(find_flag_value(&kvm_args.args, "-machine"), Some("q35"));
    }

    // Required devices & ordering (qemu-xhci before usb-tablet, virtio-vga present)
    let devices = find_all_flag_values(&no_kvm_args.args, "-device");
    assert!(devices.contains(&"qemu-xhci"));
    assert!(devices.contains(&"usb-tablet"));
    assert!(devices.contains(&"virtio-vga,xres=1280,yres=800"));
    let xhci_pos = devices.iter().position(|d| *d == "qemu-xhci").unwrap();
    let tablet_pos = devices.iter().position(|d| *d == "usb-tablet").unwrap();
    assert!(
        xhci_pos < tablet_pos,
        "qemu-xhci must appear before usb-tablet"
    );

    // No unattached memory-backend-ram and no -pidfile
    assert!(
        !no_kvm_args
            .args
            .iter()
            .any(|a| a.contains("memory-backend-ram")),
        "unattached memory-backend-ram must not be present"
    );
    assert!(
        !no_kvm_args.args.iter().any(|a| a == "-pidfile"),
        "-pidfile must not be passed to QEMU"
    );

    // BIOS has no pflash drives
    let drives = find_all_flag_values(&no_kvm_args.args, "-drive");
    assert!(!drives.iter().any(|d| d.contains("if=pflash")));

    // Display & QMP checks by platform
    let display = no_kvm_args
        .display
        .as_ref()
        .expect("display must be populated");
    #[cfg(not(target_os = "windows"))]
    {
        assert_eq!(
            display,
            &DisplayInfo {
                protocol: "spice".to_string(),
                host: "127.0.0.1".to_string(),
                port: display.port,
                tls_port: None,
            }
        );
        assert!(display.port > 0);
        let spice_arg = find_flag_value(&no_kvm_args.args, "-spice").expect("-spice arg required");
        assert!(spice_arg.contains("disable-ticketing=on"));
        assert!(spice_arg.contains("addr=127.0.0.1"));
        assert!(spice_arg.contains(&format!("port={}", display.port)));
    }
    #[cfg(target_os = "windows")]
    {
        assert!(matches!(display.protocol.as_str(), "gtk" | "sdl" | "vnc"));
        let qmp_arg = find_flag_value(&no_kvm_args.args, "-qmp").expect("-qmp arg required");
        assert!(qmp_arg.starts_with("tcp:127.0.0.1:"));
        assert!(no_kvm_args.qmp_tcp_port.is_some());
    }
}

#[test]
fn test_build_qemu_args_uefi_copies_ovmf_vars_to_vm_dir() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    let ovmf_dir = temp.path().join("host-ovmf");
    fs::create_dir_all(&ovmf_dir).unwrap();
    let host_code = ovmf_dir.join("OVMF_CODE.fd");
    let host_vars = ovmf_dir.join("OVMF_VARS.fd");
    fs::write(&host_code, b"dummy-ovmf-code").unwrap();
    fs::write(&host_vars, b"dummy-ovmf-vars").unwrap();

    let mut vm = make_test_vm("uefi-vm");
    vm.firmware = FirmwareType::UEFI;
    vm.save(&storage).unwrap();

    let qemu_binary = Path::new("/usr/bin/qemu-system-x86_64");
    let qemu_version = make_qemu_version();

    // Missing OVMF paths must fail for UEFI
    let missing_ovmf_host = make_host_info(false, false, vec![], vec![]);
    assert!(build_qemu_args(
        &vm,
        qemu_binary,
        &storage,
        &qemu_version,
        &missing_ovmf_host
    )
    .is_err());

    // Valid OVMF paths copy OVMF_VARS.fd into vm_dir and pass per-VM copy to QEMU
    let host_info = make_host_info(
        false,
        false,
        vec![host_code.clone()],
        vec![host_vars.clone()],
    );
    let args = build_qemu_args(&vm, qemu_binary, &storage, &qemu_version, &host_info).unwrap();

    assert_ne!(
        args.args.first().map(String::as_str),
        Some("/usr/bin/qemu-system-x86_64")
    );

    let vm_vars = storage.vm_dir(&vm.id).unwrap().join("OVMF_VARS.fd");
    assert!(vm_vars.exists(), "per-VM OVMF_VARS.fd copy must be created");
    assert_eq!(fs::read(&vm_vars).unwrap(), b"dummy-ovmf-vars");

    #[cfg(unix)]
    {
        let mode = fs::metadata(&vm_vars).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }

    let drives = find_all_flag_values(&args.args, "-drive");
    let code_drive = drives
        .iter()
        .find(|d| d.contains("if=pflash") && d.contains("readonly=on"))
        .expect("readonly OVMF_CODE pflash drive required");
    assert!(code_drive.contains(host_code.to_string_lossy().as_ref()));

    let vars_drive = drives
        .iter()
        .find(|d| d.contains("if=pflash") && !d.contains("readonly=on"))
        .expect("writable OVMF_VARS pflash drive required");
    assert!(
        vars_drive.contains(vm_vars.to_string_lossy().as_ref()),
        "UEFI must pass per-VM OVMF_VARS.fd path, got: {}",
        vars_drive
    );
    assert!(
        !vars_drive.contains(host_vars.to_string_lossy().as_ref()),
        "UEFI must NOT pass host template OVMF_VARS.fd path, got: {}",
        vars_drive
    );
}

#[test]
fn test_build_qemu_args_cdrom_raw_and_drive_comma_escaping() {
    let temp = TempDir::new().unwrap();
    // Use a comma in vms_dir so disk.qcow2 path contains a comma
    let storage = StoragePaths {
        data_dir: temp.path().join("data"),
        config_dir: temp.path().join("config"),
        vms_dir: temp.path().join("vms,special"),
    };
    storage.ensure_dirs().unwrap();

    let iso_path = temp.path().join("ubuntu,24=04@amd64.iso");
    fs::write(&iso_path, b"dummy iso").unwrap();

    let mut vm = make_test_vm("escape-vm");
    vm.iso_path = Some(iso_path.clone());
    vm.save(&storage).unwrap();

    let host_info = make_host_info(false, false, vec![], vec![]);
    let args = build_qemu_args(
        &vm,
        Path::new("/usr/bin/qemu-system-x86_64"),
        &storage,
        &make_qemu_version(),
        &host_info,
    )
    .unwrap();

    // CD-ROM uses -drive id=cd0 with comma-escaped file + -device ide-cd,drive=cd0,bootindex=1
    let drives = find_all_flag_values(&args.args, "-drive");
    let cd_drive = drives
        .iter()
        .find(|d| d.contains("id=cd0") && d.contains("media=cdrom"))
        .expect("cd0 -drive must be present");
    let expected_iso_escaped = iso_path.to_string_lossy().replace(',', ",,");
    assert!(
        cd_drive.contains(&expected_iso_escaped),
        "expected comma-escaped ISO path '{}' in '{}'",
        expected_iso_escaped,
        cd_drive
    );
    assert!(cd_drive.contains("ubuntu,,24=04@amd64.iso"));

    let devices = find_all_flag_values(&args.args, "-device");
    assert!(
        devices
            .iter()
            .any(|d| d.contains("ide-cd") && d.contains("drive=cd0") && d.contains("bootindex=1")),
        "expected ide-cd device with bootindex=1, got {:?}",
        devices
    );
    assert!(
        devices.iter().any(|d| d.contains("virtio-blk-pci")
            && d.contains("drive=hd0")
            && d.contains("bootindex=2")),
        "expected virtio-blk-pci device with bootindex=2, got {:?}",
        devices
    );

    // -drive for qcow2 disk must escape ',' as ',,'
    let disk_drive = drives
        .iter()
        .find(|d| d.contains("format=qcow2"))
        .expect("qcow2 disk drive must be present");
    let expected_escaped = vm.disk_path(&storage).to_string_lossy().replace(',', ",,");
    assert!(
        disk_drive.contains(&expected_escaped),
        "expected comma-escaped disk path '{}' in '{}'",
        expected_escaped,
        disk_drive
    );
    assert!(disk_drive.contains("vms,,special"));
}

// ---------------------------------------------------------------------------
// VmLock tests
// ---------------------------------------------------------------------------

#[test]
fn test_vm_lock_location_and_exclusivity() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);
    let vm_id = "lock-test-vm";

    // Invalid IDs are rejected before creating any lock file
    assert!(VmLock::acquire(&storage, "../evil").is_err());

    {
        let _lock = VmLock::acquire(&storage, vm_id).expect("initial lock acquire must succeed");

        // Must NOT create vms/<id>
        assert!(
            !storage.vms_dir.join(vm_id).exists(),
            "VmLock::acquire must not create vms/<id>"
        );

        #[cfg(any(unix, windows))]
        {
            let lock_file = storage
                .data_dir
                .join("locks")
                .join(format!("{}.lock", vm_id));
            assert!(
                lock_file.exists(),
                "lock file must exist under data_dir/locks/<id>.lock"
            );
            #[cfg(unix)]
            {
                let mode = fs::metadata(&lock_file).unwrap().permissions().mode() & 0o777;
                assert_eq!(mode, 0o600);
            }

            // Second acquire while first is held must fail on BOTH Unix (flock) and Windows (LockFileEx)
            assert!(
                VmLock::acquire(&storage, vm_id).is_err(),
                "second acquire must fail while lock is held"
            );
        }
    }

    // Releasing lock allows subsequent acquire to succeed
    let _lock2 = VmLock::acquire(&storage, vm_id).expect("re-acquire after drop must succeed");
    assert!(!storage.vms_dir.join(vm_id).exists());
}

// ---------------------------------------------------------------------------
// atomic_write tests
// ---------------------------------------------------------------------------

#[test]
fn test_atomic_write_create_overwrite_perms_and_cleanup() {
    let temp = TempDir::new().unwrap();
    let dir = temp.path().join("atomic");
    fs::create_dir_all(&dir).unwrap();
    let target = dir.join("config.toml");

    // Initial write
    atomic_write(&target, b"first version").unwrap();
    assert_eq!(fs::read(&target).unwrap(), b"first version");

    #[cfg(unix)]
    {
        let mode = fs::metadata(&target).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }

    let entries: Vec<_> = fs::read_dir(&dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().to_string())
        .collect();
    assert_eq!(entries, vec!["config.toml".to_string()]);

    // Atomic overwrite
    atomic_write(&target, b"second version").unwrap();
    assert_eq!(fs::read(&target).unwrap(), b"second version");

    #[cfg(unix)]
    {
        let mode = fs::metadata(&target).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }

    let entries_after: Vec<_> = fs::read_dir(&dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().to_string())
        .collect();
    assert_eq!(
        entries_after,
        vec!["config.toml".to_string()],
        "atomic_write must leave no leftover temp files"
    );
}

// ---------------------------------------------------------------------------
// Validation & security tests
// ---------------------------------------------------------------------------

#[test]
fn test_vm_id_validation() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    for valid in ["valid-id", "valid_id", "valid123", &"a".repeat(255)] {
        assert!(
            StoragePaths::validate_vm_id(valid).is_ok(),
            "expected valid vm_id: {}",
            valid
        );
    }

    let vm = make_test_vm("valid-id");
    assert!(vm.save(&storage).is_ok());

    let vm2 = make_test_vm("valid_id");
    assert!(vm2.save(&storage).is_ok());

    let vm3 = make_test_vm("valid123");
    assert!(vm3.save(&storage).is_ok());

    let too_long = "a".repeat(256);
    for invalid in ["", "../a", "a/b", "a\\b", "bad id", too_long.as_str()] {
        assert!(
            StoragePaths::validate_vm_id(invalid).is_err(),
            "expected invalid vm_id to be rejected: {:?}",
            invalid
        );
        let bad_vm = make_test_vm(invalid);
        assert!(
            bad_vm.save(&storage).is_err(),
            "save() must reject invalid vm_id: {:?}",
            invalid
        );
    }
}

#[test]
fn test_snapshot_name_validation() {
    let max_valid = "s".repeat(128);
    for valid in ["clean-install", "snap_1.0", "a", "0.2.0-rc1", &max_valid] {
        assert!(
            validate_snapshot_name(valid).is_ok(),
            "expected valid snapshot name: {:?}",
            valid
        );
    }

    let too_long = "s".repeat(129);
    for invalid in ["", "-c", "bad name", "a/b", too_long.as_str()] {
        assert!(
            validate_snapshot_name(invalid).is_err(),
            "expected invalid snapshot name to be rejected: {:?}",
            invalid
        );
    }
}

#[test]
fn test_save_succeeds_with_deleted_iso_while_validate_iso_fails() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    let iso_file = temp.path().join("installer.iso");
    fs::write(&iso_file, b"iso-bytes").unwrap();

    let mut vm = make_test_vm("iso-vm");
    vm.iso_path = Some(iso_file.clone());

    assert!(vm.validate_iso().is_ok());
    assert!(vm.save(&storage).is_ok());

    // Delete ISO file after creation
    fs::remove_file(&iso_file).unwrap();
    assert!(!iso_file.exists());

    // Saving updated VM metadata must still succeed, while validate_iso() fails
    assert!(vm.save(&storage).is_ok());
    assert!(vm.validate_iso().is_err());
}

#[test]
fn test_identity_profile_default_no_passwordless_sudo() {
    assert!(!IdentityProfile::default().passwordless_sudo);
    assert!(!VmConfig::default().identity.passwordless_sudo);
}

#[test]
fn test_path_safety() {
    let temp = TempDir::new().unwrap();
    let base = temp.path();
    let safe_file = base.join("safe.txt");
    fs::write(&safe_file, "test").unwrap();

    assert!(check_path_safety(&safe_file, base).is_ok());

    let outside = TempDir::new().unwrap();
    let outside_file = outside.path().join("outside.txt");
    fs::write(&outside_file, "test").unwrap();

    assert!(check_path_safety(&outside_file, base).is_err());
}

#[test]
fn test_secure_dir_permissions() {
    let temp = TempDir::new().unwrap();
    let test_dir = temp.path().join("secure_test");

    StoragePaths::create_secure_dir(&test_dir).unwrap();

    #[cfg(unix)]
    {
        let metadata = fs::metadata(&test_dir).unwrap();
        let mode = metadata.permissions().mode() & 0o777;
        assert_eq!(mode, 0o700);
    }
    #[cfg(not(unix))]
    {
        // On Windows, just verify the directory was created
        assert!(test_dir.exists());
    }
}

#[cfg(unix)]
#[test]
fn test_symlink_rejection() {
    let temp = TempDir::new().unwrap();
    let base = temp.path();
    let target = base.join("target");
    fs::create_dir(&target).unwrap();
    let link = base.join("link");
    std::os::unix::fs::symlink(&target, &link).unwrap();

    let storage = StoragePaths {
        data_dir: temp.path().join("data"),
        config_dir: temp.path().join("config"),
        vms_dir: base.to_path_buf(),
    };
    storage.ensure_dirs().unwrap();

    // Try to create a VM dir with a symlink in the path - should fail
    let vm_path = base.join("link").join("vm");
    assert!(StoragePaths::create_secure_dir(&vm_path).is_err());
}

#[test]
fn test_vm_config_default() {
    let config = VmConfig::default();
    assert_eq!(config.vcpus, 2);
    assert_eq!(config.memory_mb, 2048);
    assert_eq!(config.disk_size_gb, 20);
    assert_eq!(config.network_mode, NetworkMode::UserNat);
    assert_eq!(config.firmware, FirmwareType::UEFI);
}

#[test]
fn test_vm_config_validation() {
    let mut config = VmConfig::default();
    assert!(config.validate().is_ok());

    config.name = "".to_string();
    assert!(config.validate().is_err());

    config.name = "test".to_string();
    config.vcpus = 0;
    assert!(config.validate().is_err());

    config.vcpus = 257;
    assert!(config.validate().is_err());

    config.vcpus = 2;
    config.memory_mb = 128;
    assert!(config.validate().is_err());

    config.memory_mb = 2048;
    config.disk_size_gb = 0;
    assert!(config.validate().is_err());
}

#[test]
fn test_cloud_init_generation() {
    let vm = VmConfig {
        id: Uuid::new_v4().to_string(),
        name: "test".to_string(),
        os_type: librevm_core::model::OsType::Linux,
        os_profile: None,
        vcpus: 2,
        memory_mb: 2048,
        disk_size_gb: 20,
        network_mode: NetworkMode::UserNat,
        nic_model: NicModel::VirtioNet,
        mac_address: None,
        port_forwards: Vec::new(),
        backing_vm_id: None,
        firmware: FirmwareType::UEFI,
        boot_order: vec![BootDevice::Cdrom, BootDevice::Disk],
        link_up: true,
        iso_path: None,
        identity: IdentityProfile {
            username: "testuser".to_string(),
            password_hash: "$6$hash".to_string(),
            hostname: "testvm".to_string(),
            authorized_keys: vec!["ssh-rsa KEY".to_string()],
            passwordless_sudo: false,
        },
        created_at: Utc::now(),
        updated_at: Utc::now(),
        last_state: Some(librevm_core::model::VmState::Stopped),
    };

    let (user_data, meta_data) = generate_cloud_init_data(&vm).unwrap();

    assert!(user_data.contains("testuser"));
    assert!(user_data.contains("testvm"));
    assert!(user_data.contains("$6$hash"));
    assert!(user_data.contains("ssh-rsa KEY"));

    assert!(meta_data.contains("testvm"));
    assert!(meta_data.contains("librevm-"));
}

#[test]
fn test_password_hashing() {
    let hash1 = generate_password_hash("password123").expect("Failed to generate hash");
    let hash2 = generate_password_hash("password123").expect("Failed to generate hash");
    let hash3 = generate_password_hash("different").expect("Failed to generate hash");

    assert!(!hash1.is_empty());
    assert!(hash1.starts_with("$6$"));
    assert!(!hash2.is_empty());
    assert!(hash2.starts_with("$6$"));
    assert!(!hash3.is_empty());
    assert!(hash3.starts_with("$6$"));

    assert_ne!(hash1, hash2);
    assert_ne!(hash1, hash3);

    assert!(generate_password_hash("")
        .expect("Failed to generate hash")
        .is_empty());
}

#[test]
fn test_host_info_detection() {
    let host_info = HostInfo::detect().unwrap();
    assert!(host_info.cpu_cores > 0);
    assert!(host_info.total_memory_mb > 0);
    assert!(host_info.available_memory_mb > 0);
}

// ---------------------------------------------------------------------------
// VM hardware update & safe disk resize tests
// ---------------------------------------------------------------------------

#[test]
fn test_vm_update_spec_validation_and_grow_only_disk() {
    let temp = TempDir::new().unwrap();
    let iso_file = temp.path().join("ubuntu.iso");
    fs::write(&iso_file, b"iso-data").unwrap();

    let vm = make_test_vm("spec-vm");

    // Valid update: CPU, RAM, firmware, ISO attach, disk grow
    let updated = vm
        .with_update(&VmUpdateSpec {
            vcpus: Some(4),
            memory_mb: Some(4096),
            disk_size_gb: Some(40),
            firmware: Some(FirmwareType::UEFI),
            iso_path: Some(iso_file.clone()),
            ..Default::default()
        })
        .unwrap();
    assert_eq!(updated.vcpus, 4);
    assert_eq!(updated.memory_mb, 4096);
    assert_eq!(updated.disk_size_gb, 40);
    assert_eq!(updated.firmware, FirmwareType::UEFI);
    assert_eq!(updated.iso_path.as_deref(), Some(iso_file.as_path()));

    // Eject ISO
    let ejected = updated
        .with_update(&VmUpdateSpec {
            eject_iso: true,
            ..Default::default()
        })
        .unwrap();
    assert!(ejected.iso_path.is_none());

    // Reject disk shrinking
    let shrink_err = updated
        .with_update(&VmUpdateSpec {
            disk_size_gb: Some(15),
            ..Default::default()
        })
        .unwrap_err();
    assert!(shrink_err.to_string().to_lowercase().contains("shrink"));

    // Reject --iso + --eject-iso together
    assert!(updated
        .with_update(&VmUpdateSpec {
            iso_path: Some(iso_file.clone()),
            eject_iso: true,
            ..Default::default()
        })
        .is_err());

    // Reject invalid vCPU / RAM bounds
    assert!(updated
        .with_update(&VmUpdateSpec {
            vcpus: Some(0),
            ..Default::default()
        })
        .is_err());
    assert!(updated
        .with_update(&VmUpdateSpec {
            memory_mb: Some(128),
            ..Default::default()
        })
        .is_err());

    // resize_disk_grow_only rejects shrink without needing qemu-img
    let dummy_bin = Path::new("nonexistent-qemu-img");
    let dummy_disk = temp.path().join("disk.qcow2");
    assert!(resize_disk_grow_only(dummy_bin, &dummy_disk, 20, 10).is_err());
    // Equal size is a safe no-op
    assert!(resize_disk_grow_only(dummy_bin, &dummy_disk, 20, 20).is_ok());
}

#[test]
fn test_cli_update_cpu_ram_firmware_iso_attach_and_eject() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let iso_file = temp.path().join("debian-12.iso");
    fs::write(&iso_file, b"fake-iso-content").unwrap();

    let vm = make_test_vm("update-vm-1");
    vm.save(&storage).unwrap();

    // Update vCPU, RAM, firmware, and attach ISO
    let output = cli_command(&temp)
        .args([
            "--json",
            "update",
            "--id",
            &vm.id,
            "--vcpus",
            "6",
            "--memory-mb",
            "8192",
            "--firmware",
            "uefi",
            "--iso",
            iso_file.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let parsed: serde_json::Value =
        serde_json::from_slice(&output.stdout).expect("stdout must be valid JSON");
    assert_eq!(parsed["success"], true);
    assert_eq!(parsed["vm"]["vcpus"], 6);
    assert_eq!(parsed["vm"]["memory_mb"], 8192);
    assert_eq!(parsed["vm"]["firmware"], "uefi");
    assert_eq!(
        parsed["vm"]["iso_path"].as_str(),
        Some(iso_file.to_str().unwrap())
    );

    // Reload vm.toml from disk to confirm atomic update
    let reloaded = VmConfig::load(&storage, &vm.id).unwrap();
    assert_eq!(reloaded.vcpus, 6);
    assert_eq!(reloaded.memory_mb, 8192);
    assert_eq!(reloaded.firmware, FirmwareType::UEFI);
    assert_eq!(reloaded.iso_path.as_deref(), Some(iso_file.as_path()));

    // Eject ISO and switch firmware to BIOS
    let eject_out = cli_command(&temp)
        .args([
            "--json",
            "update",
            "--id",
            &vm.id,
            "--eject-iso",
            "--firmware",
            "bios",
        ])
        .output()
        .unwrap();
    assert!(
        eject_out.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&eject_out.stderr)
    );

    let ejected_json: serde_json::Value =
        serde_json::from_slice(&eject_out.stdout).expect("stdout must be valid JSON");
    assert_eq!(ejected_json["success"], true);
    assert!(ejected_json["vm"]["iso_path"].is_null());
    assert_eq!(ejected_json["vm"]["firmware"], "bios");

    let reloaded2 = VmConfig::load(&storage, &vm.id).unwrap();
    assert!(reloaded2.iso_path.is_none());
    assert_eq!(reloaded2.firmware, FirmwareType::BIOS);
}

#[test]
fn test_cli_update_rejects_disk_shrink_and_invalid_options() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let vm = make_test_vm("shrink-vm-1");
    vm.save(&storage).unwrap();

    // Disk shrink 20 GB -> 10 GB must be rejected
    let shrink_out = cli_command(&temp)
        .args(["--json", "update", "--id", &vm.id, "--disk-size-gb", "10"])
        .output()
        .unwrap();
    assert!(
        !shrink_out.status.success(),
        "disk shrink must fail, stdout: {}",
        String::from_utf8_lossy(&shrink_out.stdout)
    );
    let stderr = String::from_utf8_lossy(&shrink_out.stderr).to_lowercase();
    assert!(
        stderr.contains("shrink") || stderr.contains("data loss"),
        "expected shrink error in stderr, got: {}",
        stderr
    );

    // Config on disk must remain unchanged
    let reloaded = VmConfig::load(&storage, &vm.id).unwrap();
    assert_eq!(reloaded.disk_size_gb, 20);

    // Invalid firmware must be rejected
    let fw_out = cli_command(&temp)
        .args(["--json", "update", "--id", &vm.id, "--firmware", "invalid"])
        .output()
        .unwrap();
    assert!(!fw_out.status.success());

    // Invalid VM ID traversal must be rejected
    let id_out = cli_command(&temp)
        .args(["--json", "update", "--id", "../evil", "--vcpus", "4"])
        .output()
        .unwrap();
    assert!(!id_out.status.success());
}

#[test]
fn test_cli_update_rejects_running_vm() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let vm = make_test_vm("running-vm-1");
    vm.save(&storage).unwrap();

    #[cfg(unix)]
    let _server_handle = {
        use std::io::{BufRead, BufReader, Write};
        use std::os::unix::net::UnixListener;

        let qmp_path = vm.qmp_socket_path(&storage);
        let listener = UnixListener::bind(&qmp_path).unwrap();
        std::thread::spawn(move || {
            if let Ok((stream, _)) = listener.accept() {
                let mut writer = stream.try_clone().unwrap();
                let mut reader = BufReader::new(stream);
                let _ = writer.write_all(b"{\"QMP\":{\"version\":{}}}\n");
                let _ = writer.flush();
                let mut line = String::new();
                while reader.read_line(&mut line).unwrap_or(0) > 0 {
                    if line.contains("qmp_capabilities") {
                        let _ = writer.write_all(b"{\"return\":{}}\n");
                    } else if line.contains("query-status") {
                        let _ = writer.write_all(b"{\"return\":{\"status\":\"running\"}}\n");
                    }
                    let _ = writer.flush();
                    line.clear();
                }
            }
        })
    };

    #[cfg(not(unix))]
    let _server_handle = {
        use librevm_core::qmp::write_qmp_tcp_info;
        use std::io::{BufRead, BufReader, Write};
        use std::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        write_qmp_tcp_info(&vm.qmp_tcp_path(&storage), port).unwrap();
        std::thread::spawn(move || {
            if let Ok((stream, _)) = listener.accept() {
                let mut writer = stream.try_clone().unwrap();
                let mut reader = BufReader::new(stream);
                let _ = writer.write_all(b"{\"QMP\":{\"version\":{}}}\n");
                let _ = writer.flush();
                let mut line = String::new();
                while reader.read_line(&mut line).unwrap_or(0) > 0 {
                    if line.contains("qmp_capabilities") {
                        let _ = writer.write_all(b"{\"return\":{}}\n");
                    } else if line.contains("query-status") {
                        let _ = writer.write_all(b"{\"return\":{\"status\":\"running\"}}\n");
                    }
                    let _ = writer.flush();
                    line.clear();
                }
            }
        })
    };

    let output = cli_command(&temp)
        .args(["--json", "update", "--id", &vm.id, "--vcpus", "4"])
        .output()
        .unwrap();

    assert!(
        !output.status.success(),
        "updating a running VM must be rejected"
    );
    let stderr = String::from_utf8_lossy(&output.stderr).to_lowercase();
    assert!(
        stderr.contains("shut it down") || stderr.contains("running"),
        "expected running/shut-down message in stderr, got: {}",
        stderr
    );

    // Ensure vm.toml was not modified
    let reloaded = VmConfig::load(&storage, &vm.id).unwrap();
    assert_eq!(reloaded.vcpus, 2);
}

#[test]
fn test_cli_update_disk_resize_when_qemu_img_available() {
    let Ok(qemu_img) = which::which("qemu-img") else {
        return;
    };

    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let mut vm = make_test_vm("resize-vm-1");
    vm.disk_size_gb = 1;
    vm.save(&storage).unwrap();
    create_disk(&qemu_img, &vm.disk_path(&storage), 1).unwrap();

    let output = cli_command(&temp)
        .args(["--json", "update", "--id", &vm.id, "--disk-size-gb", "2"])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let reloaded = VmConfig::load(&storage, &vm.id).unwrap();
    assert_eq!(reloaded.disk_size_gb, 2);

    let info = get_disk_info(&qemu_img, &vm.disk_path(&storage)).unwrap();
    assert_eq!(info.virtual_size, 2 * 1024 * 1024 * 1024);
}

// ---------------------------------------------------------------------------
// Stage 2: TCP QMP, Windows WHPX/TCG accelerator, display, and CLI lifecycle
// ---------------------------------------------------------------------------

#[tokio::test]
async fn test_tcp_qmp_client_full_lifecycle() {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();

    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.unwrap();
        let (r, mut w) = stream.into_split();
        let mut reader = BufReader::new(r);
        let mut seen = Vec::new();

        w.write_all(b"{\"QMP\":{\"version\":{\"qemu\":{\"major\":9,\"minor\":2,\"micro\":0}}}}\n")
            .await
            .unwrap();

        let mut line = String::new();
        while reader.read_line(&mut line).await.unwrap_or(0) > 0 {
            let val: serde_json::Value = serde_json::from_str(line.trim()).unwrap();
            let cmd = val["execute"].as_str().unwrap_or("").to_string();
            let id = val["id"].as_u64().unwrap_or(0);
            seen.push(cmd.clone());

            match cmd.as_str() {
                "qmp_capabilities" => {
                    w.write_all(format!("{{\"return\":{{}},\"id\":{id}}}\n").as_bytes())
                        .await
                        .unwrap();
                }
                "query-status" => {
                    // Emit an async event first to verify QmpClient skips async events properly
                    w.write_all(b"{\"event\":\"RESUME\",\"timestamp\":{\"seconds\":1}}\n")
                        .await
                        .unwrap();
                    w.write_all(
                        format!("{{\"return\":{{\"status\":\"running\"}},\"id\":{id}}}\n")
                            .as_bytes(),
                    )
                    .await
                    .unwrap();
                }
                "system_powerdown" | "system_reset" | "quit" => {
                    w.write_all(format!("{{\"return\":{{}},\"id\":{id}}}\n").as_bytes())
                        .await
                        .unwrap();
                    if cmd == "quit" {
                        break;
                    }
                }
                _ => {}
            }
            line.clear();
        }
        seen
    });

    let mut client = QmpClient::connect(&QmpEndpoint::Tcp(addr)).await.unwrap();
    assert_eq!(client.query_status().await.unwrap(), VmState::Running);
    client.system_reset().await.unwrap();
    client.system_powerdown().await.unwrap();
    client.quit().await.unwrap();

    let seen_cmds = server.await.unwrap();
    assert_eq!(
        seen_cmds,
        vec![
            "qmp_capabilities",
            "query-status",
            "system_reset",
            "system_powerdown",
            "quit"
        ]
    );
}

#[test]
fn test_windows_accelerator_whpx_tcg_fallback_and_display_args() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);
    let vm = make_test_vm("win-vm");
    vm.save(&storage).unwrap();

    // WHPX enabled -> accel=whpx,kernel-irqchip=off
    let whpx_host = make_host_info(true, true, vec![], vec![]);
    let whpx_cfg = select_accelerator_for_platform(&whpx_host, false, true);
    assert_eq!(whpx_cfg.name, "whpx");
    assert_eq!(whpx_cfg.machine_arg, "q35,accel=whpx,kernel-irqchip=off");
    assert_eq!(whpx_cfg.cpu_arg, "max");
    assert!(whpx_cfg.fallback_warning.is_none());

    // WHPX unavailable -> safe TCG fallback with warning
    let tcg_host = make_host_info(false, false, vec![], vec![]);
    let tcg_cfg = select_accelerator_for_platform(&tcg_host, false, true);
    assert_eq!(tcg_cfg.name, "tcg");
    assert_eq!(tcg_cfg.machine_arg, "q35,accel=tcg,thread=multi");
    assert!(tcg_cfg.fallback_warning.is_some());

    // Windows GTK native display + TCP QMP
    let gtk_args = build_qemu_args_with_options(
        &vm,
        &storage,
        &whpx_host,
        false,
        true,
        Some(WindowsDisplayBackend::Gtk),
    )
    .unwrap();
    assert_eq!(gtk_args.accelerator, "whpx");
    assert_eq!(
        find_flag_value(&gtk_args.args, "-display"),
        Some("gtk,gl=off,zoom-to-fit=on")
    );
    assert_eq!(
        find_flag_value(&gtk_args.args, "-name"),
        Some("Test VM - LibreVM")
    );
    assert!(find_flag_value(&gtk_args.args, "-spice").is_none());
    assert!(find_flag_value(&gtk_args.args, "-qmp")
        .unwrap()
        .starts_with("tcp:127.0.0.1:"));
    assert_eq!(gtk_args.display.as_ref().unwrap().protocol, "gtk");
    assert!(gtk_args.qmp_tcp_port.is_some());

    // Windows VNC fallback display + TCG
    let vnc_args = build_qemu_args_with_options(
        &vm,
        &storage,
        &tcg_host,
        false,
        true,
        Some(WindowsDisplayBackend::Vnc),
    )
    .unwrap();
    assert_eq!(vnc_args.accelerator, "tcg");
    assert_eq!(find_flag_value(&vnc_args.args, "-display"), Some("none"));
    assert!(find_flag_value(&vnc_args.args, "-vnc")
        .unwrap()
        .starts_with("127.0.0.1:"));
    assert_eq!(
        vnc_args.display.as_ref().unwrap(),
        &DisplayInfo {
            protocol: "vnc".to_string(),
            host: "127.0.0.1".to_string(),
            port: vnc_args.display.as_ref().unwrap().port,
            tls_port: None,
        }
    );
}

#[test]
fn test_cli_vm_lifecycle_create_update_telemetry_delete() {
    if librevm_core::sys::find_tool_binary("LIBREVM_QEMU_IMG_BIN", "qemu-img").is_none() {
        return;
    }

    let temp = TempDir::new().unwrap();

    // 1. Create VM (BIOS, no credentials -> works even without xorriso)
    let create_out = cli_command(&temp)
        .args([
            "--json",
            "create",
            "--name",
            "E2E Lifecycle VM",
            "--os-type",
            "linux",
            "--vcpus",
            "2",
            "--memory-mb",
            "1024",
            "--disk-size-gb",
            "1",
            "--firmware",
            "bios",
        ])
        .output()
        .unwrap();
    assert!(
        create_out.status.success(),
        "create failed: {}",
        String::from_utf8_lossy(&create_out.stderr)
    );
    let created: serde_json::Value = serde_json::from_slice(&create_out.stdout).unwrap();
    let vm_id = created["id"].as_str().expect("vm id required").to_string();

    // 2. Update hardware + grow disk 1 GB -> 2 GB
    let update_out = cli_command(&temp)
        .args([
            "--json",
            "update",
            "--id",
            &vm_id,
            "--vcpus",
            "4",
            "--memory-mb",
            "2048",
            "--disk-size-gb",
            "2",
        ])
        .output()
        .unwrap();
    assert!(
        update_out.status.success(),
        "update failed: {}",
        String::from_utf8_lossy(&update_out.stderr)
    );
    let updated: serde_json::Value = serde_json::from_slice(&update_out.stdout).unwrap();
    assert_eq!(updated["vm"]["vcpus"], 4);
    assert_eq!(updated["vm"]["memory_mb"], 2048);
    assert_eq!(updated["vm"]["disk_size_gb"], 2);

    // 3. Telemetry reports stopped + valid qcow2 disk
    let tel_out = cli_command(&temp)
        .args(["--json", "telemetry", "--id", &vm_id])
        .output()
        .unwrap();
    assert!(
        tel_out.status.success(),
        "telemetry failed: {}",
        String::from_utf8_lossy(&tel_out.stderr)
    );
    let tel: serde_json::Value = serde_json::from_slice(&tel_out.stdout).unwrap();
    assert_eq!(tel["status"], "stopped");
    assert_eq!(tel["disk"]["virtual_size"], 2 * 1024 * 1024 * 1024u64);

    // 4. Delete VM
    let del_out = cli_command(&temp)
        .args(["--json", "delete", "--id", &vm_id])
        .output()
        .unwrap();
    assert!(
        del_out.status.success(),
        "delete failed: {}",
        String::from_utf8_lossy(&del_out.stderr)
    );
}

#[test]
fn test_edk2_i386_vars_copied_writable_per_vm_never_shared_directly() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    let fw_dir = temp.path().join("shared_qemu");
    fs::create_dir_all(&fw_dir).unwrap();
    let edk2_code = fw_dir.join("edk2-x86_64-code.fd");
    let edk2_vars = fw_dir.join("edk2-i386-vars.fd");
    fs::write(&edk2_code, b"edk2-code-template").unwrap();
    fs::write(&edk2_vars, b"edk2-vars-template").unwrap();

    // Simulate a read-only shared template file (common under Program Files / /usr/share)
    let mut ro_perms = fs::metadata(&edk2_vars).unwrap().permissions();
    ro_perms.set_readonly(true);
    fs::set_permissions(&edk2_vars, ro_perms).unwrap();

    let (codes, vars) = HostInfo::find_ovmf_paths_in_dirs(&[fw_dir.as_path()]);
    assert_eq!(codes, vec![edk2_code.clone()]);
    assert_eq!(vars, vec![edk2_vars.clone()]);

    let host_info = make_host_info(true, true, codes, vars);

    let mut vm1 = make_test_vm("uefi-edk2-vm1");
    vm1.firmware = FirmwareType::UEFI;
    vm1.save(&storage).unwrap();

    let args = build_qemu_args_with_options(
        &vm1,
        &storage,
        &host_info,
        false,
        true,
        Some(WindowsDisplayBackend::Gtk),
    )
    .unwrap();

    let per_vm_vars = storage.vm_dir(&vm1.id).unwrap().join("OVMF_VARS.fd");
    assert!(per_vm_vars.is_file(), "per-VM OVMF_VARS.fd must be created");
    assert_eq!(fs::read(&per_vm_vars).unwrap(), b"edk2-vars-template");
    assert!(
        !fs::metadata(&per_vm_vars).unwrap().permissions().readonly(),
        "per-VM OVMF_VARS.fd copy must be writable even when shared template is read-only"
    );

    let joined = args.args.join(" ");
    assert!(
        joined.contains(&format!(
            "if=pflash,format=raw,readonly=on,file={}",
            edk2_code.to_string_lossy()
        )),
        "expected read-only edk2-x86_64-code.fd pflash in args: {joined}"
    );
    assert!(
        joined.contains(&format!(
            "if=pflash,format=raw,file={}",
            per_vm_vars.to_string_lossy()
        )),
        "expected per-VM writable OVMF_VARS.fd pflash in args: {joined}"
    );
    assert!(
        !joined.contains(&edk2_vars.to_string_lossy().to_string()),
        "shared edk2-i386-vars.fd template must NEVER be passed directly to QEMU: {joined}"
    );

    // Restore writable permission on template so TempDir cleanup succeeds on Windows
    let mut rw_perms = fs::metadata(&edk2_vars).unwrap().permissions();
    #[allow(clippy::permissions_set_readonly_false)]
    rw_perms.set_readonly(false);
    let _ = fs::set_permissions(&edk2_vars, rw_perms);
}

#[test]
fn test_whpx_qemu11_and_irqchip_override() {
    let whpx_host = make_host_info(true, true, vec![], vec![]);
    let qemu10 = QemuVersion {
        version: "10.1.0".to_string(),
        major: 10,
        minor: 1,
        patch: 0,
    };
    let qemu11 = QemuVersion {
        version: "11.0.0".to_string(),
        major: 11,
        minor: 0,
        patch: 0,
    };

    let acc10 =
        select_accelerator_for_platform_with_options(&whpx_host, Some(&qemu10), None, false, true);
    assert_eq!(acc10.name, "whpx");
    assert_eq!(acc10.machine_arg, "q35,accel=whpx,kernel-irqchip=off");

    let acc11 =
        select_accelerator_for_platform_with_options(&whpx_host, Some(&qemu11), None, false, true);
    assert_eq!(acc11.name, "whpx");
    assert_eq!(acc11.machine_arg, "q35,accel=whpx");

    let acc11_off = select_accelerator_for_platform_with_options(
        &whpx_host,
        Some(&qemu11),
        Some("off"),
        false,
        true,
    );
    assert_eq!(acc11_off.machine_arg, "q35,accel=whpx,kernel-irqchip=off");

    let acc10_default = select_accelerator_for_platform_with_options(
        &whpx_host,
        Some(&qemu10),
        Some("default"),
        false,
        true,
    );
    assert_eq!(acc10_default.machine_arg, "q35,accel=whpx");

    let acc_on = select_accelerator_for_platform_with_options(
        &whpx_host,
        Some(&qemu11),
        Some("on"),
        false,
        true,
    );
    assert_eq!(acc_on.machine_arg, "q35,accel=whpx,kernel-irqchip=on");

    // Fallback warning includes DISM enable command
    let tcg_host = make_host_info(false, false, vec![], vec![]);
    let tcg =
        select_accelerator_for_platform_with_options(&tcg_host, Some(&qemu11), None, false, true);
    assert_eq!(tcg.name, "tcg");
    assert!(tcg
        .fallback_warning
        .unwrap()
        .contains("DISM /online /Enable-Feature /FeatureName:HypervisorPlatform /All"));
}

#[test]
fn test_start_preflight_validation_missing_qemu_ovmf_and_disk() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    let fake_qemu = temp.path().join("qemu-system-x86_64.exe");
    fs::write(&fake_qemu, b"fake").unwrap();

    let mut vm = make_test_vm("preflight-vm");
    vm.firmware = FirmwareType::UEFI;
    vm.save(&storage).unwrap();

    let no_ovmf_host = make_host_info(false, false, vec![], vec![]);

    // 1. Missing QEMU binary
    let err_no_qemu = validate_start_prerequisites(&vm, &storage, &no_ovmf_host, None)
        .unwrap_err()
        .to_string();
    assert!(
        err_no_qemu.contains("qemu-system-x86_64") && err_no_qemu.contains("LIBREVM_QEMU_BIN"),
        "unexpected missing-qemu message: {err_no_qemu}"
    );

    // 2. Missing disk.qcow2
    let err_no_disk = validate_start_prerequisites(&vm, &storage, &no_ovmf_host, Some(&fake_qemu))
        .unwrap_err()
        .to_string();
    assert!(
        err_no_disk.contains("disk image is missing") && err_no_disk.contains("disk.qcow2"),
        "unexpected missing-disk message: {err_no_disk}"
    );

    // 3. Disk exists, but OVMF missing for UEFI
    let disk_path = vm.disk_path(&storage);
    fs::write(&disk_path, b"dummy-disk").unwrap();
    let err_no_ovmf = validate_start_prerequisites(&vm, &storage, &no_ovmf_host, Some(&fake_qemu))
        .unwrap_err()
        .to_string();
    assert!(
        err_no_ovmf.contains("UEFI firmware"),
        "unexpected missing-ovmf message: {err_no_ovmf}"
    );

    // 4. All prerequisites satisfied when OVMF code + vars exist
    let fw_dir = temp.path().join("ovmf");
    fs::create_dir_all(&fw_dir).unwrap();
    let code = fw_dir.join("edk2-x86_64-code.fd");
    let vars = fw_dir.join("edk2-i386-vars.fd");
    fs::write(&code, b"code").unwrap();
    fs::write(&vars, b"vars").unwrap();
    let good_host = make_host_info(false, false, vec![code], vec![vars]);
    assert!(validate_start_prerequisites(&vm, &storage, &good_host, Some(&fake_qemu)).is_ok());

    // 5. CLI `start` fails fast with clear error when QEMU binary is missing
    let cli_storage = StoragePaths {
        data_dir: temp.path().join("cli_data"),
        config_dir: temp.path().join("cli_config"),
        vms_dir: temp.path().join("cli_data").join("vms"),
    };
    cli_storage.ensure_dirs().unwrap();
    vm.save(&cli_storage).unwrap();
    fs::write(vm.disk_path(&cli_storage), b"dummy-disk").unwrap();

    let cli_out = cli_command(&temp)
        .env("LIBREVM_DATA_DIR", &cli_storage.data_dir)
        .env("LIBREVM_CONFIG_DIR", &cli_storage.config_dir)
        .env("LIBREVM_QEMU_BIN", temp.path().join("nonexistent-qemu"))
        .args(["start", "--id", &vm.id])
        .output()
        .unwrap();
    assert!(!cli_out.status.success());
    let stderr = String::from_utf8_lossy(&cli_out.stderr);
    assert!(
        stderr.contains("qemu-system-x86_64") || stderr.contains("QEMU emulator"),
        "unexpected CLI start pre-flight stderr: {stderr}"
    );
}

#[test]
fn test_resolve_vm_by_unique_name_and_reject_ambiguous_duplicates() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let mut vm1 = make_test_vm("vm-uuid-1");
    vm1.name = "Ubuntu Lab".to_string();
    vm1.save(&storage).unwrap();

    let mut vm2 = make_test_vm("vm-uuid-2");
    vm2.name = "Duplicate Box".to_string();
    vm2.save(&storage).unwrap();

    let mut vm3 = make_test_vm("vm-uuid-3");
    vm3.name = "Duplicate Box".to_string();
    vm3.save(&storage).unwrap();

    // Exact ID resolves directly
    assert_eq!(
        VmConfig::resolve_vm_id(&storage, "vm-uuid-1").unwrap(),
        "vm-uuid-1"
    );

    // Unique exact VM name resolves to its UUID
    assert_eq!(
        VmConfig::resolve_vm_id(&storage, "Ubuntu Lab").unwrap(),
        "vm-uuid-1"
    );

    // Duplicate VM name MUST fail with an ambiguity error instead of guessing
    let amb_err = VmConfig::resolve_vm_id(&storage, "Duplicate Box")
        .unwrap_err()
        .to_string();
    assert!(
        amb_err.contains("Ambiguous VM name")
            && amb_err.contains("vm-uuid-2")
            && amb_err.contains("vm-uuid-3"),
        "expected ambiguity error with IDs, got: {amb_err}"
    );

    // CLI telemetry and update work when targeting a VM by unique name
    let tel_out = cli_command(&temp)
        .args(["--json", "telemetry", "--id", "Ubuntu Lab"])
        .output()
        .unwrap();
    assert!(
        tel_out.status.success(),
        "telemetry by unique name failed: {}",
        String::from_utf8_lossy(&tel_out.stderr)
    );
    let tel: serde_json::Value = serde_json::from_slice(&tel_out.stdout).unwrap();
    assert_eq!(tel["id"], "vm-uuid-1");

    let upd_out = cli_command(&temp)
        .args([
            "--json",
            "update",
            "--id",
            "Ubuntu Lab",
            "--vcpus",
            "4",
            "--os-profile",
            "ubuntu",
        ])
        .output()
        .unwrap();
    assert!(
        upd_out.status.success(),
        "update by unique name failed: {}",
        String::from_utf8_lossy(&upd_out.stderr)
    );
    let upd: serde_json::Value = serde_json::from_slice(&upd_out.stdout).unwrap();
    assert_eq!(upd["vm"]["vcpus"], 4);
    assert_eq!(upd["vm"]["os_profile"], "ubuntu");

    // CLI rejects ambiguous duplicate name
    let dup_out = cli_command(&temp)
        .args(["--json", "telemetry", "--id", "Duplicate Box"])
        .output()
        .unwrap();
    assert!(!dup_out.status.success());
    let dup_stderr = String::from_utf8_lossy(&dup_out.stderr);
    assert!(
        dup_stderr.contains("Ambiguous"),
        "expected ambiguous error from CLI, got: {dup_stderr}"
    );
}

#[test]
fn test_os_profile_legacy_vm_toml_backwards_compat_and_storage_free_gb() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    // Legacy vm.toml without `os_profile` field must deserialize cleanly as None
    let legacy_dir = storage.vm_dir("legacy-vm").unwrap();
    let legacy_toml = r#"
id = "legacy-vm"
name = "Legacy VM"
os_type = "linux"
vcpus = 2
memory_mb = 2048
disk_size_gb = 20
network_mode = "user-nat"
firmware = "uefi"
created_at = "2026-01-01T00:00:00Z"
updated_at = "2026-01-01T00:00:00Z"
last_state = "stopped"

[identity]
username = "user"
password_hash = ""
hostname = "librevm"
authorized_keys = []
"#;
    fs::write(legacy_dir.join("vm.toml"), legacy_toml).unwrap();

    let loaded = VmConfig::load(&storage, "legacy-vm").unwrap();
    assert_eq!(loaded.os_profile, None);

    // `host-info` reports real positive storage_free_gb / storage_free_bytes
    let hi_out = cli_command(&temp)
        .args(["--json", "host-info"])
        .output()
        .unwrap();
    assert!(
        hi_out.status.success(),
        "host-info failed: {}",
        String::from_utf8_lossy(&hi_out.stderr)
    );
    let hi: serde_json::Value = serde_json::from_slice(&hi_out.stdout).unwrap();
    let free_bytes = hi["storage_free_bytes"]
        .as_u64()
        .expect("storage_free_bytes should be populated for temp storage path");
    let free_gb = hi["storage_free_gb"]
        .as_f64()
        .expect("storage_free_gb should be populated for temp storage path");
    assert!(free_bytes > 0);
    assert!(free_gb > 0.0);
}

#[tokio::test]
async fn test_qmp_pause_resume_and_set_link_commands() {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();

    let server = tokio::spawn(async move {
        let mut seen_cmds: Vec<(String, Option<serde_json::Value>)> = Vec::new();
        let (stream, _) = listener.accept().await.unwrap();
        let (r, mut w) = stream.into_split();
        let mut reader = BufReader::new(r);
        w.write_all(b"{\"QMP\":{\"version\":{},\"capabilities\":[]}}\n")
            .await
            .unwrap();
        w.flush().await.unwrap();

        let mut line = String::new();
        while reader.read_line(&mut line).await.unwrap_or(0) > 0 {
            let req: serde_json::Value = serde_json::from_str(line.trim()).unwrap();
            let cmd = req["execute"].as_str().unwrap_or("").to_string();
            let id = req["id"].as_u64().unwrap_or(0);
            seen_cmds.push((cmd.clone(), req.get("arguments").cloned()));
            let resp = serde_json::json!({ "return": {}, "id": id });
            w.write_all(format!("{resp}\n").as_bytes()).await.unwrap();
            w.flush().await.unwrap();
            line.clear();
        }
        seen_cmds
    });

    let mut client = QmpClient::connect(&QmpEndpoint::Tcp(addr)).await.unwrap();
    client.pause().await.unwrap();
    client.resume().await.unwrap();
    client.set_link("nic0", false).await.unwrap();
    client.set_link("nic0", true).await.unwrap();
    drop(client);

    let seen = server.await.unwrap();
    assert_eq!(seen[0].0, "qmp_capabilities");
    assert_eq!(seen[1].0, "stop");
    assert_eq!(seen[2].0, "cont");
    assert_eq!(seen[3].0, "set_link");
    assert_eq!(
        seen[3].1,
        Some(serde_json::json!({ "name": "nic0", "up": false }))
    );
    assert_eq!(seen[4].0, "set_link");
    assert_eq!(
        seen[4].1,
        Some(serde_json::json!({ "name": "nic0", "up": true }))
    );
}

#[test]
fn test_deterministic_boot_order_args_and_duplicate_rejection() {
    let temp = TempDir::new().unwrap();
    let storage = make_storage(&temp);

    // Duplicate boot devices must be rejected
    assert!(BootDevice::parse_list("disk,cdrom,disk").is_err());
    assert!(BootDevice::parse_list("").is_err());
    assert!(BootDevice::parse_list("floppy").is_err());

    let iso_path = temp.path().join("boot.iso");
    fs::write(&iso_path, b"iso").unwrap();

    let mut vm = make_test_vm("boot-order-vm");
    vm.iso_path = Some(iso_path);
    vm.boot_order = BootDevice::parse_list("disk,cdrom,network").unwrap();
    vm.save(&storage).unwrap();

    let host_info = make_host_info(false, false, vec![], vec![]);
    let args = build_qemu_args_with_options(&vm, &storage, &host_info, true, false, None).unwrap();
    let devices = find_all_flag_values(&args.args, "-device");

    assert!(devices
        .iter()
        .any(|d| d.contains("virtio-blk-pci,drive=hd0,bootindex=1")));
    assert!(devices
        .iter()
        .any(|d| d.contains("ide-cd,drive=cd0,bootindex=2")));
    assert!(devices.iter().any(|d| d.contains("virtio-net-pci")
        && d.contains("id=nic0")
        && d.contains("bootindex=3")));
}

#[test]
fn test_paused_vm_blocks_update_delete_and_snapshot_while_set_link_works() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let mut vm = make_test_vm("paused-vm-1");
    vm.name = "Paused Target".to_string();
    vm.save(&storage).unwrap();

    #[cfg(unix)]
    let _server_handle = {
        use std::io::{BufRead, BufReader, Write};
        use std::os::unix::net::UnixListener;

        let qmp_path = vm.qmp_socket_path(&storage);
        let listener = UnixListener::bind(&qmp_path).unwrap();
        std::thread::spawn(move || {
            for _ in 0..8 {
                if let Ok((stream, _)) = listener.accept() {
                    let mut writer = stream.try_clone().unwrap();
                    let mut reader = BufReader::new(stream);
                    let _ = writer.write_all(b"{\"QMP\":{\"version\":{}}}\n");
                    let _ = writer.flush();
                    let mut line = String::new();
                    while reader.read_line(&mut line).unwrap_or(0) > 0 {
                        if line.contains("query-status") {
                            let _ = writer.write_all(b"{\"return\":{\"status\":\"paused\"}}\n");
                        } else {
                            let _ = writer.write_all(b"{\"return\":{}}\n");
                        }
                        let _ = writer.flush();
                        line.clear();
                    }
                }
            }
        })
    };

    #[cfg(not(unix))]
    let _server_handle = {
        use librevm_core::qmp::write_qmp_tcp_info;
        use std::io::{BufRead, BufReader, Write};
        use std::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        write_qmp_tcp_info(&vm.qmp_tcp_path(&storage), port).unwrap();
        std::thread::spawn(move || {
            for _ in 0..8 {
                if let Ok((stream, _)) = listener.accept() {
                    let mut writer = stream.try_clone().unwrap();
                    let mut reader = BufReader::new(stream);
                    let _ = writer.write_all(b"{\"QMP\":{\"version\":{}}}\n");
                    let _ = writer.flush();
                    let mut line = String::new();
                    while reader.read_line(&mut line).unwrap_or(0) > 0 {
                        if line.contains("query-status") {
                            let _ = writer.write_all(b"{\"return\":{\"status\":\"paused\"}}\n");
                        } else {
                            let _ = writer.write_all(b"{\"return\":{}}\n");
                        }
                        let _ = writer.flush();
                        line.clear();
                    }
                }
            }
        })
    };

    // 1. Update must reject paused VM
    let upd = cli_command(&temp)
        .args(["--json", "update", "--id", "Paused Target", "--vcpus", "4"])
        .output()
        .unwrap();
    assert!(!upd.status.success());
    assert!(String::from_utf8_lossy(&upd.stderr)
        .to_lowercase()
        .contains("paused"));

    // 2. Delete must reject paused VM
    let del = cli_command(&temp)
        .args(["--json", "delete", "--id", "Paused Target"])
        .output()
        .unwrap();
    assert!(!del.status.success());
    assert!(String::from_utf8_lossy(&del.stderr)
        .to_lowercase()
        .contains("paused"));

    // 3. Snapshot create must reject paused VM (if qemu-img is present)
    if which::which("qemu-img").is_ok() {
        let snap = cli_command(&temp)
            .args([
                "--json",
                "snapshot",
                "--id",
                "Paused Target",
                "create",
                "--name",
                "snap1",
            ])
            .output()
            .unwrap();
        assert!(!snap.status.success());
        assert!(String::from_utf8_lossy(&snap.stderr)
            .to_lowercase()
            .contains("paused"));
    }

    // 4. Live set-link --down succeeds on active/paused VM and persists link_up=false
    let link_out = cli_command(&temp)
        .args(["--json", "set-link", "--id", "Paused Target", "--down"])
        .output()
        .unwrap();
    assert!(
        link_out.status.success(),
        "set-link failed: {}",
        String::from_utf8_lossy(&link_out.stderr)
    );
    let link_json: serde_json::Value = serde_json::from_slice(&link_out.stdout).unwrap();
    assert_eq!(link_json["link_up"], false);
    assert_eq!(link_json["live_applied"], true);
    assert!(!VmConfig::load(&storage, &vm.id).unwrap().link_up);

    // 5. Resume succeeds via QMP
    let res_out = cli_command(&temp)
        .args(["--json", "resume", "--id", "Paused Target"])
        .output()
        .unwrap();
    assert!(
        res_out.status.success(),
        "resume failed: {}",
        String::from_utf8_lossy(&res_out.stderr)
    );
}

#[test]
fn test_nic_model_mac_validation_and_hostfwd_security() {
    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    // 1. NicModel parsing
    assert_eq!(
        NicModel::parse("virtio-net-pci").unwrap(),
        NicModel::VirtioNet
    );
    assert_eq!(NicModel::parse("e1000e").unwrap(), NicModel::E1000e);
    assert_eq!(NicModel::parse("rtl8139").unwrap(), NicModel::Rtl8139);
    assert!(NicModel::parse("ne2k_pci").is_err());

    // 2. MAC address validation & generator
    let generated = generate_random_mac();
    assert!(generated.starts_with("52:54:00:"));
    assert_eq!(validate_mac_address(&generated).unwrap(), generated);
    assert_eq!(
        validate_mac_address("52:54:00:AA:BB:CC").unwrap(),
        "52:54:00:aa:bb:cc"
    );
    assert!(validate_mac_address("01:00:5e:00:00:01").is_err()); // multicast bit set
    assert!(validate_mac_address("00:00:00:00:00:00").is_err()); // all-zero
    assert!(validate_mac_address("ff:ff:ff:ff:ff:ff").is_err()); // broadcast
    assert!(validate_mac_address("52:54:00:11:22:33,hostfwd=tcp::9-:9").is_err()); // comma injection

    // 3. PortForwardRule validation (reject commas, spaces, invalid IP, port 0)
    assert!(PortForwardRule::parse_spec("ssh,evil:tcp:2222:22").is_err());
    assert!(PortForwardRule::parse_spec("ssh name:tcp:2222:22").is_err());
    assert!(PortForwardRule::parse_spec("ssh:tcp:not-an-ip:2222:22").is_err());
    assert!(PortForwardRule::parse_spec("ssh:tcp:0:22").is_err());
    assert!(PortForwardRule::parse_spec("ssh:icmp:2222:22").is_err());

    // 4. Conflicting host ports (exact & 0.0.0.0 overlap) and Isolated mode rejection
    let mut vm = make_test_vm("net-adv-vm");
    vm.nic_model = NicModel::E1000e;
    vm.mac_address = Some("52:54:00:aa:bb:cc".to_string());
    vm.port_forwards = vec![
        PortForwardRule::parse_spec("ssh:tcp:127.0.0.1:2222:22").unwrap(),
        PortForwardRule::parse_spec("dns:udp:127.0.0.1:5353:53").unwrap(),
    ];
    vm.save(&storage).unwrap();

    // Conflicting binding on same protocol+port with 0.0.0.0 must fail validation
    let mut conflict_vm = vm.clone();
    conflict_vm
        .port_forwards
        .push(PortForwardRule::parse_spec("ssh2:tcp:0.0.0.0:2222:222").unwrap());
    assert!(conflict_vm.validate().is_err());

    // Isolated mode with port forwards must fail validation AND build_qemu_args
    let mut iso_vm = vm.clone();
    iso_vm.network_mode = NetworkMode::Isolated;
    assert!(iso_vm.validate().is_err());
    let host_info = make_host_info(false, false, vec![], vec![]);
    assert!(
        build_qemu_args_with_options(&iso_vm, &storage, &host_info, true, false, None).is_err()
    );

    // Isolated mode WITHOUT port forwards emits zero -netdev and zero NIC devices
    iso_vm.port_forwards.clear();
    let iso_args =
        build_qemu_args_with_options(&iso_vm, &storage, &host_info, true, false, None).unwrap();
    assert!(!iso_args.args.iter().any(|a| a == "-netdev"));
    assert!(!iso_args.args.iter().any(|a| a.contains("id=nic0")));

    // User NAT emits -netdev user,id=net0,hostfwd=... + -device e1000e,...,mac=...
    let nat_args =
        build_qemu_args_with_options(&vm, &storage, &host_info, true, false, None).unwrap();
    let netdev = find_flag_value(&nat_args.args, "-netdev").expect("-netdev required");
    assert_eq!(
        netdev,
        "user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22,hostfwd=udp:127.0.0.1:5353-:53"
    );
    let devices = find_all_flag_values(&nat_args.args, "-device");
    assert!(
        devices.contains(&"e1000e,netdev=net0,id=nic0,mac=52:54:00:aa:bb:cc"),
        "expected e1000e NIC with MAC, got {:?}",
        devices
    );

    // 5. CLI update roundtrip for --nic-model, --mac auto, --add-port-forward, --remove-port-forward
    let upd_out = cli_command(&temp)
        .args([
            "--json",
            "update",
            "--id",
            &vm.id,
            "--nic-model",
            "rtl8139",
            "--mac",
            "auto",
            "--add-port-forward",
            "http:tcp:8080:80",
            "--remove-port-forward",
            "dns",
            "--link-down",
        ])
        .output()
        .unwrap();
    assert!(
        upd_out.status.success(),
        "CLI net update failed: {}",
        String::from_utf8_lossy(&upd_out.stderr)
    );
    let upd: serde_json::Value = serde_json::from_slice(&upd_out.stdout).unwrap();
    assert_eq!(upd["vm"]["nic_model"], "rtl8139");
    assert!(upd["vm"]["mac_address"]
        .as_str()
        .unwrap()
        .starts_with("52:54:00:"));
    assert_eq!(upd["vm"]["link_up"], false);
    let rules = upd["vm"]["port_forwards"].as_array().unwrap();
    assert_eq!(rules.len(), 2);
    assert!(rules.iter().any(|r| r["name"] == "ssh"));
    assert!(rules
        .iter()
        .any(|r| r["name"] == "http" && r["host_port"] == 8080));
}

#[test]
fn test_clone_full_and_linked_with_dependency_guards_import_and_check_disk() {
    let temp = TempDir::new().unwrap();

    // 1. validate_import_source rejects missing, directory, and empty 0-byte files
    assert!(validate_import_source(&temp.path().join("missing.vdi")).is_err());
    assert!(validate_import_source(temp.path()).is_err());
    let empty_file = temp.path().join("empty.vmdk");
    fs::write(&empty_file, b"").unwrap();
    assert!(validate_import_source(&empty_file).is_err());

    let Ok(qemu_img) = which::which("qemu-img") else {
        return;
    };
    let _ = qemu_img;

    // 2. Create base VM
    let create_out = cli_command(&temp)
        .args([
            "--json",
            "create",
            "--name",
            "Base Box",
            "--vcpus",
            "2",
            "--memory-mb",
            "1024",
            "--disk-size-gb",
            "1",
            "--firmware",
            "bios",
        ])
        .output()
        .unwrap();
    assert!(
        create_out.status.success(),
        "create failed: {}",
        String::from_utf8_lossy(&create_out.stderr)
    );
    let base_id = serde_json::from_slice::<serde_json::Value>(&create_out.stdout).unwrap()["id"]
        .as_str()
        .unwrap()
        .to_string();

    // Place a per-VM OVMF_VARS.fd and a snapshot on Base Box
    let storage = cli_storage(&temp);
    let base_vars = storage.vm_dir(&base_id).unwrap().join("OVMF_VARS.fd");
    fs::write(&base_vars, b"nvram-data").unwrap();

    let snap_out = cli_command(&temp)
        .args([
            "--json",
            "snapshot",
            "--id",
            "Base Box",
            "create",
            "--name",
            "base-snap",
        ])
        .output()
        .unwrap();
    assert!(
        snap_out.status.success(),
        "snapshot create failed: {}",
        String::from_utf8_lossy(&snap_out.stderr)
    );

    // 3. Full clone (independent qcow2, fresh MAC, OVMF_VARS copied)
    let full_out = cli_command(&temp)
        .args([
            "--json",
            "clone",
            "--id",
            "Base Box",
            "--name",
            "Full Clone",
        ])
        .output()
        .unwrap();
    assert!(
        full_out.status.success(),
        "full clone failed: {}",
        String::from_utf8_lossy(&full_out.stderr)
    );
    let full_json: serde_json::Value = serde_json::from_slice(&full_out.stdout).unwrap();
    let full_id = full_json["id"].as_str().unwrap().to_string();
    assert_eq!(full_json["linked"], false);
    assert!(full_json["vm"]["backing_vm_id"].is_null());
    assert!(full_json["vm"]["mac_address"]
        .as_str()
        .unwrap()
        .starts_with("52:54:00:"));
    assert_eq!(
        fs::read(storage.vm_dir(&full_id).unwrap().join("OVMF_VARS.fd")).unwrap(),
        b"nvram-data"
    );

    // 4. Linked clone (backing_vm_id set, backing_filename present in disk-info)
    let linked_out = cli_command(&temp)
        .args([
            "--json",
            "clone",
            "--id",
            "Base Box",
            "--name",
            "Linked Clone",
            "--linked",
        ])
        .output()
        .unwrap();
    assert!(
        linked_out.status.success(),
        "linked clone failed: {}",
        String::from_utf8_lossy(&linked_out.stderr)
    );
    let linked_json: serde_json::Value = serde_json::from_slice(&linked_out.stdout).unwrap();
    let linked_id = linked_json["id"].as_str().unwrap().to_string();
    assert_eq!(linked_json["linked"], true);
    assert_eq!(linked_json["vm"]["backing_vm_id"], base_id);

    let di_out = cli_command(&temp)
        .args(["--json", "disk-info", "--id", "Linked Clone"])
        .output()
        .unwrap();
    assert!(di_out.status.success());
    let di: serde_json::Value = serde_json::from_slice(&di_out.stdout).unwrap();
    assert!(di["disk"]["backing_filename"].as_str().is_some());
    assert!(di["disk"]["virtual_size_bytes"].as_u64().unwrap() > 0);
    assert!(di["disk"]["actual_size_bytes"].as_u64().unwrap() > 0);

    // 5. Critical integrity guards: Base Box CANNOT be deleted, resized, or snapshot-applied
    let del_blocked = cli_command(&temp)
        .args(["--json", "delete", "--id", "Base Box"])
        .output()
        .unwrap();
    assert!(!del_blocked.status.success());
    assert!(String::from_utf8_lossy(&del_blocked.stderr).contains("Linked Clone"));

    let resize_blocked = cli_command(&temp)
        .args([
            "--json",
            "update",
            "--id",
            "Base Box",
            "--disk-size-gb",
            "2",
        ])
        .output()
        .unwrap();
    assert!(!resize_blocked.status.success());
    assert!(String::from_utf8_lossy(&resize_blocked.stderr).contains("Linked Clone"));

    let snap_apply_blocked = cli_command(&temp)
        .args([
            "--json",
            "snapshot",
            "--id",
            "Base Box",
            "apply",
            "--name",
            "base-snap",
        ])
        .output()
        .unwrap();
    assert!(!snap_apply_blocked.status.success());
    assert!(String::from_utf8_lossy(&snap_apply_blocked.stderr).contains("Linked Clone"));

    // 6. check-disk read-only succeeds and rejects invalid repair mode
    let chk_out = cli_command(&temp)
        .args(["--json", "check-disk", "--id", "Base Box"])
        .output()
        .unwrap();
    assert!(
        chk_out.status.success(),
        "check-disk failed: {}",
        String::from_utf8_lossy(&chk_out.stderr)
    );
    let chk: serde_json::Value = serde_json::from_slice(&chk_out.stdout).unwrap();
    assert_eq!(chk["check"]["clean"], true);
    assert_eq!(chk["check"]["corruptions"], 0);
    assert_eq!(chk["check"]["leaks"], 0);

    let bad_repair = cli_command(&temp)
        .args([
            "--json",
            "check-disk",
            "--id",
            "Full Clone",
            "--repair",
            "magic",
        ])
        .output()
        .unwrap();
    assert!(!bad_repair.status.success());

    // 7. Import raw disk via `create --import-disk` and `import-disk`
    let raw_img = temp.path().join("sample.raw");
    fs::write(&raw_img, vec![0u8; 1024 * 1024]).unwrap();
    let imp_create = cli_command(&temp)
        .args([
            "--json",
            "create",
            "--name",
            "Imported VM",
            "--firmware",
            "bios",
            "--import-disk",
            raw_img.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(
        imp_create.status.success(),
        "create --import-disk failed: {}",
        String::from_utf8_lossy(&imp_create.stderr)
    );
    let imp_di = cli_command(&temp)
        .args(["--json", "disk-info", "--id", "Imported VM"])
        .output()
        .unwrap();
    assert!(imp_di.status.success());
    let imp_di_json: serde_json::Value = serde_json::from_slice(&imp_di.stdout).unwrap();
    assert_eq!(imp_di_json["disk"]["format"], "qcow2");

    // Empty file import must be rejected
    let bad_imp = cli_command(&temp)
        .args([
            "--json",
            "import-disk",
            "--id",
            "Imported VM",
            "--source",
            empty_file.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(!bad_imp.status.success());

    // 8. Deleting Linked Clone unblocks deleting Base Box
    let del_linked = cli_command(&temp)
        .args(["--json", "delete", "--id", &linked_id])
        .output()
        .unwrap();
    assert!(del_linked.status.success());

    let del_base = cli_command(&temp)
        .args(["--json", "delete", "--id", "Base Box"])
        .output()
        .unwrap();
    assert!(
        del_base.status.success(),
        "delete Base Box after removing linked clone failed: {}",
        String::from_utf8_lossy(&del_base.stderr)
    );
}

#[test]
fn test_annotated_branching_snapshot_tree_reparent_and_orphan_cleanup() {
    let Ok(qemu_img) = which::which("qemu-img") else {
        return;
    };

    let temp = TempDir::new().unwrap();
    let storage = cli_storage(&temp);

    let create_out = cli_command(&temp)
        .args([
            "--json",
            "create",
            "--name",
            "Tree VM",
            "--vcpus",
            "2",
            "--memory-mb",
            "2048",
            "--disk-size-gb",
            "1",
            "--firmware",
            "bios",
        ])
        .output()
        .unwrap();
    assert!(create_out.status.success());
    let vm_id = serde_json::from_slice::<serde_json::Value>(&create_out.stdout).unwrap()["id"]
        .as_str()
        .unwrap()
        .to_string();

    // 1. Create root s1 -> child s2 -> apply s1 -> branch child s3
    for (name, desc) in [("s1", "Clean base install"), ("s2", "Installed nginx")] {
        let out = cli_command(&temp)
            .args([
                "--json",
                "snapshot",
                "--id",
                "Tree VM",
                "create",
                "--name",
                name,
                "--description",
                desc,
            ])
            .output()
            .unwrap();
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
    }

    let apply_s1 = cli_command(&temp)
        .args([
            "--json", "snapshot", "--id", "Tree VM", "apply", "--name", "s1",
        ])
        .output()
        .unwrap();
    assert!(apply_s1.status.success());

    let create_s3 = cli_command(&temp)
        .args([
            "--json",
            "snapshot",
            "--id",
            "Tree VM",
            "create",
            "--name",
            "s3",
            "--description",
            "Testing postgres",
        ])
        .output()
        .unwrap();
    assert!(create_s3.status.success());

    // 2. Edit description of s3
    let edit_s3 = cli_command(&temp)
        .args([
            "--json",
            "snapshot",
            "--id",
            "Tree VM",
            "edit",
            "--name",
            "s3",
            "--description",
            "Postgres 16 branch",
        ])
        .output()
        .unwrap();
    assert!(edit_s3.status.success());

    // 3. Inject an orphan metadata entry and an external untracked qcow2 snapshot
    let meta_path = storage.vm_dir(&vm_id).unwrap().join("snapshots.json");
    let mut meta = librevm_core::model::SnapshotTreeMetadata::load(&meta_path);
    meta.nodes.push(librevm_core::model::SnapshotNode {
        name: "ghost-orphan".to_string(),
        parent: Some("s1".to_string()),
        description: "should be pruned".to_string(),
        created_at: "2026-01-01T00:00:00Z".to_string(),
        firmware: FirmwareType::BIOS,
        vcpus: 2,
        memory_mb: 2048,
    });
    meta.save(&meta_path).unwrap();

    let disk_path = storage.vm_dir(&vm_id).unwrap().join("disk.qcow2");
    let ext_status = Command::new(&qemu_img)
        .args(["snapshot", "-c", "ext-cli", disk_path.to_str().unwrap()])
        .status()
        .unwrap();
    assert!(ext_status.success());

    // 4. List reconciles: orphan purged, ext-cli present as root, s2 & s3 parented to s1, current=s3
    let list_out = cli_command(&temp)
        .args(["--json", "snapshot", "--id", "Tree VM", "list"])
        .output()
        .unwrap();
    assert!(list_out.status.success());
    let list_json: serde_json::Value = serde_json::from_slice(&list_out.stdout).unwrap();
    assert_eq!(list_json["current_snapshot"], "s3");
    let snaps = list_json["snapshots"].as_array().unwrap();
    assert!(!snaps.iter().any(|s| s["name"] == "ghost-orphan"));
    let s1 = snaps.iter().find(|s| s["name"] == "s1").unwrap();
    let s2 = snaps.iter().find(|s| s["name"] == "s2").unwrap();
    let s3 = snaps.iter().find(|s| s["name"] == "s3").unwrap();
    let ext = snaps.iter().find(|s| s["name"] == "ext-cli").unwrap();
    assert!(s1["parent"].is_null());
    assert_eq!(s2["parent"], "s1");
    assert_eq!(s3["parent"], "s1");
    assert_eq!(s3["description"], "Postgres 16 branch");
    assert_eq!(s3["is_current"], true);
    assert!(ext["parent"].is_null());

    // 5. Delete s1 -> s2 and s3 must be re-parented to null (root)
    let del_s1 = cli_command(&temp)
        .args([
            "--json", "snapshot", "--id", "Tree VM", "delete", "--name", "s1",
        ])
        .output()
        .unwrap();
    assert!(del_s1.status.success());

    let list2 = cli_command(&temp)
        .args(["--json", "snapshot", "--id", "Tree VM", "list"])
        .output()
        .unwrap();
    assert!(list2.status.success());
    let list2_json: serde_json::Value = serde_json::from_slice(&list2.stdout).unwrap();
    let snaps2 = list2_json["snapshots"].as_array().unwrap();
    assert!(!snaps2.iter().any(|s| s["name"] == "s1"));
    assert!(snaps2.iter().find(|s| s["name"] == "s2").unwrap()["parent"].is_null());
    assert!(snaps2.iter().find(|s| s["name"] == "s3").unwrap()["parent"].is_null());
}

#[tokio::test]
async fn test_qemu_branded_title_sanitization_and_qmp_screendump() {
    use librevm_core::hypervisor::sanitize_qemu_window_title;
    use librevm_core::qmp::{QmpClient, QmpEndpoint};
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    // Sanitization strips commas, quotes, backslashes, equals, and control chars
    assert_eq!(
        sanitize_qemu_window_title("Ubuntu 24.04"),
        "Ubuntu 24.04 - LibreVM"
    );
    assert_eq!(
        sanitize_qemu_window_title("Evil,debug-threads=on\"\\\nTest"),
        "Evildebug-threadsonTest - LibreVM"
    );
    assert_eq!(sanitize_qemu_window_title("   ,,,\"\"  "), "VM - LibreVM");

    // Mock QMP TCP server verifies screendump command & filename argument
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.unwrap();
        let (r, mut w) = stream.into_split();
        let mut reader = BufReader::new(r);
        w.write_all(b"{\"QMP\":{\"version\":{\"qemu\":{\"micro\":0,\"minor\":1,\"major\":10}}}}\n")
            .await
            .unwrap();
        let mut line = String::new();
        reader.read_line(&mut line).await.unwrap(); // qmp_capabilities
        w.write_all(b"{\"return\":{}}\n").await.unwrap();

        line.clear();
        reader.read_line(&mut line).await.unwrap();
        let req: serde_json::Value = serde_json::from_str(line.trim()).unwrap();
        assert_eq!(req["execute"], "screendump");
        assert!(req["arguments"]["filename"]
            .as_str()
            .unwrap()
            .ends_with("preview.ppm"));
        w.write_all(format!("{{\"return\":{{}},\"id\":{}}}\n", req["id"]).as_bytes())
            .await
            .unwrap();
    });

    let endpoint = QmpEndpoint::Tcp(addr);
    let mut client = QmpClient::connect(&endpoint).await.unwrap();
    client
        .screendump(std::path::Path::new("/tmp/preview.ppm"))
        .await
        .unwrap();
    server.await.unwrap();
}
