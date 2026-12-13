use chrono::Utc;
use librevm_core::{
    disk::create_disk,
    hypervisor::build_qemu_args,
    identity::{generate_cloud_init_data, generate_password_hash},
    model::{FirmwareType, IdentityProfile, NetworkMode, VmConfig},
    storage::{check_path_safety, StoragePaths},
    sys::{HostInfo, QemuVersion},
};
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use tempfile::TempDir;
use uuid::Uuid;

fn make_test_vm(id: &str, _storage: &StoragePaths) -> VmConfig {
    let now = Utc::now();
    VmConfig {
        id: id.to_string(),
        name: "Test VM".to_string(),
        os_type: librevm_core::model::OsType::Linux,
        vcpus: 2,
        memory_mb: 2048,
        disk_size_gb: 20,
        network_mode: NetworkMode::UserNat,
        firmware: FirmwareType::BIOS,
        iso_path: None,
        identity: IdentityProfile::default(),
        created_at: now,
        updated_at: now,
        last_state: Some(librevm_core::model::VmState::Stopped),
    }
}

#[test]
fn test_vm_id_validation() {
    let temp = TempDir::new().unwrap();
    let storage = StoragePaths {
        data_dir: temp.path().join("data"),
        config_dir: temp.path().join("config"),
        vms_dir: temp.path().join("vms"),
    };
    storage.ensure_dirs().unwrap();

    let vm = make_test_vm("valid-id", &storage);
    assert!(vm.save(&storage).is_ok());

    let vm2 = make_test_vm("valid_id", &storage);
    assert!(vm2.save(&storage).is_ok());

    let vm3 = make_test_vm("valid123", &storage);
    assert!(vm3.save(&storage).is_ok());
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

    // check_path_safety canonicalizes paths, so it resolves symlinks
    // instead test that validate_no_symlinks (used by vm_dir) rejects symlinks in path components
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
        vcpus: 2,
        memory_mb: 2048,
        disk_size_gb: 20,
        network_mode: NetworkMode::UserNat,
        firmware: FirmwareType::UEFI,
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
    // Test that hashes are generated correctly with random salts
    let hash1 = generate_password_hash("password123").expect("Failed to generate hash");
    let hash2 = generate_password_hash("password123").expect("Failed to generate hash");
    let hash3 = generate_password_hash("different").expect("Failed to generate hash");

    // Each hash should be non-empty and in SHA-512 crypt format ($6$...)
    assert!(!hash1.is_empty());
    assert!(hash1.starts_with("$6$"));
    assert!(!hash2.is_empty());
    assert!(hash2.starts_with("$6$"));
    assert!(!hash3.is_empty());
    assert!(hash3.starts_with("$6$"));

    // Same password should produce different hashes (random salt)
    assert_ne!(hash1, hash2);

    // Different passwords should produce different hashes
    assert_ne!(hash1, hash3);

    // Empty password should produce empty string
    assert!(generate_password_hash("")
        .expect("Failed to generate hash")
        .is_empty());
}

#[test]
fn test_qemu_args_building() {
    let temp = TempDir::new().unwrap();
    let storage = StoragePaths {
        data_dir: temp.path().join("data"),
        config_dir: temp.path().join("config"),
        vms_dir: temp.path().join("vms"),
    };
    storage.ensure_dirs().unwrap();

    let vm = make_test_vm("test-vm", &storage);
    vm.save(&storage).unwrap();
    create_disk(Path::new("/usr/bin/qemu-img"), &vm.disk_path(&storage), 20).ok();

    let host_info = HostInfo {
        cpu_cores: 4,
        total_memory_mb: 16384,
        available_memory_mb: 8192,
        kvm_available: true,
        kvm_accessible: true,
        qemu_binary: Some(Path::new("/usr/bin/qemu-system-x86_64").to_path_buf()),
        qemu_img_binary: Some(Path::new("/usr/bin/qemu-img").to_path_buf()),
        ovmf_code_paths: vec![],
        ovmf_vars_paths: vec![],
    };

    let qemu_version = QemuVersion {
        version: "8.0.0".to_string(),
        major: 8,
        minor: 0,
        patch: 0,
    };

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
fn test_host_info_detection() {
    let host_info = HostInfo::detect().unwrap();
    assert!(host_info.cpu_cores > 0);
    assert!(host_info.total_memory_mb > 0);
    assert!(host_info.available_memory_mb > 0);
}
