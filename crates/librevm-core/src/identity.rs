use crate::model::VmConfig;
use crate::storage::StoragePaths;
use anyhow::{Context, Result};
use serde::Serialize;
use sha_crypt::{sha512_simple, Sha512Params};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::Command;
use tempfile::tempdir;

#[derive(Serialize)]
struct UserData {
    #[serde(rename = "#cloud-config")]
    cloud_config: CloudConfig,
}

#[derive(Serialize)]
struct CloudConfig {
    hostname: String,
    users: Vec<User>,
}

#[derive(Serialize)]
struct User {
    name: String,
    sudo: String,
    shell: String,
    lock_passwd: bool,
    passwd: String,
    ssh_authorized_keys: Vec<String>,
}

#[derive(Serialize)]
struct MetaData {
    #[serde(rename = "instance-id")]
    instance_id: String,
    #[serde(rename = "local-hostname")]
    local_hostname: String,
}

pub fn generate_cloud_init_data(vm: &VmConfig) -> Result<(String, String)> {
    let instance_id = format!("librevm-{}", &vm.id[..8.min(vm.id.len())]);

    let user_data = UserData {
        cloud_config: CloudConfig {
            hostname: vm.identity.hostname.clone(),
            users: vec![User {
                name: vm.identity.username.clone(),
                sudo: "ALL=(ALL) NOPASSWD:ALL".to_string(),
                shell: "/bin/bash".to_string(),
                lock_passwd: false,
                passwd: vm.identity.password_hash.clone(),
                ssh_authorized_keys: if vm.identity.authorized_keys.is_empty() {
                    vec!["".to_string()]
                } else {
                    vm.identity.authorized_keys.clone()
                },
            }],
        },
    };

    let meta_data = MetaData {
        instance_id,
        local_hostname: vm.identity.hostname.clone(),
    };

    let user_data_yaml =
        serde_yaml::to_string(&user_data).context("Failed to serialize user-data to YAML")?;
    let meta_data_yaml =
        serde_yaml::to_string(&meta_data).context("Failed to serialize meta-data to YAML")?;

    // Add the #cloud-config header
    let user_data_final = format!("#cloud-config\n{}", user_data_yaml);

    Ok((user_data_final, meta_data_yaml))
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

    let staging_dir = tempdir().context("Failed to create temporary staging directory")?;
    let staging_path = staging_dir.path();

    let (user_data, meta_data) = generate_cloud_init_data(vm)?;
    fs::write(staging_path.join("user-data"), user_data)
        .context("Failed to write user-data to staging")?;
    fs::write(staging_path.join("meta-data"), meta_data)
        .context("Failed to write meta-data to staging")?;

    let mut success = false;

    if let Some(xorriso) = xorriso_path {
        let status = Command::new(xorriso)
            .args([
                "-as",
                "mkisofs",
                "-output",
                iso_path
                    .to_str()
                    .context("ISO path contains invalid UTF-8")?,
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                staging_path
                    .to_str()
                    .context("Staging path contains invalid UTF-8")?,
            ])
            .status()
            .context("Failed to execute xorriso")?;

        if status.success() {
            success = true;
        }
    }

    if !success {
        if let Some(genisoimage) = genisoimage_path {
            let status = Command::new(genisoimage)
                .args([
                    "-output",
                    iso_path
                        .to_str()
                        .context("ISO path contains invalid UTF-8")?,
                    "-volid",
                    "cidata",
                    "-joliet",
                    "-rock",
                    staging_path
                        .to_str()
                        .context("Staging path contains invalid UTF-8")?,
                ])
                .status()
                .context("Failed to execute genisoimage")?;

            if status.success() {
                success = true;
            }
        }
    }

    if !success {
        return Ok(None);
    }

    fs::set_permissions(&iso_path, fs::Permissions::from_mode(0o600))
        .context("Failed to set seed ISO permissions to 0600")?;

    Ok(Some(iso_path))
}

pub fn generate_password_hash(password: &str) -> Result<String> {
    if password.is_empty() {
        return Ok(String::new());
    }
    // Use 16-char salt (128 bits) - the rounds parameter is for iterations, not salt length
    // For SHA-512 crypt, typical rounds is 5000-100000. We'll use a reasonable default.
    let params = Sha512Params::new(10000)
        .map_err(|e| anyhow::anyhow!("Failed to create SHA-512 params: {:?}", e))?;
    let hash = sha512_simple(password, &params)
        .map_err(|e| anyhow::anyhow!("Failed to generate SHA-512 crypt hash: {:?}", e))?;
    Ok(hash)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_generate_password_hash_not_empty() {
        let hash = generate_password_hash("testpassword").unwrap();
        assert!(!hash.is_empty());
        assert!(hash.starts_with("$6$"));
    }

    #[test]
    fn test_generate_password_hash_different_salts() {
        let hash1 = generate_password_hash("samepassword").unwrap();
        let hash2 = generate_password_hash("samepassword").unwrap();
        assert_ne!(hash1, hash2);
    }

    #[test]
    fn test_generate_password_hash_empty() {
        let hash = generate_password_hash("").unwrap();
        assert_eq!(hash, "");
    }
}
