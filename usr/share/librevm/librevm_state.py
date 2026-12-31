import inspect
import json
import subprocess
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional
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


@dataclass
class IdentityProfile:
    username: str = "user"
    password: str = ""
    hostname: str = "librevm"
    authorized_keys: List[str] = field(default_factory=list)


@dataclass
class VmConfig:
    id: str
    name: str
    os_type: OsType = OsType.LINUX
    vcpus: int = 2
    memory_mb: int = 2048
    disk_size_gb: int = 20
    network_mode: NetworkMode = NetworkMode.USER_NAT
    firmware: FirmwareType = FirmwareType.UEFI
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
            "vcpus": self.vcpus,
            "memory_mb": self.memory_mb,
            "disk_size_gb": self.disk_size_gb,
            "network_mode": self.network_mode.value,
            "firmware": self.firmware.value,
            "iso_path": self.iso_path,
            "identity": {
                "username": self.identity.username,
                "password": self.identity.password,
                "hostname": self.identity.hostname,
                "authorized_keys": self.identity.authorized_keys,
            },
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VmConfig":
        identity_data = data.get("identity", {})
        return cls(
            id=data["id"],
            name=data["name"],
            os_type=OsType(data.get("os_type", "linux")),
            vcpus=data.get("vcpus", 2),
            memory_mb=data.get("memory_mb", 2048),
            disk_size_gb=data.get("disk_size_gb", 20),
            network_mode=NetworkMode(data.get("network_mode", "user-nat")),
            firmware=FirmwareType(data.get("firmware", "uefi")),
            iso_path=data.get("iso_path"),
            identity=IdentityProfile(
                username=identity_data.get("username", "user"),
                password=identity_data.get("password", ""),
                hostname=identity_data.get("hostname", "librevm"),
                authorized_keys=identity_data.get("authorized_keys", []),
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
    kvm_available: bool = False
    kvm_accessible: bool = False
    qemu_binary: Optional[str] = None
    qemu_img_binary: Optional[str] = None
    qemu_version: str = ""
    ovmf_code_paths: List[str] = field(default_factory=list)
    ovmf_vars_paths: List[str] = field(default_factory=list)


class LibreVMState:
    def __init__(self, core_binary: str = "librevm-core"):
        self.core_binary = core_binary
        self.vms: Dict[str, VmConfig] = {}
        self._host_info: Optional[HostInfo] = None
        self._last_error: Optional[str] = None
        self._lock = threading.RLock()
        self._callbacks: List[Callable[[], None]] = []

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
            result = subprocess.run(
                [self.core_binary] + args,
                input=stdin_input,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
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
                self.host_info = HostInfo(
                    cpu_cores=data.get("cpu_cores", 0),
                    total_memory_mb=data.get("total_memory_mb", 0),
                    available_memory_mb=data.get("available_memory_mb", 0),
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
        def worker():
            try:
                data = self._run_core_command(["list"])
                vms_data = data.get("vms", [])
                with self._lock:
                    self.vms = {vm["id"]: VmConfig.from_dict(vm) for vm in vms_data}
            except RuntimeError as e:
                print(f"Failed to refresh VMs: {e}")
            finally:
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
        if iso_path:
            args.extend(["--iso-path", iso_path])

        stdin_input = None
        if password:
            args.append("--password-stdin")
            stdin_input = password

        def run_create() -> Optional[str]:
            try:
                data = self._run_core_command(args, stdin_input=stdin_input, timeout=60)
                vm_id = data.get("id", "")
                self._set_last_error(None)
                if vm_id:
                    self.refresh_vms()
                return vm_id if vm_id else None
            except RuntimeError as e:
                print(f"Failed to create VM: {e}")
                self._set_last_error(str(e))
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
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(["start", "--id", vm_id], timeout=30)
                with self._lock:
                    if vm_id in self.vms:
                        self.vms[vm_id].status = VmStatus.RUNNING
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to start VM: {e}")
            finally:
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
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to stop VM: {e}")
            finally:
                self._notify()
                self._dispatch_result_callback(callback, success, error)

        threading.Thread(target=worker, daemon=True).start()

    def delete_vm(
        self,
        vm_id: str,
        callback: Optional[Callable[..., None]] = None,
    ) -> None:
        def worker():
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(["delete", "--id", vm_id], timeout=30)
                with self._lock:
                    self.vms.pop(vm_id, None)
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to delete VM: {e}")
            finally:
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
        callback: Optional[Callable[[bool, Optional[str]], None]] = None,
    ) -> None:
        def worker():
            success = False
            error: Optional[str] = None
            try:
                self._run_core_command(
                    ["snapshot", "--id", vm_id, "create", "--name", name],
                    timeout=60,
                )
                success = True
            except RuntimeError as e:
                error = str(e)
                print(f"Failed to create snapshot: {e}")
            finally:
                self._notify()
                self._dispatch_result_callback(callback, success, error)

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

    def open_console(self, vm_id: str) -> bool:
        """Open the VM console using an available viewer matching the display protocol."""
        try:
            # Get telemetry to find display info
            telemetry = self.get_telemetry(vm_id)
            display = telemetry.get("display")
            if not display:
                print("No display info available for VM")
                return False

            protocol = (display.get("protocol") or "spice").lower()
            host = display.get("host", "127.0.0.1")
            port = display.get("port", 5900)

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
                print(f"Unsupported console display protocol: {protocol}")
                return False

            for viewer_args in viewers:
                try:
                    subprocess.Popen(viewer_args, start_new_session=True)
                    print(f"Launched console viewer: {viewer_args[0]}")
                    return True
                except FileNotFoundError:
                    continue

            if protocol == "spice":
                print("No suitable SPICE viewer found. Install remote-viewer, spicy, or virt-viewer")
            else:
                print("No suitable VNC viewer found. Install vncviewer")
            return False
        except RuntimeError as e:
            print(f"Failed to open console: {e}")
            return False
