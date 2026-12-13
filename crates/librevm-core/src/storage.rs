use anyhow::{Context, Result};
use dirs;
#[cfg(unix)]
use nix::fcntl::{flock, FlockArg};
#[cfg(unix)]
use nix::sys::stat::Mode;
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
#[cfg(unix)]
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};

#[allow(dead_code)]
const LIBREVM_DIR_MODE: u32 = 0o700;

#[derive(Debug, Clone)]
pub struct StoragePaths {
    pub data_dir: PathBuf,
    pub config_dir: PathBuf,
    pub vms_dir: PathBuf,
}

impl StoragePaths {
    pub fn new() -> Result<Self> {
        let data_dir = dirs::data_local_dir()
            .context("Cannot determine local data directory")?
            .join("librevm");

        let config_dir = dirs::config_dir()
            .context("Cannot determine config directory")?
            .join("librevm");

        let vms_dir = data_dir.join("vms");

        Ok(Self {
            data_dir,
            config_dir,
            vms_dir,
        })
    }

    pub fn ensure_dirs(&self) -> Result<()> {
        Self::create_secure_dir(&self.data_dir)?;
        Self::create_secure_dir(&self.config_dir)?;
        Self::create_secure_dir(&self.vms_dir)?;
        Ok(())
    }

    pub fn create_secure_dir(path: &Path) -> Result<()> {
        Self::validate_no_symlinks(path)?;

        if path.exists() {
            #[cfg(unix)]
            {
                let metadata = fs::metadata(path).context("Failed to read directory metadata")?;
                let mode = Mode::from_bits_truncate(metadata.permissions().mode());
                if mode.bits() & 0o777 != LIBREVM_DIR_MODE {
                    fs::set_permissions(path, fs::Permissions::from_mode(LIBREVM_DIR_MODE))
                        .context("Failed to set directory permissions")?;
                }
            }
            #[cfg(not(unix))]
            {
                let _ = fs::metadata(path).context("Failed to read directory metadata")?;
            }
            return Ok(());
        }

        fs::create_dir_all(path).context("Failed to create directory")?;
        #[cfg(unix)]
        {
            fs::set_permissions(path, fs::Permissions::from_mode(LIBREVM_DIR_MODE))
                .context("Failed to set directory permissions")?;
        }

        Ok(())
    }

    pub fn validate_no_symlinks(path: &Path) -> Result<()> {
        let mut current = path;
        while let Some(parent) = current.parent() {
            if current.exists() {
                let metadata =
                    fs::symlink_metadata(current).context("Failed to read symlink metadata")?;
                if metadata.file_type().is_symlink() {
                    anyhow::bail!("Path contains symlink: {}", current.display());
                }
            }
            current = parent;
        }
        Ok(())
    }

    pub fn vm_dir(&self, vm_id: &str) -> Result<PathBuf> {
        Self::validate_vm_id(vm_id)?;
        let vm_path = self.vms_dir.join(vm_id);
        Self::create_secure_dir(&vm_path)?;
        Self::validate_no_symlinks(&vm_path)?;
        Ok(vm_path)
    }

    pub fn validate_vm_id(vm_id: &str) -> Result<()> {
        if vm_id.is_empty() {
            anyhow::bail!("VM ID cannot be empty");
        }
        if vm_id.contains("..") || vm_id.contains('/') || vm_id.contains('\\') {
            anyhow::bail!("VM ID contains invalid path traversal characters");
        }
        if vm_id.len() > 255 {
            anyhow::bail!("VM ID too long (max 255 characters)");
        }
        if !vm_id
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
        {
            anyhow::bail!(
                "VM ID contains invalid characters (only alphanumeric, '-', '_' allowed)"
            );
        }
        Ok(())
    }

    pub fn resolve_safe_path(&self, base: &Path, relative: &str) -> Result<PathBuf> {
        let base_canonical = fs::canonicalize(base).context("Failed to canonicalize base path")?;
        let target = base_canonical.join(relative);
        let target_canonical =
            fs::canonicalize(&target).context("Failed to canonicalize target path")?;

        if !target_canonical.starts_with(&base_canonical) {
            anyhow::bail!("Path traversal attempt detected");
        }

        let metadata = fs::symlink_metadata(&target_canonical)
            .context("Failed to read target symlink metadata")?;
        if metadata.file_type().is_symlink() {
            anyhow::bail!("Target is a symlink");
        }

        Ok(target_canonical)
    }
}

