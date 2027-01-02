import ctypes
import getpass
import inspect
import ipaddress
import json
import locale
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import gi
gi.require_version('GLib', '2.0')
from gi.repository import GLib


class VmStatus(Enum):
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"
    UNKNOWN = "unknown"


class NetworkMode(Enum):
    ISOLATED = "isolated"
    USER_NAT = "user-nat"


class FirmwareType(Enum):
    BIOS = "bios"
    UEFI = "uefi"


class OsType(Enum):
    LINUX = "linux"
    WINDOWS = "windows"
    BSD = "bsd"
    OTHER = "other"


class NicModel(Enum):
    VIRTIO_NET = "virtio-net-pci"
    E1000E = "e1000e"
    RTL8139 = "rtl8139"


@dataclass
class PortForwardRule:
    name: str
    protocol: str = "tcp"
    host_ip: str = "127.0.0.1"
    host_port: int = 2222
    guest_port: int = 22

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "protocol": self.protocol.lower(),
            "host_ip": self.host_ip,
            "host_port": int(self.host_port),
            "guest_port": int(self.guest_port),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PortForwardRule":
        return cls(
            name=str(data.get("name", "")).strip(),
            protocol=str(data.get("protocol", "tcp")).strip().lower(),
            host_ip=str(data.get("host_ip", "127.0.0.1")).strip() or "127.0.0.1",
            host_port=int(data.get("host_port", 0)),
            guest_port=int(data.get("guest_port", 0)),
        )

    def to_cli_spec(self) -> str:
        return f"{self.name}:{self.protocol.lower()}:{self.host_ip}:{int(self.host_port)}:{int(self.guest_port)}"


def validate_mac_address(mac: str) -> Optional[str]:
    """Return normalized lowercase unicast MAC or None if invalid."""
    cleaned = (mac or "").strip()
    if not cleaned or "," in cleaned or any(ch.isspace() for ch in cleaned):
        return None
    parts = cleaned.split(":")
    if len(parts) != 6:
        return None
    octets: List[int] = []
    for p in parts:
        if len(p) != 2 or not all(c in "0123456789abcdefABCDEF" for c in p):
            return None
        octets.append(int(p, 16))
    if octets == [0, 0, 0, 0, 0, 0] or octets == [255, 255, 255, 255, 255, 255]:
        return None
    if octets[0] & 0x01:
        return None
    return ":".join(f"{o:02x}" for o in octets)


def generate_random_mac() -> str:
    """Generate a random unicast QEMU OUI MAC address (52:54:00:xx:xx:xx)."""
    return f"52:54:00:{secrets.randbelow(256):02x}:{secrets.randbelow(256):02x}:{secrets.randbelow(256):02x}"


def validate_port_forward_rule(rule: PortForwardRule) -> Optional[str]:
    """Validate a PortForwardRule and return an error message or None if valid."""
    name = (rule.name or "").strip()
    if not name or len(name) > 64 or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        return "Rule name must be 1-64 characters using only letters, digits, '.', '_', or '-'."
    proto = (rule.protocol or "").strip().lower()
    if proto not in ("tcp", "udp"):
        return "Protocol must be 'tcp' or 'udp'."
    host_ip = (rule.host_ip or "").strip()
    if "," in host_ip or any(ch.isspace() for ch in host_ip):
        return "Host IP must be a valid IPv4 address."
    try:
        ipaddress.IPv4Address(host_ip)
    except ValueError:
        return f"Invalid IPv4 address: {host_ip}"
    if not (1 <= int(rule.host_port) <= 65535):
        return "Host port must be between 1 and 65535."
    if not (1 <= int(rule.guest_port) <= 65535):
        return "Guest port must be between 1 and 65535."
    return None


@dataclass
class IdentityProfile:
    username: str = "user"
    password: str = ""
    hostname: str = "librevm"
    authorized_keys: List[str] = field(default_factory=list)
    passwordless_sudo: bool = False


@dataclass
class VmConfig:
    id: str
    name: str
    os_type: OsType = OsType.LINUX
    os_profile: Optional[str] = None
    vcpus: int = 2
    memory_mb: int = 2048
    disk_size_gb: int = 20
    network_mode: NetworkMode = NetworkMode.USER_NAT
    nic_model: NicModel = NicModel.VIRTIO_NET
    mac_address: Optional[str] = None
    port_forwards: List[PortForwardRule] = field(default_factory=list)
    backing_vm_id: Optional[str] = None
    firmware: FirmwareType = FirmwareType.UEFI
    boot_order: List[str] = field(default_factory=lambda: ["cdrom", "disk"])
    link_up: bool = True
    iso_path: Optional[str] = None
    identity: IdentityProfile = field(default_factory=IdentityProfile)
    status: VmStatus = VmStatus.STOPPED
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "os_type": self.os_type.value,
            "os_profile": self.os_profile,
            "vcpus": self.vcpus,
            "memory_mb": self.memory_mb,
            "disk_size_gb": self.disk_size_gb,
            "network_mode": self.network_mode.value,
            "nic_model": self.nic_model.value,
            "mac_address": self.mac_address,
            "port_forwards": [r.to_dict() for r in self.port_forwards],
            "backing_vm_id": self.backing_vm_id,
            "firmware": self.firmware.value,
            "boot_order": list(self.boot_order),
            "link_up": bool(self.link_up),
            "iso_path": self.iso_path,
            "identity": {
                "username": self.identity.username,
                "password": self.identity.password,
                "hostname": self.identity.hostname,
                "authorized_keys": self.identity.authorized_keys,
                "passwordless_sudo": self.identity.passwordless_sudo,
            },
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VmConfig":
        identity_data = data.get("identity") or {}
        raw_profile = data.get("os_profile")
        os_profile = str(raw_profile).strip() if isinstance(raw_profile, str) and raw_profile.strip() else None
        raw_nic = str(data.get("nic_model", "virtio-net-pci")).strip().lower()
        try:
            nic_model = NicModel(raw_nic)
        except ValueError:
            nic_model = NicModel.VIRTIO_NET
        raw_mac = data.get("mac_address")
        mac_address = str(raw_mac).strip() if isinstance(raw_mac, str) and raw_mac.strip() else None
        raw_pfs = data.get("port_forwards") or []
        port_forwards = [
            PortForwardRule.from_dict(item)
            for item in raw_pfs
            if isinstance(item, dict)
        ]
        raw_backing = data.get("backing_vm_id")
        backing_vm_id = (
            str(raw_backing).strip()
            if isinstance(raw_backing, str) and raw_backing.strip()
            else None
        )
        raw_boot = data.get("boot_order")
        if isinstance(raw_boot, list) and raw_boot:
            boot_order = [str(b).strip().lower() for b in raw_boot if str(b).strip()]
        else:
            boot_order = ["cdrom", "disk"]
        link_up = bool(data.get("link_up", True))
        return cls(
            id=data["id"],
            name=data["name"],
            os_type=OsType(data.get("os_type", "linux")),
            os_profile=os_profile,
            vcpus=data.get("vcpus", 2),
            memory_mb=data.get("memory_mb", 2048),
            disk_size_gb=data.get("disk_size_gb", 20),
            network_mode=NetworkMode(data.get("network_mode", "user-nat")),
            nic_model=nic_model,
            mac_address=mac_address,
            port_forwards=port_forwards,
            backing_vm_id=backing_vm_id,
            firmware=FirmwareType(data.get("firmware", "uefi")),
            boot_order=boot_order,
            link_up=link_up,
            iso_path=data.get("iso_path"),
            identity=IdentityProfile(
                username=identity_data.get("username", "user"),
                password=identity_data.get("password", ""),
                hostname=identity_data.get("hostname", "librevm"),
                authorized_keys=identity_data.get("authorized_keys", []),
                passwordless_sudo=bool(identity_data.get("passwordless_sudo", False)),
            ),
            status=VmStatus(data.get("status", "stopped")),
            created_at=data.get("created_at", ""),
            updated_at=data.get("updated_at", ""),
        )


