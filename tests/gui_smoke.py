#!/usr/bin/env python3
"""GUI Smoke Test for LibreVM"""
import sys
import time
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


def _collect_label_texts(root):
    """Recursively collect all Gtk.Label texts inside a widget tree."""
    texts = []
    if isinstance(root, Gtk.Label):
        texts.append(root.get_text())

    get_first_child = getattr(root, "get_first_child", None)
    if get_first_child is not None:
        child = get_first_child()
        while child is not None:
            texts.extend(_collect_label_texts(child))
            child = child.get_next_sibling()
    return texts


def _collect_buttons(root):
    """Recursively collect all Gtk.Button widgets inside a widget tree."""
    buttons = []
    if isinstance(root, Gtk.Button):
        buttons.append(root)

    get_first_child = getattr(root, "get_first_child", None)
    if get_first_child is not None:
        child = get_first_child()
        while child is not None:
            buttons.extend(_collect_buttons(child))
            child = child.get_next_sibling()
    return buttons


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
        self._telemetry_patcher = patch.object(LibreVMState, "refresh_running_telemetry")
        self._refresh_host_patcher.start()
        self._refresh_vms_patcher.start()
        self._list_snaps_patcher.start()
        self._telemetry_patcher.start()
        self.window = None

    def tearDown(self):
        if self.window is not None:
            self.window.destroy()
            self.window = None
        self._telemetry_patcher.stop()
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

    def test_esxi_top_header_bar(self):
        window = self._create_window()

        # Far-left icon + LibreVM brand title + Navigator toggle
        self.assertIsInstance(window.brand_icon, Gtk.Image)
        icon_path = window._resolve_brand_icon_path()
        self.assertIsNotNone(icon_path)
        self.assertTrue(icon_path.name.endswith("librevm.svg"))

        self.assertIsInstance(window.brand_title, Gtk.Label)
        self.assertEqual(window.brand_title.get_text(), "LibreVM")
        self.assertIsInstance(window.nav_toggle_btn, Gtk.Button)

        # Verify far-left ordering inside topbar: brand_icon before brand_title
        topbar = window.brand_icon.get_parent()
        children = []
        child = topbar.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        self.assertLess(children.index(window.brand_icon), children.index(window.brand_title))

        # Right-side host label, language selector, Help button, and search entry
        self.assertIsInstance(window.host_user_label, Gtk.Label)
        self.assertIn("@", window.host_user_label.get_text())
        self.assertIsInstance(window.lang_combo, Gtk.ComboBoxText)
        self.assertIsInstance(window.help_btn, Gtk.Button)
        self.assertIsInstance(window.search_entry, Gtk.SearchEntry)

        # Help button opens About dialog cleanly without error
        created_dialogs = []
        orig_new = Adw.MessageDialog.new

        def tracking_new(*args, **kwargs):
            dlg = orig_new(*args, **kwargs)
            created_dialogs.append(dlg)
            return dlg

        try:
            with patch.object(Adw.MessageDialog, "new", side_effect=tracking_new):
                window.help_btn.emit("clicked")
            self.assertEqual(len(created_dialogs), 1)
            self.assertIn("1.0.1", created_dialogs[0].get_body())
        finally:
            for dlg in created_dialogs:
                dlg.close()
                dlg.destroy()

    def test_esxi_collapsible_navigator_and_pages(self):
        window = self._create_window()

        self.assertIsNotNone(window.navigator_box)
        self.assertIsNotNone(window.navigator_list)
        self.assertIsNotNone(window.nav_toggle_btn)
        self.assertIsNotNone(window.vm_count_badge)

        expected_nav = [
            ("host", "Host", "overview"),
            ("host_manage", "Manage", "host_manage"),
            ("host_monitor", "Monitor", "host_monitor"),
            ("vms", "Virtual Machines", "vms"),
            ("storage", "Storage", "storage"),
            ("networking", "Networking", "networking"),
        ]
        for nav_id, expected_label, expected_page in expected_nav:
            self.assertIn(nav_id, window._nav_rows)
            self.assertEqual(window._nav_labels[nav_id].get_text(), expected_label)
            window.navigator_list.select_row(window._nav_rows[nav_id])
            self.assertEqual(
                window.content_stack.get_visible_child_name(),
                expected_page,
                f"Selecting navigator item '{nav_id}' should display '{expected_page}'",
            )

        # Verify vm_count_badge reflects running/total
        window.state.vms = {
            "vm-1": VmConfig(id="vm-1", name="VM1", status=VmStatus.RUNNING),
            "vm-2": VmConfig(id="vm-2", name="VM2", status=VmStatus.RUNNING),
            "vm-3": VmConfig(id="vm-3", name="VM3", status=VmStatus.STOPPED),
        }
        window._update_overview()
        self.assertEqual(window.vm_count_badge.get_text(), "2/3")

        # Verify collapsing and expanding Navigator toggles visibility
        self.assertTrue(window.navigator_box.get_visible())
        window.nav_toggle_btn.emit("clicked")
        self.assertFalse(window.navigator_box.get_visible())
        self.assertTrue(window.split_view.get_collapsed())

        window.nav_toggle_btn.emit("clicked")
        self.assertTrue(window.navigator_box.get_visible())
        self.assertFalse(window.split_view.get_collapsed())

    def test_esxi_action_toolbar_controls(self):
        window = self._create_window()

        self.assertIsNotNone(window.action_toolbar)
        self.assertEqual(window.toolbar_create_btn.get_label(), "+ Create / Register VM")
        self.assertEqual(window.toolbar_shutdown_btn.get_label(), "Shut down")
        self.assertEqual(window.toolbar_reboot_btn.get_label(), "Reboot")
        self.assertEqual(window.toolbar_refresh_btn.get_label(), "Refresh")
        self.assertEqual(window.toolbar_actions_btn.get_label(), "Actions")

        # Popover actions exist
        self.assertEqual(window.action_start_btn.get_label(), "Start")
        self.assertEqual(window.action_force_stop_btn.get_label(), "Force Stop")
        self.assertEqual(window.action_console_btn.get_label(), "Open Console")
        self.assertEqual(window.action_snapshots_btn.get_label(), "Snapshots")
        self.assertEqual(window.action_details_btn.get_label(), "View Details")
        self.assertEqual(window.action_delete_btn.get_label(), "Delete")

    def test_esxi_multi_vm_status_tables_and_multi_selection(self):
        window = self._create_window()
        now = time.monotonic()

        vm1 = VmConfig(
            id="vm-r1",
            name="Alpha Linux",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=40,
            status=VmStatus.RUNNING,
        )
        vm2 = VmConfig(
            id="vm-r2",
            name="Beta Windows",
            os_type=OsType.WINDOWS,
            vcpus=2,
            memory_mb=2048,
            disk_size_gb=60,
            status=VmStatus.RUNNING,
        )
        vm3 = VmConfig(
            id="vm-s1",
            name="Gamma Stopped",
            vcpus=1,
            memory_mb=1024,
            disk_size_gb=15,
            status=VmStatus.STOPPED,
        )

        window.state.vms = {vm1.id: vm1, vm2.id: vm2, vm3.id: vm3}
        window.state.vm_started_at = {
            "vm-r1": now - 305.0,
            "vm-r2": now - 3723.0,
        }
        window.state.vm_displays = {
            "vm-r1": {"protocol": "spice", "host": "127.0.0.1", "port": 5911},
            "vm-r2": {"protocol": "vnc", "host": "127.0.0.1", "port": 5905},
        }
        window._update_ui()

        expected_columns = [
            "Status",
            "Name",
            "vCPU",
            "RAM",
            "Disk",
            "Console / Port",
            "Uptime",
            "Quick Actions",
        ]

        for table_name, table_card in (
            ("host_vm_table", window.host_vm_table),
            ("vms_table", window.vms_table),
        ):
            with self.subTest(table=table_name):
                # All 8 column headers present
                header_texts = _collect_label_texts(table_card)
                for col in expected_columns:
                    self.assertIn(col, header_texts, f"Missing column '{col}' in {table_name}")

                lb = table_card.list_box
                self.assertEqual(lb.get_selection_mode(), Gtk.SelectionMode.MULTIPLE)

                rows = list(lb)
                self.assertEqual(len(rows), 3)
                rows_by_id = {row.vm_id: row for row in rows}

                # Row 1: Alpha Linux (running, 4 vCPU, 4 GB, 40 GB, spice:5911, 00:05:xx)
                r1_texts = _collect_label_texts(rows_by_id["vm-r1"])
                self.assertIn("Running", r1_texts)
                self.assertIn("Alpha Linux", r1_texts)
                self.assertIn("4", r1_texts)
                self.assertIn("4 GB", r1_texts)
                self.assertIn("40 GB", r1_texts)
                self.assertIn("spice:5911", r1_texts)
                self.assertTrue(any(t.startswith("00:05:") for t in r1_texts))
                self.assertGreaterEqual(len(_collect_buttons(rows_by_id["vm-r1"])), 4)

                # Row 2: Beta Windows (running, 2 vCPU, 2 GB, 60 GB, vnc:5905, 01:02:xx)
                r2_texts = _collect_label_texts(rows_by_id["vm-r2"])
                self.assertIn("Running", r2_texts)
                self.assertIn("Beta Windows", r2_texts)
                self.assertIn("2", r2_texts)
                self.assertIn("2 GB", r2_texts)
                self.assertIn("60 GB", r2_texts)
                self.assertIn("vnc:5905", r2_texts)
                self.assertTrue(any(t.startswith("01:02:") for t in r2_texts))

                # Row 3: Gamma Stopped (stopped, console/uptime are '—')
                r3_texts = _collect_label_texts(rows_by_id["vm-s1"])
                self.assertIn("Stopped", r3_texts)
                self.assertIn("Gamma Stopped", r3_texts)
                self.assertGreaterEqual(r3_texts.count("—"), 2)

                # Multi-row selection works simultaneously
                lb.select_row(rows_by_id["vm-r1"])
                lb.select_row(rows_by_id["vm-r2"])
                selected_ids = {r.vm_id for r in lb.get_selected_rows()}
                self.assertEqual(selected_ids, {"vm-r1", "vm-r2"})

    def test_esxi_recent_tasks_panel_columns_and_live_rendering(self):
        window = self._create_window()

        self.assertIsNotNone(window.recent_tasks_box)
        self.assertIsNotNone(window.recent_tasks_list)

        # Verify all 6 column headers
        col_texts = [lbl.get_text() for lbl in window._task_col_labels]
        self.assertEqual(
            col_texts,
            ["Task", "Target", "Initiator", "Queued / Started", "Result", "Completed"],
        )

        # Add real tasks to state and verify live rendering in panel
        t1 = window.state._start_task("Power On VM", "Alpha Linux")
        window.state._finish_task(t1, True, "Completed")

        t2 = window.state._start_task("Create Snapshot", "Beta Windows (pre-patch)")
        window.state._finish_task(t2, False, "VM must be stopped")

        window._update_recent_tasks()
        self.assertEqual(window.tasks_count_label.get_text(), "2")

        rows = list(window.recent_tasks_list)
        self.assertEqual(len(rows), 2)

        # Most recent task is first (inserted at index 0)
        row0_texts = _collect_label_texts(rows[0])
        self.assertIn("Create Snapshot", row0_texts)
        self.assertIn("Beta Windows (pre-patch)", row0_texts)
        self.assertIn("VM must be stopped", row0_texts)
        self.assertIn(t2.initiator, row0_texts)

        row1_texts = _collect_label_texts(rows[1])
        self.assertIn("Power On VM", row1_texts)
        self.assertIn("Alpha Linux", row1_texts)
        self.assertIn("Completed", row1_texts)
        self.assertIn(t1.initiator, row1_texts)

    def test_destroy_cleans_up_periodic_refresh_timer(self):
        window = self._create_window()
        self.assertIsNotNone(window._poll_source_id)
        self.assertFalse(window._destroyed)

        window.destroy()
        self.window = None

        self.assertTrue(window._destroyed)
        self.assertIsNone(window._poll_source_id)
        self.assertFalse(window._on_periodic_refresh())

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