impl Default for StoragePaths {
    fn default() -> Self {
        Self::new().expect("Failed to create storage paths")
    }
}

/// VM-level lock to prevent concurrent operations on the same VM.
/// Uses flock(2) on a lock file in the VM directory (Unix only).
#[cfg(unix)]
pub struct VmLock {
    lock_file: fs::File,
}

#[cfg(unix)]
impl VmLock {
    /// Acquire an exclusive lock for the given VM ID.
    /// Returns the lock guard which releases the lock when dropped.
    pub fn acquire(storage: &StoragePaths, vm_id: &str) -> Result<Self> {
        let vm_dir = storage.vm_dir(vm_id)?;
        let lock_path = vm_dir.join(".lock");

        // Create lock file if it doesn't exist
        let lock_file = fs::OpenOptions::new()
            .create(true)
            .write(true)
            .open(&lock_path)
            .context("Failed to open lock file")?;

        // Acquire exclusive lock (non-blocking)
        flock(lock_file.as_raw_fd(), FlockArg::LockExclusiveNonblock)
            .context("Failed to acquire VM lock - another operation may be in progress")?;

        Ok(Self { lock_file })
    }
}

#[cfg(unix)]
impl Drop for VmLock {
    fn drop(&mut self) {
        let _ = flock(self.lock_file.as_raw_fd(), FlockArg::Unlock);
    }
}

/// Stub implementation for non-Unix platforms
#[cfg(not(unix))]
pub struct VmLock;

#[cfg(not(unix))]
impl VmLock {
    pub fn acquire(_storage: &StoragePaths, _vm_id: &str) -> Result<Self> {
        Ok(Self)
    }
}

pub fn check_path_safety(path: &Path, base: &Path) -> Result<()> {
    let base_canonical = fs::canonicalize(base).context("Failed to canonicalize base")?;
    let path_canonical = fs::canonicalize(path).context("Failed to canonicalize path")?;

    if !path_canonical.starts_with(&base_canonical) {
        anyhow::bail!("Path escapes base directory");
    }

    let metadata = fs::symlink_metadata(&path_canonical).context("Failed to read metadata")?;
    if metadata.file_type().is_symlink() {
        anyhow::bail!("Path is a symlink");
    }

    Ok(())
}

pub fn set_secure_permissions(_path: &Path, _mode: u32) -> Result<()> {
    #[cfg(target_family = "unix")]
    {
        fs::set_permissions(_path, fs::Permissions::from_mode(_mode))
            .context("Failed to set permissions")
    }
    #[cfg(not(target_family = "unix"))]
    {
        Ok(())
    }
}

/// Atomically write a file with symlink protection.
/// Creates a temporary file with unique name in the same directory, writes content, then renames.
pub fn atomic_write(path: &Path, content: &[u8]) -> Result<()> {
    use std::time::{SystemTime, UNIX_EPOCH};

    // Validate parent directory has no symlinks
    if let Some(parent) = path.parent() {
        StoragePaths::validate_no_symlinks(parent)?;
    }

    // Create temp file with unique name in same directory for atomic rename
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let temp_path = path.with_extension(format!("tmp.{}", timestamp));

    // Write to temp file
    fs::write(&temp_path, content).context("Failed to write temporary file")?;
    #[cfg(unix)]
    {
        fs::set_permissions(&temp_path, fs::Permissions::from_mode(0o600))
            .context("Failed to set temp file permissions")?;
    }

    // Atomically rename temp to target (overwrites on Unix)
    fs::rename(&temp_path, path).context("Failed to rename temp file to target")?;

    // Verify the result is not a symlink
    let metadata = fs::symlink_metadata(path).context("Failed to read target metadata")?;
    if metadata.file_type().is_symlink() {
        let _ = fs::remove_file(path);
        anyhow::bail!("Target path is a symlink after write");
    }

    Ok(())
}