@dataclass
class HostInfo:
    cpu_cores: int = 0
    total_memory_mb: int = 0
    available_memory_mb: int = 0
    storage_free_bytes: Optional[int] = None
    storage_free_gb: Optional[float] = None
    kvm_available: bool = False
    kvm_accessible: bool = False
    qemu_binary: Optional[str] = None
    qemu_img_binary: Optional[str] = None
    qemu_version: str = ""
    ovmf_code_paths: List[str] = field(default_factory=list)
    ovmf_vars_paths: List[str] = field(default_factory=list)


@dataclass
class TaskRecord:
    id: str
    task: str
    target: str
    initiator: str
    started_at: str
    result: str = "Running"
    completed_at: str = "—"
    status: str = "running"


SUPPORTED_LANGUAGES = ("en", "tr")
SUPPORTED_THEMES = ("system", "light", "dark")


def normalize_language_code(raw: Optional[str]) -> Optional[str]:
    """Normalize a locale or language string (e.g. 'Turkish_Türkiye', 'tr_TR', 'en_US') to 'tr' or 'en'."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    if not cleaned or cleaned in ("c", "posix", "c.utf-8", "c.utf8"):
        return None
    # Strip encoding and modifier suffixes like '.utf-8' or '@euro'
    base = cleaned.split(".", 1)[0].split("@", 1)[0]
    if base in ("tr", "tur", "turkish", "türkçe") or base.startswith(("tr_", "tr-", "turkish_", "turkish-")):
        return "tr"
    if base in ("en", "eng", "english") or base.startswith(("en_", "en-", "english_", "english-")):
        return "en"
    return None


def normalize_theme(raw: Optional[str]) -> str:
    """Normalize a theme preference to 'system', 'light', or 'dark'."""
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in SUPPORTED_THEMES:
            return cleaned

    return "system"


def get_settings_path() -> Path:
    """Return the cross-platform path for persisted LibreVM GUI settings."""
    env_override = os.environ.get("LIBREVM_SETTINGS_PATH")
    if env_override:
        return Path(env_override)
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / "LibreVM" / "settings.json"
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "librevm" / "settings.json"


def get_default_vms_dir() -> Path:
    """Return the default VM storage directory matching librevm-core StoragePaths."""
    env_data = os.environ.get("LIBREVM_DATA_DIR")
    if env_data:
        return Path(env_data) / "vms"
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata) if local_appdata else (Path.home() / "AppData" / "Local")
        return base / "librevm" / "vms"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "librevm" / "vms"


SIDEBAR_DEFAULT_WIDTH = 240
SIDEBAR_MIN_WIDTH = 180
SIDEBAR_MAX_WIDTH = 420


def normalize_sidebar_width(raw: Any) -> int:
    """Normalize and clamp persisted sidebar width to [180, 420] px (default 240)."""
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return SIDEBAR_DEFAULT_WIDTH
    return max(SIDEBAR_MIN_WIDTH, min(SIDEBAR_MAX_WIDTH, val))


def load_settings(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load persisted user settings (language, theme, and sidebar_width) safely with defaults."""
    target = Path(path) if path is not None else get_settings_path()
    defaults: Dict[str, Any] = {
        "language": None,
        "theme": "system",
        "sidebar_width": SIDEBAR_DEFAULT_WIDTH,
    }
    try:
        if not target.is_file():
            return defaults
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return defaults
        return {
            "language": normalize_language_code(raw.get("language")),
            "theme": normalize_theme(raw.get("theme")),
            "sidebar_width": normalize_sidebar_width(raw.get("sidebar_width")),
        }
    except (OSError, ValueError, TypeError):
        return defaults


def save_settings(settings: Dict[str, Any], path: Optional[Path] = None) -> bool:
    """Persist user settings atomically to settings.json."""
    target = Path(path) if path is not None else get_settings_path()
    payload: Dict[str, Any] = {
        "language": normalize_language_code(settings.get("language")),
        "theme": normalize_theme(settings.get("theme")),
        "sidebar_width": normalize_sidebar_width(settings.get("sidebar_width")),
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp_path, target)
        return True
    except OSError as e:
        print(f"Failed to save settings to {target}: {e}")
        return False


