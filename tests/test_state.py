#!/usr/bin/env python3
"""Unit tests for LibreVM state management"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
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
        NicModel,
        PortForwardRule,
        FirmwareType,
        OsType,
        IdentityProfile,
        HostInfo,
        TaskRecord,
        detect_system_language,
        format_duration,
        generate_random_mac,
        get_host_label,
        get_host_uptime_seconds,
        get_host_user,
        get_hostname,
        get_settings_path,
        get_storage_usage,
        load_settings,
        normalize_language_code,
        normalize_theme,
        read_log_tail,
        resolve_startup_language,
        save_settings,
        validate_mac_address,
        validate_port_forward_rule,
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
class TestHostHelpers(unittest.TestCase):
    def test_host_identity_helpers(self):
        user = get_host_user()
        host = get_hostname()
        label = get_host_label()

        self.assertIsInstance(user, str)
        self.assertTrue(len(user) > 0)
        self.assertIsInstance(host, str)
        self.assertTrue(len(host) > 0)
        self.assertEqual(label, f"{user}@{host}")

    def test_format_duration(self):
        self.assertEqual(format_duration(None), "—")
        self.assertEqual(format_duration(-1), "—")
        self.assertEqual(format_duration(0), "00:00:00")
        self.assertEqual(format_duration(65), "00:01:05")
        self.assertEqual(format_duration(3661), "01:01:01")
        self.assertEqual(format_duration(90061), "1d 01:01:01")

    def test_get_storage_usage_and_uptime(self):
        usage = get_storage_usage()
        for key in (
            "total_bytes",
            "used_bytes",
            "free_bytes",
            "total_gb",
            "used_gb",
            "free_gb",
        ):
            self.assertIn(key, usage)
            self.assertIsInstance(usage[key], int)
        self.assertGreater(usage["total_bytes"], 0)
        self.assertGreaterEqual(usage["total_bytes"], usage["used_bytes"])

        uptime = get_host_uptime_seconds()
        if uptime is not None:
            self.assertIsInstance(uptime, float)
            self.assertGreaterEqual(uptime, 0.0)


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
        with patch("librevm_state.subprocess.run") as mock_run, patch.object(
            self.state, "refresh_vms"
        ):
            mock_run.return_value = _make_completed_process(
                stdout=json.dumps({"id": "new-vm-id"})
            )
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

    def test_reboot_vm_calls_stop_then_start_and_reports_callbacks(self):
        # Success path: stop -> start
        self.state.vms = {
            "vm-1": VmConfig(id="vm-1", name="Web Server", status=VmStatus.RUNNING)
        }
        done = threading.Event()
        result = {}

        def on_done(success, error):
            result["success"] = success
            result["error"] = error
            done.set()

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(stdout=json.dumps({"success": True})),
                _make_completed_process(stdout=json.dumps({"pid": 4321})),
            ]
            self.state.reboot_vm("vm-1", callback=on_done)
            self.assertTrue(done.wait(timeout=5), "reboot_vm callback timed out")

        self.assertTrue(result["success"])
        self.assertIsNone(result["error"])
        self.assertEqual(len(mock_run.call_args_list), 2)
        self.assertEqual(
            mock_run.call_args_list[0].args[0],
            ["/usr/bin/librevm-core", "stop", "--id", "vm-1"],
        )
        self.assertGreaterEqual(mock_run.call_args_list[0].kwargs["timeout"], 45)
        self.assertEqual(
            mock_run.call_args_list[1].args[0],
            ["/usr/bin/librevm-core", "start", "--id", "vm-1"],
        )
        self.assertEqual(self.state.get_vm("vm-1").status, VmStatus.RUNNING)
        self.assertIn("vm-1", self.state.vm_started_at)

        # Failure path: stop succeeds, start fails
        done_fail = threading.Event()
        fail_res = {}

        def on_fail(success, error):
            fail_res["success"] = success
            fail_res["error"] = error
            done_fail.set()

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(stdout=json.dumps({"success": True})),
                _make_completed_process(stdout="", stderr="start failed after stop", returncode=1),
            ]
            self.state.reboot_vm("vm-1", callback=on_fail)
            self.assertTrue(done_fail.wait(timeout=5), "reboot_vm failure callback timed out")

        self.assertFalse(fail_res["success"])
        self.assertIn("start failed after stop", fail_res["error"])
        latest_task = self.state.get_recent_tasks()[0]
        self.assertEqual(latest_task.task, "Reboot VM")
        self.assertEqual(latest_task.status, "failed")
        self.assertIn("start failed after stop", latest_task.result)

    def test_recent_tasks_recording_across_all_operations(self):
        # 1. create_vm success & failure (verifying running -> succeeded / failed transitions)
        observed_running = []

        def create_ok_side_effect(*_args, **_kwargs):
            tasks = self.state.get_recent_tasks()
            if tasks and tasks[0].task == "Create VM" and tasks[0].status == "running":
                observed_running.append(tasks[0].status)
            if "list" in _args[0]:
                return _make_completed_process(stdout=json.dumps({"vms": []}))
            return _make_completed_process(stdout=json.dumps({"id": "vm-new"}))

        with patch("librevm_state.subprocess.run", side_effect=create_ok_side_effect), patch.object(
            self.state, "refresh_vms"
        ):
            self.assertEqual(self.state.create_vm(name="Alpha"), "vm-new")
        self.assertEqual(observed_running, ["running"])
        task = self.state.get_recent_tasks()[0]
        self.assertIsInstance(task, TaskRecord)
        self.assertEqual(task.task, "Create VM")
        self.assertEqual(task.target, "Alpha")
        self.assertEqual(task.initiator, get_host_user())
        self.assertEqual(task.status, "succeeded")
        self.assertEqual(task.result, "Completed")
        self.assertNotEqual(task.completed_at, "—")

        with patch(
            "librevm_state.subprocess.run",
            return_value=_make_completed_process(stderr="disk full", returncode=1),
        ):
            self.assertIsNone(self.state.create_vm(name="Beta"))
        task = self.state.get_recent_tasks()[0]
        self.assertEqual(task.task, "Create VM")
        self.assertEqual(task.status, "failed")
        self.assertIn("disk full", task.result)

        # 2. Async VM & snapshot operations: start, stop, reboot, delete, snapshots
        async_ops = [
            ("Power On VM", lambda cb: self.state.start_vm("vm-1", callback=cb), [json.dumps({"pid": 100})]),
            ("Shut Down VM", lambda cb: self.state.stop_vm("vm-1", force=False, callback=cb), [json.dumps({"success": True})]),
            ("Reboot VM", lambda cb: self.state.reboot_vm("vm-1", callback=cb), [json.dumps({"success": True}), json.dumps({"pid": 101})]),
            ("Delete VM", lambda cb: self.state.delete_vm("vm-1", callback=cb), [json.dumps({"success": True})]),
            ("Create Snapshot", lambda cb: self.state.create_snapshot("vm-1", "s1", callback=cb), [json.dumps({"success": True})]),
            ("Restore Snapshot", lambda cb: self.state.apply_snapshot("vm-1", "s1", callback=cb), [json.dumps({"success": True})]),
            ("Delete Snapshot", lambda cb: self.state.delete_snapshot("vm-1", "s1", callback=cb), [json.dumps({"success": True})]),
        ]

        for expected_task_name, invoker, ok_stdouts in async_ops:
            # Success transition: running -> succeeded
            with self.subTest(task=expected_task_name, outcome="succeeded"):
                self.state.vms = {"vm-1": VmConfig(id="vm-1", name="Node-1", status=VmStatus.RUNNING)}
                done = threading.Event()
                seen_running = []
                responses = iter([_make_completed_process(stdout=s) for s in ok_stdouts])

                def ok_run(*_args, **_kwargs):
                    cur = self.state.get_recent_tasks()
                    if cur and cur[0].task == expected_task_name and cur[0].status == "running":
                        seen_running.append(True)
                    return next(responses)

                with patch("librevm_state.subprocess.run", side_effect=ok_run):
                    invoker(lambda _ok, _err: done.set())
                    self.assertTrue(done.wait(timeout=5))

                self.assertTrue(seen_running, f"{expected_task_name} did not record running state")
                rec = self.state.get_recent_tasks()[0]
                self.assertEqual(rec.task, expected_task_name)
                self.assertIn("Node-1", rec.target)
                self.assertEqual(rec.status, "succeeded")
                self.assertEqual(rec.result, "Completed")
                self.assertNotEqual(rec.completed_at, "—")

            # Failure transition: running -> failed with error detail
            with self.subTest(task=expected_task_name, outcome="failed"):
                self.state.vms = {"vm-1": VmConfig(id="vm-1", name="Node-1", status=VmStatus.RUNNING)}
                done = threading.Event()
                with patch(
                    "librevm_state.subprocess.run",
                    return_value=_make_completed_process(stderr=f"{expected_task_name} err", returncode=1),
                ):
                    invoker(lambda _ok, _err: done.set())
                    self.assertTrue(done.wait(timeout=5))

                rec = self.state.get_recent_tasks()[0]
                self.assertEqual(rec.task, expected_task_name)
                self.assertEqual(rec.status, "failed")
                self.assertIn(f"{expected_task_name} err", rec.result)
                self.assertNotEqual(rec.completed_at, "—")

        # 3. open_console success & failure
        self.state.vms = {"vm-1": VmConfig(id="vm-1", name="Node-1", status=VmStatus.RUNNING)}
        telemetry_ok = json.dumps(
            {"display": {"protocol": "spice", "host": "127.0.0.1", "port": 5920}}
        )
        with patch(
            "librevm_state.subprocess.run",
            return_value=_make_completed_process(stdout=telemetry_ok),
        ), patch("librevm_state.subprocess.Popen"):
            self.assertTrue(self.state.open_console("vm-1"))
        rec = self.state.get_recent_tasks()[0]
        self.assertEqual(rec.task, "Open Console")
        self.assertEqual(rec.target, "Node-1")
        self.assertEqual(rec.status, "succeeded")
        self.assertIn("remote-viewer", rec.result)

        with patch(
            "librevm_state.subprocess.run",
            return_value=_make_completed_process(stdout=json.dumps({"display": None})),
        ):
            self.assertFalse(self.state.open_console("vm-1"))
        rec = self.state.get_recent_tasks()[0]
        self.assertEqual(rec.task, "Open Console")
        self.assertEqual(rec.status, "failed")
        self.assertIn("No display info", rec.result)

    def test_multi_vm_independent_runtime_tracking_and_telemetry(self):
        now = time.monotonic()
        self.state.vms = {
            "vm-a": VmConfig(id="vm-a", name="App-A", status=VmStatus.RUNNING),
            "vm-b": VmConfig(id="vm-b", name="App-B", status=VmStatus.RUNNING),
            "vm-c": VmConfig(id="vm-c", name="Idle-C", status=VmStatus.STOPPED),
        }
        self.state.vm_started_at = {
            "vm-a": now - 305.0,
            "vm-b": now - 3723.0,
        }

        # Verify independent uptimes for 2 running VMs vs stopped VM
        uptime_a = self.state.get_vm_uptime("vm-a")
        uptime_b = self.state.get_vm_uptime("vm-b")
        self.assertTrue(uptime_a.startswith("00:05:"))
        self.assertTrue(uptime_b.startswith("01:02:"))
        self.assertNotEqual(uptime_a, uptime_b)
        self.assertEqual(self.state.get_vm_uptime("vm-c"), "—")

        # Poll telemetry for running VMs and verify independent display labels
        telemetry_done = threading.Event()
        self.state.add_callback(telemetry_done.set)

        def telemetry_side_effect(cmd, **_kwargs):
            if "vm-a" in cmd:
                return _make_completed_process(
                    stdout=json.dumps(
                        {"display": {"protocol": "spice", "host": "127.0.0.1", "port": 5911}}
                    )
                )
            if "vm-b" in cmd:
                return _make_completed_process(
                    stdout=json.dumps(
                        {"display": {"protocol": "vnc", "host": "127.0.0.1", "port": 5905}}
                    )
                )
            raise AssertionError(f"Unexpected telemetry call for non-running VM: {cmd}")

        with patch("librevm_state.subprocess.run", side_effect=telemetry_side_effect):
            self.state.refresh_running_telemetry()
            self.assertTrue(telemetry_done.wait(timeout=5))

        self.assertEqual(self.state.get_vm_console_label("vm-a"), "spice:5911")
        self.assertEqual(self.state.get_vm_console_label("vm-b"), "vnc:5905")
        self.assertEqual(self.state.get_vm_console_label("vm-c"), "—")

        # Stopping vm-a must NOT clear vm-b's uptime or display info
        stop_done = threading.Event()
        with patch(
            "librevm_state.subprocess.run",
            return_value=_make_completed_process(stdout=json.dumps({"success": True})),
        ):
            self.state.stop_vm("vm-a", callback=lambda _ok, _err: stop_done.set())
            self.assertTrue(stop_done.wait(timeout=5))

        self.assertEqual(self.state.get_vm("vm-a").status, VmStatus.STOPPED)
        self.assertNotIn("vm-a", self.state.vm_started_at)
        self.assertNotIn("vm-a", self.state.vm_displays)
        self.assertEqual(self.state.get_vm_uptime("vm-a"), "—")
        self.assertEqual(self.state.get_vm_console_label("vm-a"), "—")

        # vm-b remains running with intact uptime and console label
        self.assertEqual(self.state.get_vm("vm-b").status, VmStatus.RUNNING)
        self.assertIn("vm-b", self.state.vm_started_at)
        self.assertIn("vm-b", self.state.vm_displays)
        self.assertTrue(self.state.get_vm_uptime("vm-b").startswith("01:02:"))
        self.assertEqual(self.state.get_vm_console_label("vm-b"), "vnc:5905")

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

    def test_open_console_native_windows_gtk_and_sdl_display(self):
        self.state.vms = {"vm-1": VmConfig(id="vm-1", name="WinVM", status=VmStatus.RUNNING)}
        for proto in ("gtk", "sdl"):
            with self.subTest(protocol=proto):
                telemetry_json = json.dumps(
                    {
                        "id": "vm-1",
                        "status": "running",
                        "display": {"protocol": proto, "host": "127.0.0.1", "port": 0},
                    }
                )
                with patch("librevm_state.subprocess.run") as mock_run, patch(
                    "librevm_state.subprocess.Popen"
                ) as mock_popen:
                    mock_run.return_value = _make_completed_process(stdout=telemetry_json)
                    opened = self.state.open_console("vm-1")

                self.assertTrue(opened)
                mock_popen.assert_not_called()
                self.assertEqual(self.state.get_vm_console_label("vm-1"), f"native:{proto}")

    def test_create_vm_passwordless_sudo_opt_in_only(self):
        with patch("librevm_state.subprocess.run") as mock_run, patch.object(
            self.state, "refresh_vms"
        ):
            mock_run.return_value = _make_completed_process(stdout=json.dumps({"id": "vm-1"}))
            self.state.create_vm(name="Default Sudo")
            default_cmd = mock_run.call_args.args[0]
            self.assertNotIn("--passwordless-sudo", default_cmd)
            self.assertNotIn("--os-profile", default_cmd)

            self.state.create_vm(name="Opt-In Sudo", passwordless_sudo=True, os_profile="windows-11")
            optin_cmd = mock_run.call_args.args[0]
            self.assertIn("--passwordless-sudo", optin_cmd)
            self.assertIn("--os-profile", optin_cmd)
            self.assertEqual(optin_cmd[optin_cmd.index("--os-profile") + 1], "windows-11")

    def test_host_info_parses_storage_free_space_and_vm_os_profile_roundtrip(self):
        host_json = json.dumps(
            {
                "cpu_cores": 8,
                "total_memory_mb": 16384,
                "available_memory_mb": 12000,
                "storage_free_bytes": 107374182400,
                "storage_free_gb": 100.0,
                "kvm_available": True,
                "kvm_accessible": True,
                "qemu_version": "10.1.0",
                "ovmf_code_paths": [],
                "ovmf_vars_paths": [],
            }
        )
        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=host_json)
            done = threading.Event()
            self.state.add_callback(done.set)
            self.state.refresh_host_info()
            self.assertTrue(done.wait(timeout=3.0))

        self.assertIsNotNone(self.state.host_info)
        self.assertEqual(self.state.host_info.storage_free_bytes, 107374182400)
        self.assertAlmostEqual(self.state.host_info.storage_free_gb, 100.0)

        vm = VmConfig.from_dict({"id": "vm-p1", "name": "Win11", "os_type": "windows", "os_profile": "windows-11"})
        self.assertEqual(vm.os_profile, "windows-11")
        self.assertEqual(vm.to_dict()["os_profile"], "windows-11")
        legacy = VmConfig.from_dict({"id": "vm-p2", "name": "Legacy"})
        self.assertIsNone(legacy.os_profile)

    def test_pause_resume_and_set_link_ipc_and_recent_tasks(self):
        self.state.vms = {
            "vm-1": VmConfig(id="vm-1", name="Lab Box", status=VmStatus.RUNNING, link_up=True)
        }
        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps({"success": True}))

            done = threading.Event()
            self.state.pause_vm("vm-1", callback=lambda ok, err: done.set())
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(self.state.vms["vm-1"].status, VmStatus.PAUSED)
            self.assertIn("pause", mock_run.call_args.args[0])

            done.clear()
            self.state.resume_vm("vm-1", callback=lambda ok, err: done.set())
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(self.state.vms["vm-1"].status, VmStatus.RUNNING)
            self.assertIn("resume", mock_run.call_args.args[0])

            done.clear()
            self.state.set_link("vm-1", False, callback=lambda ok, err: done.set())
            self.assertTrue(done.wait(timeout=3.0))
            self.assertFalse(self.state.vms["vm-1"].link_up)
            self.assertIn("set-link", mock_run.call_args.args[0])
            self.assertIn("--down", mock_run.call_args.args[0])

        task_names = [t.task for t in self.state.get_recent_tasks()]
        self.assertIn("Pause VM", task_names)
        self.assertIn("Resume VM", task_names)
        self.assertIn("Disconnect NIC", task_names)

    def test_update_vm_boot_order_nic_mac_and_port_forwards(self):
        self.state.vms = {"vm-1": VmConfig(id="vm-1", name="Net Box", status=VmStatus.STOPPED)}
        rule = PortForwardRule(name="ssh", protocol="tcp", host_ip="127.0.0.1", host_port=2222, guest_port=22)
        self.assertIsNone(validate_port_forward_rule(rule))
        self.assertIsNotNone(validate_mac_address(generate_random_mac()))
        self.assertIsNone(validate_mac_address("01:00:5e:00:00:01"))

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps({"success": True}))
            done = threading.Event()
            self.state.update_vm(
                vm_id="vm-1",
                boot_order=["disk", "cdrom", "network"],
                network_mode=NetworkMode.USER_NAT,
                nic_model=NicModel.E1000E,
                mac_address="52:54:00:aa:bb:cc",
                port_forwards=[rule],
                link_up=False,
                callback=lambda ok, err: done.set(),
            )
            self.assertTrue(done.wait(timeout=3.0))
            cmd = mock_run.call_args.args[0]
            self.assertIn("--boot-order", cmd)
            self.assertEqual(cmd[cmd.index("--boot-order") + 1], "disk,cdrom,network")
            self.assertIn("--nic-model", cmd)
            self.assertEqual(cmd[cmd.index("--nic-model") + 1], "e1000e")
            self.assertIn("--mac", cmd)
            self.assertEqual(cmd[cmd.index("--mac") + 1], "52:54:00:aa:bb:cc")
            self.assertIn("--clear-port-forwards", cmd)
            self.assertIn("--add-port-forward", cmd)
            self.assertIn("ssh:tcp:127.0.0.1:2222:22", cmd)
            self.assertIn("--link-down", cmd)

    def test_diagnostics_zip_redacts_secrets_and_reads_bounded_logs(self):
        import zipfile

        secret_pw = "SuperSecretPass!99"
        secret_hash = "$6$rounds=5000$saltsalt$VERYSECRETHASHVALUE123456"
        secret_ssh = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAISecretKeyBlobHere alice@workstation"

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            startup_log = td_path / "startup.log"
            big_prefix = ("X" * 1024 + "\n") * 140
            startup_log.write_text(
                big_prefix
                + f"Loading C:\\Users\\alice\\secret.iso and /home/alice/private {secret_hash}\n",
                encoding="utf-8",
            )
            tail = read_log_tail(startup_log, max_bytes=4096)
            self.assertIn("truncated to last 4096 bytes", tail)
            self.assertLessEqual(len(tail), 4200)

            vms_dir = td_path / "vms"
            vm_dir = vms_dir / "vm-diag-1"
            vm_dir.mkdir(parents=True)
            (vm_dir / "qemu-stderr.log").write_text(
                f"qemu: failed opening /home/alice/disk.qcow2 with key {secret_ssh}\n",
                encoding="utf-8",
            )

            self.state.host_info = HostInfo(
                cpu_cores=8,
                total_memory_mb=16384,
                available_memory_mb=8192,
                storage_free_gb=120.5,
                qemu_binary="C:\\Users\\alice\\qemu\\qemu-system-x86_64.exe",
            )
            self.state.vms = {
                "vm-diag-1": VmConfig(
                    id="vm-diag-1",
                    name="Prod VM",
                    iso_path="C:\\Users\\alice\\Downloads\\ubuntu-24.04.iso",
                    identity=IdentityProfile(
                        username="alice_admin",
                        password=secret_pw,
                        hostname="prod-vm",
                        authorized_keys=[secret_ssh],
                    ),
                )
            }

            zip_out = td_path / "diag.zip"
            with patch("librevm_state.get_default_vms_dir", return_value=vms_dir):
                exported = self.state.export_diagnostics_zip(
                    zip_out, vm_id="vm-diag-1", startup_log_path=startup_log
                )

            self.assertTrue(exported.is_file())
            with zipfile.ZipFile(exported, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("diagnostics-meta.json", names)
                self.assertIn("host-info.json", names)
                self.assertIn("vms-redacted.json", names)
                self.assertIn("recent-tasks.json", names)
                self.assertIn("startup.log", names)
                self.assertIn("vm-vm-diag-1-qemu-stderr.log", names)

                for member in names:
                    content = zf.read(member).decode("utf-8")
                    self.assertNotIn(secret_pw, content, f"password leaked in {member}")
                    self.assertNotIn(secret_hash, content, f"hash leaked in {member}")
                    self.assertNotIn("AAAAC3NzaC1lZDI1NTE5", content, f"ssh key leaked in {member}")
                    self.assertNotIn("alice_admin", content, f"username leaked in {member}")
                    self.assertNotIn("C:\\Users\\alice", content, f"win home path leaked in {member}")
                    self.assertNotIn("/home/alice", content, f"unix home path leaked in {member}")

                vms_json = json.loads(zf.read("vms-redacted.json").decode("utf-8"))
                self.assertEqual(vms_json["vms"][0]["iso_path"], "<REDACTED_DIR>/ubuntu-24.04.iso")
                self.assertEqual(vms_json["vms"][0]["identity"]["username"], "<REDACTED>")

                # Cross-platform basename extraction works for both Windows and POSIX paths
                self.assertEqual(
                    librevm_state.redact_vm_dict({"iso_path": "/home/alice/isos/debian-12.iso"})["iso_path"],
                    "<REDACTED_DIR>/debian-12.iso",
                )
                self.assertEqual(
                    librevm_state.redact_vm_dict({"iso_path": "C:\\Users\\alice\\Downloads\\win11.iso"})["iso_path"],
                    "<REDACTED_DIR>/win11.iso",
                )

    def test_update_vm_success_eject_and_failure_with_recent_tasks(self):
        self.state.vms = {
            "vm-1": VmConfig(
                id="vm-1",
                name="App Server",
                vcpus=2,
                memory_mb=2048,
                disk_size_gb=20,
                firmware=FirmwareType.UEFI,
                iso_path="/isos/old.iso",
                status=VmStatus.STOPPED,
            )
        }

        # 1. Success update with vCPU, RAM, disk grow, firmware, and ISO attach
        updated_payload = {
            "success": True,
            "vm": {
                "id": "vm-1",
                "name": "App Server",
                "os_type": "linux",
                "vcpus": 4,
                "memory_mb": 4096,
                "disk_size_gb": 40,
                "network_mode": "user-nat",
                "firmware": "bios",
                "iso_path": "/isos/new.iso",
                "identity": {"username": "user", "hostname": "librevm", "authorized_keys": []},
                "status": "stopped",
                "created_at": "2026-12-01T10:00:00Z",
                "updated_at": "2027-01-01T12:00:00Z",
            },
        }
        done = threading.Event()
        res = {}

        def on_done(ok, err):
            res["ok"] = ok
            res["err"] = err
            done.set()

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps(updated_payload))
            self.state.update_vm(
                "vm-1",
                vcpus=4,
                memory_mb=4096,
                disk_size_gb=40,
                firmware=FirmwareType.BIOS,
                iso_path="/isos/new.iso",
                callback=on_done,
            )
            self.assertTrue(done.wait(timeout=5))

        self.assertTrue(res["ok"])
        self.assertIsNone(res["err"])
        cmd = mock_run.call_args.args[0]
        self.assertEqual(
            cmd,
            [
                "/usr/bin/librevm-core",
                "update",
                "--id",
                "vm-1",
                "--vcpus",
                "4",
                "--memory-mb",
                "4096",
                "--disk-size-gb",
                "40",
                "--firmware",
                "bios",
                "--iso",
                "/isos/new.iso",
            ],
        )
        self.assertGreaterEqual(mock_run.call_args.kwargs["timeout"], 60)

        vm = self.state.get_vm("vm-1")
        self.assertEqual(vm.vcpus, 4)
        self.assertEqual(vm.memory_mb, 4096)
        self.assertEqual(vm.disk_size_gb, 40)
        self.assertEqual(vm.firmware, FirmwareType.BIOS)
        self.assertEqual(vm.iso_path, "/isos/new.iso")

        task = self.state.get_recent_tasks()[0]
        self.assertEqual(task.task, "Update VM")
        self.assertEqual(task.target, "App Server")
        self.assertEqual(task.status, "succeeded")

        # 2. Eject ISO
        done_eject = threading.Event()
        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps({"success": True}))
            self.state.update_vm("vm-1", eject_iso=True, callback=lambda _ok, _err: done_eject.set())
            self.assertTrue(done_eject.wait(timeout=5))
        self.assertIn("--eject-iso", mock_run.call_args.args[0])
        self.assertIsNone(self.state.get_vm("vm-1").iso_path)

        # 3. Failure (e.g. running VM / disk shrink rejected)
        done_fail = threading.Event()
        fail_res = {}

        def on_fail(ok, err):
            fail_res["ok"] = ok
            fail_res["err"] = err
            done_fail.set()

        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(
                stderr="VM is running; shut it down first", returncode=1
            )
            self.state.update_vm("vm-1", vcpus=8, callback=on_fail)
            self.assertTrue(done_fail.wait(timeout=5))

        self.assertFalse(fail_res["ok"])
        self.assertIn("shut it down first", fail_res["err"])
        fail_task = self.state.get_recent_tasks()[0]
        self.assertEqual(fail_task.task, "Update VM")
        self.assertEqual(fail_task.status, "failed")

    def test_clone_vm_full_and_linked_and_backing_vm_id_roundtrip(self):
        vm = VmConfig.from_dict(
            {
                "id": "vm-clone-1",
                "name": "Clone Linked",
                "backing_vm_id": "vm-base-1",
            }
        )
        self.assertEqual(vm.backing_vm_id, "vm-base-1")
        self.assertEqual(vm.to_dict()["backing_vm_id"], "vm-base-1")

        self.state.vms = {
            "vm-base-1": VmConfig(id="vm-base-1", name="Base Box", status=VmStatus.STOPPED)
        }

        with patch("librevm_state.subprocess.run") as mock_run:
            # Full clone
            mock_run.return_value = _make_completed_process(
                stdout=json.dumps(
                    {
                        "id": "vm-full-1",
                        "linked": False,
                        "vm": {"id": "vm-full-1", "name": "Full Copy", "status": "stopped"},
                    }
                )
            )
            done = threading.Event()
            res = {}

            def on_full(new_id, err):
                res["id"] = new_id
                res["err"] = err
                done.set()

            self.state.clone_vm("vm-base-1", "Full Copy", linked=False, callback=on_full)
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(res["id"], "vm-full-1")
            self.assertIsNone(res["err"])
            cmd = mock_run.call_args.args[0]
            self.assertIn("clone", cmd)
            self.assertNotIn("--linked", cmd)
            self.assertIn("vm-full-1", self.state.vms)

            # Linked clone
            mock_run.return_value = _make_completed_process(
                stdout=json.dumps(
                    {
                        "success": True,
                        "linked": True,
                        "vm": {
                            "id": "vm-linked-1",
                            "name": "Linked Copy",
                            "backing_vm_id": "vm-base-1",
                            "status": "stopped",
                        },
                    }
                )
            )
            done.clear()
            self.state.clone_vm("vm-base-1", "Linked Copy", linked=True, callback=on_full)
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(res["id"], "vm-linked-1")
            self.assertIn("--linked", mock_run.call_args.args[0])
            self.assertEqual(self.state.vms["vm-linked-1"].backing_vm_id, "vm-base-1")

        task_names = [t.task for t in self.state.get_recent_tasks()]
        self.assertIn("Clone VM (Full)", task_names)
        self.assertIn("Clone VM (Linked)", task_names)

    def test_import_disk_check_disk_and_create_vm_import_disk(self):
        self.state.vms = {
            "vm-1": VmConfig(id="vm-1", name="Disk Box", status=VmStatus.STOPPED)
        }
        with patch("librevm_state.subprocess.run") as mock_run, patch.object(
            self.state, "refresh_vms"
        ):
            mock_run.return_value = _make_completed_process(stdout=json.dumps({"id": "vm-imp"}))
            self.state.create_vm(name="Imported VM", import_disk="/tmp/source.vdi")
            cmd = mock_run.call_args.args[0]
            self.assertIn("--import-disk", cmd)
            self.assertEqual(cmd[cmd.index("--import-disk") + 1], "/tmp/source.vdi")

            # import_disk on existing VM
            mock_run.return_value = _make_completed_process(
                stdout=json.dumps(
                    {
                        "success": True,
                        "vm": {"id": "vm-1", "name": "Disk Box", "disk_size_gb": 40},
                        "disk": {
                            "actual_size_bytes": 1073741824,
                            "virtual_size_bytes": 42949672960,
                        },
                    }
                )
            )
            done = threading.Event()
            imp_ok = {}

            def on_imp(ok, err):
                imp_ok["ok"] = ok
                imp_ok["err"] = err
                done.set()

            self.state.import_disk("vm-1", "/tmp/disk.vmdk", callback=on_imp)
            self.assertTrue(done.wait(timeout=3.0))
            self.assertTrue(imp_ok["ok"])
            self.assertEqual(self.state.vms["vm-1"].disk_size_gb, 40)
            self.assertEqual(self.state.vm_disk_info["vm-1"]["actual_size_bytes"], 1073741824)
            self.assertIn("import-disk", mock_run.call_args.args[0])

            # check_disk
            mock_run.return_value = _make_completed_process(
                stdout=json.dumps(
                    {
                        "success": True,
                        "check": {"clean": True, "corruptions": 0, "leaks": 0},
                    }
                )
            )
            done.clear()
            chk_res = {}

            def on_chk(data, err):
                chk_res["data"] = data
                chk_res["err"] = err
                done.set()

            self.state.check_disk("vm-1", callback=on_chk)
            self.assertTrue(done.wait(timeout=3.0))
            self.assertTrue(chk_res["data"]["clean"])
            self.assertIsNone(chk_res["err"])
            self.assertIn("check-disk", mock_run.call_args.args[0])

        task_names = [t.task for t in self.state.get_recent_tasks()]
        self.assertIn("Import Disk", task_names)
        self.assertIn("Check Disk", task_names)

    def test_snapshot_create_with_description_and_edit_note(self):
        self.state.vms = {
            "vm-1": VmConfig(id="vm-1", name="Snap Box", status=VmStatus.STOPPED)
        }
        with patch("librevm_state.subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(stdout=json.dumps({"success": True}))
            done = threading.Event()
            self.state.create_snapshot(
                "vm-1",
                "pre-upgrade",
                description="Clean OS baseline",
                callback=lambda ok, err: done.set(),
            )
            self.assertTrue(done.wait(timeout=3.0))
            create_cmd = mock_run.call_args.args[0]
            self.assertIn("--description", create_cmd)
            self.assertEqual(create_cmd[create_cmd.index("--description") + 1], "Clean OS baseline")

            done.clear()
            self.state.edit_snapshot(
                "vm-1",
                "pre-upgrade",
                "Updated note",
                callback=lambda ok, err: done.set(),
            )
            self.assertTrue(done.wait(timeout=3.0))
            edit_cmd = mock_run.call_args.args[0]
            self.assertIn("edit", edit_cmd)
            self.assertIn("--description", edit_cmd)
            self.assertEqual(edit_cmd[edit_cmd.index("--description") + 1], "Updated note")

        task_names = [t.task for t in self.state.get_recent_tasks()]
        self.assertIn("Create Snapshot", task_names)
        self.assertIn("Edit Snapshot Note", task_names)

    def test_live_resource_samplers_and_screendump_cleanup(self):
        # 1. HostResourceSampler records bounded history
        host_sample = self.state.host_sampler.sample()
        self.assertIn("cpu_pct", host_sample)
        self.assertIn("ram_pct", host_sample)
        self.assertGreaterEqual(len(self.state.host_sampler.cpu_history), 1)

        # 2. ProcessResourceSampler computes CPU% & RSS on consecutive samples
        with patch(
            "librevm_state._read_process_cpu_and_rss",
            side_effect=[(10.0, 512 * 1024 * 1024), (11.0, 1024 * 1024 * 1024)],
        ), patch("librevm_state.time.monotonic", side_effect=[100.0, 102.0]):
            s1 = self.state.proc_sampler.sample_pid(4242, host_cores=8, vm_vcpus=2, alloc_mb=2048)
            s2 = self.state.proc_sampler.sample_pid(4242, host_cores=8, vm_vcpus=2, alloc_mb=2048)
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)
        self.assertAlmostEqual(s2["rss_mb"], 1024.0, places=1)
        self.assertAlmostEqual(s2["ram_pct"], 50.0, places=1)
        self.assertAlmostEqual(s2["cpu_vcpu_pct"], 25.0, places=1)
        self.assertAlmostEqual(s2["cpu_host_pct"], 6.2, places=1)

        # 3. capture_vm_screendump reads PPM bytes and deletes temp file
        captured = {}
        done = threading.Event()
        created_paths = []

        def fake_run(cmd, **_kwargs):
            out_path = Path(cmd[cmd.index("--output") + 1])
            created_paths.append(out_path)
            out_path.write_bytes(b"P6\n2 2\n255\n" + b"\x00\x80\xff" * 4)
            return _make_completed_process(stdout=json.dumps({"success": True}))

        with patch("librevm_state.subprocess.run", side_effect=fake_run):
            self.state.capture_vm_screendump(
                "vm-1",
                callback=lambda vid, data: (captured.update({"id": vid, "data": data}), done.set()),
            )
            self.assertTrue(done.wait(timeout=3.0))

        self.assertEqual(captured["id"], "vm-1")
        self.assertTrue(captured["data"].startswith(b"P6\n"))
        self.assertEqual(len(created_paths), 1)
        self.assertFalse(created_paths[0].exists(), "Temp screendump PPM must be cleaned up")


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestSettingsAndStartupLocale(unittest.TestCase):
    def test_normalize_language_and_theme(self):
        self.assertEqual(normalize_language_code("tr"), "tr")
        self.assertEqual(normalize_language_code("tr_TR.UTF-8"), "tr")
        self.assertEqual(normalize_language_code("Turkish_Türkiye"), "tr")
        self.assertEqual(normalize_language_code("Turkish_Turkey.1254"), "tr")
        self.assertEqual(normalize_language_code("en_US.UTF-8"), "en")
        self.assertEqual(normalize_language_code("English_United States"), "en")
        self.assertIsNone(normalize_language_code("C"))
        self.assertIsNone(normalize_language_code("POSIX"))
        self.assertIsNone(normalize_language_code(""))
        self.assertIsNone(normalize_language_code(None))

        self.assertEqual(normalize_theme("system"), "system")
        self.assertEqual(normalize_theme("LIGHT"), "light")
        self.assertEqual(normalize_theme("dark"), "dark")
        self.assertEqual(normalize_theme("invalid"), "system")

    def test_settings_persistence_roundtrip_and_corrupt_fallback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_file = Path(tmpdir) / "LibreVM" / "settings.json"
            self.assertEqual(
                load_settings(settings_file),
                {"language": None, "theme": "system", "sidebar_width": 240},
            )

            self.assertTrue(
                save_settings({"language": "tr", "theme": "dark", "sidebar_width": 310}, settings_file)
            )
            self.assertTrue(settings_file.is_file())
            self.assertEqual(
                load_settings(settings_file),
                {"language": "tr", "theme": "dark", "sidebar_width": 310},
            )

            # Out-of-range sidebar_width is clamped safely to [180, 420]
            self.assertTrue(
                save_settings({"language": "en", "theme": "light", "sidebar_width": 900}, settings_file)
            )
            self.assertEqual(
                load_settings(settings_file),
                {"language": "en", "theme": "light", "sidebar_width": 420},
            )
            self.assertTrue(
                save_settings({"language": "en", "theme": "light", "sidebar_width": 50}, settings_file)
            )
            self.assertEqual(
                load_settings(settings_file),
                {"language": "en", "theme": "light", "sidebar_width": 180},
            )

            # Corrupt file falls back cleanly to defaults
            settings_file.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(
                load_settings(settings_file),
                {"language": None, "theme": "system", "sidebar_width": 240},
            )

    def test_settings_path_platform_locations(self):
        with patch.dict(os.environ, {"LIBREVM_SETTINGS_PATH": "/custom/settings.json"}, clear=False):
            self.assertEqual(get_settings_path(), Path("/custom/settings.json"))

        with patch.dict(os.environ, {"APPDATA": r"C:\Users\Test\AppData\Roaming"}, clear=False):
            env_without = {k: v for k, v in os.environ.items() if k != "LIBREVM_SETTINGS_PATH"}
            with patch.dict(os.environ, env_without, clear=True), patch.object(
                librevm_state.sys, "platform", "win32"
            ):
                p = get_settings_path()
                self.assertTrue(str(p).endswith(os.path.join("LibreVM", "settings.json")))

        env_linux = {"XDG_CONFIG_HOME": "/home/test/.config"}
        with patch.dict(os.environ, env_linux, clear=True), patch.object(
            librevm_state.sys, "platform", "linux"
        ):
            self.assertEqual(get_settings_path(), Path("/home/test/.config/librevm/settings.json"))

    def test_startup_language_priority_saved_overrides_system(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_file = Path(tmpdir) / "settings.json"

            # 1. No saved preference -> detects Turkish system locale (Windows-style Turkish_Türkiye)
            with patch.dict(os.environ, {}, clear=True), patch.object(
                librevm_state.locale, "getlocale", return_value=("Turkish_Türkiye", "1254")
            ):
                self.assertEqual(detect_system_language(), "tr")
                self.assertEqual(resolve_startup_language(settings_file), "tr")

            # 2. No saved preference -> detects tr_TR via LANG
            with patch.dict(os.environ, {"LANG": "tr_TR.UTF-8"}, clear=True), patch.object(
                librevm_state.locale, "getlocale", return_value=("en_US", "UTF-8")
            ):
                self.assertEqual(resolve_startup_language(settings_file), "tr")

            # 3. Saved preference 'en' MUST override Turkish system locale
            save_settings({"language": "en", "theme": "system"}, settings_file)
            with patch.dict(os.environ, {"LANG": "tr_TR.UTF-8"}, clear=True), patch.object(
                librevm_state.locale, "getlocale", return_value=("Turkish_Türkiye", "1254")
            ):
                self.assertEqual(resolve_startup_language(settings_file), "en")

            # 4. Saved preference 'tr' MUST override English system locale
            save_settings({"language": "tr", "theme": "dark"}, settings_file)
            with patch.dict(os.environ, {"LANG": "en_US.UTF-8"}, clear=True), patch.object(
                librevm_state.locale, "getlocale", return_value=("en_US", "UTF-8")
            ):
                self.assertEqual(resolve_startup_language(settings_file), "tr")


if __name__ == "__main__":
    if not STATE_AVAILABLE:
        print("Skipping state tests: librevm_state not available")
        sys.exit(0)

    unittest.main()
