use crate::storage::StoragePaths;
use anyhow::{Context, Result};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs;
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use uuid::Uuid;

fn default_true() -> bool {
    true
}

fn default_localhost() -> String {
    "127.0.0.1".to_string()
}

pub fn default_boot_order() -> Vec<BootDevice> {
    vec![BootDevice::Cdrom, BootDevice::Disk]
}

#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize, PartialEq, Eq)]
pub enum NicModel {
    #[default]
    #[serde(rename = "virtio-net-pci")]
    VirtioNet,
    #[serde(rename = "e1000e")]
    E1000e,
    #[serde(rename = "rtl8139")]
    Rtl8139,
}

impl NicModel {
    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "virtio-net-pci" | "virtio-net" | "virtio" => Ok(Self::VirtioNet),
            "e1000e" => Ok(Self::E1000e),
            "rtl8139" => Ok(Self::Rtl8139),
            other => anyhow::bail!(
                "Invalid NIC model '{}'; expected 'virtio-net-pci', 'e1000e', or 'rtl8139'",
                other
            ),
        }
    }

    pub fn qemu_device(self) -> &'static str {
        match self {
            Self::VirtioNet => "virtio-net-pci",
            Self::E1000e => "e1000e",
            Self::Rtl8139 => "rtl8139",
        }
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Hash)]
#[serde(rename_all = "lowercase")]
pub enum PortForwardProtocol {
    Tcp,
    Udp,
}

impl PortForwardProtocol {
    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "tcp" => Ok(Self::Tcp),
            "udp" => Ok(Self::Udp),
            other => anyhow::bail!(
                "Invalid port forwarding protocol '{}'; expected 'tcp' or 'udp'",
                other
            ),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Tcp => "tcp",
            Self::Udp => "udp",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PortForwardRule {
    pub name: String,
    pub protocol: PortForwardProtocol,
    #[serde(default = "default_localhost")]
    pub host_ip: String,
    pub host_port: u16,
    pub guest_port: u16,
}

impl PortForwardRule {
    pub fn validate(&self) -> Result<()> {
        if self.name.is_empty() || self.name.len() > 64 {
            anyhow::bail!("Port forward rule name must be 1..=64 characters");
        }
        if !self
            .name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_' || c == '.')
        {
            anyhow::bail!(
                "Port forward rule name '{}' contains invalid characters (only [A-Za-z0-9._-] allowed)",
                self.name
            );
        }
        if self.host_ip.contains(',') || self.host_ip.contains(char::is_whitespace) {
            anyhow::bail!(
                "Invalid host IP '{}': whitespace and commas are not allowed",
                self.host_ip
            );
        }
        self.host_ip.parse::<Ipv4Addr>().with_context(|| {
            format!(
                "Invalid port forward host IP '{}' (must be a valid IPv4 address such as 127.0.0.1)",
                self.host_ip
            )
        })?;
        if self.host_port == 0 {
            anyhow::bail!("Port forward host_port must be in 1..=65535");
        }
        if self.guest_port == 0 {
            anyhow::bail!("Port forward guest_port must be in 1..=65535");
        }
        Ok(())
    }

    /// Parse CLI spec: `name:proto:host_port:guest_port` (defaults host_ip to 127.0.0.1)
    /// or `name:proto:host_ip:host_port:guest_port`.
    pub fn parse_spec(spec: &str) -> Result<Self> {
        if spec.contains(',') {
            anyhow::bail!(
                "Port forward specification must not contain commas: '{}'",
                spec
            );
        }
        let parts: Vec<&str> = spec.split(':').collect();
        let (name, proto_str, host_ip, host_port_str, guest_port_str) = match parts.as_slice() {
            [name, proto, hp, gp] => (*name, *proto, "127.0.0.1", *hp, *gp),
            [name, proto, hip, hp, gp] => (*name, *proto, *hip, *hp, *gp),
            _ => anyhow::bail!(
                "Invalid port forward spec '{}'; expected name:proto:[host_ip:]host_port:guest_port",
                spec
            ),
        };
        let protocol = PortForwardProtocol::parse(proto_str)?;
        let host_port: u16 = host_port_str
            .parse()
            .with_context(|| format!("Invalid host port '{}'", host_port_str))?;
        let guest_port: u16 = guest_port_str
            .parse()
            .with_context(|| format!("Invalid guest port '{}'", guest_port_str))?;
        let rule = Self {
            name: name.to_string(),
            protocol,
            host_ip: host_ip.to_string(),
            host_port,
            guest_port,
        };
        rule.validate()?;
        Ok(rule)
    }

