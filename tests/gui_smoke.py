#!/usr/bin/env python3
"""GUI Smoke Test for LibreVM"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "usr" / "share" / "librevm"))

try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Gtk, Adw, GLib
    GI_AVAILABLE = True
except (ImportError, ValueError):
    GI_AVAILABLE = False

try:
    from librevm_state import LibreVMState, VmConfig, VmStatus, NetworkMode, FirmwareType, OsType, IdentityProfile
    STATE_AVAILABLE = True
except ImportError:
    STATE_AVAILABLE = False


@unittest.skipUnless(GI_AVAILABLE, "GTK4/Libadwaita not available")
class TestGuiSmoke(unittest.TestCase):
    def setUp(self):
        self.app = Adw.Application(application_id="org.librevm.Test", flags=0)
        self.window = None

    def test_window_creation(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        self.assertIsNotNone(self.window)
        self.assertEqual(self.window.get_default_size(), (1200, 800))

    def test_split_view_exists(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        self.assertIsNotNone(self.window.split_view)

    def test_sidebar_exists(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        sidebar = self.window.split_view.get_sidebar()
        self.assertIsNotNone(sidebar)

    def test_content_stack_exists(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        self.assertIsNotNone(self.window.content_stack)

    def test_overview_page_exists(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        overview = self.window.content_stack.get_child_by_name("overview")
        self.assertIsNotNone(overview)

    def test_update_overview(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        # Test that _update_overview runs without AttributeError
        self.window._update_overview()

    def test_update_ui(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        # Test that _update_ui runs without errors
        self.window._update_ui()

    def test_wizard_page_exists(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        wizard = self.window.content_stack.get_child_by_name("wizard")
        self.assertIsNotNone(wizard)

    def test_detail_page_exists(self):
        from librevm_gui import LibreVMWindow
        self.window = LibreVMWindow(self.app)
        detail = self.window.content_stack.get_child_by_name("detail")
        self.assertIsNotNone(detail)


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestStateManagement(unittest.TestCase):
    def setUp(self):
        self.state = LibreVMState(core_binary="echo")

    def test_initial_state(self):
        self.assertEqual(len(self.state.get_all_vms()), 0)
        self.assertIsNone(self.state.host_info)

    def test_vm_config_creation(self):
        vm = VmConfig(
            id="test-123",
            name="Test VM",
            os_type=OsType.LINUX,
            vcpus=2,
            memory_mb=2048,
            disk_size_gb=20,
            network_mode=NetworkMode.USER_NAT,
            firmware=FirmwareType.UEFI,
        )
        self.assertEqual(vm.id, "test-123")
        self.assertEqual(vm.name, "Test VM")
        self.assertEqual(vm.status, VmStatus.STOPPED)

    def test_vm_config_to_dict(self):
        vm = VmConfig(
            id="test-123",
            name="Test VM",
            os_type=OsType.LINUX,
            vcpus=2,
            memory_mb=2048,
            disk_size_gb=20,
            network_mode=NetworkMode.USER_NAT,
            firmware=FirmwareType.UEFI,
            identity=IdentityProfile(
                username="testuser",
                password="secret",
                hostname="testvm",
                authorized_keys=[],
            )
        )
        data = vm.to_dict()
        self.assertEqual(data["id"], "test-123")
        self.assertEqual(data["name"], "Test VM")
        self.assertEqual(data["identity"]["username"], "testuser")

    def test_vm_config_from_dict(self):
        data = {
            "id": "test-456",
            "name": "Another VM",
            "os_type": "windows",
            "vcpus": 4,
            "memory_mb": 4096,
            "disk_size_gb": 50,
            "network_mode": "isolated",
            "firmware": "bios",
            "iso_path": "/path/to/iso",
            "identity": {
                "username": "admin",
                "password": "pass",
                "hostname": "winvm",
                "authorized_keys": ["ssh-rsa KEY"],
            },
            "status": "running",
            "created_at": "2024-01-01T00:00:00Z",
            "updated_at": "2024-01-01T00:00:00Z",
        }
        vm = VmConfig.from_dict(data)
        self.assertEqual(vm.id, "test-456")
        self.assertEqual(vm.os_type, OsType.WINDOWS)
        self.assertEqual(vm.network_mode, NetworkMode.ISOLATED)
        self.assertEqual(vm.firmware, FirmwareType.BIOS)
        self.assertEqual(vm.status, VmStatus.RUNNING)
        self.assertEqual(vm.identity.username, "admin")


if __name__ == "__main__":
    if not GI_AVAILABLE:
        print("Skipping GUI tests: GTK4/Libadwaita not available")
        sys.exit(0)

    unittest.main()