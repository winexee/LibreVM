use crate::hypervisor::get_vm_status;
use crate::model::{FirmwareType, SnapshotTreeMetadata, VmConfig};
use crate::storage::{set_secure_permissions, StoragePaths};
use crate::sys::detect_storage_free_bytes;
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::fs;
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use uuid::Uuid;

const ALLOWED_IMPORT_FORMATS: &[&str] = &["vdi", "vmdk", "vhdx", "raw", "qcow2"];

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
    pub virtual_size_bytes: u64,
    pub actual_size_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub backing_filename: Option<String>,
    pub snapshots: Vec<SnapshotInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiskCheckResult {
    pub path: String,
    pub format: String,
    pub clean: bool,
    pub corruptions: u64,
    pub leaks: u64,
    pub check_errors: u64,
    pub corruptions_fixed: u64,
    pub leaks_fixed: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repair_mode: Option<String>,
    pub raw_output: serde_json::Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SnapshotInfo {
    pub id: String,
    pub name: String,
    pub created_at: String,
    pub vm_state: String,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SnapshotTreeEntry {
    pub id: String,
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent: Option<String>,
    pub description: String,
    pub created_at: String,
    pub vm_state: String,
    pub size: u64,
    pub firmware: FirmwareType,
    pub vcpus: u32,
    pub memory_mb: u64,
    pub is_current: bool,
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
    let backing_filename = info
        .get("backing-filename")
        .and_then(|v| v.as_str())
        .map(str::to_string);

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
        virtual_size_bytes: virtual_size,
        actual_size_bytes: actual_size,
        backing_filename,
        snapshots,
    })
}

fn strip_windows_verbatim_prefix(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let s = path.to_string_lossy();
        if let Some(stripped) = s.strip_prefix(r"\\?\") {
            return PathBuf::from(stripped);
        }
    }
    path.to_path_buf()
}

fn temp_qcow2_path(dst: &Path) -> Result<PathBuf> {
    let parent = dst
        .parent()
        .context("Destination disk path has no parent")?;
    let fname = dst
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("disk.qcow2");
    Ok(parent.join(format!(".{}.tmp.{}.qcow2", fname, Uuid::new_v4())))
}

/// Validate a source disk image file before cloning or importing:
/// rejects nonexistent paths, symlinks, directories, and 0-byte empty files.
pub fn validate_import_source(src: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(src)
        .with_context(|| format!("Source disk image not found: {}", src.display()))?;
    if meta.file_type().is_symlink() {
        anyhow::bail!(
            "Source disk image cannot be a symlink for security reasons: {}",
            src.display()
        );
    }
    if !meta.is_file() {
        anyhow::bail!("Source disk path is not a regular file: {}", src.display());
    }
    if meta.len() == 0 {
        anyhow::bail!("Source disk image is empty (0 bytes): {}", src.display());
    }
    Ok(())
}

