use crate::hypervisor::get_vm_status;
use crate::model::VmConfig;
use crate::storage::StoragePaths;
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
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

fn path_to_str(path: &Path) -> Result<&str> {
    path.to_str().context("Path contains invalid UTF-8")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiskInfo {
    pub path: String,
    pub format: String,
    pub virtual_size: u64,
    pub actual_size: u64,
    pub snapshots: Vec<SnapshotInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SnapshotInfo {
    pub id: String,
    pub name: String,
    pub created_at: String,
    pub vm_state: String,
    pub size: u64,
}

pub fn create_disk(qemu_img: &Path, path: &Path, size_gb: u64) -> Result<()> {
    let size_str = format!("{}G", size_gb);
    let path_str = path_to_str(path)?;
    let output = new_hidden_command(qemu_img)
        .args(["create", "-f", "qcow2", path_str, &size_str])
        .output()
        .context("Failed to execute qemu-img create")?;

    if !output.status.success() {
        anyhow::bail!(
            "qemu-img create failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(())
}

pub fn get_disk_info(qemu_img: &Path, path: &Path) -> Result<DiskInfo> {
    let path_str = path_to_str(path)?;
    let output = new_hidden_command(qemu_img)
        .args(["info", "-U", "--output=json", path_str])
        .output()
        .context("Failed to execute qemu-img info")?;

    if !output.status.success() {
        anyhow::bail!(
            "qemu-img info failed: {}",
            String::from_utf8_lossy(&output.stderr)
        );
    }

    let info: serde_json::Value =
        serde_json::from_slice(&output.stdout).context("Failed to parse qemu-img info JSON")?;

    let virtual_size = info["virtual-size"]
        .as_u64()
        .context("Missing virtual-size field")?;
    let actual_size = info["actual-size"]
        .as_u64()
        .context("Missing actual-size field")?;
    let format = info["format"].as_str().unwrap_or("qcow2").to_string();

    let snapshots = info["snapshots"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|s| {
                    let date_sec = s["date-sec"].as_u64()?;
                    let date_nsec = s["date-nsec"].as_u64().unwrap_or(0);
                    let created_at = format!("{}.{:09}", date_sec, date_nsec);
                    let id = s["id"].as_str()?.to_string();
                    let name = s["name"].as_str()?.to_string();
                    let vm_state_size = s["vm-state-size"].as_u64().unwrap_or(0);
                    Some(SnapshotInfo {
                        id,
                        name,
                        created_at,
                        vm_state: if vm_state_size > 0 {
                            "running"
                        } else {
                            "shutdown"
                        }
                        .to_string(),
                        size: vm_state_size,
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    Ok(DiskInfo {
        path: path.display().to_string(),
        format,
        virtual_size,
        actual_size,
        snapshots,
    })
}

pub fn resize_disk(qemu_img: &Path, path: &Path, new_size_gb: u64) -> Result<()> {
    let size_str = format!("{}G", new_size_gb);
    let path_str = path_to_str(path)?;
    let output = new_hidden_command(qemu_img)
        .args(["resize", path_str, &size_str])
        .output()
        .context("Failed to execute qemu-img resize")?;

    if !output.status.success() {
        anyhow::bail!(
            "qemu-img resize failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(())
}

/// Safely grow a VM disk image. Strictly rejects shrinking based on both configured
/// size and actual virtual disk size reported by `qemu-img info`.
pub fn resize_disk_grow_only(
    qemu_img: &Path,
    path: &Path,
    current_size_gb: u64,
    new_size_gb: u64,
) -> Result<()> {
    if new_size_gb < current_size_gb {
        anyhow::bail!(
            "Disk shrinking is not allowed ({} GB -> {} GB) to prevent data loss",
            current_size_gb,
            new_size_gb
        );
    }
    if new_size_gb == current_size_gb {
        return Ok(());
    }
    if !path.exists() {
        anyhow::bail!("VM disk image not found: {}", path.display());
    }
    if let Ok(info) = get_disk_info(qemu_img, path) {
        let new_bytes = new_size_gb.saturating_mul(1024 * 1024 * 1024);
        if new_bytes < info.virtual_size {
            anyhow::bail!(
                "Disk shrinking is not allowed (image virtual size {} bytes > requested {} GB) to prevent data loss",
                info.virtual_size,
                new_size_gb
            );
        }
    }
    resize_disk(qemu_img, path, new_size_gb)
}

pub fn validate_snapshot_name(snapshot_name: &str) -> Result<()> {
    if snapshot_name.is_empty() {
        anyhow::bail!("Snapshot name cannot be empty");
    }
    if snapshot_name.len() > 128 {
        anyhow::bail!("Snapshot name too long (max 128 characters)");
    }
    if snapshot_name.starts_with('-') {
        anyhow::bail!("Snapshot name cannot start with '-'");
    }
    if !snapshot_name
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '_' || c == '-')
    {
        anyhow::bail!("Snapshot name contains invalid characters (only [A-Za-z0-9._-] allowed)");
    }
    Ok(())
}

async fn check_vm_not_running(vm: &VmConfig, storage: &StoragePaths) -> Result<()> {
    let status = get_vm_status(vm, storage).await?;
    match status {
        crate::model::VmState::Running | crate::model::VmState::Paused => {
            anyhow::bail!("Cannot perform snapshot operation on running or paused VM");
        }
        _ => Ok(()),
    }
}

pub async fn create_snapshot(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
) -> Result<()> {
    validate_snapshot_name(snapshot_name)?;
    check_vm_not_running(vm, storage).await?;
    let path_str = path_to_str(path)?;
    let output = new_hidden_command(qemu_img)
        .args(["snapshot", "-c", snapshot_name, path_str])
        .output()
        .context("Failed to execute qemu-img snapshot create")?;

    if !output.status.success() {
        anyhow::bail!(
            "qemu-img snapshot create failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(())
}

pub fn list_snapshots(qemu_img: &Path, path: &Path) -> Result<Vec<SnapshotInfo>> {
    let info = get_disk_info(qemu_img, path)?;
    Ok(info.snapshots)
}

pub async fn apply_snapshot(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
) -> Result<()> {
    validate_snapshot_name(snapshot_name)?;
    check_vm_not_running(vm, storage).await?;
    let path_str = path_to_str(path)?;
    let output = new_hidden_command(qemu_img)
        .args(["snapshot", "-a", snapshot_name, path_str])
        .output()
        .context("Failed to execute qemu-img snapshot apply")?;

    if !output.status.success() {
        anyhow::bail!(
            "qemu-img snapshot apply failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(())
}

pub async fn delete_snapshot(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
) -> Result<()> {
    validate_snapshot_name(snapshot_name)?;
    check_vm_not_running(vm, storage).await?;
    let path_str = path_to_str(path)?;
    let output = new_hidden_command(qemu_img)
        .args(["snapshot", "-d", snapshot_name, path_str])
        .output()
        .context("Failed to execute qemu-img snapshot delete")?;

    if !output.status.success() {
        anyhow::bail!(
            "qemu-img snapshot delete failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(())
}

pub fn ensure_disk_exists(vm: &VmConfig, storage: &StoragePaths, qemu_img: &Path) -> Result<()> {
    let disk_path = vm.disk_path(storage);
    if !disk_path.exists() {
        create_disk(qemu_img, &disk_path, vm.disk_size_gb)?;
    }
    Ok(())
}
