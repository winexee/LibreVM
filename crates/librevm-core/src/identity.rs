use crate::model::VmConfig;
use crate::storage::{atomic_write, set_secure_permissions, StoragePaths};
use anyhow::{Context, Result};
use serde::Serialize;
use sha_crypt::{sha512_simple, Sha512Params};
use std::fs;
use std::io::Write;
#[cfg(target_family = "unix")]
use std::os::unix::fs::OpenOptionsExt;
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::Command;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn new_hidden_command(program: &Path) -> Command {
    #[cfg(windows)]
    {
        let mut cmd = Command::new(program);
        cmd.creation_flags(CREATE_NO_WINDOW);
        cmd
    }
    #[cfg(not(windows))]
    {
        Command::new(program)
    }
}

#[derive(Serialize)]
#[serde(rename_all = "kebab-case")]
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
    #[serde(skip_serializing_if = "String::is_empty")]
    passwd: String,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    ssh_authorized_keys: Vec<String>,
}

#[derive(Serialize)]
struct MetaData {
    #[serde(rename = "instance-id")]
    instance_id: String,
    #[serde(rename = "local-hostname")]
    local_hostname: String,
}

fn write_file_0600_new(path: &Path, content: &[u8]) -> Result<()> {
    let mut opts = fs::OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(target_family = "unix")]
    {
        opts.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    let mut file = opts
        .open(path)
        .with_context(|| format!("Failed to create file securely: {}", path.display()))?;
    file.write_all(content)
        .with_context(|| format!("Failed to write file: {}", path.display()))?;
    file.sync_all()
        .with_context(|| format!("Failed to sync file: {}", path.display()))?;
    Ok(())
}

pub fn generate_cloud_init_data(vm: &VmConfig) -> Result<(String, String)> {
    let instance_id = format!("librevm-{}", &vm.id[..8.min(vm.id.len())]);

    let has_password = !vm.identity.password_hash.is_empty();
    let lock_passwd = !has_password;

    let passwd = if has_password {
        vm.identity.password_hash.clone()
    } else {
        String::new()
    };

    let user_data = CloudConfig {
        hostname: vm.identity.hostname.clone(),
        users: vec![User {
            name: vm.identity.username.clone(),
            sudo: if vm.identity.passwordless_sudo {
                "ALL=(ALL) NOPASSWD:ALL".to_string()
            } else {
                "ALL=(ALL) ALL".to_string()
            },
            shell: "/bin/bash".to_string(),
            lock_passwd,
            passwd,
            ssh_authorized_keys: vm.identity.authorized_keys.clone(),
        }],
    };

    let meta_data = MetaData {
        instance_id,
        local_hostname: vm.identity.hostname.clone(),
    };

    let user_data_yaml =
        serde_yaml::to_string(&user_data).context("Failed to serialize user-data to YAML")?;
    let meta_data_yaml =
        serde_yaml::to_string(&meta_data).context("Failed to serialize meta-data to YAML")?;

    // #cloud-config must be the first line, followed by YAML content
    let user_data_final = format!("#cloud-config\n{}", user_data_yaml.trim());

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

    atomic_write(&user_data_path, user_data.as_bytes()).context("Failed to write user-data")?;
    atomic_write(&meta_data_path, meta_data.as_bytes()).context("Failed to write meta-data")?;

    Ok((user_data_path, meta_data_path))
}

pub fn generate_seed_iso(
    vm: &VmConfig,
    storage: &StoragePaths,
    xorriso_path: Option<&Path>,
    genisoimage_path: Option<&Path>,
) -> Result<std::path::PathBuf> {
    let vm_dir = storage.vm_dir(&vm.id)?;
    let iso_path = vm.seed_iso_path(storage);

    // Create 0700 staging directory inside vm_dir so the final rename is same-filesystem and atomic
    let staging_dir = tempfile::Builder::new()
        .prefix(".seed-staging-")
        .tempdir_in(&vm_dir)
        .context("Failed to create temporary staging directory")?;
    let staging_path = staging_dir.path();
    set_secure_permissions(staging_path, 0o700)?;

    let content_dir = staging_path.join("content");
    fs::create_dir(&content_dir).context("Failed to create staging content directory")?;
    set_secure_permissions(&content_dir, 0o700)?;

    let (user_data, meta_data) = generate_cloud_init_data(vm)?;
    write_file_0600_new(&content_dir.join("user-data"), user_data.as_bytes())
        .context("Failed to write user-data to staging")?;
    write_file_0600_new(&content_dir.join("meta-data"), meta_data.as_bytes())
        .context("Failed to write meta-data to staging")?;

    let staging_iso = staging_path.join("seed.iso");
    let staging_iso_str = staging_iso
        .to_str()
        .context("Staging ISO path contains invalid UTF-8")?;
    let content_dir_str = content_dir
        .to_str()
        .context("Staging content path contains invalid UTF-8")?;

    let mut last_error = None;

    if let Some(xorriso) = xorriso_path {
        let output = new_hidden_command(xorriso)
            .args([
                "-as",
                "mkisofs",
                "-output",
                staging_iso_str,
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                content_dir_str,
            ])
            .output()
            .context("Failed to execute xorriso")?;

        if output.status.success() {
            set_secure_permissions(&staging_iso, 0o600)?;
            fs::rename(&staging_iso, &iso_path)
                .context("Failed to move seed ISO atomically into VM directory")?;
            return Ok(iso_path);
        }
        let _ = fs::remove_file(&staging_iso);
        last_error = Some(anyhow::anyhow!(
            "xorriso failed with status {}: {}",
            output.status,
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }

    if let Some(genisoimage) = genisoimage_path {
        let output = new_hidden_command(genisoimage)
            .args([
                "-output",
                staging_iso_str,
                "-volid",
                "cidata",
                "-joliet",
                "-rock",
                content_dir_str,
            ])
            .output()
            .context("Failed to execute genisoimage")?;

        if output.status.success() {
            set_secure_permissions(&staging_iso, 0o600)?;
            fs::rename(&staging_iso, &iso_path)
                .context("Failed to move seed ISO atomically into VM directory")?;
            return Ok(iso_path);
        }
        let _ = fs::remove_file(&staging_iso);
        last_error = Some(anyhow::anyhow!(
            "genisoimage failed with status {}: {}",
            output.status,
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }

    Err(last_error.unwrap_or_else(|| {
        anyhow::anyhow!("No ISO generation tool available (need xorriso or genisoimage)")
    }))
}

pub fn generate_password_hash(password: &str) -> Result<String> {
    if password.is_empty() {
        return Ok(String::new());
    }
    // sha512_simple generates a random salt automatically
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
