use crate::model::VmConfig;
use crate::storage::StoragePaths;
use anyhow::{Context, Result};
use std::fs;
use std::path::Path;
use std::process::Command;

const USER_DATA_TEMPLATE: &str = r#"#cloud-config
hostname: {hostname}
users:
  - name: {username}
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: false
    passwd: {password_hash}
    ssh_authorized_keys:
{ssh_keys}
"#;

const META_DATA_TEMPLATE: &str = r#"instance-id: {instance_id}
local-hostname: {hostname}
"#;

pub fn generate_cloud_init_data(vm: &VmConfig) -> Result<(String, String)> {
    let instance_id = format!("librevm-{}", &vm.id[..8.min(vm.id.len())]);
    let mut ssh_keys = String::new();
    for key in &vm.identity.authorized_keys {
        ssh_keys.push_str(&format!("      - {}\n", key));
    }
    if ssh_keys.is_empty() {
        ssh_keys.push_str("      - \"\"\n");
    }

    let user_data = USER_DATA_TEMPLATE
        .replace("{hostname}", &vm.identity.hostname)
        .replace("{username}", &vm.identity.username)
        .replace("{password_hash}", &vm.identity.password_hash)
        .replace("{ssh_keys}", &ssh_keys);

    let meta_data = META_DATA_TEMPLATE
        .replace("{instance_id}", &instance_id)
        .replace("{hostname}", &vm.identity.hostname);

    Ok((user_data, meta_data))
}

pub fn write_cloud_init_files(
    vm: &VmConfig,
    storage: &StoragePaths,
) -> Result<(std::path::PathBuf, std::path::PathBuf)> {
    let vm_dir = storage.vm_dir(&vm.id)?;
    let user_data_path = vm_dir.join("user-data");
    let meta_data_path = vm_dir.join("meta-data");

    let (user_data, meta_data) = generate_cloud_init_data(vm)?;

    fs::write(&user_data_path, user_data).context("Failed to write user-data")?;
    fs::write(&meta_data_path, meta_data).context("Failed to write meta-data")?;

    crate::storage::set_secure_permissions(&user_data_path, 0o600)?;
    crate::storage::set_secure_permissions(&meta_data_path, 0o600)?;

    Ok((user_data_path, meta_data_path))
}

pub fn generate_seed_iso(
    vm: &VmConfig,
    storage: &StoragePaths,
    xorriso_path: Option<&Path>,
    genisoimage_path: Option<&Path>,
) -> Result<Option<std::path::PathBuf>> {
    let iso_path = vm.seed_iso_path(storage);
    let _ = write_cloud_init_files(vm, storage)?;

    let vm_dir = storage.vm_dir(&vm.id)?;

    if let Some(xorriso) = xorriso_path {
        let status = Command::new(xorriso)
            .args([
                "-as",
                "mkisofs",
                "-output",
                iso_path.to_str().unwrap(),
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                vm_dir.to_str().unwrap(),
            ])
            .status()
            .context("Failed to execute xorriso")?;

        if status.success() {
            return Ok(Some(iso_path));
        }
    }

    if let Some(genisoimage) = genisoimage_path {
        let status = Command::new(genisoimage)
            .args([
                "-output",
                iso_path.to_str().unwrap(),
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                vm_dir.to_str().unwrap(),
            ])
            .status()
            .context("Failed to execute genisoimage")?;

        if status.success() {
            return Ok(Some(iso_path));
        }
    }

    Ok(None)
}

pub fn hash_password(password: &str) -> String {
    use std::collections::hash_map::DefaultHasher;
    use std::hash::{Hash, Hasher};

    let mut hasher = DefaultHasher::new();
    password.hash(&mut hasher);
    format!("${:x}$", hasher.finish())
}

pub fn generate_password_hash(password: &str) -> String {
    if password.is_empty() {
        return String::new();
    }
    hash_password(password)
}