def detect_system_language() -> str:
    """Detect the system UI language ('tr' or 'en') across Linux and Windows."""
    for env_key in ("LIBREVM_LANG", "LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        raw = os.environ.get(env_key)
        if not raw:
            continue
        candidates = raw.split(":") if env_key == "LANGUAGE" else [raw]
        for candidate in candidates:
            norm = normalize_language_code(candidate)
            if norm is not None:
                return norm

    try:
        loc_name = locale.getlocale()[0]
        norm = normalize_language_code(loc_name)
        if norm is not None:
            return norm
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            # Primary language ID 0x1F is LANG_TURKISH
            if (int(lang_id) & 0x3FF) == 0x1F:
                return "tr"
        except Exception:
            pass

    return "en"


def resolve_startup_language(settings_path: Optional[Path] = None) -> str:
    """Resolve the startup UI language: saved user preference first, then system locale."""
    saved = load_settings(settings_path).get("language")
    if saved in SUPPORTED_LANGUAGES:
        return saved
    return detect_system_language()


def get_host_user() -> str:
    """Return the current local username safely across platforms."""
    try:
        user = getpass.getuser()
        if user:
            return user
    except Exception:
        pass
    return os.environ.get("USER") or os.environ.get("USERNAME") or "user"


def get_hostname() -> str:
    """Return the local hostname safely across platforms."""
    try:
        host = socket.gethostname()
        if host:
            return host
    except Exception:
        pass
    return "localhost"


def get_host_label() -> str:
    """Return user@hostname label for the top header bar."""
    return f"{get_host_user()}@{get_hostname()}"


def get_host_uptime_seconds() -> Optional[float]:
    """Return host uptime in seconds using platform-appropriate APIs."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/uptime", "r", encoding="utf-8") as fh:
                first = fh.read().strip().split()[0]
                return float(first)
        except (OSError, ValueError, IndexError):
            return None
    if sys.platform == "win32":
        try:
            get_tick = ctypes.windll.kernel32.GetTickCount64
            get_tick.restype = ctypes.c_uint64
            return float(get_tick()) / 1000.0
        except Exception:
            return None
    return None


def format_duration(seconds: Optional[float]) -> str:
    """Format a duration in seconds as HH:MM:SS or Xd HH:MM:SS."""
    if seconds is None or seconds < 0:
        return "—"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def get_storage_usage(path: Optional[str] = None) -> Dict[str, int]:
    """Return host disk storage metrics for the given path or user home."""
    candidates: List[str] = []
    if path:
        candidates.append(path)
    try:
        candidates.append(str(Path.home()))
    except Exception:
        pass
    if sys.platform == "win32":
        candidates.append(os.environ.get("SystemDrive", "C:") + "\\")
    else:
        candidates.append("/")

    for target in candidates:
        try:
            usage = shutil.disk_usage(target)
            gib = 1024 ** 3
            return {
                "total_bytes": usage.total,
                "used_bytes": usage.used,
                "free_bytes": usage.free,
                "total_gb": int(round(usage.total / gib)),
                "used_gb": int(round(usage.used / gib)),
                "free_gb": int(round(usage.free / gib)),
            }
        except OSError:
            continue

    return {
        "total_bytes": 0,
        "used_bytes": 0,
        "free_bytes": 0,
        "total_gb": 0,
        "used_gb": 0,
        "free_gb": 0,
    }


class LibreVMState:
    MAX_RECENT_TASKS = 50

    def __init__(self, core_binary: str = "librevm-core"):
        self.core_binary = core_binary
        self.vms: Dict[str, VmConfig] = {}
        self._host_info: Optional[HostInfo] = None
        self._last_error: Optional[str] = None
        self._lock = threading.RLock()
        self._callbacks: List[Callable[[], None]] = []
        self.vm_displays: Dict[str, Dict[str, Any]] = {}
        self.vm_disk_info: Dict[str, Dict[str, Any]] = {}
        self.vm_started_at: Dict[str, float] = {}
        self.vm_pids: Dict[str, int] = {}
        self.vm_metrics: Dict[str, Dict[str, Any]] = {}
        self.host_sampler = HostResourceSampler()
        self.proc_sampler = ProcessResourceSampler()
        self.recent_tasks: List[TaskRecord] = []
        self._task_seq: int = 0
        self._vms_poll_in_flight: bool = False
        self._has_loaded_vms: bool = False
        self._telemetry_poll_in_flight: bool = False
        self._metrics_sample_in_flight: bool = False
        self._screendump_in_flight: set = set()

    @property
    def host_info(self) -> Optional[HostInfo]:
        with self._lock:
            return self._host_info

    @host_info.setter
    def host_info(self, value: Optional[HostInfo]) -> None:
        with self._lock:
            self._host_info = value

    def get_last_error(self) -> Optional[str]:
        with self._lock:
            return self._last_error

    def _set_last_error(self, error: Optional[str]) -> None:
        with self._lock:
            self._last_error = error

    def add_callback(self, callback: Callable[[], None]) -> None:
        with self._lock:
            self._callbacks.append(callback)

    def _notify(self) -> None:
        with self._lock:
            callbacks = list(self._callbacks)
        for callback in callbacks:
            GLib.idle_add(callback)

    def _vm_target_label(self, vm_id: str) -> str:
        with self._lock:
            vm = self.vms.get(vm_id)
            return vm.name if vm else vm_id

    def _start_task(self, task: str, target: str) -> TaskRecord:
        with self._lock:
            self._task_seq += 1
            record = TaskRecord(
                id=f"task-{self._task_seq}",
                task=task,
                target=target,
                initiator=get_host_user(),
                started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                result="Running",
                completed_at="—",
                status="running",
            )
            self.recent_tasks.insert(0, record)
            if len(self.recent_tasks) > self.MAX_RECENT_TASKS:
                del self.recent_tasks[self.MAX_RECENT_TASKS:]
        self._notify()
        return record

    def _finish_task(
        self,
        record: TaskRecord,
        success: bool,
        detail: Optional[str] = None,
    ) -> None:
        with self._lock:
            record.completed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            record.status = "succeeded" if success else "failed"
            if detail:
                record.result = detail
            else:
                record.result = "Completed" if success else "Failed"

    def get_recent_tasks(self) -> List[TaskRecord]:
        with self._lock:
            return list(self.recent_tasks)

    def get_vm_console_label(self, vm_id: str) -> str:
        with self._lock:
            vm = self.vms.get(vm_id)
            if not vm or vm.status != VmStatus.RUNNING:
                return "—"
            display = self.vm_displays.get(vm_id)
            if not display:
                return "—"
            protocol = (display.get("protocol") or "spice").lower()
            if protocol in ("gtk", "sdl"):
                return f"native:{protocol}"
            if display.get("port") is None:
                return "—"
            return f"{protocol}:{display['port']}"

    def get_vm_uptime(self, vm_id: str) -> str:
        with self._lock:
            vm = self.vms.get(vm_id)
            if not vm or vm.status != VmStatus.RUNNING:
                return "—"
            started = self.vm_started_at.get(vm_id)
            if started is None:
                return "—"
            elapsed = max(0.0, time.monotonic() - started)
            return format_duration(elapsed)

    def _dispatch_result_callback(
        self,
        callback: Optional[Callable[..., None]],
        success: bool,
        error: Optional[str] = None,
    ) -> None:
        """Invoke a result callback on the GLib main loop.

        Supports both (success: bool, error: Optional[str]) callbacks and legacy
        zero-argument callbacks (invoked only on success).
        """
        if not callback:
            return
        try:
            sig = inspect.signature(callback)
            positional = [
                p for p in sig.parameters.values()
                if p.kind in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
            has_varargs = any(
                p.kind == inspect.Parameter.VAR_POSITIONAL
                for p in sig.parameters.values()
            )
            if not has_varargs and len(positional) == 0:
                if success:
                    GLib.idle_add(callback)
                return
        except (TypeError, ValueError):
            pass
        GLib.idle_add(callback, success, error)

    def _run_core_command(
        self,
        args: List[str],
        stdin_input: Optional[str] = None,
        timeout: int = 30,
    ) -> Dict[str, Any]:
        try:
            run_kwargs: Dict[str, Any] = {
                "input": stdin_input,
                "capture_output": True,
                "text": True,
                "timeout": timeout,
            }
            if sys.platform == "win32":
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run([self.core_binary] + args, **run_kwargs)
            if result.returncode != 0:
                stderr = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()
                raise RuntimeError(f"Command failed: {stderr}")
            return json.loads(result.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
            raise RuntimeError(f"Failed to execute core command: {e}")

    def refresh_host_info(self) -> None:
        def worker():
            try:
                data = self._run_core_command(["host-info"])
                raw_qemu_version = data.get("qemu_version")
                if isinstance(raw_qemu_version, dict):
                    qemu_version = raw_qemu_version.get("version", "")
                elif isinstance(raw_qemu_version, str):
                    qemu_version = raw_qemu_version
                else:
                    qemu_version = ""
                raw_free_bytes = data.get("storage_free_bytes")
                raw_free_gb = data.get("storage_free_gb")
                storage_free_bytes = int(raw_free_bytes) if isinstance(raw_free_bytes, (int, float)) else None
                storage_free_gb = float(raw_free_gb) if isinstance(raw_free_gb, (int, float)) else None
                self.host_info = HostInfo(
                    cpu_cores=data.get("cpu_cores", 0),
                    total_memory_mb=data.get("total_memory_mb", 0),
                    available_memory_mb=data.get("available_memory_mb", 0),
                    storage_free_bytes=storage_free_bytes,
                    storage_free_gb=storage_free_gb,
                    kvm_available=data.get("kvm_available", False),
                    kvm_accessible=data.get("kvm_accessible", False),
                    qemu_binary=data.get("qemu_binary"),
                    qemu_img_binary=data.get("qemu_img_binary"),
                    qemu_version=qemu_version,
                    ovmf_code_paths=data.get("ovmf_code_paths", []),
                    ovmf_vars_paths=data.get("ovmf_vars_paths", []),
                )
            except RuntimeError as e:
                print(f"Failed to refresh host info: {e}")
            finally:
                self._notify()

        threading.Thread(target=worker, daemon=True).start()

    def refresh_vms(self) -> None:
        with self._lock:
            if self._vms_poll_in_flight:
                return
            self._vms_poll_in_flight = True

        def worker():
            changed = False
            try:
                data = self._run_core_command(["list"])
                vms_data = data.get("vms", [])
                now = time.monotonic()
                with self._lock:
                    prev_snapshot = {vid: vm.to_dict() for vid, vm in self.vms.items()}
                    new_vms = {vm["id"]: VmConfig.from_dict(vm) for vm in vms_data}
                    new_snapshot = {vid: vm.to_dict() for vid, vm in new_vms.items()}
                    changed = (not self._has_loaded_vms) or (new_snapshot != prev_snapshot)
                    self._has_loaded_vms = True
                    self.vms = new_vms
                    valid_ids = set(new_vms.keys())
                    for vm_id in list(self.vm_started_at.keys()):
                        if vm_id not in valid_ids:
                            self.vm_started_at.pop(vm_id, None)
                    for vm_id in list(self.vm_displays.keys()):
                        if vm_id not in valid_ids:
                            self.vm_displays.pop(vm_id, None)
                    for vm_id in list(self.vm_disk_info.keys()):
                        if vm_id not in valid_ids:
                            self.vm_disk_info.pop(vm_id, None)
                    for vm_id in list(self.vm_pids.keys()):
                        if vm_id not in valid_ids:
                            self.vm_pids.pop(vm_id, None)
                            self.vm_metrics.pop(vm_id, None)
                    for vm_id, vm in new_vms.items():
                        if vm.status in (VmStatus.RUNNING, VmStatus.PAUSED):
                            if vm.status == VmStatus.RUNNING and vm_id not in self.vm_started_at:
                                self.vm_started_at[vm_id] = now
                        else:
                            self.vm_started_at.pop(vm_id, None)
                            self.vm_displays.pop(vm_id, None)
                            self.vm_pids.pop(vm_id, None)
                            self.vm_metrics.pop(vm_id, None)
            except RuntimeError as e:
                print(f"Failed to refresh VMs: {e}")
            finally:
                with self._lock:
                    self._vms_poll_in_flight = False
                if changed:
                    self._notify()

        threading.Thread(target=worker, daemon=True).start()

    def refresh_running_telemetry(self) -> None:
        """Poll display and status telemetry for running VMs without overlapping polls."""
        with self._lock:
            if self._telemetry_poll_in_flight:
                return
            running_ids = [
                vm_id for vm_id, vm in self.vms.items()
                if vm.status in (VmStatus.RUNNING, VmStatus.PAUSED)
            ]
            if not running_ids:
                return
            self._telemetry_poll_in_flight = True

        def worker():
            changed = False
            try:
                for vm_id in running_ids:
                    try:
                        telemetry = self._run_core_command(
                            ["telemetry", "--id", vm_id],
                            timeout=10,
                        )
                        raw_status = telemetry.get("status")
                        parsed_status: Optional[VmStatus] = None
                        if isinstance(raw_status, str):
                            try:
                                parsed_status = VmStatus(raw_status.lower())
                            except ValueError:
                                parsed_status = None

                        display = telemetry.get("display")
                        disk = telemetry.get("disk")
                        pid_val = telemetry.get("pid")
                        now = time.monotonic()

                        with self._lock:
                            vm = self.vms.get(vm_id)
                            if vm is not None and parsed_status is not None and vm.status != parsed_status:
                                vm.status = parsed_status
                                changed = True

                            effective_status = (
                                parsed_status
                                if parsed_status is not None
                                else (vm.status if vm is not None else VmStatus.STOPPED)
                            )

                            if isinstance(disk, dict) and self.vm_disk_info.get(vm_id) != disk:
                                self.vm_disk_info[vm_id] = disk
                                changed = True

                            if effective_status in (VmStatus.RUNNING, VmStatus.PAUSED):
                                if isinstance(display, dict):
                                    if self.vm_displays.get(vm_id) != display:
                                        self.vm_displays[vm_id] = display
                                        changed = True
                                elif vm_id in self.vm_displays:
                                    self.vm_displays.pop(vm_id, None)
                                    changed = True
                                if isinstance(pid_val, int) and pid_val > 0 and self.vm_pids.get(vm_id) != pid_val:
                                    self.vm_pids[vm_id] = pid_val
                                    changed = True
                                if effective_status == VmStatus.RUNNING and vm_id not in self.vm_started_at:
                                    self.vm_started_at[vm_id] = now
                                    changed = True
                            else:
                                if (
                                    vm_id in self.vm_displays
                                    or vm_id in self.vm_started_at
                                    or vm_id in self.vm_pids
                                ):
                                    changed = True
                                self.vm_displays.pop(vm_id, None)
                                self.vm_started_at.pop(vm_id, None)
                                self.vm_pids.pop(vm_id, None)
                                self.vm_metrics.pop(vm_id, None)
                    except RuntimeError:
                        continue
            finally:
                with self._lock:
                    self._telemetry_poll_in_flight = False
                if changed:
                    self._notify()

        threading.Thread(target=worker, daemon=True).start()

    def create_vm(
        self,
        name: str,
        os_type: OsType = OsType.LINUX,
        vcpus: int = 2,
        memory_mb: int = 2048,
        disk_size_gb: int = 20,
        network_mode: NetworkMode = NetworkMode.USER_NAT,
        firmware: FirmwareType = FirmwareType.UEFI,
        iso_path: Optional[str] = None,
        username: str = "user",
        password: str = "",
        hostname: str = "librevm",
        passwordless_sudo: bool = False,
        os_profile: Optional[str] = None,
        import_disk: Optional[str] = None,
        callback: Optional[Callable[[Optional[str]], None]] = None,
    ) -> Optional[str]:
        """Create a VM. If callback is provided, runs asynchronously and calls callback with VM ID or None on error."""
        args = [
            "create",
            "--name", name,
            "--os-type", os_type.value,
            "--vcpus", str(vcpus),
            "--memory-mb", str(memory_mb),
            "--disk-size-gb", str(disk_size_gb),
            "--network-mode", network_mode.value,
            "--firmware", firmware.value,
            "--username", username,
            "--hostname", hostname,
        ]
        if os_profile and str(os_profile).strip():
            args.extend(["--os-profile", str(os_profile).strip()])
        if import_disk and str(import_disk).strip():
            args.extend(["--import-disk", str(import_disk).strip()])
        if iso_path:
            args.extend(["--iso-path", iso_path])
        if passwordless_sudo:
            args.append("--passwordless-sudo")

        stdin_input = None
        if password:
            args.append("--password-stdin")
            stdin_input = password

        create_timeout = 300 if import_disk else 60

        def run_create() -> Optional[str]:
            task = self._start_task("Create VM", name)
            try:
                data = self._run_core_command(args, stdin_input=stdin_input, timeout=create_timeout)
                vm_id = data.get("id", "")
                self._set_last_error(None)
                if vm_id:
                    self._finish_task(task, True, "Completed")
                    self.refresh_vms()
                    return vm_id
                self._finish_task(task, False, "Empty VM ID returned")
                self._notify()
                return None
            except RuntimeError as e:
                print(f"Failed to create VM: {e}")
                self._set_last_error(str(e))
                self._finish_task(task, False, str(e))
                self._notify()
                return None

        if callback:
            def worker():
                vm_id = run_create()
                GLib.idle_add(callback, vm_id)

            threading.Thread(target=worker, daemon=True).start()
            return None
        return run_create()

    def start_vm(
        self,
        vm_id: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            task = self._start_task("Power On VM", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                data = self._run_core_command(["start", "--id", vm_id], timeout=30)
                pid_val = data.get("pid") if isinstance(data, dict) else None
                display_val = data.get("display") if isinstance(data, dict) else None
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.RUNNING
                    self.vm_started_at[vm_id] = time.monotonic()
                    if isinstance(pid_val, int) and pid_val > 0:
                        self.vm_pids[vm_id] = pid_val
                    if isinstance(display_val, dict):
                        self.vm_displays[vm_id] = display_val
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to start VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def stop_vm(
        self,
        vm_id: str,
        force: bool = False,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            task_name = "Force Stop VM" if force else "Shut Down VM"
            task = self._start_task(task_name, self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                args = ["stop", "--id", vm_id]
                if force:
                    args.append("--force")
                cmd_timeout = 30 if force else 45
                self._run_core_command(args, timeout=cmd_timeout)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.STOPPED
                    self.vm_started_at.pop(vm_id, None)
                    self.vm_displays.pop(vm_id, None)
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to stop VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def reboot_vm(
        self,
        vm_id: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        """Gracefully stop and restart a VM."""
        def worker():
            task = self._start_task("Reboot VM", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(["stop", "--id", vm_id], timeout=45)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.STOPPED
                    self.vm_started_at.pop(vm_id, None)
                    self.vm_displays.pop(vm_id, None)
                start_data = self._run_core_command(["start", "--id", vm_id], timeout=30)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.RUNNING
                    self.vm_started_at[vm_id] = time.monotonic()
                    display = start_data.get("display") if isinstance(start_data, dict) else None
                    if isinstance(display, dict):
                        self.vm_displays[vm_id] = display
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to reboot VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def update_vm(
        self,
        vm_id: str,
        vcpus: Optional[int] = None,
        memory_mb: Optional[int] = None,
        disk_size_gb: Optional[int] = None,
        firmware: Optional[FirmwareType] = None,
        iso_path: Optional[str] = None,
        eject_iso: bool = False,
        os_profile: Optional[str] = None,
        boot_order: Optional[List[str]] = None,
        network_mode: Optional[NetworkMode] = None,
        nic_model: Optional[NicModel] = None,
        mac_address: Optional[str] = None,
        port_forwards: Optional[List[PortForwardRule]] = None,
        link_up: Optional[bool] = None,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        """Update hardware and networking settings of a stopped VM via `librevm-core update`."""
        args = ["update", "--id", vm_id]
        if os_profile is not None:
            args.extend(["--os-profile", str(os_profile).strip()])
        if vcpus is not None:
            args.extend(["--vcpus", str(vcpus)])
        if memory_mb is not None:
            args.extend(["--memory-mb", str(memory_mb)])
        if disk_size_gb is not None:
            args.extend(["--disk-size-gb", str(disk_size_gb)])
        if firmware is not None:
            fw_value = firmware.value if isinstance(firmware, FirmwareType) else str(firmware)
            args.extend(["--firmware", fw_value])
        if boot_order is not None:
            args.extend(["--boot-order", ",".join(boot_order)])
        if network_mode is not None:
            nm_value = network_mode.value if isinstance(network_mode, NetworkMode) else str(network_mode)
            args.extend(["--network-mode", nm_value])
        if nic_model is not None:
            nic_val = nic_model.value if isinstance(nic_model, NicModel) else str(nic_model)
            args.extend(["--nic-model", nic_val])
        if mac_address is not None:
            args.extend(["--mac", mac_address if mac_address.strip() else "clear"])
        if port_forwards is not None:
            args.append("--clear-port-forwards")
            for rule in port_forwards:
                args.extend(["--add-port-forward", rule.to_cli_spec()])
        if link_up is True:
            args.append("--link-up")
        elif link_up is False:
            args.append("--link-down")
        if eject_iso:
            args.append("--eject-iso")
        elif iso_path is not None:
            args.extend(["--iso", iso_path])

        def worker():
            task = self._start_task("Update VM", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                data = self._run_core_command(args, timeout=60)
                vm_data = data.get("vm") if isinstance(data, dict) else None
                with self._lock:
                    if isinstance(vm_data, dict) and vm_data.get("id"):
                        self.vms[vm_id] = VmConfig.from_dict(vm_data)
                    elif vm_id in self.vms:
                        vm = self.vms[vm_id]
                        if vcpus is not None:
                            vm.vcpus = vcpus
                        if memory_mb is not None:
                            vm.memory_mb = memory_mb
                        if disk_size_gb is not None:
                            vm.disk_size_gb = disk_size_gb
                        if firmware is not None:
                            vm.firmware = (
                                firmware
                                if isinstance(firmware, FirmwareType)
                                else FirmwareType(str(firmware).lower())
                            )
                        if boot_order is not None:
                            vm.boot_order = list(boot_order)
                        if network_mode is not None:
                            vm.network_mode = (
                                network_mode
                                if isinstance(network_mode, NetworkMode)
                                else NetworkMode(str(network_mode).lower())
                            )
                        if nic_model is not None:
                            vm.nic_model = (
                                nic_model
                                if isinstance(nic_model, NicModel)
                                else NicModel(str(nic_model).lower())
                            )
                        if mac_address is not None:
                            vm.mac_address = mac_address.strip() or None
                        if port_forwards is not None:
                            vm.port_forwards = list(port_forwards)
                        if link_up is not None:
                            vm.link_up = bool(link_up)
                        if eject_iso:
                            vm.iso_path = None
                        elif iso_path is not None:
                            vm.iso_path = iso_path
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to update VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def pause_vm(
        self,
        vm_id: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            task = self._start_task("Pause VM", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(["pause", "--id", vm_id], timeout=20)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.PAUSED
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to pause VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def resume_vm(
        self,
        vm_id: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            task = self._start_task("Resume VM", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(["resume", "--id", vm_id], timeout=20)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.RUNNING
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to resume VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def set_link(
        self,
        vm_id: str,
        up: bool,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            action = "Connect NIC" if up else "Disconnect NIC"
            task = self._start_task(action, self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                flag = "--up" if up else "--down"
                self._run_core_command(["set-link", "--id", vm_id, flag], timeout=20)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].link_up = bool(up)
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to change NIC link state: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def delete_vm(
        self,
        vm_id: str,
        callback: Optional[Callable[..., None]] = None,
    ) -> None:
        def worker():
            task = self._start_task("Delete VM", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(["delete", "--id", vm_id], timeout=30)
                with self._lock:
                    self.vms.pop(vm_id, None)
                    self.vm_started_at.pop(vm_id, None)
                    self.vm_displays.pop(vm_id, None)
                    self.vm_disk_info.pop(vm_id, None)
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to delete VM: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def get_vm_status(self, vm_id: str) -> VmStatus:
        with self._lock:
            return self.vms.get(vm_id, VmConfig(id="", name="")).status

    def get_vm(self, vm_id: str) -> Optional[VmConfig]:
        with self._lock:
            return self.vms.get(vm_id)

    def get_all_vms(self) -> List[VmConfig]:
        with self._lock:
            return list(self.vms.values())

    def create_snapshot(
        self,
        vm_id: str,
        name: str,
        description: str = "",
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            target = f"{self._vm_target_label(vm_id)} ({name})"
            task = self._start_task("Create Snapshot", target)
            success = False
            error: Optional[str] = None
            try:
                cmd = ["snapshot", "--id", vm_id, "create", "--name", name]
                if description and description.strip():
                    cmd.extend(["--description", description.strip()])
                self._run_core_command(cmd, timeout=60)
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to create snapshot: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def edit_snapshot(
        self,
        vm_id: str,
        name: str,
        description: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            target = f"{self._vm_target_label(vm_id)} ({name})"
            task = self._start_task("Edit Snapshot Note", target)
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(
                    [
                        "snapshot",
                        "--id",
                        vm_id,
                        "edit",
                        "--name",
                        name,
                        "--description",
                        description.strip(),
                    ],
                    timeout=30,
                )
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to edit snapshot: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def clone_vm(
        self,
        vm_id: str,
        new_name: str,
        linked: bool = False,
        callback: Optional[Callable[[Optional[str], Optional[str]], None]] = None,
    ) -> None:
        """Clone a stopped VM (full or linked) in a background thread so GTK never freezes."""
        def worker():
            task_label = "Clone VM (Linked)" if linked else "Clone VM (Full)"
            task = self._start_task(task_label, f"{self._vm_target_label(vm_id)} -> {new_name}")
            new_id: Optional[str] = None
            error: Optional[str] = None
            try:
                cmd = ["clone", "--id", vm_id, "--name", new_name]
                if linked:
                    cmd.append("--linked")
                data = self._run_core_command(cmd, timeout=300)
                vm_data = data.get("vm")
                new_id = data.get("id") or (
                    vm_data.get("id") if isinstance(vm_data, dict) else None
                )
                if isinstance(vm_data, dict) and vm_data.get("id"):
                    with self._lock:
                        self.vms[vm_data["id"]] = VmConfig.from_dict(vm_data)
                else:
                    self.refresh_vms()
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to clone VM: {e}")
            finally:
                self._finish_task(task, new_id is not None, None if new_id else error)
                self._notify()
                if callback:
                    GLib.idle_add(callback, new_id, error)

        threading.Thread(target=worker, daemon=True).start()

    def import_disk(
        self,
        vm_id: str,
        source_path: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        """Import a VDI/VMDK/VHDX/raw/qcow2 disk into a stopped VM in a background thread."""
        def worker():
            task = self._start_task("Import Disk", self._vm_target_label(vm_id))
            success = False
            error: Optional[str] = None
            try:
                data = self._run_core_command(
                    ["import-disk", "--id", vm_id, "--source", source_path],
                    timeout=300,
                )
                vm_data = data.get("vm")
                disk_data = data.get("disk")
                with self._lock:
                    if isinstance(vm_data, dict) and vm_data.get("id"):
                        self.vms[vm_id] = VmConfig.from_dict(vm_data)
                    if isinstance(disk_data, dict):
                        self.vm_disk_info[vm_id] = disk_data
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to import disk: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def check_disk(
        self,
        vm_id: str,
        repair: Optional[str] = None,
        callback: Optional[Callable[[Optional[Dict[str, Any]], Optional[str]], None]] = None,
    ) -> None:
        """Run `qemu-img check` on a stopped VM in a background thread."""
        def worker():
            task = self._start_task("Check Disk", self._vm_target_label(vm_id))
            result_dict: Optional[Dict[str, Any]] = None
            error: Optional[str] = None
            try:
                cmd = ["check-disk", "--id", vm_id]
                if repair:
                    cmd.extend(["--repair", repair])
                data = self._run_core_command(cmd, timeout=180)
                result_dict = data.get("check") if isinstance(data, dict) else None
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to check disk: {e}")
            finally:
                ok = result_dict is not None and error is None
                summary = (
                    "Clean"
                    if (ok and result_dict.get("clean"))
                    else (
                        f"corruptions={result_dict.get('corruptions', 0)}, leaks={result_dict.get('leaks', 0)}"
                        if ok
                        else error
                    )
                )
                self._finish_task(task, ok, summary)
                self._notify()
                if callback:
                    GLib.idle_add(callback, result_dict, error)

        threading.Thread(target=worker, daemon=True).start()

    def refresh_disk_info(self, vm_id: str) -> None:
        def worker():
            try:
                data = self._run_core_command(["disk-info", "--id", vm_id], timeout=20)
                disk = data.get("disk") if isinstance(data, dict) else None
                if isinstance(disk, dict):
                    with self._lock:
                        self.vm_disk_info[vm_id] = disk
                    self._notify()
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def list_snapshots(
        self, vm_id: str, callback: Optional[Callable[[List[Dict[str, Any]]], None]] = None
    ) -> Optional[List[Dict[str, Any]]]:
        """List snapshots. If callback is provided, runs asynchronously and calls callback with snapshot list."""
        def worker():
            try:
                data = self._run_core_command(["snapshot", "--id", vm_id, "list"])
                snapshots = data.get("snapshots", [])
                if callback:
                    GLib.idle_add(callback, snapshots)
                else:
                    return snapshots
            except RuntimeError as e:
                print(f"Failed to list snapshots: {e}")
                if callback:
                    GLib.idle_add(callback, [])

        if callback:
            threading.Thread(target=worker, daemon=True).start()
            return None
        else:
            try:
                data = self._run_core_command(["snapshot", "--id", vm_id, "list"])
                return data.get("snapshots", [])
            except RuntimeError as e:
                print(f"Failed to list snapshots: {e}")
                return []

    def apply_snapshot(
        self,
        vm_id: str,
        name: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            target = f"{self._vm_target_label(vm_id)} ({name})"
            task = self._start_task("Restore Snapshot", target)
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(
                    ["snapshot", "--id", vm_id, "apply", "--name", name],
                    timeout=60,
                )
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to apply snapshot: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def delete_snapshot(
        self,
        vm_id: str,
        name: str,
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            target = f"{self._vm_target_label(vm_id)} ({name})"
            task = self._start_task("Delete Snapshot", target)
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(
                    ["snapshot", "--id", vm_id, "delete", "--name", name],
                    timeout=60,
                )
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to delete snapshot: {e}")
            finally:
                self._finish_task(task, success, None if success else error)
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def get_telemetry(self, vm_id: str) -> Dict[str, Any]:
        try:
            return self._run_core_command(["telemetry", "--id", vm_id])
        except RuntimeError as e:
            print(f"Failed to get telemetry: {e}")
            return {}

    def get_disk_info(self, vm_id: str) -> Dict[str, Any]:
        try:
            return self._run_core_command(["disk-info", "--id", vm_id])
        except RuntimeError as e:
            print(f"Failed to get disk info: {e}")
            return {}

    def sample_live_metrics(self) -> Dict[str, Any]:
        """Sample live host CPU/RAM and per-VM QEMU process CPU/RAM metrics without external deps."""
        host_sample = self.host_sampler.sample()
        host_cores = (
            self.host_info.cpu_cores
            if (self.host_info and self.host_info.cpu_cores > 0)
            else (os.cpu_count() or 1)
        )
        with self._lock:
            active_items = [
                (vm_id, self.vm_pids.get(vm_id), vm.vcpus, vm.memory_mb)
                for vm_id, vm in self.vms.items()
                if vm.status in (VmStatus.RUNNING, VmStatus.PAUSED)
            ]
        active_pids = set()
        for vm_id, pid, vcpus, alloc_mb in active_items:
            if not pid:
                continue
            active_pids.add(pid)
            sample = self.proc_sampler.sample_pid(pid, host_cores=host_cores, vm_vcpus=vcpus, alloc_mb=alloc_mb)
            with self._lock:
                if sample is not None:
                    self.vm_metrics[vm_id] = sample
        self.proc_sampler.prune(active_pids)
        return host_sample

    def sample_live_metrics_async(
        self, callback: Optional[Callable[[Dict[str, Any]], None]] = None
    ) -> None:
        """Sample host & per-VM metrics on a background thread so GTK main loop never blocks."""
        with self._lock:
            if self._metrics_sample_in_flight:
                return
            self._metrics_sample_in_flight = True

        def worker():
            sample: Dict[str, Any] = {}
            try:
                sample = self.sample_live_metrics()
            except Exception:
                sample = {}
            finally:
                with self._lock:
                    self._metrics_sample_in_flight = False
                if callback is not None:
                    GLib.idle_add(callback, sample)

        threading.Thread(target=worker, daemon=True).start()

    def capture_vm_screendump(
        self,
        vm_id: str,
        callback: Callable[[str, Optional[bytes]], None],
    ) -> None:
        """Capture a running VM's framebuffer via QMP screendump in a background thread and clean up temp file."""
        with self._lock:
            if vm_id in self._screendump_in_flight:
                return
            self._screendump_in_flight.add(vm_id)

        def worker():
            import tempfile as _tf

            ppm_bytes: Optional[bytes] = None
            tmp_path: Optional[Path] = None
            try:
                fd, raw_path = _tf.mkstemp(prefix="librevm-preview-", suffix=".ppm")
                os.close(fd)
                tmp_path = Path(raw_path)
                self._run_core_command(
                    ["screendump", "--id", vm_id, "--output", str(tmp_path)],
                    timeout=8,
                )
                if tmp_path.is_file() and tmp_path.stat().st_size > 16:
                    ppm_bytes = tmp_path.read_bytes()
            except Exception:
                ppm_bytes = None
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                with self._lock:
                    self._screendump_in_flight.discard(vm_id)
                GLib.idle_add(callback, vm_id, ppm_bytes)

        threading.Thread(target=worker, daemon=True).start()

    def open_console(self, vm_id: str) -> bool:
        """Open the VM console using an available viewer matching the display protocol."""
        task = self._start_task("Open Console", self._vm_target_label(vm_id))
        try:
            # Get telemetry to find display info
            telemetry = self.get_telemetry(vm_id)
            display = telemetry.get("display")
            if not display:
                msg = "No display info available for VM"
                print(msg)
                self._finish_task(task, False, msg)
                self._notify()
                return False

            with self._lock:
                if isinstance(display, dict):
                    self.vm_displays[vm_id] = display

            protocol = (display.get("protocol") or "spice").lower()
            host = display.get("host", "127.0.0.1")
            port = display.get("port", 5900)

            if protocol in ("gtk", "sdl"):
                self._finish_task(task, True, f"Native QEMU window active ({protocol})")
                self._notify()
                return True

            if protocol == "spice":
                spice_uri = f"spice://{host}:{port}"
                viewers = [
                    ["remote-viewer", spice_uri],
                    ["spicy", "--uri", spice_uri],
                    ["virt-viewer", "--connect", spice_uri],
                ]
            elif protocol == "vnc":
                vnc_target = f"{host}:{port - 5900}" if port >= 5900 else f"{host}::{port}"
                viewers = [
                    ["vncviewer", vnc_target],
                ]
            else:
                msg = f"Unsupported console display protocol: {protocol}"
                print(msg)
                self._finish_task(task, False, msg)
                self._notify()
                return False

            for viewer_args in viewers:
                try:
                    subprocess.Popen(viewer_args, start_new_session=True)
                    print(f"Launched console viewer: {viewer_args[0]}")
                    self._finish_task(task, True, f"Opened with {viewer_args[0]}")
                    self._notify()
                    return True
                except FileNotFoundError:
                    continue

            if protocol == "spice":
                msg = "No suitable SPICE viewer found. Install remote-viewer, spicy, or virt-viewer"
            else:
                msg = "No suitable VNC viewer found. Install vncviewer"
            print(msg)
            self._finish_task(task, False, msg)
            self._notify()
            return False
        except RuntimeError as e:
            msg = f"Failed to open console: {e}"
            print(msg)
            self._finish_task(task, False, msg)
            self._notify()
            return False

    def export_diagnostics_zip(
        self,
        output_path: Path,
        vm_id: Optional[str] = None,
        startup_log_path: Optional[Path] = None,
    ) -> Path:
        """Export a redacted diagnostics archive (.zip) without passwords, SSH keys, or raw home paths."""
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        hi = self.host_info
        host_payload: Dict[str, Any] = {}
        if hi is not None:
            host_payload = {
                "cpu_cores": hi.cpu_cores,
                "total_memory_mb": hi.total_memory_mb,
                "available_memory_mb": hi.available_memory_mb,
                "storage_free_bytes": hi.storage_free_bytes,
                "storage_free_gb": hi.storage_free_gb,
                "kvm_available": hi.kvm_available,
                "kvm_accessible": hi.kvm_accessible,
                "qemu_binary": redact_sensitive_text(hi.qemu_binary or ""),
                "qemu_img_binary": redact_sensitive_text(hi.qemu_img_binary or ""),
                "qemu_version": hi.qemu_version,
                "ovmf_code_paths": [redact_sensitive_text(p) for p in hi.ovmf_code_paths],
                "ovmf_vars_paths": [redact_sensitive_text(p) for p in hi.ovmf_vars_paths],
            }

        redacted_vms = [redact_vm_dict(vm.to_dict()) for vm in self.get_all_vms()]
        tasks_payload = [
            {
                "id": t.id,
                "task": t.task,
                "target": redact_sensitive_text(t.target),
                "initiator": "<REDACTED_USER>",
                "started_at": t.started_at,
                "completed_at": t.completed_at,
                "status": t.status,
                "result": redact_sensitive_text(t.result),
            }
            for t in self.get_recent_tasks()
        ]

        log_path = startup_log_path if startup_log_path is not None else get_startup_log_path()
        startup_log_text = redact_sensitive_text(read_log_tail(log_path))

        meta = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "platform": sys.platform,
            "python_version": sys.version.split()[0],
            "redacted_fields": [
                "identity.password",
                "identity.password_hash",
                "identity.authorized_keys",
                "identity.username",
                "iso_path_directory",
                "user_home_paths",
            ],
        }

        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("diagnostics-meta.json", json.dumps(meta, indent=2))
            zf.writestr("host-info.json", json.dumps(host_payload, indent=2))
            zf.writestr("vms-redacted.json", json.dumps({"vms": redacted_vms}, indent=2))
            zf.writestr("recent-tasks.json", json.dumps({"tasks": tasks_payload}, indent=2))
            zf.writestr("startup.log", startup_log_text or "(no startup.log available)\n")

            if vm_id:
                stderr_path = get_vm_stderr_log_path(vm_id)
                stderr_text = redact_sensitive_text(read_log_tail(stderr_path))
                safe_vm = re.sub(r"[^A-Za-z0-9._-]", "_", vm_id)
                zf.writestr(
                    f"vm-{safe_vm}-qemu-stderr.log",
                    stderr_text or "(no qemu-stderr.log available for selected VM)\n",
                )

        return out


