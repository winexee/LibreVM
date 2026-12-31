#!/usr/bin/env python3
"""Unit tests for LibreVM state management"""
import json
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "usr" / "share" / "librevm"))

try:
    import librevm_state
    from librevm_state import (
        LibreVMState,
        VmConfig,
        VmStatus,
        NetworkMode,
        FirmwareType,
        OsType,
        IdentityProfile,
        HostInfo,
    )
    STATE_AVAILABLE = True
except ImportError:
    STATE_AVAILABLE = False


def _make_completed_process(stdout="", stderr="", returncode=0):
    proc = MagicMock(spec=subprocess.CompletedProcess)
    proc.stdout = stdout
    proc.stderr = stderr
    proc.returncode = returncode
    return proc


def _immediate_idle_add(func, *args):
    func(*args)
    return 0


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestVmConfig(unittest.TestCase):
    def test_default_config(self):
        vm = VmConfig(id="test", name="Test")
        self.assertEqual(vm.vcpus, 2)
        self.assertEqual(vm.memory_mb, 2048)
        self.assertEqual(vm.disk_size_gb, 20)
        self.assertEqual(vm.network_mode, NetworkMode.USER_NAT)
        self.assertEqual(vm.firmware, FirmwareType.UEFI)
        self.assertEqual(vm.status, VmStatus.STOPPED)

    def test_to_dict_roundtrip(self):
        vm = VmConfig(
            id="test-123",
            name="Test VM",
            os_type=OsType.LINUX,
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=50,
            network_mode=NetworkMode.ISOLATED,
            firmware=FirmwareType.BIOS,
            iso_path="/test.iso",
            identity=IdentityProfile(
                username="user",
                password="pass",
                hostname="testvm",
                authorized_keys=["key1", "key2"],
            ),
        )
        data = vm.to_dict()
        vm2 = VmConfig.from_dict(data)

        self.assertEqual(vm.id, vm2.id)
        self.assertEqual(vm.name, vm2.name)
        self.assertEqual(vm.os_type, vm2.os_type)
        self.assertEqual(vm.vcpus, vm2.vcpus)
        self.assertEqual(vm.memory_mb, vm2.memory_mb)
        self.assertEqual(vm.disk_size_gb, vm2.disk_size_gb)
        self.assertEqual(vm.network_mode, vm2.network_mode)
        self.assertEqual(vm.firmware, vm2.firmware)
        self.assertEqual(vm.iso_path, vm2.iso_path)
        self.assertEqual(vm.identity.username, vm2.identity.username)
        self.assertEqual(vm.identity.password, vm2.identity.password)
        self.assertEqual(vm.identity.hostname, vm2.identity.hostname)
        self.assertEqual(vm.identity.authorized_keys, vm2.identity.authorized_keys)

    def test_status_enum_values(self):
        self.assertEqual(VmStatus.RUNNING.value, "running")
        self.assertEqual(VmStatus.STOPPED.value, "stopped")
        self.assertEqual(VmStatus.PAUSED.value, "paused")
        self.assertEqual(VmStatus.ERROR.value, "error")

    def test_network_mode_enum_values(self):
        self.assertEqual(NetworkMode.USER_NAT.value, "user-nat")
        self.assertEqual(NetworkMode.ISOLATED.value, "isolated")

    def test_firmware_enum_values(self):
        self.assertEqual(FirmwareType.UEFI.value, "uefi")
        self.assertEqual(FirmwareType.BIOS.value, "bios")

    def test_os_type_enum_values(self):
        self.assertEqual(OsType.LINUX.value, "linux")
        self.assertEqual(OsType.WINDOWS.value, "windows")
        self.assertEqual(OsType.BSD.value, "bsd")
        self.assertEqual(OsType.OTHER.value, "other")


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestHostInfo(unittest.TestCase):
    def test_host_info_creation(self):
        hi = HostInfo(
            cpu_cores=8,
            total_memory_mb=16384,
            available_memory_mb=8192,
            kvm_available=True,
            kvm_accessible=True,
            qemu_binary="/usr/bin/qemu-system-x86_64",
            qemu_img_binary="/usr/bin/qemu-img",
            qemu_version="8.0.0",
            ovmf_code_paths=["/usr/share/OVMF/OVMF_CODE.fd"],
            ovmf_vars_paths=["/usr/share/OVMF/OVMF_VARS.fd"],
        )
        self.assertEqual(hi.cpu_cores, 8)
        self.assertEqual(hi.total_memory_mb, 16384)
        self.assertTrue(hi.kvm_available)
        self.assertTrue(hi.kvm_accessible)


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestLibreVMStateSubprocess(unittest.TestCase):
    def setUp(self):
        self.state = LibreVMState(core_binary="/usr/bin/librevm-core")
        self.idle_patcher = patch.object(
            librevm_state.GLib, "idle_add", side_effect=_immediate_idle_add
        )
        self.idle_patcher.start()

    def tearDown(self):
        self.idle_patcher.stop()

    def test_refresh_host_info_with_null_qemu_version(self):
        payload = {
            "cpu_cores": 8,
            "total_memory_mb": 32768,
            "available_memory_mb": 16384,
            "kvm_available": False,
            "kvm_accessible": False,
            "qemu_binary": None,
            "qemu_img_binary": None,
            "qemu_version": None,
            "ovmf_code_paths": [],
            "ovmf_vars_paths": [],
        }
        done = threading.Event()
        self.state.add_callback(done.set)

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps(payload))
            self.state.refresh_host_info()
            self.assertTrue(done.wait(timeout=5), "refresh_host_info callback timed out")

        hi = self.state.host_info
        self.assertIsNotNone(hi)
        self.assertEqual(hi.cpu_cores, 8)
        self.assertEqual(hi.total_memory_mb, 32768)
        self.assertEqual(hi.available_memory_mb, 16384)
        self.assertEqual(hi.qemu_version, "")
        self.assertIsNone(hi.qemu_binary)

    def test_refresh_host_info_with_dict_qemu_version(self):
        payload = {
            "cpu_cores": 12,
            "total_memory_mb": 65536,
            "available_memory_mb": 40960,
            "kvm_available": True,
            "kvm_accessible": True,
            "qemu_binary": "/usr/bin/qemu-system-x86_64",
            "qemu_img_binary": "/usr/bin/qemu-img",
            "qemu_version": {
                "version": "9.1.2",
                "major": 9,
                "minor": 1,
                "patch": 2,
            },
            "ovmf_code_paths": ["/usr/share/OVMF/OVMF_CODE.fd"],
            "ovmf_vars_paths": ["/usr/share/OVMF/OVMF_VARS.fd"],
        }
        done = threading.Event()
        self.state.add_callback(done.set)

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps(payload))
            self.state.refresh_host_info()
            self.assertTrue(done.wait(timeout=5), "refresh_host_info callback timed out")

        hi = self.state.host_info
        self.assertIsNotNone(hi)
        self.assertEqual(hi.qemu_version, "9.1.2")
        self.assertTrue(hi.kvm_available)
        self.assertTrue(hi.kvm_accessible)
        self.assertEqual(hi.ovmf_code_paths, ["/usr/share/OVMF/OVMF_CODE.fd"])
        self.assertEqual(hi.ovmf_vars_paths, ["/usr/share/OVMF/OVMF_VARS.fd"])

    def test_refresh_vms_parses_iso_identity_and_updated_at(self):
        payload = {
            "vms": [
                {
                    "id": "vm-001",
                    "name": "Ubuntu Server",
                    "os_type": "linux",
                    "vcpus": 4,
                    "memory_mb": 4096,
                    "disk_size_gb": 40,
                    "network_mode": "user-nat",
                    "firmware": "uefi",
                    "iso_path": "/isos/ubuntu-24.04.iso",
                    "identity": {
                        "username": "alice",
                        "hostname": "ubuntu-box",
                        "authorized_keys": ["ssh-ed25519 AAAA..."],
                    },
                    "status": "running",
                    "created_at": "2026-12-01T10:00:00Z",
                    "updated_at": "2026-12-13T12:34:56Z",
                }
            ]
        }
        done = threading.Event()
        self.state.add_callback(done.set)

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps(payload))
            self.state.refresh_vms()
            self.assertTrue(done.wait(timeout=5), "refresh_vms callback timed out")

        vm = self.state.get_vm("vm-001")
        self.assertIsNotNone(vm)
        self.assertEqual(vm.name, "Ubuntu Server")
        self.assertEqual(vm.iso_path, "/isos/ubuntu-24.04.iso")
        self.assertEqual(vm.identity.username, "alice")
        self.assertEqual(vm.identity.hostname, "ubuntu-box")
        self.assertEqual(vm.identity.authorized_keys, ["ssh-ed25519 AAAA..."])
        self.assertEqual(vm.updated_at, "2026-12-13T12:34:56Z")
        self.assertEqual(vm.status, VmStatus.RUNNING)

    def test_create_vm_uses_extended_timeout(self):
        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(stdout=json.dumps({"id": "new-vm-id"})),
                _make_completed_process(stdout=json.dumps({"vms": []})),
            ]
            vm_id = self.state.create_vm(
                name="Created VM",
                os_type=OsType.LINUX,
                vcpus=2,
                memory_mb=2048,
                disk_size_gb=20,
            )

        self.assertEqual(vm_id, "new-vm-id")
        create_call = mock_run.call_args_list[0]
        self.assertIn("create", create_call.args[0])
        self.assertGreaterEqual(create_call.kwargs["timeout"], 60)

    def test_vm_lifecycle_and_snapshot_callbacks_success_and_failure(self):
        operations = [
            (
                "start_vm",
                lambda cb: self.state.start_vm("vm-1", callback=cb),
                json.dumps({"pid": 1234}),
                30,
                VmStatus.RUNNING,
            ),
            (
                "stop_vm",
                lambda cb: self.state.stop_vm("vm-1", force=False, callback=cb),
                json.dumps({"success": True}),
                45,
                VmStatus.STOPPED,
            ),
            (
                "delete_vm",
                lambda cb: self.state.delete_vm("vm-1", callback=cb),
                json.dumps({"success": True}),
                30,
                None,
            ),
            (
                "create_snapshot",
                lambda cb: self.state.create_snapshot("vm-1", "snap-1", callback=cb),
                json.dumps({"success": True}),
                60,
                None,
            ),
            (
                "apply_snapshot",
                lambda cb: self.state.apply_snapshot("vm-1", "snap-1", callback=cb),
                json.dumps({"success": True}),
                60,
                None,
            ),
            (
                "delete_snapshot",
                lambda cb: self.state.delete_snapshot("vm-1", "snap-1", callback=cb),
                json.dumps({"success": True}),
                60,
                None,
            ),
        ]

        for op_name, invoker, ok_stdout, min_timeout, expected_status in operations:
            # --- Success path ---
            with self.subTest(operation=op_name, outcome="success"):
                self.state.vms = {
                    "vm-1": VmConfig(
                        id="vm-1",
                        name="Test VM",
                        status=(
                            VmStatus.RUNNING
                            if op_name == "stop_vm"
                            else VmStatus.STOPPED
                        ),
                    )
                }
                done = threading.Event()
                result = {}

                def on_done(success, error):
                    result["success"] = success
                    result["error"] = error
                    done.set()

                with patch("librevm_state.subprocess.run") as mock_run:
                    mock_run.return_value = _make_completed_process(stdout=ok_stdout)
                    invoker(on_done)
                    self.assertTrue(done.wait(timeout=5), f"{op_name} callback timed out")
                    self.assertGreaterEqual(
                        mock_run.call_args.kwargs["timeout"],
                        min_timeout,
                        f"{op_name} timeout must be >= {min_timeout}s",
                    )

                self.assertTrue(result["success"])
                self.assertIsNone(result["error"])
                if expected_status is not None:
                    self.assertEqual(self.state.get_vm("vm-1").status, expected_status)
                if op_name == "delete_vm":
                    self.assertIsNone(self.state.get_vm("vm-1"))

            # --- Failure path ---
            with self.subTest(operation=op_name, outcome="failure"):
                self.state.vms = {"vm-1": VmConfig(id="vm-1", name="Test VM")}
                done = threading.Event()
                result = {}

                def on_fail(success, error):
                    result["success"] = success
                    result["error"] = error
                    done.set()

                with patch("librevm_state.subprocess.run") as mock_run:
                    mock_run.return_value = _make_completed_process(
                        stdout="",
                        stderr=f"{op_name} boom",
                        returncode=1,
                    )
                    invoker(on_fail)
                    self.assertTrue(done.wait(timeout=5), f"{op_name} failure callback timed out")

                self.assertFalse(result["success"])
                self.assertIsNotNone(result["error"])
                self.assertIn(f"{op_name} boom", result["error"])

    def test_open_console_spice_never_calls_vncviewer(self):
        telemetry_json = json.dumps(
            {
                "id": "vm-1",
                "status": "running",
                "display": {
                    "protocol": "spice",
                    "host": "127.0.0.1",
                    "port": 5931,
                },
            }
        )

        # When all SPICE viewers are missing, tries only SPICE viewers and NEVER vncviewer
        with patch("librevm_state.subprocess.run") as mock_run, patch(
            "librevm_state.subprocess.Popen", side_effect=FileNotFoundError
        ) as mock_popen:
            mock_run.return_value = _make_completed_process(stdout=telemetry_json)
            opened = self.state.open_console("vm-1")

        self.assertFalse(opened)
        attempted_bins = [call.args[0][0] for call in mock_popen.call_args_list]
        self.assertEqual(attempted_bins, ["remote-viewer", "spicy", "virt-viewer"])
        self.assertNotIn("vncviewer", attempted_bins)

        # When a SPICE viewer succeeds, returns True with spice:// URI
        with patch("librevm_state.subprocess.run") as mock_run, patch(
            "librevm_state.subprocess.Popen"
        ) as mock_popen:
            mock_run.return_value = _make_completed_process(stdout=telemetry_json)
            opened = self.state.open_console("vm-1")

        self.assertTrue(opened)
        mock_popen.assert_called_once_with(
            ["remote-viewer", "spice://127.0.0.1:5931"], start_new_session=True
        )

    def test_open_console_vnc_calls_vncviewer(self):
        telemetry_json = json.dumps(
            {
                "id": "vm-1",
                "status": "running",
                "display": {
                    "protocol": "vnc",
                    "host": "127.0.0.1",
                    "port": 5905,
                },
            }
        )

        with patch("librevm_state.subprocess.run") as mock_run, patch(
            "librevm_state.subprocess.Popen"
        ) as mock_popen:
            mock_run.return_value = _make_completed_process(stdout=telemetry_json)
            opened = self.state.open_console("vm-1")

        self.assertTrue(opened)
        mock_popen.assert_called_once_with(
            ["vncviewer", "127.0.0.1:5"], start_new_session=True
        )

    def test_open_console_missing_display_returns_false(self):
        telemetry_json = json.dumps(
            {
                "id": "vm-1",
                "status": "stopped",
                "display": None,
            }
        )

        with patch("librevm_state.subprocess.run") as mock_run, patch(
            "librevm_state.subprocess.Popen"
        ) as mock_popen:
            mock_run.return_value = _make_completed_process(stdout=telemetry_json)
            opened = self.state.open_console("vm-1")

        self.assertFalse(opened)
        mock_popen.assert_not_called()


if __name__ == "__main__":
    if not STATE_AVAILABLE:
        print("Skipping state tests: librevm_state not available")
        sys.exit(0)

    unittest.main()
