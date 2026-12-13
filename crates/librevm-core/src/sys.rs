use crate::model::FirmwareType;
use anyhow::{Context, Result};
#[cfg(target_family = "unix")]
use nix::sys::stat::{self, SFlag};
#[cfg(target_family = "unix")]
use nix::unistd::access;
use std::fs;
#[cfg(target_family = "unix")]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use sysinfo::{CpuRefreshKind, MemoryRefreshKind, RefreshKind, System};

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct HostInfo {
    pub cpu_cores: usize,
    pub total_memory_mb: u64,
    pub available_memory_mb: u64,
    pub kvm_available: bool,
    pub kvm_accessible: bool,
    pub qemu_binary: Option<PathBuf>,
    pub qemu_img_binary: Option<PathBuf>,
    pub ovmf_code_paths: Vec<PathBuf>,
    pub ovmf_vars_paths: Vec<PathBuf>,
}

impl HostInfo {
    pub fn detect() -> Result<Self> {
        let mut sys = System::new_with_specifics(
            RefreshKind::new()
                .with_cpu(CpuRefreshKind::everything())
                .with_memory(MemoryRefreshKind::everything()),
        );
        sys.refresh_cpu_all();
        sys.refresh_memory();

        let cpu_cores = sys.cpus().len();
        let total_memory_mb = sys.total_memory() / (1024 * 1024);
        let available_memory_mb = sys.available_memory() / (1024 * 1024);

        let kvm_available = Path::new("/dev/kvm").exists();
        let kvm_accessible = {
            #[cfg(target_family = "unix")]
            {
                kvm_available
                    && access(
                        Path::new("/dev/kvm"),
                        nix::unistd::AccessFlags::R_OK | nix::unistd::AccessFlags::W_OK,
                    )
                    .is_ok()
            }
            #[cfg(not(target_family = "unix"))]
            {
                false
            }
        };

        let qemu_binary = Self::find_binary("qemu-system-x86_64");
        let qemu_img_binary = Self::find_binary("qemu-img");

        let (ovmf_code_paths, ovmf_vars_paths) = Self::find_ovmf_paths();

        Ok(Self {
            cpu_cores,
            total_memory_mb,
            available_memory_mb,
            kvm_available,
            kvm_accessible,
            qemu_binary,
            qemu_img_binary,
            ovmf_code_paths,
            ovmf_vars_paths,
        })
    }

    fn find_binary(name: &str) -> Option<PathBuf> {
        which::which(name).ok()
    }

    fn find_ovmf_paths() -> (Vec<PathBuf>, Vec<PathBuf>) {
        let mut code_paths = Vec::new();
        let mut vars_paths = Vec::new();

        let search_dirs = [
            "/usr/share/OVMF",
            "/usr/share/edk2",
            "/usr/share/edk2/ovmf",
            "/usr/lib/edk2",
            "/usr/lib/edk2/ovmf",
            "/usr/share/qemu",
            "/usr/share/qemu/firmware",
        ];

        fn search_dir_recursive(
            dir: &Path,
            code_paths: &mut Vec<PathBuf>,
            vars_paths: &mut Vec<PathBuf>,
        ) {
            if !dir.exists() || !dir.is_dir() {
                return;
            }
            if let Ok(entries) = fs::read_dir(dir) {
                for entry in entries.flatten() {
                    let file_name = entry.file_name().to_string_lossy().to_lowercase();
                    let full_path = entry.path();
                    if full_path.is_dir() {
                        search_dir_recursive(&full_path, code_paths, vars_paths);
                    } else if file_name.ends_with(".fd") {
                        if file_name.contains("code") {
                            code_paths.push(full_path);
                        } else if file_name.contains("vars") {
                            vars_paths.push(full_path);
                        }
                    }
                }
            }
        }

        for dir in search_dirs {
            search_dir_recursive(Path::new(dir), &mut code_paths, &mut vars_paths);
        }

        (code_paths, vars_paths)
    }

    pub fn validate_firmware(&self, firmware: FirmwareType) -> Result<PathBuf> {
        match firmware {
            FirmwareType::UEFI => self.ovmf_code_paths.first().cloned().context(
                "UEFI firmware (OVMF_CODE.fd) not found. Install 'ovmf' or 'edk2-ovmf' package.",
            ),
            FirmwareType::BIOS => self
                .ovmf_code_paths
                .first()
                .cloned()
                .or_else(|| self.ovmf_vars_paths.first().cloned())
                .context("BIOS firmware not found. Install 'ovmf' or 'edk2-ovmf' package."),
        }
    }
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct QemuVersion {
    pub version: String,
    pub major: u32,
    pub minor: u32,
    pub patch: u32,
}

impl QemuVersion {
    pub fn detect(qemu_binary: &Path) -> Result<Self> {
        let output = Command::new(qemu_binary)
            .arg("--version")
            .output()
            .context("Failed to execute qemu-system-x86_64 --version")?;

        let version_str = String::from_utf8_lossy(&output.stdout);
        let version_line = version_str.lines().next().unwrap_or("");

        let version = version_line
            .split_whitespace()
            .nth(3)
            .or_else(|| version_line.split_whitespace().nth(2))
            .unwrap_or("unknown")
            .to_string();

        let (major, minor, patch) = Self::parse_version(&version);

        Ok(Self {
            version,
            major,
            minor,
            patch,
        })
    }

    fn parse_version(version: &str) -> (u32, u32, u32) {
        let parts: Vec<&str> = version.split('.').collect();
        let major = parts.first().and_then(|s| s.parse().ok()).unwrap_or(0);
        let minor = parts.get(1).and_then(|s| s.parse().ok()).unwrap_or(0);
        let patch = parts.get(2).and_then(|s| s.parse().ok()).unwrap_or(0);
        (major, minor, patch)
    }

    pub fn supports_feature(&self, feature: &str) -> bool {
        match feature {
            "virtiofs" => self.major > 5 || (self.major == 5 && self.minor >= 2),
            "iommu" => self.major >= 4,
            "sandbox" => self.major >= 6,
            _ => true,
        }
    }
}

pub fn get_kvm_info() -> Result<KvmInfo> {
    let _path = Path::new("/dev/kvm");
    #[cfg(target_family = "unix")]
    {
        let metadata = fs::metadata(_path).context("Cannot stat /dev/kvm")?;
        let mode = stat::Mode::from_bits_truncate(metadata.permissions().mode());
        let is_char_device = SFlag::from_bits_truncate(mode.bits()).contains(SFlag::S_IFCHR);

        Ok(KvmInfo {
            exists: true,
            is_char_device,
            readable: access(_path, nix::unistd::AccessFlags::R_OK).is_ok(),
            writable: access(_path, nix::unistd::AccessFlags::W_OK).is_ok(),
            mode: format!("{:o}", mode.bits() & 0o777),
        })
    }
    #[cfg(not(target_family = "unix"))]
    {
        Ok(KvmInfo {
            exists: false,
            is_char_device: false,
            readable: false,
            writable: false,
            mode: "0".to_string(),
        })
    }
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct KvmInfo {
    pub exists: bool,
    pub is_char_device: bool,
    pub readable: bool,
    pub writable: bool,
    pub mode: String,
}