# ------------------------------------------------------------------
# Safe Bounded Log Readers & Diagnostics Redaction Helpers
# ------------------------------------------------------------------

def get_startup_log_path() -> Path:
    override = os.environ.get("LIBREVM_STARTUP_LOG", "").strip()
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "LibreVM" / "logs" / "startup.log"
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        return Path(xdg_state) / "librevm" / "startup.log"
    return Path.home() / ".local" / "state" / "librevm" / "startup.log"


def get_vm_stderr_log_path(vm_id: str) -> Path:
    safe_id = Path(vm_id).name
    return get_default_vms_dir() / safe_id / "qemu-stderr.log"


def read_log_tail(path: Path, max_bytes: int = 131072) -> str:
    """Safely read at most the last `max_bytes` of a log file without loading huge files."""
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        with path.open("rb") as f:
            truncated = False
            if size > max_bytes:
                f.seek(size - max_bytes)
                truncated = True
            raw = f.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        if truncated:
            return f"[... truncated to last {max_bytes} bytes ...]\n{text}"
        return text
    except OSError:
        return ""


def redact_sensitive_text(text: str) -> str:
    """Redact user home directories, usernames in paths, SSH key blobs, and crypt password hashes."""
    if not text:
        return ""
    out = text
    try:
        home_str = str(Path.home())
        if home_str:
            out = out.replace(home_str, "<HOME>")
            out = out.replace(home_str.replace("\\", "/"), "<HOME>")
    except Exception:
        pass
    out = re.sub(r"[A-Za-z]:[\\/]Users[\\/][^\\/\s\"']+", r"<HOME>", out)
    out = re.sub(r"/home/[^/\s\"']+", "/home/<USER>", out)
    out = re.sub(r"/Users/[^/\s\"']+", "/Users/<USER>", out)
    out = re.sub(r"\$6\$[^\s\"',]+", "<REDACTED_HASH>", out)
    out = re.sub(r"(ssh-(?:rsa|ed25519|ecdsa)\s+)[A-Za-z0-9+/=]+(?:\s+[^\r\n\"]+)?", r"\1<REDACTED_KEY>", out)
    return out