    pub fn to_qemu_hostfwd(&self) -> String {
        format!(
            "{}:{}:{}-:{}",
            self.protocol.as_str(),
            self.host_ip,
            self.host_port,
            self.guest_port
        )
    }
}

/// Validate and normalize an Ethernet unicast MAC address (`xx:xx:xx:xx:xx:xx`).
/// Rejects malformed strings, commas/whitespace, all-zero, broadcast, and multicast MACs.
pub fn validate_mac_address(mac: &str) -> Result<String> {
    let trimmed = mac.trim();
    if trimmed.contains(',') || trimmed.chars().any(char::is_whitespace) {
        anyhow::bail!(
            "Invalid MAC address '{}': commas and whitespace are not allowed",
            mac
        );
    }
    let parts: Vec<&str> = trimmed.split(':').collect();
    if parts.len() != 6 {
        anyhow::bail!(
            "Invalid MAC address '{}': expected 6 colon-separated hex octets (e.g. 52:54:00:12:34:56)",
            mac
        );
    }
    let mut octets = [0u8; 6];
    for (i, part) in parts.iter().enumerate() {
        if part.len() != 2 || !part.chars().all(|c| c.is_ascii_hexdigit()) {
            anyhow::bail!("Invalid MAC address octet '{}' in '{}'", part, mac);
        }
        octets[i] = u8::from_str_radix(part, 16)
            .with_context(|| format!("Invalid hex octet '{}' in MAC '{}'", part, mac))?;
    }
    if octets == [0, 0, 0, 0, 0, 0] {
        anyhow::bail!("MAC address cannot be all zeros (00:00:00:00:00:00)");
    }
    if octets == [0xff, 0xff, 0xff, 0xff, 0xff, 0xff] {
        anyhow::bail!("MAC address cannot be the broadcast address (ff:ff:ff:ff:ff:ff)");
    }
    if octets[0] & 0x01 != 0 {
        anyhow::bail!(
            "MAC address '{}' has the multicast bit set (first octet must be even/unicast)",
            mac
        );
    }
    Ok(format!(
        "{:02x}:{:02x}:{:02x}:{:02x}:{:02x}:{:02x}",
        octets[0], octets[1], octets[2], octets[3], octets[4], octets[5]
    ))
}

/// Generate a random unicast QEMU-OUI MAC address (`52:54:00:xx:xx:xx`).
pub fn generate_random_mac() -> String {
    let bytes = Uuid::new_v4();
    let b = bytes.as_bytes();
    format!("52:54:00:{:02x}:{:02x}:{:02x}", b[0], b[1], b[2])
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Hash)]
#[serde(rename_all = "lowercase")]
pub enum BootDevice {
    Disk,
    Cdrom,
    Network,
}

