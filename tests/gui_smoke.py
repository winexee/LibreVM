#!/usr/bin/env python3
"""GUI Smoke Test for LibreVM"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "usr" / "share" / "librevm"))

try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw, Gio, GLib, Gdk

    GI_AVAILABLE = bool(Gtk.init_check() and Gdk.Display.get_default() is not None)
except (ImportError, ValueError):
    GI_AVAILABLE = False

try:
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


def _find_button_by_label(root, label_text):
    """Recursively find a Gtk.Button with matching label inside a widget tree."""
    if isinstance(root, Gtk.Button) and root.get_label() == label_text:
        return root

    get_first_child = getattr(root, "get_first_child", None)
    if get_first_child is not None:
        child = get_first_child()
        while child is not None:
            found = _find_button_by_label(child, label_text)
            if found is not None:
                return found
            child = child.get_next_sibling()
    return None


@unittest.skipUnless(GI_AVAILABLE, "GTK4/Libadwaita not available")
class TestGuiSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(
            application_id="org.librevm.Test",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)

    def setUp(self):
        self._refresh_host_patcher = patch.object(LibreVMState, "refresh_host_info")
        self._refresh_vms_patcher = patch.object(LibreVMState, "refresh_vms")
        self._list_snaps_patcher = patch.object(LibreVMState, "list_snapshots")
        self._refresh_host_patcher.start()
        self._refresh_vms_patcher.start()
        self._list_snaps_patcher.start()
        self.window = None

    def tearDown(self):
        if self.window is not None:
            self.window.destroy()
            self.window = None
        self._list_snaps_patcher.stop()
        self._refresh_vms_patcher.stop()
        self._refresh_host_patcher.stop()

    def _create_window(self):
        from librevm_gui import LibreVMWindow

        self.window = LibreVMWindow(self.app)
        return self.window

    def test_window_creation(self):
        window = self._create_window()
        self.assertIsNotNone(window)
        self.assertEqual(window.get_default_size(), (1200, 800))

    def test_split_view_exists(self):
        window = self._create_window()
        self.assertIsNotNone(window.split_view)

    def test_sidebar_exists(self):
        window = self._create_window()
        sidebar = window.split_view.get_sidebar()
        self.assertIsNotNone(sidebar)

    def test_content_stack_exists(self):
        window = self._create_window()
        self.assertIsNotNone(window.content_stack)

    def test_overview_page_exists(self):
        window = self._create_window()
        overview = window.content_stack.get_child_by_name("overview")
        self.assertIsNotNone(overview)

    def test_update_overview(self):
        window = self._create_window()
        window._update_overview()

    def test_update_ui(self):
        window = self._create_window()
        window._update_ui()

    def test_wizard_page_exists(self):
        window = self._create_window()
        wizard = window.content_stack.get_child_by_name("wizard")
        self.assertIsNotNone(wizard)

    def test_detail_page_exists(self):
        window = self._create_window()
        detail = window.content_stack.get_child_by_name("detail")
        self.assertIsNotNone(detail)

    def test_wizard_open_fill_reset_and_cancel(self):
        window = self._create_window()

        # Open New VM wizard
        window._on_new_vm(None)
        self.assertEqual(window.content_stack.get_visible_child_name(), "wizard")
        self.assertIsNone(window._current_detail_vm_id)

        # Fill all entry rows and verify reading them back
        window._set_entry_text(window.wizard_name, "Dev VM")
        window._set_entry_text(window.wizard_iso, "/tmp/test.iso")
        window._set_entry_text(window.wizard_username, "alice")
        window._set_entry_text(window.wizard_password, "s3cr3t!")
        window._set_entry_text(window.wizard_hostname, "dev-box")

        self.assertEqual(window._get_entry_text(window.wizard_name), "Dev VM")
        self.assertEqual(window._get_entry_text(window.wizard_iso), "/tmp/test.iso")
        self.assertEqual(window._get_entry_text(window.wizard_username), "alice")
        self.assertEqual(window._get_entry_text(window.wizard_password), "s3cr3t!")
        self.assertEqual(window._get_entry_text(window.wizard_hostname), "dev-box")

        # Reset wizard and verify defaults are restored
        window._reset_wizard()
        self.assertEqual(window._get_entry_text(window.wizard_name), "")
        self.assertEqual(window._get_entry_text(window.wizard_iso), "")
        self.assertEqual(window._get_entry_text(window.wizard_username), "user")
        self.assertEqual(window._get_entry_text(window.wizard_password), "")
        self.assertEqual(window._get_entry_text(window.wizard_hostname), "librevm")

        # Cancel back to overview via the Cancel button
        cancel_btn = _find_button_by_label(window.wizard, "Cancel")
        self.assertIsNotNone(cancel_btn, "Wizard must contain a Cancel button")
        cancel_btn.emit("clicked")
        self.assertEqual(window.content_stack.get_visible_child_name(), "overview")

    def test_detail_page_rebuild_does_not_duplicate_children(self):
        window = self._create_window()
        vm = VmConfig(
            id="vm-detail-1",
            name="Detail VM",
            status=VmStatus.STOPPED,
            iso_path="/isos/linux.iso",
        )
        window.state.vms = {vm.id: vm}

        window._show_vm_detail(vm.id)
        initial_count = len(list(window.detail_content))
        self.assertGreater(initial_count, 0)

        window._refresh_vm_detail(vm.id)
        self.assertEqual(len(list(window.detail_content)), initial_count)

        window._refresh_vm_detail(vm.id)
        self.assertEqual(len(list(window.detail_content)), initial_count)

    def test_snapshot_dialog_stopped_vs_running_and_no_handler_duplication(self):
        window = self._create_window()
        snapshots = [
            {"id": "1", "name": "before-upgrade", "created_at": "2026-12-13 10:00:00"},
            {"id": "2", "name": "after-upgrade", "created_at": "2026-12-13 11:00:00"},
        ]

        # Stopped VM: selecting a snapshot enables restore_btn and delete_btn
        stopped_vm = VmConfig(id="vm-stopped", name="Stopped VM", status=VmStatus.STOPPED)
        stopped_box = window._build_snapshot_dialog_content(stopped_vm)
        self.assertTrue(stopped_box.create_btn.get_sensitive())
        window._populate_snapshot_list(snapshots, stopped_box)

        self.assertFalse(stopped_box.restore_btn.get_sensitive())
        self.assertFalse(stopped_box.delete_btn.get_sensitive())

        rows = list(window.snapshot_list_box)
        self.assertEqual(len(rows), 2)
        window.snapshot_list_box.select_row(rows[0])
        self.assertTrue(stopped_box.restore_btn.get_sensitive())
        self.assertTrue(stopped_box.delete_btn.get_sensitive())

        # Re-populating snapshot list multiple times must NOT duplicate row-selected handlers
        window._populate_snapshot_list(snapshots, stopped_box)
        window._populate_snapshot_list(snapshots, stopped_box)
        rows_after = list(window.snapshot_list_box)
        self.assertEqual(len(rows_after), 2)

        with patch.object(
            stopped_box.delete_btn,
            "set_sensitive",
            wraps=stopped_box.delete_btn.set_sensitive,
        ) as spy_sensitive:
            window.snapshot_list_box.select_row(rows_after[0])
            self.assertEqual(
                spy_sensitive.call_count,
                1,
                "row-selected handler should fire exactly once per selection",
            )

        # Running VM: create_btn, restore_btn, and delete_btn stay insensitive
        running_vm = VmConfig(id="vm-running", name="Running VM", status=VmStatus.RUNNING)
        running_box = window._build_snapshot_dialog_content(running_vm)
        self.assertFalse(running_box.create_btn.get_sensitive())
        window._populate_snapshot_list(snapshots, running_box)

        running_rows = list(window.snapshot_list_box)
        self.assertEqual(len(running_rows), 2)
        window.snapshot_list_box.select_row(running_rows[0])
        self.assertFalse(running_box.restore_btn.get_sensitive())
        self.assertFalse(running_box.delete_btn.get_sensitive())

    def test_language_switching_en_and_tr_without_locale_error(self):
        window = self._create_window()
        vm = VmConfig(id="vm-lang", name="Lang VM", status=VmStatus.STOPPED)
        window.state.vms = {vm.id: vm}
        window._show_vm_detail(vm.id)

        # Switch to Turkish and back to English without raising locale.Error
        window.lang_combo.set_active_id("tr")
        window._on_language_changed(window.lang_combo)

        window.lang_combo.set_active_id("en")
        window._on_language_changed(window.lang_combo)

        self.assertEqual(window.lang_combo.get_active_id(), "en")

    def test_error_and_delete_dialogs_do_not_raise_type_error(self):
        window = self._create_window()
        vm = VmConfig(id="vm-del", name="Delete Me", status=VmStatus.STOPPED)
        created_dialogs = []
        orig_new = Adw.MessageDialog.new

        def tracking_new(*args, **kwargs):
            dlg = orig_new(*args, **kwargs)
            created_dialogs.append(dlg)
            return dlg

        try:
            with patch.object(Adw.MessageDialog, "new", side_effect=tracking_new):
                window._show_error("Test error message")
                window._confirm_delete(vm)
            self.assertEqual(len(created_dialogs), 2)
        finally:
            for dlg in created_dialogs:
                dlg.close()
                dlg.destroy()

    def test_update_vm_list_preserves_selection_by_vm_id(self):
        window = self._create_window()
        vm1 = VmConfig(id="vm-alpha", name="Alpha VM", status=VmStatus.STOPPED)
        vm2 = VmConfig(id="vm-beta", name="Beta VM", status=VmStatus.RUNNING)
        window.state.vms = {vm1.id: vm1, vm2.id: vm2}

        window._update_vm_list()
        rows = list(window.vm_list_box)
        beta_row = next(r for r in rows if getattr(r, "vm_id", None) == "vm-beta")
        window.vm_list_box.select_row(beta_row)

        # Rebuild list and verify selection is preserved via row.vm_id
        window._update_vm_list()
        selected = window.vm_list_box.get_selected_row()
        self.assertIsNotNone(selected)
        self.assertEqual(getattr(selected, "vm_id", None), "vm-beta")

    def test_update_overview_cleans_up_kvm_status_icon_css_classes(self):
        window = self._create_window()
        icon = window.kvm_status_icon

        window.state.host_info = HostInfo(
            cpu_cores=8,
            total_memory_mb=16384,
            available_memory_mb=8192,
            kvm_available=True,
            kvm_accessible=True,
        )
        window._update_overview()
        self.assertTrue(icon.has_css_class("success"))
        self.assertFalse(icon.has_css_class("warning"))
        self.assertFalse(icon.has_css_class("error"))

        window.state.host_info = HostInfo(
            cpu_cores=8,
            total_memory_mb=16384,
            available_memory_mb=8192,
            kvm_available=True,
            kvm_accessible=False,
        )
        window._update_overview()
        self.assertFalse(icon.has_css_class("success"))
        self.assertTrue(icon.has_css_class("warning"))
        self.assertFalse(icon.has_css_class("error"))

        window.state.host_info = HostInfo(
            cpu_cores=8,
            total_memory_mb=16384,
            available_memory_mb=8192,
            kvm_available=False,
            kvm_accessible=False,
        )
        window._update_overview()
        self.assertFalse(icon.has_css_class("success"))
        self.assertFalse(icon.has_css_class("warning"))
        self.assertTrue(icon.has_css_class("error"))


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
            ),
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
    if not GI_AVAILABLE and not STATE_AVAILABLE:
        print("Skipping GUI and state tests: GTK4/Libadwaita and librevm_state not available")
        sys.exit(0)

    unittest.main()