def _cross_platform_basename(raw_path: str) -> str:
    """Extract the final file name regardless of POSIX ('/') or Windows ('\\') separators."""
    parts = [p for p in re.split(r"[\\/]+", raw_path.strip()) if p]
    return parts[-1] if parts else ""


def redact_vm_dict(vm_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deep-sanitized VM dict safe for diagnostics export."""
    cleaned = dict(vm_dict)
    iso = cleaned.get("iso_path")
    if isinstance(iso, str) and iso.strip():
        basename = _cross_platform_basename(iso)
        cleaned["iso_path"] = f"<REDACTED_DIR>/{basename}" if basename else "<REDACTED_DIR>"

    ident = cleaned.get("identity")
    if isinstance(ident, dict):
        cleaned["identity"] = {
            "username": "<REDACTED>",
            "password": "<REDACTED>" if ident.get("password") else "",
            "password_hash": "<REDACTED>" if ident.get("password_hash") else "",
            "hostname": ident.get("hostname", ""),
            "authorized_keys_count": len(ident.get("authorized_keys") or []),
            "authorized_keys": ["<REDACTED>"] * len(ident.get("authorized_keys") or []),
            "passwordless_sudo": bool(ident.get("passwordless_sudo", False)),
        }
    return cleaned


# ------------------------------------------------------------------
# Zero-Dependency Real-Time Host & Per-VM Process Resource Samplers
# ------------------------------------------------------------------

def _read_windows_system_times() -> Optional[tuple]:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        def _ft_to_int(ft: FILETIME) -> int:
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
        ok = ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        )
        if not ok:
            return None
        return _ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user)
    except Exception:
        return None


def _read_windows_memory_status() -> Optional[tuple]:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return None
        total_mb = int(mem.ullTotalPhys // (1024 * 1024))
        avail_mb = int(mem.ullAvailPhys // (1024 * 1024))
        used_mb = max(0, total_mb - avail_mb)
        return used_mb, total_mb
    except Exception:
        return None


def _read_linux_proc_stat_cpu() -> Optional[tuple]:
    try:
        first_line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
        parts = [int(x) for x in first_line.split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
        return idle, total
    except Exception:
        return None


def _read_linux_proc_meminfo() -> Optional[tuple]:
    try:
        vals: Dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" not in line:
                continue
            k, rest = line.split(":", 1)
            if k in ("MemTotal", "MemAvailable", "MemFree"):
                vals[k] = int(rest.strip().split()[0])
        if "MemTotal" not in vals:
            return None
        total_mb = vals["MemTotal"] // 1024
        avail_mb = vals.get("MemAvailable", vals.get("MemFree", 0)) // 1024
        return max(0, total_mb - avail_mb), total_mb
    except Exception:
        return None


class HostResourceSampler:
    """Samples real-time host CPU% and RAM usage with bounded sparkline history."""

    def __init__(self, max_history: int = 30):
        self._max_history = max_history
        self._prev_cpu: Optional[tuple] = None
        self.cpu_history: List[float] = []
        self.ram_history: List[float] = []
        self.last_sample: Dict[str, Any] = {
            "cpu_pct": 0.0,
            "ram_used_mb": 0,
            "ram_total_mb": 0,
            "ram_pct": 0.0,
        }

    def sample(self) -> Dict[str, Any]:
        cpu_pct = self.last_sample["cpu_pct"]
        if sys.platform == "win32":
            cur = _read_windows_system_times()
            if cur is not None:
                if self._prev_cpu is not None:
                    d_idle = cur[0] - self._prev_cpu[0]
                    d_total = (cur[1] - self._prev_cpu[1]) + (cur[2] - self._prev_cpu[2])
                    if d_total > 0:
                        cpu_pct = max(0.0, min(100.0, 100.0 * (1.0 - d_idle / d_total)))
                self._prev_cpu = cur
            mem = _read_windows_memory_status()
        else:
            cur = _read_linux_proc_stat_cpu()
            if cur is not None:
                if self._prev_cpu is not None:
                    d_idle = cur[0] - self._prev_cpu[0]
                    d_total = cur[1] - self._prev_cpu[1]
                    if d_total > 0:
                        cpu_pct = max(0.0, min(100.0, 100.0 * (1.0 - d_idle / d_total)))
                self._prev_cpu = cur
            mem = _read_linux_proc_meminfo()

        used_mb, total_mb = mem if mem is not None else (0, 0)
        ram_pct = (100.0 * used_mb / total_mb) if total_mb > 0 else 0.0

        self.cpu_history.append(round(cpu_pct, 1))
        self.ram_history.append(round(ram_pct, 1))
        if len(self.cpu_history) > self._max_history:
            del self.cpu_history[:-self._max_history]
        if len(self.ram_history) > self._max_history:
            del self.ram_history[:-self._max_history]

        self.last_sample = {
            "cpu_pct": round(cpu_pct, 1),
            "ram_used_mb": used_mb,
            "ram_total_mb": total_mb,
            "ram_pct": round(ram_pct, 1),
        }
        return dict(self.last_sample)


def _read_process_cpu_and_rss(pid: int) -> Optional[tuple]:
    """Return (cpu_seconds, rss_bytes) for `pid` on Windows or Linux without external libraries."""
    if pid <= 0:
        return None
    if sys.platform == "win32":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            PROCESS_VM_READ = 0x0010

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_uint32),
                    ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid))
            if not handle:
                handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return None
            try:
                c_ft, e_ft, k_ft, u_ft = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                if not k32.GetProcessTimes(
                    ctypes.c_void_p(handle),
                    ctypes.byref(c_ft),
                    ctypes.byref(e_ft),
                    ctypes.byref(k_ft),
                    ctypes.byref(u_ft),
                ):
                    return None
                kt = (k_ft.dwHighDateTime << 32) | k_ft.dwLowDateTime
                ut = (u_ft.dwHighDateTime << 32) | u_ft.dwLowDateTime
                cpu_seconds = (kt + ut) / 10_000_000.0

                rss_bytes = 0
                pmc = PROCESS_MEMORY_COUNTERS()
                pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                psapi = getattr(ctypes.windll, "psapi", None)
                if psapi is not None:
                    if psapi.GetProcessMemoryInfo(
                        ctypes.c_void_p(handle), ctypes.byref(pmc), pmc.cb
                    ):
                        rss_bytes = int(pmc.WorkingSetSize)
                return cpu_seconds, rss_bytes
            finally:
                k32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            return None
    else:
        try:
            stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            rparen = stat_text.rfind(")")
            if rparen < 0:
                return None
            fields = stat_text[rparen + 2 :].split()
            utime = int(fields[11])
            stime = int(fields[12])
            clk_tck = float(os.sysconf("SC_CLK_TCK"))
            cpu_seconds = (utime + stime) / clk_tck

            statm_parts = Path(f"/proc/{pid}/statm").read_text(encoding="utf-8").split()
            rss_pages = int(statm_parts[1]) if len(statm_parts) > 1 else 0
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            return cpu_seconds, rss_pages * page_size
        except Exception:
            return None


class ProcessResourceSampler:
    """Computes per-PID CPU% and RSS memory from consecutive OS samples."""

    def __init__(self) -> None:
        self._prev: Dict[int, tuple] = {}

    def sample_pid(
        self, pid: int, host_cores: int, vm_vcpus: int, alloc_mb: int
    ) -> Optional[Dict[str, Any]]:
        reading = _read_process_cpu_and_rss(pid)
        if reading is None:
            return None
        cpu_secs, rss_bytes = reading
        now = time.monotonic()
        cpu_host_pct = 0.0
        cpu_vcpu_pct = 0.0

        prev = self._prev.get(pid)
        if prev is not None:
            prev_cpu, prev_ts = prev
            dt = now - prev_ts
            if dt > 0.05 and cpu_secs >= prev_cpu:
                raw_cores_used = (cpu_secs - prev_cpu) / dt
                cpu_host_pct = max(0.0, min(100.0, 100.0 * raw_cores_used / max(1, host_cores)))
                cpu_vcpu_pct = max(0.0, min(100.0, 100.0 * raw_cores_used / max(1, vm_vcpus)))
        self._prev[pid] = (cpu_secs, now)

        rss_mb = rss_bytes / (1024.0 * 1024.0)
        ram_pct = max(0.0, min(100.0, 100.0 * rss_mb / max(1, alloc_mb)))
        return {
            "pid": pid,
            "cpu_host_pct": round(cpu_host_pct, 1),
            "cpu_vcpu_pct": round(cpu_vcpu_pct, 1),
            "rss_mb": round(rss_mb, 1),
            "ram_rss_mb": round(rss_mb, 1),
            "ram_pct": round(ram_pct, 1),
        }

    def prune(self, active_pids: set) -> None:
        for pid in list(self._prev.keys()):
            if pid not in active_pids:
                self._prev.pop(pid, None)
