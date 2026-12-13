use crate::model::VmConfig;
use crate::storage::StoragePaths;
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::path::Path;
use std::process::Command;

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
    let status = Command::new(qemu_img)
        .args(["create", "-f", "qcow2", path.to_str().unwrap(), &size_str])
        .status()
        .context("Failed to execute qemu-img create")?;

    if !status.success() {
        anyhow::bail!("qemu-img create failed with exit code: {:?}", status.code());
    }
    Ok(())
}

pub fn get_disk_info(qemu_img: &Path, path: &Path) -> Result<DiskInfo> {
    let output = Command::new(qemu_img)
        .args(["info", "--output=json", path.to_str().unwrap()])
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

    let virtual_size = info["virtual-size"].as_u64().unwrap_or(0);
    let actual_size = info["actual-size"].as_u64().unwrap_or(0);
    let format = info["format"].as_str().unwrap_or("qcow2").to_string();

    let snapshots = info["snapshots"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|s| {
                    let date_sec = s["date-sec"].as_u64()?;
                    let date_nsec = s["date-nsec"].as_u64().unwrap_or(0);
                    let created_at = format!("{}.{:09}", date_sec, date_nsec);
                    Some(SnapshotInfo {
                        id: s["id"].as_str()?.to_string(),
                        name: s["name"].as_str()?.to_string(),
                        created_at,
                        vm_state: if s["vm-state-size"].as_u64().unwrap_or(0) > 0 {
                            "running"
                        } else {
                            "shutdown"
                        }
                        .to_string(),
                        size: s["vm-state-size"].as_u64().unwrap_or(0),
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
    let status = Command::new(qemu_img)
        .args(["resize", path.to_str().unwrap(), &size_str])
        .status()
        .context("Failed to execute qemu-img resize")?;

    if !status.success() {
        anyhow::bail!("qemu-img resize failed with exit code: {:?}", status.code());
    }
    Ok(())
}

pub fn create_snapshot(qemu_img: &Path, path: &Path, snapshot_name: &str) -> Result<()> {
    let status = Command::new(qemu_img)
        .args(["snapshot", "-c", snapshot_name, path.to_str().unwrap()])
        .status()
        .context("Failed to execute qemu-img snapshot create")?;

    if !status.success() {
        anyhow::bail!(
            "qemu-img snapshot create failed with exit code: {:?}",
            status.code()
        );
    }
    Ok(())
}

pub fn list_snapshots(qemu_img: &Path, path: &Path) -> Result<Vec<SnapshotInfo>> {
    let info = get_disk_info(qemu_img, path)?;
    Ok(info.snapshots)
}

pub fn apply_snapshot(qemu_img: &Path, path: &Path, snapshot_name: &str) -> Result<()> {
    let status = Command::new(qemu_img)
        .args(["snapshot", "-a", snapshot_name, path.to_str().unwrap()])
        .status()
        .context("Failed to execute qemu-img snapshot apply")?;

    if !status.success() {
        anyhow::bail!(
            "qemu-img snapshot apply failed with exit code: {:?}",
            status.code()
        );
    }
    Ok(())
}

pub fn delete_snapshot(qemu_img: &Path, path: &Path, snapshot_name: &str) -> Result<()> {
    let status = Command::new(qemu_img)
        .args(["snapshot", "-d", snapshot_name, path.to_str().unwrap()])
        .status()
        .context("Failed to execute qemu-img snapshot delete")?;

    if !status.success() {
        anyhow::bail!(
            "qemu-img snapshot delete failed with exit code: {:?}",
            status.code()
        );
    }
    Ok(())
}

pub fn commit_snapshot(qemu_img: &Path, path: &Path) -> Result<()> {
    let status = Command::new(qemu_img)
        .args(["snapshot", "-c", "auto-commit", path.to_str().unwrap()])
        .status()
        .context("Failed to execute qemu-img snapshot commit")?;

    if !status.success() {
        anyhow::bail!(
            "qemu-img snapshot commit failed with exit code: {:?}",
            status.code()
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