/// Create an independent full qcow2 clone using `qemu-img convert -O qcow2` with free-space check
/// and atomic temp-file rename.
pub fn clone_disk_full(qemu_img: &Path, src: &Path, dst: &Path) -> Result<()> {
    validate_import_source(src)?;
    let info = get_disk_info(qemu_img, src)?;

    if let Some(parent) = dst.parent() {
        if let Some(free_bytes) = detect_storage_free_bytes(parent) {
            if info.actual_size_bytes > free_bytes {
                anyhow::bail!(
                    "Insufficient free disk space for full clone: need ~{} bytes, available {} bytes",
                    info.actual_size_bytes,
                    free_bytes
                );
            }
        }
    }

    let tmp = temp_qcow2_path(dst)?;
    let src_str = path_to_str(src)?;
    let tmp_str = path_to_str(&tmp)?;
    let output = new_hidden_command(qemu_img)
        .args(["convert", "-O", "qcow2", src_str, tmp_str])
        .output()
        .context("Failed to execute qemu-img convert for full clone")?;

    if !output.status.success() {
        let _ = fs::remove_file(&tmp);
        anyhow::bail!(
            "qemu-img convert (full clone) failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }

    let _ = set_secure_permissions(&tmp, 0o600);
    if let Err(e) = fs::rename(&tmp, dst) {
        let _ = fs::remove_file(&tmp);
        return Err(e).context("Failed to finalize cloned disk image");
    }
    Ok(())
}

/// Create a linked qcow2 clone backed by the canonicalized source qcow2 disk.
pub fn clone_disk_linked(qemu_img: &Path, src: &Path, dst: &Path) -> Result<()> {
    validate_import_source(src)?;
    let info = get_disk_info(qemu_img, src)?;
    if !info.format.eq_ignore_ascii_case("qcow2") {
        anyhow::bail!(
            "Linked clones require a qcow2 source disk (found '{}')",
            info.format
        );
    }

    let canonical = strip_windows_verbatim_prefix(
        &fs::canonicalize(src).context("Failed to canonicalize backing disk path")?,
    );
    let tmp = temp_qcow2_path(dst)?;
    let backing_str = path_to_str(&canonical)?;
    let tmp_str = path_to_str(&tmp)?;

    let output = new_hidden_command(qemu_img)
        .args([
            "create",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            "-b",
            backing_str,
            tmp_str,
        ])
        .output()
        .context("Failed to execute qemu-img create for linked clone")?;

    if !output.status.success() {
        let _ = fs::remove_file(&tmp);
        anyhow::bail!(
            "qemu-img create (linked clone) failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }

    let _ = set_secure_permissions(&tmp, 0o600);
    if let Err(e) = fs::rename(&tmp, dst) {
        let _ = fs::remove_file(&tmp);
        return Err(e).context("Failed to finalize linked clone disk image");
    }
    Ok(())
}

/// Validate and import an external disk image (`vdi`, `vmdk`, `vhdx`, `raw`, `qcow2`) into a
/// managed `qcow2` disk atomically. Returns the imported virtual disk size in GB (rounded up, min 1).
pub fn import_disk(qemu_img: &Path, src: &Path, dst: &Path) -> Result<u64> {
    validate_import_source(src)?;
    let info = get_disk_info(qemu_img, src)?;
    let fmt = info.format.to_ascii_lowercase();
    if !ALLOWED_IMPORT_FORMATS.contains(&fmt.as_str()) {
        anyhow::bail!(
            "Unsupported disk import format '{}'; allowed formats: {}",
            info.format,
            ALLOWED_IMPORT_FORMATS.join(", ")
        );
    }

    if let Some(parent) = dst.parent() {
        if let Some(free_bytes) = detect_storage_free_bytes(parent) {
            if info.actual_size_bytes > free_bytes {
                anyhow::bail!(
                    "Insufficient free disk space to import disk: need ~{} bytes, available {} bytes",
                    info.actual_size_bytes,
                    free_bytes
                );
            }
        }
    }

    let tmp = temp_qcow2_path(dst)?;
    let src_str = path_to_str(src)?;
    let tmp_str = path_to_str(&tmp)?;
    let output = new_hidden_command(qemu_img)
        .args(["convert", "-f", &fmt, "-O", "qcow2", src_str, tmp_str])
        .output()
        .context("Failed to execute qemu-img convert for disk import")?;

    if !output.status.success() {
        let _ = fs::remove_file(&tmp);
        anyhow::bail!(
            "qemu-img convert (import) failed with exit code {:?}: {}",
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }

    let _ = set_secure_permissions(&tmp, 0o600);
    if let Err(e) = fs::rename(&tmp, dst) {
        let _ = fs::remove_file(&tmp);
        return Err(e).context("Failed to finalize imported disk image");
    }

    let gb = info.virtual_size_bytes.div_ceil(1024 * 1024 * 1024).max(1);
    Ok(gb)
}

/// Run `qemu-img check --output=json` on a VM disk image.
/// Read-only by default; `repair` only permits `"leaks"` or `"all"`.
pub fn check_disk(qemu_img: &Path, path: &Path, repair: Option<&str>) -> Result<DiskCheckResult> {
    if !path.is_file() {
        anyhow::bail!("VM disk image not found: {}", path.display());
    }
    let validated_repair = match repair.map(str::trim) {
        None | Some("") => None,
        Some("leaks") => Some("leaks"),
        Some("all") => Some("all"),
        Some(other) => anyhow::bail!("Invalid repair mode '{}'; expected 'leaks' or 'all'", other),
    };

    let path_str = path_to_str(path)?;
    let mut cmd = new_hidden_command(qemu_img);
    cmd.args(["check", "--output=json"]);
    if let Some(mode) = validated_repair {
        cmd.args(["-r", mode]);
    }
    cmd.arg(path_str);

    let output = cmd.output().context("Failed to execute qemu-img check")?;
    let exit_code = output.status.code().unwrap_or(1);
    // qemu-img check exit codes: 0=clean, 2=corruptions found, 3=leaks found
    if exit_code != 0 && exit_code != 2 && exit_code != 3 {
        anyhow::bail!(
            "qemu-img check failed with exit code {}: {}",
            exit_code,
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }

    let raw: serde_json::Value = serde_json::from_slice(&output.stdout).with_context(|| {
        format!(
            "Failed to parse qemu-img check JSON (stderr: {})",
            String::from_utf8_lossy(&output.stderr).trim()
        )
    })?;

    let format = raw["format"].as_str().unwrap_or("qcow2").to_string();
    let corruptions = raw["corruptions"].as_u64().unwrap_or(0);
    let leaks = raw["leaks"].as_u64().unwrap_or(0);
    let check_errors = raw["check-errors"].as_u64().unwrap_or(0);
    let corruptions_fixed = raw["corruptions-fixed"].as_u64().unwrap_or(0);
    let leaks_fixed = raw["leaks-fixed"].as_u64().unwrap_or(0);
    let clean = corruptions == 0 && leaks == 0 && check_errors == 0 && exit_code == 0;

    Ok(DiskCheckResult {
        path: path.display().to_string(),
        format,
        clean,
        corruptions,
        leaks,
        check_errors,
        corruptions_fixed,
        leaks_fixed,
        repair_mode: validated_repair.map(str::to_string),
        raw_output: raw,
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

/// Create a qcow2 snapshot and record its branching tree metadata in `<vm_dir>/snapshots.json`.
pub async fn create_snapshot_with_description(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
    description: &str,
) -> Result<()> {
    create_snapshot(vm, storage, qemu_img, path, snapshot_name).await?;
    let meta_path = vm.snapshots_meta_path(storage);
    let mut meta = SnapshotTreeMetadata::load(&meta_path);
    meta.record_create(vm, snapshot_name, description);
    meta.save(&meta_path)?;
    Ok(())
}

/// Reconcile `<vm_dir>/snapshots.json` with `qemu-img info` and return the merged snapshot tree.
pub fn list_snapshot_tree(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
) -> Result<(Option<String>, Vec<SnapshotTreeEntry>)> {
    let disk_snaps = list_snapshots(qemu_img, path)?;
    let meta_path = vm.snapshots_meta_path(storage);
    let mut meta = SnapshotTreeMetadata::load(&meta_path);
    let disk_pairs: Vec<(String, String)> = disk_snaps
        .iter()
        .map(|s| (s.name.clone(), s.created_at.clone()))
        .collect();
    if meta.reconcile_with_disk(vm, &disk_pairs) && (meta_path.exists() || !meta.nodes.is_empty()) {
        let _ = meta.save(&meta_path);
    }

    let current = meta.current_snapshot.clone();
    let entries = disk_snaps
        .into_iter()
        .map(|ds| {
            let node = meta.nodes.iter().find(|n| n.name == ds.name);
            let is_current = current.as_deref() == Some(ds.name.as_str());
            SnapshotTreeEntry {
                id: ds.id,
                name: ds.name,
                parent: node.and_then(|n| n.parent.clone()),
                description: node.map(|n| n.description.clone()).unwrap_or_default(),
                created_at: node
                    .map(|n| n.created_at.clone())
                    .filter(|s| !s.is_empty())
                    .unwrap_or(ds.created_at),
                vm_state: ds.vm_state,
                size: ds.size,
                firmware: node
                    .map(|n| n.firmware.clone())
                    .unwrap_or_else(|| vm.firmware.clone()),
                vcpus: node.map(|n| n.vcpus).unwrap_or(vm.vcpus),
                memory_mb: node.map(|n| n.memory_mb).unwrap_or(vm.memory_mb),
                is_current,
            }
        })
        .collect();

    Ok((current, entries))
}

/// Apply a qcow2 snapshot and update `current_snapshot` in `<vm_dir>/snapshots.json`.
pub async fn apply_snapshot_with_tree(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
) -> Result<()> {
    apply_snapshot(vm, storage, qemu_img, path, snapshot_name).await?;
    let meta_path = vm.snapshots_meta_path(storage);
    let mut meta = SnapshotTreeMetadata::load(&meta_path);
    let disk_snaps = list_snapshots(qemu_img, path)?;
    let disk_pairs: Vec<(String, String)> = disk_snaps
        .iter()
        .map(|s| (s.name.clone(), s.created_at.clone()))
        .collect();
    meta.reconcile_with_disk(vm, &disk_pairs);
    meta.record_apply(snapshot_name);
    meta.save(&meta_path)?;
    Ok(())
}

/// Delete a qcow2 snapshot, re-parenting any child nodes in `<vm_dir>/snapshots.json`.
pub async fn delete_snapshot_with_tree(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
) -> Result<()> {
    delete_snapshot(vm, storage, qemu_img, path, snapshot_name).await?;
    let meta_path = vm.snapshots_meta_path(storage);
    if meta_path.exists() {
        let mut meta = SnapshotTreeMetadata::load(&meta_path);
        meta.record_delete(snapshot_name);
        meta.save(&meta_path)?;
    }
    Ok(())
}

/// Edit the description/notes of an existing snapshot in `<vm_dir>/snapshots.json` atomically.
pub fn edit_snapshot_description(
    vm: &VmConfig,
    storage: &StoragePaths,
    qemu_img: &Path,
    path: &Path,
    snapshot_name: &str,
    description: &str,
) -> Result<()> {
    validate_snapshot_name(snapshot_name)?;
    let disk_snaps = list_snapshots(qemu_img, path)?;
    if !disk_snaps.iter().any(|s| s.name == snapshot_name) {
        anyhow::bail!("Snapshot '{}' does not exist on disk", snapshot_name);
    }
    let meta_path = vm.snapshots_meta_path(storage);
    let mut meta = SnapshotTreeMetadata::load(&meta_path);
    let disk_pairs: Vec<(String, String)> = disk_snaps
        .iter()
        .map(|s| (s.name.clone(), s.created_at.clone()))
        .collect();
    meta.reconcile_with_disk(vm, &disk_pairs);
    meta.edit_description(snapshot_name, description)?;
    meta.save(&meta_path)?;
    Ok(())
}
