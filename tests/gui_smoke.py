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
        NicModel,
        PortForwardRule,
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


def _collect_widgets_of_type(root, widget_type):
    """Recursively collect all widgets matching widget_type inside a widget tree."""
    found = []
    if isinstance(root, widget_type):
        found.append(root)

    get_first_child = getattr(root, "get_first_child", None)
    if get_first_child is not None:
        child = get_first_child()
        while child is not None:
            found.extend(_collect_widgets_of_type(child, widget_type))
            child = child.get_next_sibling()
    return found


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

        # Rectangular frame CSS rules must zero border-radius on outer window frame selectors
        css = librevm_gui.APP_CSS
        for selector in ("window", "window.csd", "window.background", "decoration", "popover", ".esxi-topbar"):
            self.assertIn(selector, css)
        self.assertIn("border-radius: 0px;", css)

    def test_single_instance_app_activation_reuses_existing_window(self):
        import librevm_gui

        app = librevm_gui.LibreVMApp()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        try:
            with patch.object(librevm_gui.LibreVMWindow, "present") as mock_present:
                app.on_activate(app)
                first_window = app._window
                self.assertIsNotNone(first_window)
                self.assertEqual(mock_present.call_count, 1)

                # Second activate must NOT create a new window; it must present the existing one
                app.on_activate(app)
                self.assertIs(app._window, first_window)
                self.assertEqual(mock_present.call_count, 2)
        finally:
            if app._window is not None:
                app._window.destroy()
                app._window = None

    def test_main_split_and_sidebar_exist(self):
        window = self._create_window()
        self.assertIsNotNone(window.main_split)
        self.assertIsNotNone(window.navigator_box)
        self.assertTrue(window.navigator_box.get_visible())

    def test_content_stack_and_core_pages_exist(self):
        window = self._create_window()
        self.assertIsNotNone(window.content_stack)
        for page_name in (
            "manage",
            "monitor",
            "overview",
            "storage",
            "networking",
            "settings",
            "about",
        ):
            self.assertIsNotNone(
                window.content_stack.get_child_by_name(page_name),
                f"Expected stack page '{page_name}' to exist",
            )
        # Separate detail page with duplicate Adw.HeaderBar must NOT exist
        self.assertIsNone(window.content_stack.get_child_by_name("detail"))
        self.assertEqual(window.content_stack.get_visible_child_name(), "manage")

    def test_no_duplicate_header_bar_in_window_tree(self):
        window = self._create_window()
        vm = VmConfig(id="vm-hdr", name="Header Check VM", status=VmStatus.STOPPED)
        window.state.vms = {vm.id: vm}
        window._update_ui()
        window._show_vm_detail(vm.id)
        # Zero Adw.HeaderBar instances inside the window (single unified top bar only)
        header_bars = _collect_widgets_of_type(window, Adw.HeaderBar)
        self.assertEqual(len(header_bars), 0)
        window_controls = _collect_widgets_of_type(window, Gtk.WindowControls)
        self.assertEqual(len(window_controls), 1)

    def test_update_overview(self):
        window = self._create_window()
        window._update_overview()

    def test_update_ui(self):
        window = self._create_window()
        window._update_ui()

    def test_simplified_top_header_bar(self):
        window = self._create_window()

        # Left side: brand icon + LibreVM title + Navigator rail toggle
        self.assertIsInstance(window.brand_icon, Gtk.Image)
        icon_path = window._resolve_brand_icon_path()
        self.assertIsNotNone(icon_path)
        self.assertIn(icon_path.name, ("librevm.png", "librevm.svg"))

        self.assertIsInstance(window.brand_title, Gtk.Label)
        self.assertEqual(window.brand_title.get_text(), "LibreVM")
        self.assertIsInstance(window.nav_toggle_btn, Gtk.Button)
        self.assertIsInstance(window.window_controls, Gtk.WindowControls)

        children = _direct_children(window.topbar_box)
        self.assertLess(children.index(window.brand_icon), children.index(window.brand_title))
        self.assertLess(children.index(window.brand_title), children.index(window.nav_toggle_btn))
        self.assertLess(children.index(window.nav_toggle_btn), children.index(window.tasks_menu_btn))
        self.assertEqual(children[-1], window.window_controls)
        self.assertIsInstance(window.tasks_menu_btn, Gtk.MenuButton)
        self.assertIsInstance(window.tasks_popover, Gtk.Popover)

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

        # No floating sidebar VM list or redundant Navigator header
        self.assertFalse(hasattr(window, "nav_vm_list_box"))
        self.assertFalse(hasattr(window, "nav_header_box"))
        self.assertFalse(hasattr(window, "vm_count_badge"))

        # Clean sidebar hierarchy: Virtual Machines section -> Manage, Monitor; then Host, Storage, Networking, Settings, About
        list_rows = _direct_children(window.navigator_list)
        nav_order = [getattr(r, "nav_id", None) for r in list_rows]
        self.assertEqual(
            nav_order,
            ["manage", "monitor", "host", "storage", "networking", "settings", "about"],
        )

        # Distinct symbolic icons across navigation sections (no duplicate gear icon on Manage)
        self.assertTrue(window._nav_icons["monitor"].has_css_class("esxi-nav-icon"))
        self.assertTrue(bool(window._nav_icons["monitor"].get_icon_name()))
        self.assertNotEqual(
            window._nav_icons["manage"].get_icon_name(),
            window._nav_icons["settings"].get_icon_name(),
        )

        # Selecting each nav item displays its corresponding stack page
        expected_pages = [
            ("manage", "manage"),
            ("monitor", "monitor"),
            ("host", "overview"),
            ("storage", "storage"),
            ("networking", "networking"),
            ("settings", "settings"),
            ("about", "about"),
        ]
        for nav_id, expected_page in expected_pages:
            window._select_nav_item(nav_id)
            self.assertEqual(window.content_stack.get_visible_child_name(), expected_page)

        # Active running VM count updates subtly in the Virtual Machines section header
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
        self.assertEqual(window.vm_active_count_label.get_text(), "1")

        # Collapse to icon-only rail (~54px): sidebar stays VISIBLE, labels hide, tooltips remain
        self.assertTrue(window.navigator_box.get_visible())
        window.nav_toggle_btn.emit("clicked")
        self.assertTrue(window.navigator_box.get_visible())
        self.assertTrue(window.navigator_box.has_css_class("esxi-navigator-collapsed"))
        self.assertEqual(window.navigator_box.get_size_request()[0], librevm_gui.NAV_RAIL_WIDTH)
        self.assertFalse(window.nav_vms_section_box.get_visible())
        for nav_id, lbl in window._nav_labels.items():
            self.assertFalse(lbl.get_visible(), f"Label for '{nav_id}' should be hidden in rail mode")
            self.assertTrue(bool(window._nav_rows[nav_id].get_tooltip_text()))

        # Expand back to resizable width
        window.nav_toggle_btn.emit("clicked")
        self.assertTrue(window.navigator_box.get_visible())
        self.assertFalse(window.navigator_box.has_css_class("esxi-navigator-collapsed"))
        self.assertEqual(window.navigator_box.get_size_request()[0], librevm_gui.NAV_MIN_WIDTH)
        self.assertEqual(window.main_split.get_position(), librevm_gui.NAV_EXPANDED_WIDTH)
        self.assertTrue(window.nav_vms_section_box.get_visible())
        for lbl in window._nav_labels.values():
            self.assertTrue(lbl.get_visible())

    def test_resizable_sidebar_paned_clamping_and_persistence(self):
        import librevm_gui

        window = self._create_window()
        self.assertIsInstance(window.main_split, Gtk.Paned)
        self.assertEqual(window.main_split.get_position(), 240)
        self.assertEqual(window._sidebar_width, 240)

        # Drag below minimum -> clamped to 180
        window.main_split.set_position(120)
        self.assertEqual(window.main_split.get_position(), 180)
        self.assertEqual(window._sidebar_width, 180)

        # Drag above maximum -> clamped to 420
        window.main_split.set_position(600)
        self.assertEqual(window.main_split.get_position(), 420)
        self.assertEqual(window._sidebar_width, 420)

        # Drag to custom width 310 -> debounced save scheduled, flush writes to settings.json
        window.main_split.set_position(310)
        self.assertEqual(window._sidebar_width, 310)
        self.assertIsNotNone(window._sidebar_save_source_id)
        window._flush_sidebar_width_setting()
        self.assertEqual(load_settings(self._settings_path)["sidebar_width"], 310)

        # Collapse to rail (54px) and expand back -> restores 310px
        window.nav_toggle_btn.emit("clicked")
        self.assertEqual(window.main_split.get_position(), librevm_gui.NAV_RAIL_WIDTH)
        window.nav_toggle_btn.emit("clicked")
        self.assertEqual(window.main_split.get_position(), 310)

        # Opening a new window restores persisted sidebar_width (310px)
        window.destroy()
        self.window = None
        window2 = self._create_window()
        self.assertEqual(window2.main_split.get_position(), 310)
        self.assertEqual(window2._sidebar_width, 310)

    def test_settings_and_about_pages(self):
        window = self._create_window()

        # About page displays dynamic version LibreVM 1.4.1, license, and GitHub link
        window._select_nav_item("about")
        self.assertEqual(window.content_stack.get_visible_child_name(), "about")
        self.assertEqual(window.about_title_label.get_text(), "LibreVM 1.4.1")
        self.assertEqual(window.about_ver_val.get_text(), "1.4.1")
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
        self.assertEqual(window._nav_labels["manage"].get_text(), "Yönet")
        self.assertEqual(window._nav_labels["monitor"].get_text(), "İzle")
        self.assertEqual(window._nav_labels["host"].get_text(), "Ana Bilgisayar")
        self.assertEqual(window._nav_labels["settings"].get_text(), "Ayarlar")
        self.assertEqual(window._nav_labels["about"].get_text(), "Hakkında")
        self.assertEqual(window.tasks_btn_label.get_text(), "Görevler")
        self.assertEqual(window.toolbar_create_label.get_text(), "Sanal Makine Oluştur")

        # Switch back to English
        window.lang_buttons["en"].set_active(True)
        self.assertEqual(load_settings(self._settings_path)["language"], "en")
        self.assertEqual(window._nav_labels["host"].get_text(), "Host")

    def test_language_switching_en_and_tr_without_locale_error(self):
        window = self._create_window()
        vm = VmConfig(id="vm-lang", name="Lang VM", status=VmStatus.STOPPED)
        window.state.vms = {vm.id: vm}
        window._show_vm_detail(vm.id)

        # Switch to Turkish and back to English while detail page is active without locale.Error
        window.set_language("tr", persist=True)
        self.assertEqual(window._nav_labels["host"].get_text(), "Ana Bilgisayar")
        self.assertTrue(window.lang_buttons["tr"].get_active())

        window.set_language("en", persist=True)
        self.assertEqual(window._nav_labels["host"].get_text(), "Host")
        self.assertTrue(window.lang_buttons["en"].get_active())

    def test_startup_turkish_locale_loads_before_widget_creation(self):
        import librevm_gui

        # Save 'tr' preference and reset module translator state
        save_settings({"language": "tr", "theme": "system"}, self._settings_path)
        librevm_gui._active_language = None

        window = self._create_window()
        # Window must open immediately in Turkish without any manual switch
        self.assertEqual(window._nav_labels["manage"].get_text(), "Yönet")
        self.assertEqual(window._nav_labels["monitor"].get_text(), "İzle")
        self.assertEqual(window._nav_labels["host"].get_text(), "Ana Bilgisayar")
        self.assertEqual(window._nav_labels["settings"].get_text(), "Ayarlar")
        self.assertEqual(window._nav_labels["about"].get_text(), "Hakkında")
        self.assertEqual(window.tasks_btn_label.get_text(), "Görevler")
        self.assertEqual(window.toolbar_create_label.get_text(), "Sanal Makine Oluştur")
        self.assertTrue(window.lang_buttons["tr"].get_active())

    def test_modal_create_vm_dialog(self):
        import librevm_gui
        window = self._create_window()
        window.state.host_info = HostInfo(
            cpu_cores=16,
            total_memory_mb=32768,
            available_memory_mb=24576,
            kvm_available=True,
            kvm_accessible=True,
        )

        # Clicking 'Create Virtual Machine' opens a separate modal Gtk.Window without dark banner
        window.toolbar_create_btn.emit("clicked")
        dialog = window._active_create_dialog
        self.assertIsNotNone(dialog)
        self.assertIsInstance(dialog, Gtk.Window)
        self.assertTrue(dialog.get_modal())
        self.assertEqual(dialog.get_transient_for(), window)
        # First child of dialog root is tabs bar (no dark librevm-modal-header banner)
        root_children = _direct_children(dialog.get_child())
        self.assertTrue(root_children[0].has_css_class("librevm-modal-tabs"))

        # Empty name => both OS dropdowns default to 'Select', Create disabled
        self.assertEqual(dialog.os_type_dropdown.get_selected(), 0)
        self.assertEqual(dialog.os_version_dropdown.get_selected(), 0)
        self.assertFalse(dialog.create_btn.get_sensitive())
        self.assertFalse(dialog.passwordless_sudo_check.get_active())

        # Enter name -> live OS detection matches Linux + Ubuntu, location preview updates, Create activates
        dialog.name_entry.set_text("Prod Ubuntu")
        self.assertEqual(dialog._selected_os_category(), "linux")
        self.assertEqual(dialog._selected_profile_id(), "ubuntu")
        self.assertIn("prod-ubuntu", dialog.location_preview_label.get_text())
        self.assertTrue(dialog.create_btn.get_sensitive())

        # Clearing name returns untouched OS dropdowns back to Select
        dialog.name_entry.set_text("")
        self.assertEqual(dialog.os_type_dropdown.get_selected(), 0)
        self.assertEqual(dialog.os_version_dropdown.get_selected(), 0)

        # Live name matching for Debian, Fedora, Win11, macOS
        dialog.name_entry.set_text("debi-srv")
        self.assertEqual((dialog._selected_os_category(), dialog._selected_profile_id()), ("linux", "debian"))
        dialog.name_entry.set_text("fedor-ws")
        self.assertEqual((dialog._selected_os_category(), dialog._selected_profile_id()), ("linux", "fedora"))
        dialog.name_entry.set_text("win11-lab")
        self.assertEqual((dialog._selected_os_category(), dialog._selected_profile_id()), ("windows", "windows-11"))
        self.assertFalse(dialog.identity_fields_grid.get_sensitive())
        dialog.name_entry.set_text("macos-dev")
        self.assertEqual((dialog._selected_os_category(), dialog._selected_profile_id()), ("macos", "macos"))

        # Manual OS selection must NOT be overwritten when name changes later
        dialog.os_type_dropdown.set_selected(1)  # Linux
        dialog.os_version_dropdown.set_selected(dialog._version_option_ids.index("ubuntu"))
        self.assertTrue(dialog.identity_fields_grid.get_sensitive())
        dialog.name_entry.set_text("win10-renamed")
        self.assertEqual((dialog._selected_os_category(), dialog._selected_profile_id()), ("linux", "ubuntu"))

        # High RAM updates safety bar CSS class
        dialog.ram_adj.set_value(28672)
        self.assertTrue(dialog.ram_safety_bar.has_css_class("ram-critical"))

        dialog.close()
        dialog.destroy()

    def test_smart_os_profiles_iso_detection_preserves_manual_edits(self):
        import librevm_gui
        window = self._create_window()
        window.state.host_info = HostInfo(
            cpu_cores=16,
            total_memory_mb=32768,
            available_memory_mb=24576,
            storage_free_gb=500.0,
            kvm_available=True,
            kvm_accessible=True,
            ovmf_code_paths=["/usr/share/OVMF/OVMF_CODE.fd"],
            ovmf_vars_paths=["/usr/share/OVMF/OVMF_VARS.fd"],
        )

        expected_ids = [
            "ubuntu",
            "debian",
            "fedora",
            "arch",
            "windows-10",
            "windows-11",
            "freebsd",
            "macos",
            "other-linux",
            "other",
        ]
        self.assertEqual([p.profile_id for p in librevm_gui.OS_PROFILES], expected_ids)

        window.toolbar_create_btn.emit("clicked")
        dialog = window._active_create_dialog
        self.assertIsNotNone(dialog)

        # Auto-detect Fedora from ISO filename when fields are untouched
        dialog.iso_entry.set_text("/isos/Fedora-Workstation-Live-x86_64-41.iso")
        self.assertEqual(dialog._selected_profile().profile_id, "fedora")
        self.assertEqual(int(dialog.ram_adj.get_value()), 4096)
        self.assertEqual(int(dialog.disk_adj.get_value()), 30)
        self.assertTrue(dialog.iso_detect_label.get_visible())

        # User manually changes RAM and Disk -> subsequent ISO detection MUST NOT overwrite them
        dialog.ram_adj.set_value(8192)
        dialog.disk_adj.set_value(80)
        dialog.iso_entry.set_text("/isos/Win11_24H2_English_x64.iso")
        self.assertEqual(dialog._selected_profile().profile_id, "windows-11")
        self.assertEqual(int(dialog.ram_adj.get_value()), 8192)
        self.assertEqual(int(dialog.disk_adj.get_value()), 80)
        self.assertIn("preserved", dialog.iso_detect_label.get_text())

        # User manually picks Debian profile -> ISO change MUST NOT override manual profile choice
        dialog.os_type_dropdown.set_selected(1)  # Linux
        dialog.os_version_dropdown.set_selected(dialog._version_option_ids.index("debian"))
        dialog.iso_entry.set_text("/isos/ubuntu-24.04-desktop-amd64.iso")
        self.assertEqual(dialog._selected_profile().profile_id, "debian")

        dialog.close()
        dialog.destroy()

    def test_live_multi_issue_validation_banner_and_windows11_warning(self):
        window = self._create_window()
        window.state.host_info = HostInfo(
            cpu_cores=4,
            total_memory_mb=8192,
            available_memory_mb=4096,
            storage_free_gb=25.0,
            kvm_available=False,
            kvm_accessible=False,
            ovmf_code_paths=[],
            ovmf_vars_paths=[],
        )

        window.toolbar_create_btn.emit("clicked")
        dialog = window._active_create_dialog
        self.assertIsNotNone(dialog)

        # Empty name => red blocking error, Create disabled
        self.assertTrue(dialog.validation_banner.has_css_class("validation-error"))
        self.assertFalse(dialog.create_btn.get_sensitive())
        self.assertGreaterEqual(len(dialog.validation_banner.errors), 1)

        # Typing 'Win11 Test' auto-selects Windows + Windows 11 => Create enabled, multi-warning banner
        dialog.name_entry.set_text("Win11 Test")
        self.assertEqual(dialog._selected_profile_id(), "windows-11")
        self.assertTrue(dialog.create_btn.get_sensitive())
        self.assertTrue(dialog.validation_banner.has_css_class("validation-warning"))

        joined_warnings = "\n".join(dialog.validation_banner.warnings)
        self.assertIn("TPM 2.0", joined_warnings)
        self.assertIn("OVMF/EDK2", joined_warnings)
        self.assertIn("available host storage", joined_warnings)
        self.assertIn("TCG", joined_warnings)

        # Invalid non-existent ISO path => blocking error disables Create
        dialog.iso_entry.set_text("/nonexistent/path/missing.iso")
        self.assertTrue(dialog.validation_banner.has_css_class("validation-error"))
        self.assertFalse(dialog.create_btn.get_sensitive())

        dialog.close()
        dialog.destroy()

        # EditVmDialog also shows Windows 11 + OVMF warnings and blocks invalid new ISO
        win11_vm = VmConfig(
            id="vm-w11",
            name="Win11 Box",
            os_type=OsType.WINDOWS,
            os_profile="windows-11",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=64,
            firmware=FirmwareType.UEFI,
            status=VmStatus.STOPPED,
        )
        edit_dlg = window._open_edit_vm_dialog(win11_vm)
        self.assertTrue(edit_dlg.validation_banner.has_css_class("validation-warning"))
        self.assertTrue(any("TPM 2.0" in w for w in edit_dlg.validation_banner.warnings))
        self.assertTrue(edit_dlg.save_btn.get_sensitive())

        edit_dlg.iso_entry.set_text("/nonexistent/new.iso")
        self.assertTrue(edit_dlg.validation_banner.has_css_class("validation-error"))
        self.assertFalse(edit_dlg.save_btn.get_sensitive())

        edit_dlg.close()
        edit_dlg.destroy()

    def test_pause_resume_and_hover_row_action_menu_states(self):
        window = self._create_window()
        running_vm = VmConfig(id="vm-p-run", name="Running VM", status=VmStatus.RUNNING)
        paused_vm = VmConfig(id="vm-p-pau", name="Paused VM", status=VmStatus.PAUSED)
        stopped_vm = VmConfig(id="vm-p-stop", name="Stopped VM", status=VmStatus.STOPPED)
        window.state.vms = {
            running_vm.id: running_vm,
            paused_vm.id: paused_vm,
            stopped_vm.id: stopped_vm,
        }
        window._update_ui()

        rows = {r.vm_id: r for r in list(window.vm_list_box)}

        # Running VM row '...' menu: Pause enabled, Start/Clone/Delete disabled
        run_items = rows["vm-p-run"].more_menu_btn.vm_menu_items
        self.assertTrue(run_items["pause_resume"].get_sensitive())
        self.assertEqual(run_items["pause_resume"]._menu_label, "Pause")
        self.assertFalse(run_items["start"].get_sensitive())
        self.assertFalse(run_items["delete"].get_sensitive())
        self.assertFalse(run_items["clone"].get_sensitive())
        self.assertTrue(run_items["about_vm"].get_sensitive())

        with patch.object(window.state, "pause_vm") as mock_pause:
            run_items["pause_resume"].emit("clicked")
            mock_pause.assert_called_once()
            self.assertEqual(mock_pause.call_args.args[0], "vm-p-run")

        # Paused VM row '...' menu: Resume enabled, Delete disabled
        pau_items = rows["vm-p-pau"].more_menu_btn.vm_menu_items
        self.assertTrue(pau_items["pause_resume"].get_sensitive())
        self.assertEqual(pau_items["pause_resume"]._menu_label, "Resume")
        self.assertFalse(pau_items["delete"].get_sensitive())

        with patch.object(window.state, "resume_vm") as mock_resume:
            pau_items["pause_resume"].emit("clicked")
            mock_resume.assert_called_once()
            self.assertEqual(mock_resume.call_args.args[0], "vm-p-pau")

        # Stopped VM row '...' menu: Start, Clone, Edit, Snapshots, About VM, Delete enabled
        stop_items = rows["vm-p-stop"].more_menu_btn.vm_menu_items
        self.assertTrue(stop_items["start"].get_sensitive())
        self.assertTrue(stop_items["clone"].get_sensitive())
        self.assertTrue(stop_items["delete"].get_sensitive())
        self.assertTrue(stop_items["about_vm"].get_sensitive())
        self.assertFalse(stop_items["shutdown"].get_sensitive())

        # Clicking 'About Virtual Machine' opens AboutVmDialog with full specs
        stop_items["about_vm"].emit("clicked")
        about_dlg = window._active_about_vm_dialog
        self.assertIsNotNone(about_dlg)
        spec_keys = [k for k, _v in about_dlg.spec_rows]
        self.assertIn("Operating System", spec_keys)
        self.assertIn("Disk (Actual / Virtual)", spec_keys)
        self.assertIn("Memory (RAM)", spec_keys)
        self.assertIn("Processor (vCPU)", spec_keys)
        self.assertIn("Video Memory / Console & Accelerator", spec_keys)
        self.assertIn("Firmware", spec_keys)
        self.assertIn("Network", spec_keys)
        about_dlg.close()
        about_dlg.destroy()

    def test_interactive_networking_page_and_network_edit_dialog(self):
        window = self._create_window()
        nat_vm = VmConfig(
            id="vm-net-1",
            name="NAT VM",
            network_mode=NetworkMode.USER_NAT,
            nic_model=NicModel.E1000E,
            mac_address="52:54:00:11:22:33",
            port_forwards=[PortForwardRule(name="ssh", protocol="tcp", host_ip="127.0.0.1", host_port=2222, guest_port=22)],
            link_up=True,
            status=VmStatus.STOPPED,
        )
        iso_vm = VmConfig(
            id="vm-net-2",
            name="Isolated VM",
            network_mode=NetworkMode.ISOLATED,
            status=VmStatus.STOPPED,
        )
        window.state.vms = {nat_vm.id: nat_vm, iso_vm.id: iso_vm}
        window._update_ui()

        # Networking page lists NIC model, MAC, rule count, and Edit Network / Ports button
        net_texts = _collect_label_texts(window.network_vms_box)
        self.assertIn("e1000e", net_texts)
        self.assertIn("52:54:00:11:22:33", net_texts)
        self.assertIn("1 rule(s)", net_texts)

        # Open NetworkEditDialog for NAT VM
        dlg = window._open_network_edit_dialog(nat_vm)
        self.assertTrue(dlg.save_btn.get_sensitive())

        # Adding 0.0.0.0 rule shows explicit security warning
        dlg.pf_host_ip_entry.set_text("0.0.0.0")
        self.assertTrue(dlg.validation_banner.has_css_class("validation-warning"))
        self.assertTrue(any("0.0.0.0" in w for w in dlg.validation_banner.warnings))

        # Invalid MAC triggers blocking red error
        dlg.mac_entry.set_text("01:00:5e:00:00:01")
        self.assertTrue(dlg.validation_banner.has_css_class("validation-error"))
        self.assertFalse(dlg.save_btn.get_sensitive())

        # Fix MAC, add HTTP preset, save -> invokes update_vm with rules
        dlg.pf_host_ip_entry.set_text("127.0.0.1")
        dlg.mac_entry.set_text("52:54:00:aa:bb:cc")
        dlg._add_preset_rule("http", "tcp", 8080, 80)
        self.assertTrue(dlg.save_btn.get_sensitive())
        with patch.object(window.state, "update_vm") as mock_upd:
            dlg.save_btn.emit("clicked")
            mock_upd.assert_called_once()
            kwargs = mock_upd.call_args.kwargs
            self.assertEqual(kwargs["nic_model"], NicModel.E1000E)
            self.assertEqual(kwargs["mac_address"], "52:54:00:aa:bb:cc")
            self.assertEqual(len(kwargs["port_forwards"]), 2)

        # Switching to Isolated disables port forwarding inputs
        dlg.mode_dropdown.set_selected(1)
        self.assertFalse(dlg.pf_add_btn.get_sensitive())
        self.assertTrue(dlg.pf_isolated_note.get_visible())
        dlg.close()
        dlg.destroy()

    def test_edit_vm_dialog_boot_order_and_nic_mac_controls(self):
        window = self._create_window()
        vm = VmConfig(
            id="vm-boot-1",
            name="Boot VM",
            boot_order=["cdrom", "disk", "network"],
            nic_model=NicModel.VIRTIO_NET,
            status=VmStatus.STOPPED,
        )
        dlg = window._open_edit_vm_dialog(vm)
        self.assertEqual(dlg._boot_order, ["cdrom", "disk", "network"])
        # Select first row (cdrom) and move down -> ["disk", "cdrom", "network"]
        dlg.boot_down_btn.emit("clicked")
        self.assertEqual(dlg._boot_order, ["disk", "cdrom", "network"])

        # Generate valid random MAC and reject invalid MAC
        dlg.mac_generate_btn.emit("clicked")
        self.assertTrue(dlg.mac_entry.get_text().startswith("52:54:00:"))
        dlg.mac_entry.set_text("bad-mac")
        self.assertFalse(dlg.save_btn.get_sensitive())
        dlg.mac_entry.set_text("52:54:00:12:34:56")
        dlg.nic_model_dropdown.set_selected(1)  # e1000e
        self.assertTrue(dlg.save_btn.get_sensitive())

        with patch.object(window.state, "update_vm") as mock_upd:
            dlg.save_btn.emit("clicked")
            mock_upd.assert_called_once()
            kwargs = mock_upd.call_args.kwargs
            self.assertEqual(kwargs["boot_order"], ["disk", "cdrom", "network"])
            self.assertEqual(kwargs["nic_model"], NicModel.E1000E)
            self.assertEqual(kwargs["mac_address"], "52:54:00:12:34:56")
        dlg.close()
        dlg.destroy()

    def test_manage_page_log_viewer_and_diagnostics_controls(self):
        window = self._create_window()
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "startup.log"
            log_file.write_text("[2027-01-01] LibreVM GUI started cleanly\n", encoding="utf-8")
            with patch.dict(os.environ, {"LIBREVM_STARTUP_LOG": str(log_file)}):
                window._update_host_manage_page()
                buf = window.log_text_view.get_buffer()
                start, end = buf.get_bounds()
                text = buf.get_text(start, end, False)
                self.assertIn("LibreVM GUI started cleanly", text)
                self.assertIsNotNone(window.export_diag_btn)
                self.assertIsNotNone(window.log_copy_btn)

    def test_modal_edit_vm_dialog_stopped_and_running(self):
        window = self._create_window()
        window.state.host_info = HostInfo(
            cpu_cores=12,
            total_memory_mb=32768,
            available_memory_mb=16384,
            storage_free_gb=500.0,
        )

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

    def test_esxi_action_toolbar_controls(self):
        window = self._create_window()

        self.assertIsNotNone(window.action_toolbar)
        # Simplified flat toolbar has ONLY 3 icon+label actions
        toolbar_buttons = _collect_buttons(window.action_toolbar)
        self.assertEqual(len(toolbar_buttons), 3)
        for btn in toolbar_buttons:
            self.assertTrue(btn.has_css_class("flat"))
            self.assertTrue(btn.has_css_class("esxi-flat-toolbar-btn"))
        self.assertEqual(window.toolbar_create_label.get_text(), "Create Virtual Machine")
        self.assertEqual(window.toolbar_shutdown_label.get_text(), "Stop")
        self.assertEqual(window.toolbar_reboot_label.get_text(), "Reboot")
        self.assertFalse(hasattr(window, "toolbar_actions_btn"))
        self.assertFalse(hasattr(window, "toolbar_refresh_btn"))

    def test_real_host_vcpu_disk_limits_and_ram_512mb_snapping(self):
        import librevm_gui

        # Clean 512 MB slider snapping (no messy 4321 MB values)
        self.assertEqual(librevm_gui.snap_ram_slider_value(4321, 512, 16384), 4096.0)
        self.assertEqual(librevm_gui.snap_ram_slider_value(4500, 512, 16384), 4608.0)
        self.assertEqual(librevm_gui.snap_ram_slider_value(2048, 512, 16384), 2048.0)

        window = self._create_window()
        window.state.host_info = HostInfo(
            cpu_cores=12,
            total_memory_mb=32768,
            available_memory_mb=24576,
            storage_free_gb=180.0,
            kvm_available=True,
            kvm_accessible=True,
        )

        # NewVmDialog locks vCPU upper to real host_cores (12) and disk upper to real free space (180 GB)
        window.toolbar_create_btn.emit("clicked")
        dlg = window._active_create_dialog
        self.assertIsNotNone(dlg)
        self.assertEqual(int(dlg.vcpu_adj.get_upper()), 12)
        self.assertEqual(int(dlg.disk_adj.get_upper()), 180)
        self.assertEqual(int(dlg.ram_adj.get_value()) % 512, 0)
        dlg.close()
        dlg.destroy()

        # EditVmDialog respects real host_cores and allows expanding up to current disk + free storage
        vm = VmConfig(id="vm-lim", name="Limit VM", vcpus=4, memory_mb=4096, disk_size_gb=40)
        ed = window._open_edit_vm_dialog(vm)
        self.assertEqual(int(ed.vcpu_adj.get_upper()), 12)
        self.assertEqual(int(ed.disk_adj.get_upper()), 40 + 180)
        ed.close()
        ed.destroy()

    def test_manage_master_detail_cards_and_search_filter(self):
        window = self._create_window()
        now = time.monotonic()

        vm1 = VmConfig(
            id="vm-r1",
            name="Alpha Linux",
            os_profile="ubuntu",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=40,
            status=VmStatus.RUNNING,
        )
        vm2 = VmConfig(
            id="vm-r2",
            name="Beta Windows",
            os_type=OsType.WINDOWS,
            os_profile="windows-11",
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

        # Left master pane has all 3 compact rows with hover '...' menu
        rows = list(window.vm_list_box)
        self.assertEqual(len(rows), 3)
        rows_by_id = {row.vm_id: row for row in rows}
        self.assertIn("4 vCPU · 4 GB · 40 GB", _collect_label_texts(rows_by_id["vm-r1"]))
        self.assertTrue(hasattr(rows_by_id["vm-r1"], "more_menu_btn"))
        self.assertIn("about_vm", rows_by_id["vm-r1"].more_menu_btn.vm_menu_items)

        # Selecting Alpha Linux renders VirtualBox 7.x collapsible info cards in scrollable detail pane
        window.vm_list_box.select_row(rows_by_id["vm-r1"])
        detail_texts = _collect_label_texts(window.manage_detail_box)
        for section_title in ("General", "System", "Display / Console", "Storage", "Network", "Snapshots"):
            self.assertIn(section_title, detail_texts)
        self.assertIn("spice:5911", detail_texts)
        self.assertIn("Alpha Linux - LibreVM", detail_texts)

        # Search filter narrows master list cleanly
        window.manage_search_entry.set_text("beta")
        window.manage_search_entry.emit("search-changed")
        filtered_rows = list(window.vm_list_box)
        self.assertEqual(len(filtered_rows), 1)
        self.assertEqual(filtered_rows[0].vm_id, "vm-r2")

    def test_multi_vm_monitor_page_sparkline_cards_and_filter(self):
        window = self._create_window()
        vm_run = VmConfig(
            id="vm-m1",
            name="Live Ubuntu",
            os_profile="ubuntu",
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=40,
            status=VmStatus.RUNNING,
        )
        vm_stop = VmConfig(
            id="vm-m2",
            name="Cold Debian",
            os_profile="debian",
            vcpus=2,
            memory_mb=2048,
            disk_size_gb=25,
            status=VmStatus.STOPPED,
        )
        window.state.vms = {vm_run.id: vm_run, vm_stop.id: vm_stop}
        window.state.vm_metrics = {
            "vm-m1": {"cpu_host_pct": 18.5, "cpu_vm_pct": 55.5, "ram_rss_mb": 1536.0, "ram_pct": 37.5}
        }
        window.state.host_sampler.cpu_history = [12.0, 22.5, 19.0]
        window.state.host_sampler.ram_history = [40.0, 42.0, 41.5]

        window._select_nav_item("monitor")
        self.assertEqual(window.content_stack.get_visible_child_name(), "monitor")
        self.assertIsInstance(window.monitor_sparkline_area, Gtk.DrawingArea)

        # All VMs shown by default
        monitor_texts = _collect_label_texts(window.monitor_vm_grid)
        self.assertIn("Live Ubuntu", monitor_texts)
        self.assertIn("Cold Debian", monitor_texts)
        self.assertTrue(any("18.5%" in t for t in monitor_texts))
        self.assertTrue(any("1536 / 4096 MB" in t for t in monitor_texts))

        # Running Only filter hides stopped VMs
        window.monitor_filter_running_btn.set_active(True)
        running_only_texts = _collect_label_texts(window.monitor_vm_grid)
        self.assertIn("Live Ubuntu", running_only_texts)
        self.assertNotIn("Cold Debian", running_only_texts)

    def test_tasks_popover_untruncated_errors_and_badge(self):
        window = self._create_window()

        self.assertFalse(hasattr(window, "recent_tasks_box"))
        self.assertIsNotNone(window.tasks_popover)
        self.assertIsNotNone(window.recent_tasks_list)
        self.assertFalse(window.tasks_dot_label.get_visible())

        t1 = window.state._start_task("Power On VM", "Alpha Linux")
        window.state._finish_task(t1, True, "Completed")

        long_error = (
            "Failed to execute core command: QEMU failed because Windows Hypervisor Platform "
            "returned ACCESS_DENIED while initializing vCPU 0 (full diagnostic error line must not be truncated)"
        )
        t2 = window.state._start_task("Update VM", "Beta Windows")
        window.state._finish_task(t2, False, long_error)

        window._update_recent_tasks()
        self.assertEqual(window.tasks_count_label.get_text(), "2")
        self.assertTrue(window.tasks_dot_label.get_visible())
        self.assertTrue(window.tasks_dot_label.has_css_class("tasks-dot-error"))

        rows = list(window.recent_tasks_list)
        self.assertEqual(len(rows), 2)

        # Full error text is preserved, wrapped, and selectable (no Initiator clutter)
        self.assertEqual(rows[0].result_label.get_text(), long_error)
        self.assertTrue(rows[0].result_label.get_wrap())
        self.assertTrue(rows[0].result_label.get_selectable())
        row0_texts = _collect_label_texts(rows[0])
        self.assertIn("Update VM", row0_texts)
        self.assertIn("Beta Windows", row0_texts)

        row1_texts = _collect_label_texts(rows[1])
        self.assertIn("Power On VM", row1_texts)
        self.assertIn("Alpha Linux", row1_texts)
        self.assertIn("Completed", row1_texts)

    def test_destroy_cleans_up_periodic_refresh_timer(self):
        window = self._create_window()
        self.assertIsNotNone(window._poll_source_id)
        # Monitor timer must stay idle (None) when not on Monitor page
        self.assertIsNone(window._monitor_source_id)
        self.assertFalse(window._destroyed)

        # Switching to Monitor starts the on-demand timer; leaving stops it
        window._select_nav_item("monitor")
        self.assertIsNotNone(window._monitor_source_id)
        window._select_nav_item("manage")
        self.assertIsNone(window._monitor_source_id)

        # Switching back to Monitor and destroying cleans up both timers
        window._select_nav_item("monitor")
        self.assertIsNotNone(window._monitor_source_id)

        window.destroy()
        self.window = None

        self.assertTrue(window._destroyed)
        self.assertIsNone(window._poll_source_id)
        self.assertIsNone(window._monitor_source_id)
        self.assertFalse(window._on_periodic_refresh())
        self.assertFalse(window._on_monitor_tick())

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
        initial_count = len(list(window.manage_detail_box))
        self.assertGreater(initial_count, 0)

        window._refresh_vm_detail(vm.id)
        self.assertEqual(len(list(window.manage_detail_box)), initial_count)

        window._refresh_vm_detail(vm.id)
        self.assertEqual(len(list(window.manage_detail_box)), initial_count)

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

    def test_snapshot_branching_tree_rows_and_annotated_dialog_ui(self):
        from librevm_gui import build_snapshot_tree_rows

        snaps = [
            {
                "id": "1",
                "name": "base",
                "parent": None,
                "description": "Fresh install",
                "created_at": "2027-01-01 10:00:00",
                "vcpus": 2,
                "memory_mb": 2048,
                "firmware": "uefi",
                "is_current": False,
            },
            {
                "id": "2",
                "name": "branch-a",
                "parent": "base",
                "description": "App v1",
                "created_at": "2027-01-01 11:00:00",
                "vcpus": 2,
                "memory_mb": 2048,
                "firmware": "uefi",
                "is_current": False,
            },
            {
                "id": "3",
                "name": "branch-b",
                "parent": "base",
                "description": "Experimental kernel",
                "created_at": "2027-01-01 12:00:00",
                "vcpus": 4,
                "memory_mb": 4096,
                "firmware": "uefi",
                "is_current": True,
            },
        ]
        tree_rows = build_snapshot_tree_rows(snaps)
        self.assertEqual(len(tree_rows), 4)
        self.assertEqual(tree_rows[0]["snap"]["name"], "base")
        self.assertEqual(tree_rows[1]["snap"]["name"], "branch-a")
        self.assertIn("├─ ", tree_rows[1]["prefix"])
        self.assertEqual(tree_rows[2]["snap"]["name"], "branch-b")
        self.assertIn("└─ ", tree_rows[2]["prefix"])
        self.assertEqual(tree_rows[3]["kind"], "current_state")
        self.assertIn("└─ ", tree_rows[3]["prefix"])

        window = self._create_window()
        vm = VmConfig(id="vm-tree", name="Tree VM", status=VmStatus.STOPPED)
        box = window._build_snapshot_dialog_content(vm)
        window._populate_snapshot_list(snaps, box)

        rows = list(window.snapshot_list_box)
        self.assertEqual(len(rows), 4)
        all_texts = _collect_label_texts(window.snapshot_list_box)
        self.assertIn("Active Branch", all_texts)
        self.assertIn("Current State", all_texts)

        # Selecting branch-b shows notes and hardware summary and enables Edit Note
        window.snapshot_list_box.select_row(rows[2])
        self.assertTrue(box.edit_note_btn.get_sensitive())
        detail_txt = box.detail_label.get_text()
        self.assertIn("branch-b", detail_txt)
        self.assertIn("Experimental kernel", detail_txt)
        self.assertIn("4 vCPU", detail_txt)

    def test_clone_vm_dialog_full_linked_and_running_guard(self):
        from librevm_gui import CloneVmDialog

        window = self._create_window()
        stopped_vm = VmConfig(id="vm-src", name="Ubuntu Base", status=VmStatus.STOPPED)
        dlg = CloneVmDialog(window, stopped_vm)
        try:
            self.assertTrue(dlg.clone_btn.get_sensitive())
            self.assertTrue(dlg.full_btn.get_active())

            # Toggle to Linked Clone -> warning shown, still valid
            dlg.linked_btn.set_active(True)
            self.assertTrue(dlg.clone_btn.get_sensitive())
            banner_texts = _collect_label_texts(dlg.validation_banner)
            self.assertTrue(any("Ubuntu Base" in t for t in banner_texts))

            # Empty name blocks cloning
            dlg.name_entry.set_text("   ")
            self.assertFalse(dlg.clone_btn.get_sensitive())

            # Valid name invokes state.clone_vm with linked=True
            dlg.name_entry.set_text("Ubuntu Linked")
            self.assertTrue(dlg.clone_btn.get_sensitive())
            with patch.object(window.state, "clone_vm") as mock_clone:
                dlg._on_clone_clicked(dlg.clone_btn)
                mock_clone.assert_called_once()
                args, kwargs = mock_clone.call_args
                self.assertEqual(args[0], "vm-src")
                self.assertEqual(args[1], "Ubuntu Linked")
                self.assertTrue(kwargs.get("linked"))
        finally:
            dlg.close()
            dlg.destroy()

        # Running source VM blocks cloning
        running_vm = VmConfig(id="vm-run", name="Running VM", status=VmStatus.RUNNING)
        dlg_run = CloneVmDialog(window, running_vm)
        try:
            self.assertFalse(dlg_run.clone_btn.get_sensitive())
        finally:
            dlg_run.close()
            dlg_run.destroy()

    def test_storage_page_actual_virtual_size_linked_badge_and_actions(self):
        window = self._create_window()
        base_vm = VmConfig(id="vm-base", name="Base VM", disk_size_gb=30, status=VmStatus.STOPPED)
        linked_vm = VmConfig(
            id="vm-linked",
            name="Linked VM",
            disk_size_gb=30,
            backing_vm_id="vm-base",
            status=VmStatus.STOPPED,
        )
        window.state.vms = {base_vm.id: base_vm, linked_vm.id: linked_vm}
        window.state.vm_disk_info = {
            "vm-linked": {
                "actual_size_bytes": 512 * 1024 * 1024,
                "virtual_size_bytes": 30 * 1024 * 1024 * 1024,
            }
        }
        window._update_storage_page()

        texts = _collect_label_texts(window.storage_vm_list_box)
        self.assertIn("Linked", texts)
        self.assertTrue(any("0.5 GB / 30.0 GB" in t for t in texts))

        btn_labels = [
            b.get_label()
            for b in _collect_buttons(window.storage_vm_list_box)
            if b.get_label()
        ]
        self.assertIn("Check Disk", btn_labels)
        self.assertIn("Import Disk", btn_labels)
        self.assertIn("Clone", btn_labels)

    def test_new_vm_dialog_import_existing_disk_mode_validation(self):
        from librevm_gui import NewVmDialog

        window = self._create_window()
        dlg = NewVmDialog(window)
        try:
            dlg.name_entry.set_text("Imported Box")
            dlg.disk_mode_import_btn.set_active(True)
            self.assertTrue(dlg.import_disk_box.get_visible())
            self.assertFalse(dlg.new_disk_box.get_visible())
            # Empty path -> blocked
            self.assertFalse(dlg.create_btn.get_sensitive())

            # Non-existent path -> blocked
            dlg.import_disk_entry.set_text("/nonexistent/image.vdi")
            self.assertFalse(dlg.create_btn.get_sensitive())

            # Existing file -> valid and passed to create_vm
            with tempfile.NamedTemporaryFile(suffix=".vdi", delete=False) as tf:
                tmp_path = tf.name
            try:
                dlg.import_disk_entry.set_text(tmp_path)
                self.assertTrue(dlg.create_btn.get_sensitive())
                with patch.object(window.state, "create_vm") as mock_create:
                    dlg._on_create_clicked(dlg.create_btn)
                    mock_create.assert_called_once()
                    self.assertEqual(mock_create.call_args.kwargs.get("import_disk"), tmp_path)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        finally:
            dlg.close()
            dlg.destroy()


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
