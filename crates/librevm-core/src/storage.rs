use anyhow::{Context, Result};
#[cfg(unix)]
use nix::fcntl::{Flock, FlockArg};
#[cfg(unix)]
use nix::sys::stat::Mode;
use std::fs;
use std::io::Write;
#[cfg(unix)]
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};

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
        let data_dir = match std::env::var_os("LIBREVM_DATA_DIR") {
            Some(dir) if !dir.is_empty() => PathBuf::from(dir),
            _ => dirs::data_local_dir()
                .context("Cannot determine local data directory")?
                .join("librevm"),
        };

        let config_dir = match std::env::var_os("LIBREVM_CONFIG_DIR") {
            Some(dir) if !dir.is_empty() => PathBuf::from(dir),
            _ => dirs::config_dir()
                .context("Cannot determine config directory")?
                .join("librevm"),
        };

        let vms_dir = data_dir.join("vms");

        Ok(Self {
            data_dir,
            config_dir,
            vms_dir,
        })
    }

    pub fn locks_dir(&self) -> PathBuf {
        self.data_dir.join("locks")
    }

    pub fn ensure_dirs(&self) -> Result<()> {
        Self::create_secure_dir_under(&self.data_dir, &self.data_dir)?;
        Self::create_secure_dir_under(&self.config_dir, &self.config_dir)?;
        let vms_root = if self.vms_dir.starts_with(&self.data_dir) {
            &self.data_dir
        } else {
            &self.vms_dir
        };
        Self::create_secure_dir_under(&self.vms_dir, vms_root)?;
        Self::create_secure_dir_under(&self.locks_dir(), &self.data_dir)?;
        Ok(())
    }

    pub fn create_secure_dir(path: &Path) -> Result<()> {
        Self::validate_no_symlinks(path)?;
        Self::ensure_dir_with_mode(path)
    }

    pub fn create_secure_dir_under(path: &Path, root: &Path) -> Result<()> {
        Self::validate_no_symlinks_under(path, root)?;
        Self::ensure_dir_with_mode(path)
    }

    fn ensure_dir_with_mode(path: &Path) -> Result<()> {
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

    /// Validate that no path component within `root` (from `root` down to `path`) is a symlink.
    /// Does not inspect system ancestors above `root` (e.g. `/home -> /var/home`).
    pub fn validate_no_symlinks_under(path: &Path, root: &Path) -> Result<()> {
        let rel = path.strip_prefix(root).with_context(|| {
            format!(
                "Path {} is not under root {}",
                path.display(),
                root.display()
            )
        })?;

        let mut current = root.to_path_buf();
        if let Ok(metadata) = fs::symlink_metadata(&current) {
            if metadata.file_type().is_symlink() {
                anyhow::bail!("Path contains symlink: {}", current.display());
            }
        }

        for component in rel.components() {
            match component {
                Component::ParentDir => {
                    anyhow::bail!(
                        "Path contains parent directory traversal: {}",
                        path.display()
                    );
                }
                Component::CurDir => continue,
                Component::Normal(segment) => {
                    current.push(segment);
                    if let Ok(metadata) = fs::symlink_metadata(&current) {
                        if metadata.file_type().is_symlink() {
                            anyhow::bail!("Path contains symlink: {}", current.display());
                        }
                    }
                }
                Component::RootDir | Component::Prefix(_) => {
                    anyhow::bail!("Unexpected absolute component in path: {}", path.display());
                }
            }
        }

        Ok(())
    }

    pub fn validate_no_symlinks(path: &Path) -> Result<()> {
        let mut current = path;
        while let Some(parent) = current.parent() {
            if let Ok(metadata) = fs::symlink_metadata(current) {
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
        let root = if self.vms_dir.starts_with(&self.data_dir) {
            &self.data_dir
        } else {
            &self.vms_dir
        };
        Self::create_secure_dir_under(&vm_path, root)?;
        Self::validate_no_symlinks_under(&vm_path, root)?;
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
        let rel_path = Path::new(relative);
        if rel_path.is_absolute() {
            anyhow::bail!("Relative path cannot be absolute: {}", relative);
        }

        let target = base.join(rel_path);
        // Validate symlink components BEFORE canonicalize()
        Self::validate_no_symlinks_under(&target, base)?;

        let base_canonical = fs::canonicalize(base).context("Failed to canonicalize base path")?;
        let target_canonical =
            fs::canonicalize(&target).context("Failed to canonicalize target path")?;

        if !target_canonical.starts_with(&base_canonical) {
            anyhow::bail!("Path traversal attempt detected");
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
/// Uses flock(2) on a centralized lock file under `<data_dir>/locks/<vm_id>.lock` (Unix only).
#[cfg(unix)]
pub struct VmLock {
    _lock: Flock<fs::File>,
}

#[cfg(unix)]
impl VmLock {
    /// Acquire an exclusive lock for the given VM ID.
    /// Returns the lock guard which releases the lock when dropped.
    pub fn acquire(storage: &StoragePaths, vm_id: &str) -> Result<Self> {
        StoragePaths::validate_vm_id(vm_id)?;
        let locks_dir = storage.locks_dir();
        StoragePaths::create_secure_dir_under(&locks_dir, &storage.data_dir)?;
        let lock_path = locks_dir.join(format!("{}.lock", vm_id));
        StoragePaths::validate_no_symlinks_under(&lock_path, &storage.data_dir)?;

        let lock_file = fs::OpenOptions::new()
            .create(true)
            .write(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(&lock_path)
            .context("Failed to open lock file")?;

        // Acquire exclusive lock (non-blocking); Flock automatically unlocks on drop
        let lock =
            Flock::lock(lock_file, FlockArg::LockExclusiveNonblock).map_err(|(_, err)| {
                anyhow::anyhow!(
                    "Failed to acquire VM lock - another operation may be in progress: {}",
                    err
                )
            })?;

        Ok(Self { _lock: lock })
    }
}

/// Windows VM-level lock using Win32 `LockFileEx` (`LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY`).
/// Automatically released by the OS when the guard is dropped or the owning process exits/crashes.
#[cfg(windows)]
pub struct VmLock {
    _file: fs::File,
}

#[cfg(windows)]
impl VmLock {
    pub fn acquire(storage: &StoragePaths, vm_id: &str) -> Result<Self> {
        use std::os::windows::io::AsRawHandle;

        const LOCKFILE_FAIL_IMMEDIATELY: u32 = 0x0000_0001;
        const LOCKFILE_EXCLUSIVE_LOCK: u32 = 0x0000_0002;

        #[repr(C)]
        struct Overlapped {
            internal: usize,
            internal_high: usize,
            offset: u32,
            offset_high: u32,
            event: *mut core::ffi::c_void,
        }

        #[link(name = "kernel32")]
        extern "system" {
            fn LockFileEx(
                file: *mut core::ffi::c_void,
                flags: u32,
                reserved: u32,
                bytes_low: u32,
                bytes_high: u32,
                overlapped: *mut Overlapped,
            ) -> i32;
        }

        StoragePaths::validate_vm_id(vm_id)?;
        let locks_dir = storage.locks_dir();
        StoragePaths::create_secure_dir_under(&locks_dir, &storage.data_dir)?;
        let lock_path = locks_dir.join(format!("{}.lock", vm_id));
        StoragePaths::validate_no_symlinks_under(&lock_path, &storage.data_dir)?;

        let lock_file = fs::OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .open(&lock_path)
            .context("Failed to open Windows lock file")?;

        let mut overlapped = Overlapped {
            internal: 0,
            internal_high: 0,
            offset: 0,
            offset_high: 0,
            event: std::ptr::null_mut(),
        };

        // SAFETY: `lock_file` provides a valid OS file handle and `overlapped` is valid for the call.
        let ok = unsafe {
            LockFileEx(
                lock_file.as_raw_handle(),
                LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY,
                0,
                u32::MAX,
                u32::MAX,
                &mut overlapped,
            )
        };
        if ok == 0 {
            let err = std::io::Error::last_os_error();
            anyhow::bail!(
                "Failed to acquire VM lock - another operation may be in progress: {}",
                err
            );
        }

        Ok(Self { _file: lock_file })
    }
}

/// Fallback implementation for other non-Unix, non-Windows platforms
#[cfg(not(any(unix, windows)))]
pub struct VmLock;

#[cfg(not(any(unix, windows)))]
impl VmLock {
    pub fn acquire(_storage: &StoragePaths, vm_id: &str) -> Result<Self> {
        StoragePaths::validate_vm_id(vm_id)?;
        Ok(Self)
    }
}

pub fn check_path_safety(path: &Path, base: &Path) -> Result<()> {
    // Check symlink components BEFORE canonicalize()
    if let Ok(metadata) = fs::symlink_metadata(path) {
        if metadata.file_type().is_symlink() {
            anyhow::bail!("Path is a symlink: {}", path.display());
        }
    }
    if path.starts_with(base) {
        StoragePaths::validate_no_symlinks_under(path, base)?;
    }

    let base_canonical = fs::canonicalize(base).context("Failed to canonicalize base")?;
    if path.starts_with(&base_canonical) {
        StoragePaths::validate_no_symlinks_under(path, &base_canonical)?;
    }

    let path_canonical = fs::canonicalize(path).context("Failed to canonicalize path")?;

    if !path_canonical.starts_with(&base_canonical) {
        anyhow::bail!("Path escapes base directory");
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

/// Atomically write a file with symlink protection and 0600 permissions from creation.
/// Creates a temporary file with unique name in the same directory, writes content, syncs, then renames.
pub fn atomic_write(path: &Path, content: &[u8]) -> Result<()> {
    let parent = path
        .parent()
        .context("Target path has no parent directory")?;

    // Check immediate parent and target (if present) for symlinks without breaking on system ancestor symlinks
    if let Ok(meta) = fs::symlink_metadata(parent) {
        if meta.file_type().is_symlink() {
            anyhow::bail!("Parent directory is a symlink: {}", parent.display());
        }
    }
    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() {
            anyhow::bail!("Target path is a symlink: {}", path.display());
        }
    }

    let file_name = path.file_name().and_then(|n| n.to_str()).unwrap_or("file");
    let temp_path = parent.join(format!(".{}.tmp.{}", file_name, uuid::Uuid::new_v4()));

    let write_result = (|| -> Result<()> {
        let mut opts = fs::OpenOptions::new();
        opts.write(true).create_new(true);
        #[cfg(unix)]
        {
            opts.mode(0o600).custom_flags(libc::O_NOFOLLOW);
        }

        let mut file = opts
            .open(&temp_path)
            .context("Failed to create temporary file securely")?;
        file.write_all(content)
            .context("Failed to write temporary file")?;
        file.sync_all().context("Failed to sync temporary file")?;
        Ok(())
    })();

    if let Err(e) = write_result {
        let _ = fs::remove_file(&temp_path);
        return Err(e);
    }

    if let Err(e) = fs::rename(&temp_path, path) {
        let _ = fs::remove_file(&temp_path);
        return Err(e).context("Failed to rename temp file to target");
    }

    Ok(())
}
