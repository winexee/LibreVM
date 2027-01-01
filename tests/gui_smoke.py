#!/usr/bin/env python3
"""GUI Smoke Test for LibreVM"""
import os
import sys
import tempfile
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
        load_settings,
        save_settings,
    )
    STATE_AVAILABLE = True
except ImportError:
    STATE_AVAILABLE = False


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


def _direct_children(container):
    """Return direct child widgets of a GTK4 container."""
    children = []
    child = container.get_first_child()
    while child is not None:
        children.append(child)
        child = child.get_next_sibling()
    return children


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
        self._tmpdir = tempfile.TemporaryDirectory()
        self._settings_path = Path(self._tmpdir.name) / "settings.json"
        save_settings({"language": "en", "theme": "system"}, self._settings_path)
        self._env_patcher = patch.dict(
            os.environ, {"LIBREVM_SETTINGS_PATH": str(self._settings_path)}, clear=False
        )
        self._env_patcher.start()

        import librevm_gui
        librevm_gui.setup_gettext("en")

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
        self._env_patcher.stop()
        self._tmpdir.cleanup()

    def _create_window(self):
        from librevm_gui import LibreVMWindow

        self.window = LibreVMWindow(self.app)
        return self.window

    def test_window_creation_and_rectangular_css(self):
        import librevm_gui

        window = self._create_window()
        self.assertIsNotNone(window)
        self.assertEqual(window.get_default_size(), (1200, 800))

        # Rectangular frame CSS rules must zero border-radius on all window/dialog/popover selectors
        css = librevm_gui.APP_CSS
        for selector in ("window", "window.csd", "decoration", "headerbar", "dialog", "popover"):
            self.assertIn(selector, css)
        self.assertIn("border-radius: 0px;", css)

    def test_simplified_top_header_bar(self):
        window = self._create_window()

        # Left side: brand icon + LibreVM title + Navigator rail toggle
        self.assertIsInstance(window.brand_icon, Gtk.Image)
        icon_path = window._resolve_brand_icon_path()
        self.assertIsNotNone(icon_path)
        self.assertTrue(icon_path.name.endswith("librevm.svg"))

        self.assertIsInstance(window.brand_title, Gtk.Label)
        self.assertEqual(window.brand_title.get_text(), "LibreVM")
        self.assertIsInstance(window.nav_toggle_btn, Gtk.Button)
        self.assertIsInstance(window.window_controls, Gtk.WindowControls)

        children = _direct_children(window.topbar_box)
        self.assertLess(children.index(window.brand_icon), children.index(window.brand_title))
        self.assertLess(children.index(window.brand_title), children.index(window.nav_toggle_btn))
        self.assertEqual(children[-1], window.window_controls)

        # Removed top-bar widgets must not exist
        self.assertFalse(hasattr(window, "search_entry"))
        self.assertFalse(hasattr(window, "host_user_label"))
        self.assertFalse(hasattr(window, "lang_combo"))
        self.assertFalse(hasattr(window, "help_btn"))
        for child in children:
            self.assertNotIsInstance(child, Gtk.SearchEntry)
            self.assertNotIsInstance(child, Gtk.ComboBoxText)

    def test_icon_only_rail_navigator_and_hierarchy(self):
        import librevm_gui

        window = self._create_window()

        # Verify Virtual Machines section sits ABOVE Host in the Navigator
        nav_scroll_box = window.vms_nav_list.get_parent()
        nav_children = _direct_children(nav_scroll_box)
        self.assertLess(
            nav_children.index(window.vms_nav_list),
            nav_children.index(window.navigator_list),
        )
        self.assertLess(
            nav_children.index(window.nav_vm_list_box),
            nav_children.index(window.navigator_list),
        )

        # Verify Host expand/collapse arrow (▸ / ▾) toggles Manage & Monitor
        self.assertEqual(window.host_expand_btn.get_label(), "▸")
        self.assertFalse(window._nav_rows["host_manage"].get_visible())
        self.assertFalse(window._nav_rows["host_monitor"].get_visible())

        window.host_expand_btn.emit("clicked")
        self.assertEqual(window.host_expand_btn.get_label(), "▾")
        self.assertTrue(window._nav_rows["host_manage"].get_visible())
        self.assertTrue(window._nav_rows["host_monitor"].get_visible())

        window.host_expand_btn.emit("clicked")
        self.assertEqual(window.host_expand_btn.get_label(), "▸")
        self.assertFalse(window._nav_rows["host_manage"].get_visible())
        self.assertFalse(window._nav_rows["host_monitor"].get_visible())

        # Monitor icon uses a visible symbolic icon class
        self.assertTrue(window._nav_icons["host_monitor"].has_css_class("esxi-nav-icon"))
        self.assertTrue(bool(window._nav_icons["host_monitor"].get_icon_name()))

        # Verify Settings and About sit under Networking
        list_rows = _direct_children(window.navigator_list)
        nav_order = [getattr(r, "nav_id", None) for r in list_rows]
        self.assertEqual(
            nav_order,
            ["host", "host_manage", "host_monitor", "storage", "networking", "settings", "about"],
        )

        # Selecting each nav item displays its corresponding stack page
        expected_pages = [
            ("vms", "vms"),
            ("host", "overview"),
            ("host_manage", "host_manage"),
            ("host_monitor", "host_monitor"),
            ("storage", "storage"),
            ("networking", "networking"),
            ("settings", "settings"),
            ("about", "about"),
        ]
        for nav_id, expected_page in expected_pages:
            window._select_nav_item(nav_id)
            self.assertEqual(window.content_stack.get_visible_child_name(), expected_page)

        # Populate VMs and verify sidebar shows status dot, vCPU/RAM/Disk, and quick actions
        vm1 = VmConfig(
            id="vm-1",
            name="Ubuntu Lab",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=40,
            status=VmStatus.RUNNING,
        )
        vm2 = VmConfig(
            id="vm-2",
            name="Debian Dev",
            vcpus=2,
            memory_mb=2048,
            disk_size_gb=25,
            status=VmStatus.STOPPED,
        )
        window.state.vms = {vm1.id: vm1, vm2.id: vm2}
        window._update_ui()
        self.assertEqual(window.vm_count_badge.get_text(), "1/2")

        sidebar_vm_texts = _collect_label_texts(window.nav_vm_list_box)
        self.assertIn("Ubuntu Lab", sidebar_vm_texts)
        self.assertIn("4 vCPU · 4 GB · 40 GB", sidebar_vm_texts)
        self.assertIn("Debian Dev", sidebar_vm_texts)
        self.assertIn("2 vCPU · 2 GB · 25 GB", sidebar_vm_texts)
        # Each sidebar VM card has name + Start/Stop + Console + Edit Settings buttons
        self.assertGreaterEqual(len(_collect_buttons(window.nav_vm_list_box)), 8)

        # Collapse to icon-only rail (~54px): sidebar stays VISIBLE, labels hide, tooltips remain
        self.assertTrue(window.navigator_box.get_visible())
        window.nav_toggle_btn.emit("clicked")
        self.assertTrue(window.navigator_box.get_visible())
        self.assertTrue(window.navigator_box.has_css_class("esxi-navigator-collapsed"))
        self.assertEqual(window.navigator_box.get_size_request()[0], librevm_gui.NAV_RAIL_WIDTH)
        self.assertFalse(window.nav_header_box.get_visible())
        for nav_id, lbl in window._nav_labels.items():
            self.assertFalse(lbl.get_visible(), f"Label for '{nav_id}' should be hidden in rail mode")
            self.assertTrue(bool(window._nav_rows[nav_id].get_tooltip_text()))

        # Expand back to full width
        window.nav_toggle_btn.emit("clicked")
        self.assertTrue(window.navigator_box.get_visible())
        self.assertFalse(window.navigator_box.has_css_class("esxi-navigator-collapsed"))
        self.assertEqual(window.navigator_box.get_size_request()[0], librevm_gui.NAV_EXPANDED_WIDTH)
        self.assertTrue(window.nav_header_box.get_visible())
        for lbl in window._nav_labels.values():
            self.assertTrue(lbl.get_visible())

    def test_settings_and_about_pages(self):
        window = self._create_window()

        # About page displays dynamic version LibreVM 1.0.1, license, and GitHub link
        window._select_nav_item("about")
        self.assertEqual(window.content_stack.get_visible_child_name(), "about")
        self.assertEqual(window.about_title_label.get_text(), "LibreVM 1.0.1")
        self.assertEqual(window.about_ver_val.get_text(), "1.0.1")
        self.assertIn("MIT", window.about_license_val.get_text())
        self.assertIn("github.com", window.about_repo_link.get_uri())

        # Settings page: switch Theme -> Dark (applied immediately & persisted)
        window._select_nav_item("settings")
        self.assertEqual(window.content_stack.get_visible_child_name(), "settings")
        window.theme_buttons["dark"].set_active(True)
        self.assertEqual(
            Adw.StyleManager.get_default().get_color_scheme(),
            Adw.ColorScheme.FORCE_DARK,
        )
        self.assertTrue(window.has_css_class("librevm-dark"))
        self.assertEqual(load_settings(self._settings_path)["theme"], "dark")

        # Switch Theme -> Light
        window.theme_buttons["light"].set_active(True)
        self.assertEqual(
            Adw.StyleManager.get_default().get_color_scheme(),
            Adw.ColorScheme.FORCE_LIGHT,
        )
        self.assertFalse(window.has_css_class("librevm-dark"))
        self.assertEqual(load_settings(self._settings_path)["theme"], "light")

        # Switch Language -> Turkish (applied immediately & persisted)
        window.lang_buttons["tr"].set_active(True)
        self.assertEqual(load_settings(self._settings_path)["language"], "tr")
        self.assertEqual(window._nav_labels["host"].get_text(), "Ana Bilgisayar")
        self.assertEqual(window._nav_labels["vms"].get_text(), "Sanal Makineler")
        self.assertEqual(window._nav_labels["settings"].get_text(), "Ayarlar")
        self.assertEqual(window._nav_labels["about"].get_text(), "Hakkında")
        self.assertEqual(window.toolbar_create_label.get_text(), "+ VM Oluştur / Kaydet")

        # Switch back to English
        window.lang_buttons["en"].set_active(True)
        self.assertEqual(load_settings(self._settings_path)["language"], "en")
        self.assertEqual(window._nav_labels["host"].get_text(), "Host")

    def test_startup_turkish_locale_loads_before_widget_creation(self):
        import librevm_gui

        # Save 'tr' preference and reset module translator state
        save_settings({"language": "tr", "theme": "system"}, self._settings_path)
        librevm_gui._active_language = None

        window = self._create_window()
        # Window must open immediately in Turkish without any manual switch
        self.assertEqual(window._nav_labels["host"].get_text(), "Ana Bilgisayar")
        self.assertEqual(window._nav_labels["vms"].get_text(), "Sanal Makineler")
        self.assertEqual(window._nav_labels["settings"].get_text(), "Ayarlar")
        self.assertEqual(window._nav_labels["about"].get_text(), "Hakkında")
        self.assertEqual(window.toolbar_create_label.get_text(), "+ VM Oluştur / Kaydet")
        self.assertTrue(window.lang_buttons["tr"].get_active())

    def test_modal_create_vm_dialog(self):
        window = self._create_window()
        window.state.host_info = HostInfo(
            cpu_cores=16,
            total_memory_mb=32768,
            available_memory_mb=24576,
            kvm_available=True,
            kvm_accessible=True,
        )

        # Clicking '+ Create / Register VM' opens a separate modal Gtk.Window
        window.toolbar_create_btn.emit("clicked")
        dialog = window._active_create_dialog
        self.assertIsNotNone(dialog)
        self.assertIsInstance(dialog, Gtk.Window)
        self.assertTrue(dialog.get_modal())
        self.assertEqual(dialog.get_transient_for(), window)

        # Empty name disables Create button
        self.assertFalse(dialog.create_btn.get_sensitive())
        self.assertFalse(dialog.passwordless_sudo_check.get_active())

        # Enter name -> location preview updates and Create button activates
        dialog.name_entry.set_text("Prod Ubuntu")
        self.assertIn("prod-ubuntu", dialog.location_preview_label.get_text())
        self.assertTrue(dialog.create_btn.get_sensitive())

        # Selecting Windows profile disables Linux cloud-init fields
        dialog.os_profile_dropdown.set_selected(3)  # Windows
        self.assertFalse(dialog.identity_fields_grid.get_sensitive())

        # Selecting Ubuntu re-enables Linux cloud-init fields
        dialog.os_profile_dropdown.set_selected(0)  # Ubuntu
        self.assertTrue(dialog.identity_fields_grid.get_sensitive())

        # High RAM updates safety bar CSS class
        dialog.ram_adj.set_value(28672)
        self.assertTrue(dialog.ram_safety_bar.has_css_class("ram-critical"))

        dialog.close()
        dialog.destroy()

    def test_modal_edit_vm_dialog_stopped_and_running(self):
        window = self._create_window()
        window.state.host_info = HostInfo(cpu_cores=12, total_memory_mb=32768, available_memory_mb=16384)

        stopped_vm = VmConfig(
            id="vm-edit-1",
            name="Edit Target",
            vcpus=2,
            memory_mb=2048,
            disk_size_gb=30,
            firmware=FirmwareType.UEFI,
            iso_path="/isos/ubuntu.iso",
            status=VmStatus.STOPPED,
        )
        running_vm = VmConfig(
            id="vm-edit-2",
            name="Live Target",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=50,
            firmware=FirmwareType.BIOS,
            status=VmStatus.RUNNING,
        )
        window.state.vms = {stopped_vm.id: stopped_vm, running_vm.id: running_vm}

        # Stopped VM: editable, pre-filled, disk lower bound prevents shrinking, Save invokes update_vm
        dlg = window._open_edit_vm_dialog(stopped_vm)
        self.assertIsInstance(dlg, Gtk.Window)
        self.assertTrue(dlg.get_modal())
        self.assertTrue(dlg.save_btn.get_sensitive())
        self.assertEqual(int(dlg.vcpu_adj.get_value()), 2)
        self.assertEqual(int(dlg.ram_adj.get_value()), 2048)
        self.assertEqual(int(dlg.disk_adj.get_value()), 30)
        self.assertEqual(int(dlg.disk_adj.get_lower()), 30)
        self.assertEqual(dlg.iso_entry.get_text(), "/isos/ubuntu.iso")

        dlg.vcpu_adj.set_value(4)
        dlg.ram_adj.set_value(4096)
        dlg.disk_adj.set_value(45)
        dlg.firmware_dropdown.set_selected(1)  # BIOS
        dlg.eject_iso_btn.emit("clicked")
        self.assertEqual(dlg.iso_entry.get_text(), "")

        with patch.object(window.state, "update_vm") as mock_update:
            dlg.save_btn.emit("clicked")
            mock_update.assert_called_once()
            kwargs = mock_update.call_args.kwargs
            self.assertEqual(kwargs["vm_id"], "vm-edit-1")
            self.assertEqual(kwargs["vcpus"], 4)
            self.assertEqual(kwargs["memory_mb"], 4096)
            self.assertEqual(kwargs["disk_size_gb"], 45)
            self.assertEqual(kwargs["firmware"], FirmwareType.BIOS)
            self.assertTrue(kwargs["eject_iso"])
        dlg.close()
        dlg.destroy()

        # Running VM: warning banner shown and Save disabled
        dlg_run = window._open_edit_vm_dialog(running_vm)
        self.assertIsNotNone(dlg_run.running_warn_label)
        self.assertFalse(dlg_run.save_btn.get_sensitive())
        self.assertFalse(dlg_run.form_box.get_sensitive())
        dlg_run.close()
        dlg_run.destroy()

    def test_esxi_action_toolbar_and_multi_vm_tables(self):
        window = self._create_window()
        now = time.monotonic()

        self.assertEqual(window.toolbar_create_label.get_text(), "+ Create / Register VM")
        self.assertEqual(window.toolbar_shutdown_label.get_text(), "Shut down")
        self.assertEqual(window.toolbar_reboot_label.get_text(), "Reboot")
        self.assertEqual(window.toolbar_refresh_label.get_text(), "Refresh")
        self.assertEqual(window.toolbar_actions_btn.get_label(), "Actions")
        self.assertEqual(window.action_edit_btn.get_label(), "Edit Settings")

        vm1 = VmConfig(
            id="vm-r1",
            name="Alpha Linux",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=40,
            status=VmStatus.RUNNING,
        )
        vm2 = VmConfig(
            id="vm-s1",
            name="Gamma Stopped",
            vcpus=1,
            memory_mb=1024,
            disk_size_gb=15,
            status=VmStatus.STOPPED,
        )
        window.state.vms = {vm1.id: vm1, vm2.id: vm2}
        window.state.vm_started_at = {"vm-r1": now - 305.0}
        window.state.vm_displays = {
            "vm-r1": {"protocol": "spice", "host": "127.0.0.1", "port": 5911},
        }
        window._update_ui()

        for table_card in (window.host_vm_table, window.vms_table):
            lb = table_card.list_box
            self.assertEqual(lb.get_selection_mode(), Gtk.SelectionMode.MULTIPLE)
            rows = list(lb)
            self.assertEqual(len(rows), 2)
            rows_by_id = {row.vm_id: row for row in rows}
            r1_texts = _collect_label_texts(rows_by_id["vm-r1"])
            self.assertIn("Running", r1_texts)
            self.assertIn("Alpha Linux", r1_texts)
            self.assertIn("spice:5911", r1_texts)
            self.assertGreaterEqual(len(_collect_buttons(rows_by_id["vm-r1"])), 5)

    def test_recent_tasks_panel_and_cleanup(self):
        window = self._create_window()
        t1 = window.state._start_task("Update VM", "Alpha Linux")
        window.state._finish_task(t1, True, "Completed")
        window._update_recent_tasks()
        self.assertEqual(window.tasks_count_label.get_text(), "1")
        row0_texts = _collect_label_texts(list(window.recent_tasks_list)[0])
        self.assertIn("Update VM", row0_texts)
        self.assertIn("Alpha Linux", row0_texts)

        self.assertIsNotNone(window._poll_source_id)
        window.destroy()
        self.window = None
        self.assertTrue(window._destroyed)
        self.assertIsNone(window._poll_source_id)
        self.assertFalse(window._on_periodic_refresh())

    def test_detail_page_and_snapshot_dialog(self):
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

        snapshots = [{"id": "1", "name": "before-upgrade", "created_at": "2026-12-13 10:00:00"}]
        box = window._build_snapshot_dialog_content(vm)
        self.assertTrue(box.create_btn.get_sensitive())
        window._populate_snapshot_list(snapshots, box)
        rows = list(window.snapshot_list_box)
        self.assertEqual(len(rows), 1)
        window.snapshot_list_box.select_row(rows[0])
        self.assertTrue(box.restore_btn.get_sensitive())
        self.assertTrue(box.delete_btn.get_sensitive())


if __name__ == "__main__":
    if not GI_AVAILABLE and not STATE_AVAILABLE:
        print("Skipping GUI and state tests: GTK4/Libadwaita and librevm_state not available")
        sys.exit(0)

    unittest.main()