impl BootDevice {
    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "disk" | "hd" | "hdd" => Ok(Self::Disk),
            "cdrom" | "cd" | "iso" => Ok(Self::Cdrom),
            "network" | "net" | "pxe" => Ok(Self::Network),
            other => anyhow::bail!(
                "Invalid boot device '{}'; expected 'disk', 'cdrom', or 'network'",
                other
            ),
        }
    }

    pub fn parse_list(csv: &str) -> Result<Vec<Self>> {
        let mut order = Vec::new();
        let mut seen = HashSet::new();
        for part in csv.split(',') {
            let trimmed = part.trim();
            if trimmed.is_empty() {
                continue;
            }
            let dev = Self::parse(trimmed)?;
            if !seen.insert(dev) {
                anyhow::bail!("Duplicate boot device in boot order: {:?}", dev);
            }
            order.push(dev);
        }
        if order.is_empty() {
            anyhow::bail!("Boot order must specify at least one device (disk, cdrom, network)");
        }
        Ok(order)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
pub enum NetworkMode {
    #[serde(rename = "isolated")]
    Isolated,
    #[serde(rename = "user-nat")]
    UserNat,
}

impl NetworkMode {
    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_lowercase().as_str() {
            "isolated" => Ok(Self::Isolated),
            "user-nat" => Ok(Self::UserNat),
            other => anyhow::bail!(
                "Invalid network mode '{}'; expected 'user-nat' or 'isolated'",
                other
            ),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum FirmwareType {
    BIOS,
    UEFI,
}

impl FirmwareType {
    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_lowercase().as_str() {
            "bios" => Ok(Self::BIOS),
            "uefi" => Ok(Self::UEFI),
            other => anyhow::bail!(
                "Invalid firmware type '{}'; expected 'uefi' or 'bios'",
                other
            ),
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct VmUpdateSpec {
    pub name: Option<String>,
    pub os_profile: Option<String>,
    pub vcpus: Option<u32>,
    pub memory_mb: Option<u64>,
    pub disk_size_gb: Option<u64>,
    pub firmware: Option<FirmwareType>,
    pub network_mode: Option<NetworkMode>,
    pub nic_model: Option<NicModel>,
    /// `None` = unchanged, `Some(None)` = clear MAC, `Some(Some(mac))` = set MAC
    pub mac_address: Option<Option<String>>,
    pub add_port_forwards: Vec<PortForwardRule>,
    pub remove_port_forwards: Vec<String>,
    pub clear_port_forwards: bool,
    pub boot_order: Option<Vec<BootDevice>>,
    pub link_up: Option<bool>,
    pub iso_path: Option<PathBuf>,
    pub eject_iso: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum OsType {
    Linux,
    Windows,
    Bsd,
    Other,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct IdentityProfile {
    pub username: String,
    pub password_hash: String,
    pub hostname: String,
    pub authorized_keys: Vec<String>,
    #[serde(default)]
    pub passwordless_sudo: bool,
}

impl Default for IdentityProfile {
    fn default() -> Self {
        Self {
            username: "user".to_string(),
            password_hash: String::new(),
            hostname: "librevm".to_string(),
            authorized_keys: Vec::new(),
            passwordless_sudo: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VmConfig {
    pub id: String,
    pub name: String,
    pub os_type: OsType,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub os_profile: Option<String>,
    pub vcpus: u32,
    pub memory_mb: u64,
    pub disk_size_gb: u64,
    pub network_mode: NetworkMode,
    #[serde(default)]
    pub nic_model: NicModel,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mac_address: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub port_forwards: Vec<PortForwardRule>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub backing_vm_id: Option<String>,
    pub firmware: FirmwareType,
    #[serde(default = "default_boot_order")]
    pub boot_order: Vec<BootDevice>,
    #[serde(default = "default_true")]
    pub link_up: bool,
    pub iso_path: Option<PathBuf>,
    pub identity: IdentityProfile,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    pub last_state: Option<VmState>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum VmState {
    Stopped,
    Running,
    Paused,
    Error,
    Unknown,
}

impl Default for VmConfig {
    fn default() -> Self {
        let now = Utc::now();
        Self {
            id: Uuid::new_v4().to_string(),
            name: "New VM".to_string(),
            os_type: OsType::Linux,
            os_profile: None,
            vcpus: 2,
            memory_mb: 2048,
            disk_size_gb: 20,
            network_mode: NetworkMode::UserNat,
            nic_model: NicModel::VirtioNet,
            mac_address: None,
            port_forwards: Vec::new(),
            backing_vm_id: None,
            firmware: FirmwareType::UEFI,
            boot_order: default_boot_order(),
            link_up: true,
            iso_path: None,
            identity: IdentityProfile::default(),
            created_at: now,
            updated_at: now,
            last_state: Some(VmState::Stopped),
        }
    }
}

impl VmConfig {
    pub fn new(name: String) -> Self {
        let now = Utc::now();
        Self {
            id: Uuid::new_v4().to_string(),
            name,
            os_type: OsType::Linux,
            os_profile: None,
            vcpus: 2,
            memory_mb: 2048,
            disk_size_gb: 20,
            network_mode: NetworkMode::UserNat,
            nic_model: NicModel::VirtioNet,
            mac_address: None,
            port_forwards: Vec::new(),
            backing_vm_id: None,
            firmware: FirmwareType::UEFI,
            boot_order: default_boot_order(),
            link_up: true,
            iso_path: None,
            identity: IdentityProfile::default(),
            created_at: now,
            updated_at: now,
            last_state: Some(VmState::Stopped),
        }
    }

    pub fn validate(&self) -> Result<()> {
        if self.name.trim().is_empty() {
            anyhow::bail!("VM name cannot be empty");
        }
        if self.vcpus == 0 || self.vcpus > 256 {
            anyhow::bail!("vCPUs must be between 1 and 256");
        }
        if self.memory_mb < 256 || self.memory_mb > 1048576 {
            anyhow::bail!("Memory must be between 256 MB and 1048576 MB");
        }
        if self.disk_size_gb == 0 || self.disk_size_gb > 1048576 {
            anyhow::bail!("Disk size must be between 1 GB and 1048576 GB");
        }
        if self.identity.username.trim().is_empty() {
            anyhow::bail!("Identity username cannot be empty");
        }
        if self.identity.hostname.trim().is_empty() {
            anyhow::bail!("Identity hostname cannot be empty");
        }
        let mut seen_boot = HashSet::new();
        for dev in &self.boot_order {
            if !seen_boot.insert(*dev) {
                anyhow::bail!("Duplicate boot device in boot_order: {:?}", dev);
            }
        }
        if let Some(mac) = &self.mac_address {
            validate_mac_address(mac)?;
        }
        if self.network_mode == NetworkMode::Isolated && !self.port_forwards.is_empty() {
            anyhow::bail!(
                "Port forwarding rules are only supported in 'user-nat' network mode (not 'isolated')"
            );
        }
        let mut seen_rule_names = HashSet::new();
        let mut seen_bindings: Vec<(PortForwardProtocol, String, u16)> = Vec::new();
        for rule in &self.port_forwards {
            rule.validate()?;
            if !seen_rule_names.insert(rule.name.clone()) {
                anyhow::bail!("Duplicate port forward rule name: '{}'", rule.name);
            }
            for (proto, existing_ip, existing_port) in &seen_bindings {
                if *proto == rule.protocol
                    && *existing_port == rule.host_port
                    && (existing_ip == &rule.host_ip
                        || existing_ip == "0.0.0.0"
                        || rule.host_ip == "0.0.0.0")
                {
                    anyhow::bail!(
                        "Conflicting port forward binding: {} {}:{} conflicts with existing {}:{}",
                        rule.protocol.as_str(),
                        rule.host_ip,
                        rule.host_port,
                        existing_ip,
                        existing_port
                    );
                }
            }
            seen_bindings.push((rule.protocol, rule.host_ip.clone(), rule.host_port));
        }
        Ok(())
    }

    pub fn validate_iso(&self) -> Result<()> {
        if let Some(iso) = &self.iso_path {
            if !iso.exists() {
                anyhow::bail!("ISO file does not exist: {}", iso.display());
            }
            if !iso.is_file() {
                anyhow::bail!("ISO path is not a file: {}", iso.display());
            }
        }
        Ok(())
    }

    /// Return a validated updated copy of this VM config without persisting it.
    /// Strictly rejects disk shrinking to prevent data loss.
    pub fn with_update(&self, spec: &VmUpdateSpec) -> Result<Self> {
        if spec.iso_path.is_some() && spec.eject_iso {
            anyhow::bail!("Cannot specify both --iso and --eject-iso");
        }

        let mut updated = self.clone();
        if let Some(name) = &spec.name {
            updated.name = name.clone();
        }
        if let Some(profile) = &spec.os_profile {
            let trimmed = profile.trim();
            updated.os_profile = if trimmed.is_empty() {
                None
            } else {
                Some(trimmed.to_string())
            };
        }
        if let Some(vcpus) = spec.vcpus {
            updated.vcpus = vcpus;
        }
        if let Some(memory_mb) = spec.memory_mb {
            updated.memory_mb = memory_mb;
        }
        if let Some(new_disk_gb) = spec.disk_size_gb {
            if new_disk_gb < self.disk_size_gb {
                anyhow::bail!(
                    "Disk shrinking is not allowed ({} GB -> {} GB) to prevent data loss",
                    self.disk_size_gb,
                    new_disk_gb
                );
            }
            updated.disk_size_gb = new_disk_gb;
        }
        if let Some(firmware) = &spec.firmware {
            updated.firmware = firmware.clone();
        }
        if let Some(network_mode) = &spec.network_mode {
            updated.network_mode = network_mode.clone();
        }
        if let Some(nic_model) = spec.nic_model {
            updated.nic_model = nic_model;
        }
        if let Some(mac_opt) = &spec.mac_address {
            updated.mac_address = match mac_opt {
                Some(raw) => Some(validate_mac_address(raw)?),
                None => None,
            };
        }
        if spec.clear_port_forwards {
            updated.port_forwards.clear();
        }
        if !spec.remove_port_forwards.is_empty() {
            updated
                .port_forwards
                .retain(|r| !spec.remove_port_forwards.contains(&r.name));
        }
        for rule in &spec.add_port_forwards {
            rule.validate()?;
            updated.port_forwards.push(rule.clone());
        }
        if let Some(boot_order) = &spec.boot_order {
            if boot_order.is_empty() {
                anyhow::bail!("Boot order must specify at least one device (disk, cdrom, network)");
            }
            updated.boot_order = boot_order.clone();
        }
        if let Some(link_up) = spec.link_up {
            updated.link_up = link_up;
        }
        if spec.eject_iso {
            updated.iso_path = None;
        } else if let Some(iso) = &spec.iso_path {
            updated.iso_path = Some(iso.clone());
        }

        updated.validate()?;
        if spec.iso_path.is_some() {
            updated.validate_iso()?;
        }
        updated.updated_at = Utc::now();
        Ok(updated)
    }

    pub fn save(&self, storage: &StoragePaths) -> Result<()> {
        self.validate()?;
        let vm_dir = storage.vm_dir(&self.id)?;
        let config_path = vm_dir.join("vm.toml");
        let content = toml::to_string_pretty(self).context("Failed to serialize VM config")?;
        crate::storage::atomic_write(&config_path, content.as_bytes())?;
        Ok(())
    }

    pub fn load(storage: &StoragePaths, vm_id: &str) -> Result<Self> {
        StoragePaths::validate_vm_id(vm_id)?;
        let vm_dir = storage.vm_dir(vm_id)?;
        let config_path = vm_dir.join("vm.toml");
        if !config_path.exists() {
            anyhow::bail!("VM config not found: {}", config_path.display());
        }
        let content = fs::read_to_string(&config_path).context("Failed to read VM config")?;
        let mut config: Self = toml::from_str(&content).context("Failed to parse VM config")?;
        config.id = vm_id.to_string();
        Ok(config)
    }

    /// Resolve a CLI `--id` selector to a concrete VM ID:
    /// 1. Reject empty values or path traversal characters (`..`, `/`, `\`).
    /// 2. Prefer an exact existing VM ID match (`<vms_dir>/<id>/vm.toml`).
    /// 3. Otherwise search for a unique exact VM name match; reject ambiguous duplicates.
    pub fn resolve_vm_id(storage: &StoragePaths, id_or_name: &str) -> Result<String> {
        let trimmed = id_or_name.trim();
        if trimmed.is_empty() {
            anyhow::bail!("VM ID or name cannot be empty");
        }
        if trimmed.contains("..") || trimmed.contains('/') || trimmed.contains('\\') {
            anyhow::bail!("VM ID contains invalid path traversal characters");
        }

        if StoragePaths::validate_vm_id(trimmed).is_ok() {
            let direct_cfg = storage.vms_dir.join(trimmed).join("vm.toml");
            if direct_cfg.is_file() {
                return Ok(trimmed.to_string());
            }
        }

        let vms = Self::list_all(storage)?;
        let matches: Vec<&VmConfig> = vms.iter().filter(|vm| vm.name == trimmed).collect();
        match matches.len() {
            1 => Ok(matches[0].id.clone()),
            n if n > 1 => {
                let ids: Vec<&str> = matches.iter().map(|vm| vm.id.as_str()).collect();
                anyhow::bail!(
                    "Ambiguous VM name '{}': matches {} VMs ({}). Specify the VM ID instead.",
                    trimmed,
                    n,
                    ids.join(", ")
                );
            }
            _ => {
                anyhow::bail!("VM not found by ID or name: {}", trimmed);
            }
        }
    }

    pub fn list_all(storage: &StoragePaths) -> Result<Vec<Self>> {
        let mut vms = Vec::new();
        if !storage.vms_dir.exists() {
            return Ok(vms);
        }
        for entry in fs::read_dir(&storage.vms_dir)? {
            let entry = entry?;
            if entry.file_type()?.is_dir() {
                let vm_id = entry.file_name().to_string_lossy().to_string();
                if let Ok(config) = Self::load(storage, &vm_id) {
                    vms.push(config);
                }
            }
        }
        vms.sort_by(|a, b| a.name.cmp(&b.name));
        Ok(vms)
    }

    pub fn delete(storage: &StoragePaths, vm_id: &str) -> Result<()> {
        StoragePaths::validate_vm_id(vm_id)?;
        let vm_dir = storage.vms_dir.join(vm_id);
        if vm_dir.exists() {
            fs::remove_dir_all(&vm_dir).context("Failed to remove VM directory")?;
        }
        Ok(())
    }

    /// Return all VMs that reference `vm_id` as their linked-clone backing VM.
    pub fn dependent_linked_clones(storage: &StoragePaths, vm_id: &str) -> Result<Vec<Self>> {
        let all = Self::list_all(storage)?;
        Ok(all
            .into_iter()
            .filter(|vm| vm.id != vm_id && vm.backing_vm_id.as_deref() == Some(vm_id))
            .collect())
    }

    pub fn disk_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("disk.qcow2")
    }

    pub fn seed_iso_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("seed.iso")
    }

    pub fn qmp_socket_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("qmp.sock")
    }

    pub fn qmp_tcp_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("qmp.json")
    }

    pub fn pid_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("qemu.pid")
    }

    pub fn display_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("display.json")
    }

    pub fn snapshots_dir(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("snapshots")
    }

    pub fn snapshots_meta_path(&self, storage: &StoragePaths) -> PathBuf {
        storage.vms_dir.join(&self.id).join("snapshots.json")
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SnapshotNode {
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent: Option<String>,
    #[serde(default)]
    pub description: String,
    pub created_at: String,
    pub firmware: FirmwareType,
    pub vcpus: u32,
    pub memory_mb: u64,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct SnapshotTreeMetadata {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub current_snapshot: Option<String>,
    #[serde(default)]
    pub nodes: Vec<SnapshotNode>,
}

impl SnapshotTreeMetadata {
    pub fn load(path: &Path) -> Self {
        fs::read_to_string(path)
            .ok()
            .and_then(|s| serde_json::from_str::<Self>(&s).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, path: &Path) -> Result<()> {
        let bytes =
            serde_json::to_vec_pretty(self).context("Failed to serialize snapshots.json")?;
        crate::storage::atomic_write(path, &bytes).context("Failed to write snapshots.json")
    }

    pub fn record_create(&mut self, vm: &VmConfig, name: &str, description: &str) {
        let valid_parent = self
            .current_snapshot
            .as_ref()
            .filter(|p| p.as_str() != name && self.nodes.iter().any(|n| &n.name == *p))
            .cloned();
        self.nodes.retain(|n| n.name != name);
        self.nodes.push(SnapshotNode {
            name: name.to_string(),
            parent: valid_parent,
            description: description.trim().to_string(),
            created_at: Utc::now().to_rfc3339(),
            firmware: vm.firmware.clone(),
            vcpus: vm.vcpus,
            memory_mb: vm.memory_mb,
        });
        self.current_snapshot = Some(name.to_string());
    }

    pub fn record_apply(&mut self, name: &str) {
        self.current_snapshot = Some(name.to_string());
    }

    pub fn record_delete(&mut self, name: &str) {
        let deleted_parent = self
            .nodes
            .iter()
            .find(|n| n.name == name)
            .and_then(|n| n.parent.clone());
        for node in &mut self.nodes {
            if node.parent.as_deref() == Some(name) {
                node.parent = deleted_parent.clone();
            }
        }
        self.nodes.retain(|n| n.name != name);
        if self.current_snapshot.as_deref() == Some(name) {
            self.current_snapshot = deleted_parent;
        }
    }

    pub fn edit_description(&mut self, name: &str, description: &str) -> Result<()> {
        let node = self
            .nodes
            .iter_mut()
            .find(|n| n.name == name)
            .with_context(|| format!("Snapshot '{}' not found", name))?;
        node.description = description.trim().to_string();
        Ok(())
    }

    /// Reconcile `snapshots.json` against the authoritative list from `qemu-img info`:
    /// - Purge orphan metadata entries no longer present on disk (re-parenting surviving children).
    /// - Register external snapshots created outside LibreVM as root nodes (`parent: None`).
    /// - Clear `current_snapshot` if it no longer exists on disk.
    ///
    /// Returns `true` if metadata was modified.
    pub fn reconcile_with_disk(
        &mut self,
        vm: &VmConfig,
        disk_snapshots: &[(String, String)],
    ) -> bool {
        let mut changed = false;
        let live_names: HashSet<&str> = disk_snapshots.iter().map(|(n, _)| n.as_str()).collect();

        // Purge orphans while re-parenting surviving children
        let orphan_names: Vec<String> = self
            .nodes
            .iter()
            .filter(|n| !live_names.contains(n.name.as_str()))
            .map(|n| n.name.clone())
            .collect();
        for orphan in orphan_names {
            self.record_delete(&orphan);
            changed = true;
        }

        // Fix dangling parent pointers (e.g. from hand-edited JSON)
        let remaining_names: HashSet<String> = self.nodes.iter().map(|n| n.name.clone()).collect();
        for node in &mut self.nodes {
            if let Some(ref parent) = node.parent {
                if !remaining_names.contains(parent) || parent == &node.name {
                    node.parent = None;
                    changed = true;
                }
            }
        }

        // Register external disk snapshots not tracked in metadata as root nodes
        for (snap_name, snap_created) in disk_snapshots {
            if !self.nodes.iter().any(|n| &n.name == snap_name) {
                self.nodes.push(SnapshotNode {
                    name: snap_name.clone(),
                    parent: None,
                    description: String::new(),
                    created_at: snap_created.clone(),
                    firmware: vm.firmware.clone(),
                    vcpus: vm.vcpus,
                    memory_mb: vm.memory_mb,
                });
                changed = true;
            }
        }

        if let Some(ref cur) = self.current_snapshot {
            if !live_names.contains(cur.as_str()) {
                self.current_snapshot = None;
                changed = true;
            }
        }

        changed
    }
}
