#!/usr/bin/env python3
import gettext
import locale
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, GLib, Gdk, Gio

from librevm_state import (
    LibreVMState,
    VmConfig,
    VmStatus,
    NetworkMode,
    FirmwareType,
    OsType,
    HostInfo,
    TaskRecord,
    format_duration,
    get_host_label,
    get_host_uptime_seconds,
    get_hostname,
    get_storage_usage,
)

try:
    from . import __version__ as APP_VERSION
except ImportError:
    try:
        from __init__ import __version__ as APP_VERSION
    except ImportError:
        APP_VERSION = "1.0.0"

APP_ID = "org.librevm.LibreVM"
TRANSLATION_DOMAIN = "librevm"


class LibreVMWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app)
        self.set_default_size(1200, 800)
        self.set_title(_("LibreVM"))

        self.state = LibreVMState()
        self.state.add_callback(self._on_state_changed)
        self._current_detail_vm_id: Optional[str] = None
        self._navigator_visible: bool = True
        self._tasks_expanded: bool = True
        self._poll_source_id: Optional[int] = None
        self._destroyed: bool = False
        self._nav_rows: Dict[str, Gtk.ListBoxRow] = {}
        self._nav_labels: Dict[str, Gtk.Label] = {}
        self._table_header_labels: List[List[Gtk.Label]] = []

        self._configure_icon_theme()
        self._setup_ui()
        self._setup_css()

        self.connect("close-request", self._on_window_cleanup)
        self.connect("destroy", self._on_window_cleanup)

        self.state.refresh_host_info()
        self.state.refresh_vms()
        self._poll_source_id = GLib.timeout_add_seconds(5, self._on_periodic_refresh)

    # ------------------------------------------------------------------
    # Lifecycle & icon setup
    # ------------------------------------------------------------------

    def _configure_icon_theme(self) -> None:
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                theme = Gtk.IconTheme.get_for_display(display)
                share_dir = Path(__file__).parent
                repo_icons = share_dir.parent.parent / "usr" / "share" / "icons"
                for candidate in (
                    share_dir,
                    repo_icons,
                    Path("/opt/librevm/share/librevm"),
                    Path("/opt/librevm/share/icons"),
                    Path("/usr/share/icons"),
                ):
                    if candidate.is_dir():
                        theme.add_search_path(str(candidate))
            self.set_icon_name("librevm")
        except Exception:
            pass

    def _resolve_brand_icon_path(self) -> Optional[Path]:
        here = Path(__file__).resolve().parent
        candidates = [
            here / "librevm.svg",
            here.parent.parent.parent / "usr" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "librevm.svg",
            here.parent / "icons" / "hicolor" / "scalable" / "apps" / "librevm.svg",
            Path("/opt/librevm/share/librevm/librevm.svg"),
            Path("/opt/librevm/share/icons/hicolor/scalable/apps/librevm.svg"),
            Path("/usr/share/librevm/librevm.svg"),
            Path("/usr/share/icons/hicolor/scalable/apps/librevm.svg"),
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _create_brand_icon(self) -> Gtk.Image:
        icon_path = self._resolve_brand_icon_path()
        if icon_path is not None:
            try:
                image = Gtk.Image.new_from_file(str(icon_path))
                image.set_pixel_size(24)
                return image
            except Exception:
                pass
        image = Gtk.Image.new_from_icon_name("computer-symbolic")
        image.set_pixel_size(24)
        return image

    def destroy(self) -> None:
        self._on_window_cleanup()
        super().destroy()

    def _on_window_cleanup(self, *_args: Any) -> bool:
        self._destroyed = True
        if self._poll_source_id is not None:
            try:
                GLib.source_remove(self._poll_source_id)
            except Exception:
                pass
            self._poll_source_id = None
        return False

    def _on_periodic_refresh(self) -> bool:
        if self._destroyed:
            self._poll_source_id = None
            return False
        self.state.refresh_vms()
        self.state.refresh_running_telemetry()
        self._update_host_uptime_and_storage()
        return True

    # ------------------------------------------------------------------
    # Top-level layout (ESXi Host Client shell)
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_content(root_box)

        root_box.append(self._setup_top_header())

        self.split_view = Adw.NavigationSplitView()
        self.split_view.set_vexpand(True)
        self.split_view.set_min_sidebar_width(220)
        self.split_view.set_max_sidebar_width(280)
        root_box.append(self.split_view)

        self._setup_navigator()
        self._setup_main_pane()

    def _setup_top_header(self) -> Gtk.Widget:
        handle = Gtk.WindowHandle()
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bar.add_css_class("esxi-topbar")

        # Far left: icon + LibreVM title + Navigator collapse/expand button
        self.brand_icon = self._create_brand_icon()
        self.brand_icon.add_css_class("esxi-brand-icon")
        bar.append(self.brand_icon)

        self.brand_title = Gtk.Label(label=_("LibreVM"))
        self.brand_title.add_css_class("esxi-brand-title")
        bar.append(self.brand_title)

        self.nav_toggle_btn = Gtk.Button.new_from_icon_name("sidebar-show-symbolic")
        self.nav_toggle_btn.add_css_class("esxi-topbar-btn")
        self.nav_toggle_btn.set_tooltip_text(_("Toggle Navigator"))
        self.nav_toggle_btn.connect("clicked", self._on_toggle_navigator)
        bar.append(self.nav_toggle_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bar.append(spacer)

        # Right side: quick VM search, host user@hostname, TR/EN selector, Help, window controls
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.add_css_class("esxi-search")
        self.search_entry.set_placeholder_text(_("Search VMs..."))
        self.search_entry.set_size_request(210, -1)
        self.search_entry.connect("search-changed", self._on_search_changed)
        bar.append(self.search_entry)

        host_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        host_box.add_css_class("esxi-host-chip")
        host_icon = Gtk.Image.new_from_icon_name("avatar-default-symbolic")
        host_icon.set_pixel_size(14)
        host_box.append(host_icon)
        self.host_user_label = Gtk.Label(label=get_host_label())
        self.host_user_label.add_css_class("esxi-host-label")
        host_box.append(self.host_user_label)
        bar.append(host_box)

        self.lang_combo = Gtk.ComboBoxText()
        self.lang_combo.add_css_class("esxi-lang-combo")
        self.lang_combo.append("en", "EN")
        self.lang_combo.append("tr", "TR")
        raw_locale = (locale.getlocale()[0] or "en").lower()
        current_locale = "tr" if raw_locale.startswith(("tr", "turkish")) else "en"
        self.lang_combo.set_active_id(current_locale)
        self.lang_combo.set_tooltip_text(_("Language"))
        self.lang_combo.connect("changed", self._on_language_changed)
        bar.append(self.lang_combo)

        self.help_btn = Gtk.Button(label=_("Help"))
        self.help_btn.add_css_class("esxi-topbar-btn")
        self.help_btn.set_tooltip_text(_("Help & About"))
        self.help_btn.connect("clicked", self._on_help_clicked)
        bar.append(self.help_btn)

        controls = Gtk.WindowControls(side=Gtk.PackType.END)
        controls.add_css_class("esxi-window-controls")
        bar.append(controls)

        handle.set_child(bar)
        return handle

    # ------------------------------------------------------------------
    # Left Collapsible Navigator
    # ------------------------------------------------------------------

    def _setup_navigator(self) -> None:
        self.navigator_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.navigator_box.add_css_class("esxi-navigator")

        nav_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        nav_header.add_css_class("esxi-nav-header")
        self.nav_header_label = Gtk.Label(label=_("Navigator"))
        self.nav_header_label.set_halign(Gtk.Align.START)
        self.nav_header_label.set_hexpand(True)
        nav_header.append(self.nav_header_label)
        self.navigator_box.append(nav_header)

        self.navigator_list = Gtk.ListBox()
        self.navigator_list.add_css_class("esxi-nav-list")
        self.navigator_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.navigator_list.connect("row-selected", self._on_nav_selected)

        nav_items = [
            ("host", _("Host"), "computer-symbolic", False),
            ("host_manage", _("Manage"), "emblem-system-symbolic", True),
            ("host_monitor", _("Monitor"), "utilities-system-monitor-symbolic", True),
            ("vms", _("Virtual Machines"), "system-run-symbolic", False),
            ("storage", _("Storage"), "drive-harddisk-symbolic", False),
            ("networking", _("Networking"), "network-wired-symbolic", False),
        ]

        self.vm_count_badge = Gtk.Label(label="0/0")
        self.vm_count_badge.add_css_class("esxi-badge")

        for nav_id, label_text, icon_name, is_sub in nav_items:
            row = Gtk.ListBoxRow()
            row.nav_id = nav_id
            row.add_css_class("esxi-nav-row")
            if is_sub:
                row.add_css_class("esxi-nav-subrow")

            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(16)
            row_box.append(icon)

            lbl = Gtk.Label(label=label_text)
            lbl.set_halign(Gtk.Align.START)
            lbl.set_hexpand(True)
            row_box.append(lbl)
            self._nav_labels[nav_id] = lbl

            if nav_id == "vms":
                row_box.append(self.vm_count_badge)

            row.set_child(row_box)
            self.navigator_list.append(row)
            self._nav_rows[nav_id] = row

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.navigator_list)
        scrolled.set_vexpand(True)
        self.navigator_box.append(scrolled)

        sidebar_page = Adw.NavigationPage.new(self.navigator_box, _("Navigator"))
        self.split_view.set_sidebar(sidebar_page)
        self.navigator_list.select_row(self._nav_rows["host"])

    def _on_toggle_navigator(self, _button: Optional[Gtk.Button] = None) -> None:
        self._navigator_visible = not self._navigator_visible
        self.split_view.set_collapsed(not self._navigator_visible)
        self.split_view.set_show_content(True)
        self.navigator_box.set_visible(self._navigator_visible)

    def _on_nav_selected(self, _list_box: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]) -> None:
        if row is None:
            return
        nav_id = getattr(row, "nav_id", None)
        page_map = {
            "host": "overview",
            "host_manage": "host_manage",
            "host_monitor": "host_monitor",
            "vms": "vms",
            "storage": "storage",
            "networking": "networking",
        }
        target_page = page_map.get(nav_id)
        if target_page and hasattr(self, "content_stack"):
            self._current_detail_vm_id = None
            self.content_stack.set_visible_child_name(target_page)
            self._update_toolbar_sensitivity()

    # ------------------------------------------------------------------
    # Right Main Pane: Action Toolbar + Content Stack + Recent Tasks
    # ------------------------------------------------------------------

    def _setup_main_pane(self) -> None:
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        main_box.add_css_class("esxi-main")

        main_box.append(self._setup_action_toolbar())

        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.content_stack.set_transition_duration(120)

        self._setup_overview_page()
        self._setup_host_manage_page()
        self._setup_host_monitor_page()
        self._setup_vms_page()
        self._setup_storage_page()
        self._setup_networking_page()
        self._setup_vm_detail_page()
        self._setup_new_vm_wizard()

        self.content_stack.set_visible_child_name("overview")
        main_box.append(self.content_stack)

        main_box.append(self._setup_recent_tasks_panel())

        content_page = Adw.NavigationPage.new(main_box, _("LibreVM"))
        self.split_view.set_content(content_page)
        self._update_toolbar_sensitivity()

    def _setup_action_toolbar(self) -> Gtk.Widget:
        self.action_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.action_toolbar.add_css_class("esxi-toolbar")

        self.toolbar_create_btn = Gtk.Button(label=_("+ Create / Register VM"))
        self.toolbar_create_btn.add_css_class("esxi-primary-btn")
        self.toolbar_create_btn.connect("clicked", self._on_new_vm)
        self.action_toolbar.append(self.toolbar_create_btn)

        self.toolbar_shutdown_btn = Gtk.Button(label=_("Shut down"))
        self.toolbar_shutdown_btn.add_css_class("esxi-toolbar-btn")
        self.toolbar_shutdown_btn.connect("clicked", self._on_toolbar_shutdown)
        self.action_toolbar.append(self.toolbar_shutdown_btn)

        self.toolbar_reboot_btn = Gtk.Button(label=_("Reboot"))
        self.toolbar_reboot_btn.add_css_class("esxi-toolbar-btn")
        self.toolbar_reboot_btn.connect("clicked", self._on_toolbar_reboot)
        self.action_toolbar.append(self.toolbar_reboot_btn)

        self.toolbar_refresh_btn = Gtk.Button(label=_("Refresh"))
        self.toolbar_refresh_btn.add_css_class("esxi-toolbar-btn")
        self.toolbar_refresh_btn.connect("clicked", self._on_toolbar_refresh)
        self.action_toolbar.append(self.toolbar_refresh_btn)

        # Actions MenuButton + Popover
        self.toolbar_actions_btn = Gtk.MenuButton(label=_("Actions"))
        self.toolbar_actions_btn.add_css_class("esxi-toolbar-btn")
        self.actions_popover = Gtk.Popover()
        popover_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        popover_box.set_margin_top(6)
        popover_box.set_margin_bottom(6)
        popover_box.set_margin_start(6)
        popover_box.set_margin_end(6)

        self.action_start_btn = Gtk.Button(label=_("Start"))
        self.action_start_btn.add_css_class("flat")
        self.action_start_btn.set_halign(Gtk.Align.FILL)
        self.action_start_btn.connect("clicked", self._on_action_start)
        popover_box.append(self.action_start_btn)

        self.action_force_stop_btn = Gtk.Button(label=_("Force Stop"))
        self.action_force_stop_btn.add_css_class("flat")
        self.action_force_stop_btn.set_halign(Gtk.Align.FILL)
        self.action_force_stop_btn.connect("clicked", self._on_action_force_stop)
        popover_box.append(self.action_force_stop_btn)

        self.action_console_btn = Gtk.Button(label=_("Open Console"))
        self.action_console_btn.add_css_class("flat")
        self.action_console_btn.set_halign(Gtk.Align.FILL)
        self.action_console_btn.connect("clicked", self._on_action_console)
        popover_box.append(self.action_console_btn)

        self.action_snapshots_btn = Gtk.Button(label=_("Snapshots"))
        self.action_snapshots_btn.add_css_class("flat")
        self.action_snapshots_btn.set_halign(Gtk.Align.FILL)
        self.action_snapshots_btn.connect("clicked", self._on_action_snapshots)
        popover_box.append(self.action_snapshots_btn)

        self.action_details_btn = Gtk.Button(label=_("View Details"))
        self.action_details_btn.add_css_class("flat")
        self.action_details_btn.set_halign(Gtk.Align.FILL)
        self.action_details_btn.connect("clicked", self._on_action_details)
        popover_box.append(self.action_details_btn)

        popover_box.append(Gtk.Separator())

        self.action_delete_btn = Gtk.Button(label=_("Delete"))
        self.action_delete_btn.add_css_class("flat")
        self.action_delete_btn.add_css_class("destructive-action")
        self.action_delete_btn.set_halign(Gtk.Align.FILL)
        self.action_delete_btn.connect("clicked", self._on_action_delete)
        popover_box.append(self.action_delete_btn)

        self.actions_popover.set_child(popover_box)
        self.toolbar_actions_btn.set_popover(self.actions_popover)
        self.action_toolbar.append(self.toolbar_actions_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        self.action_toolbar.append(spacer)

        self.toolbar_selection_label = Gtk.Label(label="")
        self.toolbar_selection_label.add_css_class("dim-label")
        self.action_toolbar.append(self.toolbar_selection_label)

        return self.action_toolbar

    # ------------------------------------------------------------------
    # Reusable ESXi Card & Progress Bar builders
    # ------------------------------------------------------------------

    def _create_esxi_card(self, title: str, body: Gtk.Widget) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("esxi-card")

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_box.add_css_class("esxi-card-header")
        header_label = Gtk.Label(label=title)
        header_label.set_halign(Gtk.Align.START)
        header_label.set_hexpand(True)
        header_box.append(header_label)
        card.append(header_box)

        body_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body_wrap.add_css_class("esxi-card-body")
        body_wrap.append(body)
        card.append(body_wrap)

        card.header_label = header_label
        card.body_wrap = body_wrap
        return card

    def _create_card(self, child: Gtk.Widget) -> Gtk.Box:
        """Create a styled card container."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("esxi-card")
        card.append(child)
        return card

    def _create_resource_bar(self, title: str) -> Gtk.Box:
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_lbl = Gtk.Label(label=title)
        title_lbl.add_css_class("esxi-metric-title")
        title_lbl.set_halign(Gtk.Align.START)
        title_lbl.set_hexpand(True)
        top.append(title_lbl)

        val_lbl = Gtk.Label(label="0%")
        val_lbl.add_css_class("esxi-metric-value")
        val_lbl.set_halign(Gtk.Align.END)
        top.append(val_lbl)
        container.append(top)

        bar = Gtk.ProgressBar()
        bar.add_css_class("esxi-progress")
        bar.set_fraction(0.0)
        container.append(bar)

        detail_lbl = Gtk.Label(label="")
        detail_lbl.add_css_class("dim-label")
        detail_lbl.set_halign(Gtk.Align.START)
        container.append(detail_lbl)

        container.title_label = title_lbl
        container.value_label = val_lbl
        container.progress_bar = bar
        container.detail_label = detail_lbl
        return container

    def _create_stat_pill(self, title: str, value: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("esxi-stat-pill")
        val = Gtk.Label(label=value)
        val.add_css_class("title-3")
        val.set_halign(Gtk.Align.CENTER)
        box.append(val)
        lbl = Gtk.Label(label=title)
        lbl.add_css_class("dim-label")
        lbl.set_halign(Gtk.Align.CENTER)
        box.append(lbl)
        box.value_label = val
        box.title_label = lbl
        return box

    # ------------------------------------------------------------------
    # Reusable Multi-VM Live Status Table
    # ------------------------------------------------------------------

    def _create_vm_table(self, title: str) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("esxi-card")
        card.set_vexpand(True)

        header_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_bar.add_css_class("esxi-card-header")
        title_label = Gtk.Label(label=title)
        title_label.set_halign(Gtk.Align.START)
        title_label.set_hexpand(True)
        header_bar.append(title_label)

        count_label = Gtk.Label(label="0")
        count_label.add_css_class("dim-label")
        header_bar.append(count_label)
        card.append(header_bar)

        # Column headers
        col_defs = [
            (_("Status"), 105, False),
            (_("Name"), 180, True),
            (_("vCPU"), 55, False),
            (_("RAM"), 75, False),
            (_("Disk"), 70, False),
            (_("Console / Port"), 115, False),
            (_("Uptime"), 95, False),
            (_("Quick Actions"), 210, False),
        ]
        col_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        col_header.add_css_class("esxi-table-header")
        header_labels: List[Gtk.Label] = []
        for col_title, width, expand in col_defs:
            lbl = Gtk.Label(label=col_title)
            lbl.set_halign(Gtk.Align.START)
            lbl.set_size_request(width, -1)
            lbl.set_hexpand(expand)
            col_header.append(lbl)
            header_labels.append(lbl)
        self._table_header_labels.append(header_labels)
        card.append(col_header)

        list_box = Gtk.ListBox()
        list_box.add_css_class("esxi-table-list")
        list_box.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        list_box.connect("selected-rows-changed", self._on_table_selection_changed)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(list_box)
        scrolled.set_vexpand(True)
        scrolled.set_min_content_height(180)
        card.append(scrolled)

        card.header_label = title_label
        card.count_label = count_label
        card.list_box = list_box
        return card

    def _create_vm_table_row(self, vm: VmConfig) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.add_css_class("esxi-table-row")
        row.vm_id = vm.id

        # Double-click opens VM details
        gesture = Gtk.GestureClick.new()
        gesture.connect("pressed", self._on_vm_row_clicked, vm.id)
        row.add_controller(gesture)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)

        # 1. Status (colored dot + status text)
        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        status_box.set_size_request(105, -1)
        dot = Gtk.Label(label="●")
        dot.add_css_class(f"dot-{vm.status.value}")
        status_box.append(dot)
        status_lbl = Gtk.Label(label=_(vm.status.value.capitalize()))
        status_lbl.add_css_class(f"status-{vm.status.value}")
        status_lbl.set_halign(Gtk.Align.START)
        status_box.append(status_lbl)
        box.append(status_box)

        # 2. Name (with subtitle)
        name_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name_box.set_size_request(180, -1)
        name_box.set_hexpand(True)
        name_lbl = Gtk.Label(label=vm.name)
        name_lbl.add_css_class("esxi-vm-name")
        name_lbl.set_halign(Gtk.Align.START)
        name_lbl.set_ellipsize(3)  # Pango.EllipsizeMode.END
        name_box.append(name_lbl)
        sub = f"{vm.os_type.value.capitalize()} · {vm.firmware.value.upper()} · {vm.network_mode.value}"
        sub_lbl = Gtk.Label(label=sub)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("esxi-vm-sub")
        sub_lbl.set_halign(Gtk.Align.START)
        name_box.append(sub_lbl)
        box.append(name_box)

        # 3. vCPU
        vcpu_lbl = Gtk.Label(label=str(vm.vcpus))
        vcpu_lbl.set_size_request(55, -1)
        vcpu_lbl.set_halign(Gtk.Align.START)
        box.append(vcpu_lbl)

        # 4. RAM
        ram_text = (
            f"{vm.memory_mb // 1024} GB"
            if vm.memory_mb >= 1024 and vm.memory_mb % 1024 == 0
            else f"{vm.memory_mb} MB"
        )
        ram_lbl = Gtk.Label(label=ram_text)
        ram_lbl.set_size_request(75, -1)
        ram_lbl.set_halign(Gtk.Align.START)
        box.append(ram_lbl)

        # 5. Disk
        disk_lbl = Gtk.Label(label=f"{vm.disk_size_gb} GB")
        disk_lbl.set_size_request(70, -1)
        disk_lbl.set_halign(Gtk.Align.START)
        box.append(disk_lbl)

        # 6. Console / Port
        console_lbl = Gtk.Label(label=self.state.get_vm_console_label(vm.id))
        console_lbl.set_size_request(115, -1)
        console_lbl.set_halign(Gtk.Align.START)
        console_lbl.add_css_class("monospace")
        box.append(console_lbl)

        # 7. Uptime
        uptime_lbl = Gtk.Label(label=self.state.get_vm_uptime(vm.id))
        uptime_lbl.set_size_request(95, -1)
        uptime_lbl.set_halign(Gtk.Align.START)
        uptime_lbl.add_css_class("monospace")
        box.append(uptime_lbl)

        # 8. Quick Actions
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions_box.set_size_request(210, -1)

        start_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        start_btn.add_css_class("esxi-row-btn")
        start_btn.set_tooltip_text(_("Start"))
        start_btn.set_sensitive(vm.status != VmStatus.RUNNING)
        start_btn.connect("clicked", lambda btn, vid=vm.id: self._on_start_vm(vid, btn))
        actions_box.append(start_btn)

        stop_btn = Gtk.Button.new_from_icon_name("media-playback-stop-symbolic")
        stop_btn.add_css_class("esxi-row-btn")
        stop_btn.set_tooltip_text(_("Stop"))
        stop_btn.set_sensitive(vm.status == VmStatus.RUNNING)
        stop_btn.connect("clicked", lambda btn, vid=vm.id: self._on_stop_vm(vid, False, btn))
        actions_box.append(stop_btn)

        console_btn = Gtk.Button.new_from_icon_name("utilities-terminal-symbolic")
        console_btn.add_css_class("esxi-row-btn")
        console_btn.set_tooltip_text(_("Open Console"))
        console_btn.set_sensitive(vm.status == VmStatus.RUNNING)
        console_btn.connect("clicked", lambda btn, vid=vm.id: self._on_open_console(vid, btn))
        actions_box.append(console_btn)

        snap_btn = Gtk.Button.new_from_icon_name("document-save-symbolic")
        snap_btn.add_css_class("esxi-row-btn")
        snap_btn.set_tooltip_text(_("Snapshots"))
        snap_btn.connect("clicked", lambda _btn, v=vm: self._show_snapshots(v))
        actions_box.append(snap_btn)

        details_btn = Gtk.Button(label=_("Details"))
        details_btn.add_css_class("esxi-row-btn")
        details_btn.connect("clicked", lambda _btn, vid=vm.id: self._show_vm_detail(vid))
        actions_box.append(details_btn)

        box.append(actions_box)
        row.set_child(box)
        return row

    def _on_vm_row_clicked(
        self,
        _gesture: Gtk.GestureClick,
        n_press: int,
        _x: float,
        _y: float,
        vm_id: str,
    ) -> None:
        if n_press == 2:
            self._show_vm_detail(vm_id)

    def _on_table_selection_changed(self, _list_box: Gtk.ListBox) -> None:
        self._update_toolbar_sensitivity()

    def _get_active_vm_table(self) -> Gtk.ListBox:
        visible = self.content_stack.get_visible_child_name() if hasattr(self, "content_stack") else "overview"
        if visible == "overview" and hasattr(self, "host_vm_table"):
            return self.host_vm_table.list_box
        return self.vm_list_box

    def _get_selected_vms(self) -> List[VmConfig]:
        if (
            self._current_detail_vm_id
            and hasattr(self, "content_stack")
            and self.content_stack.get_visible_child_name() == "detail"
        ):
            vm = self.state.get_vm(self._current_detail_vm_id)
            return [vm] if vm else []

        list_box = self._get_active_vm_table()
        rows = list_box.get_selected_rows()
        if not rows:
            single = list_box.get_selected_row()
            rows = [single] if single else []

        selected: List[VmConfig] = []
        for row in rows:
            vm_id = getattr(row, "vm_id", None)
            if vm_id:
                vm = self.state.get_vm(vm_id)
                if vm:
                    selected.append(vm)
        return selected

    def _update_toolbar_sensitivity(self) -> None:
        selected = self._get_selected_vms()
        has_any = len(selected) > 0
        has_running = any(vm.status == VmStatus.RUNNING for vm in selected)
        has_stopped = any(vm.status != VmStatus.RUNNING for vm in selected)

        self.toolbar_shutdown_btn.set_sensitive(has_running)
        self.toolbar_reboot_btn.set_sensitive(has_running)
        self.action_start_btn.set_sensitive(has_stopped)
        self.action_force_stop_btn.set_sensitive(has_running)
        self.action_console_btn.set_sensitive(has_running)
        self.action_snapshots_btn.set_sensitive(has_any)
        self.action_details_btn.set_sensitive(has_any)
        self.action_delete_btn.set_sensitive(has_any)

        if has_any:
            self.toolbar_selection_label.set_text(_("{} VM(s) selected").format(len(selected)))
        else:
            self.toolbar_selection_label.set_text("")

    # ------------------------------------------------------------------
    # Pages: Overview, Host Manage, Host Monitor, VMs, Storage, Networking
    # ------------------------------------------------------------------

    def _setup_overview_page(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(12)
        outer.set_margin_bottom(12)
        outer.set_margin_start(14)
        outer.set_margin_end(14)

        # Host Summary Card (Left: Host metadata + accel status; Right: CPU/RAM/Storage bars)
        summary_body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)

        left_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left_col.set_hexpand(True)

        # Host key-value grid
        info_grid = Gtk.Grid()
        info_grid.set_row_spacing(6)
        info_grid.set_column_spacing(16)

        self.host_name_key = Gtk.Label(label=_("Hostname"))
        self.host_name_key.add_css_class("dim-label")
        self.host_name_key.set_halign(Gtk.Align.START)
        self.host_name_val = Gtk.Label(label=get_hostname())
        self.host_name_val.set_halign(Gtk.Align.START)
        info_grid.attach(self.host_name_key, 0, 0, 1, 1)
        info_grid.attach(self.host_name_val, 1, 0, 1, 1)

        self.host_ver_key = Gtk.Label(label=_("Version"))
        self.host_ver_key.add_css_class("dim-label")
        self.host_ver_key.set_halign(Gtk.Align.START)
        self.host_ver_val = Gtk.Label(label=f"LibreVM {APP_VERSION}")
        self.host_ver_val.set_halign(Gtk.Align.START)
        info_grid.attach(self.host_ver_key, 0, 1, 1, 1)
        info_grid.attach(self.host_ver_val, 1, 1, 1, 1)

        self.host_uptime_key = Gtk.Label(label=_("Uptime"))
        self.host_uptime_key.add_css_class("dim-label")
        self.host_uptime_key.set_halign(Gtk.Align.START)
        self.host_uptime_val = Gtk.Label(label=format_duration(get_host_uptime_seconds()))
        self.host_uptime_val.set_halign(Gtk.Align.START)
        self.host_uptime_val.add_css_class("monospace")
        info_grid.attach(self.host_uptime_key, 0, 2, 1, 1)
        info_grid.attach(self.host_uptime_val, 1, 2, 1, 1)

        left_col.append(info_grid)

        # KVM / WHPX Acceleration Status row
        accel_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        accel_box.add_css_class("esxi-accel-banner")
        self.kvm_status_icon = Gtk.Image.new_from_icon_name("dialog-question-symbolic")
        self.kvm_status_icon.set_pixel_size(24)
        accel_box.append(self.kvm_status_icon)

        accel_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.kvm_status_title = Gtk.Label(label=_("Checking Hypervisor..."))
        self.kvm_status_title.add_css_class("esxi-accel-title")
        self.kvm_status_title.set_halign(Gtk.Align.START)
        accel_text.append(self.kvm_status_title)

        self.kvm_status_subtitle = Gtk.Label(label="")
        self.kvm_status_subtitle.add_css_class("dim-label")
        self.kvm_status_subtitle.set_halign(Gtk.Align.START)
        self.kvm_status_subtitle.set_wrap(True)
        accel_text.append(self.kvm_status_subtitle)
        accel_box.append(accel_text)
        left_col.append(accel_box)

        # Compact VM count pills
        pills_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.total_vms_card = self._create_stat_pill(_("Total VMs"), "0")
        self.running_vms_card = self._create_stat_pill(_("Running"), "0")
        self.stopped_vms_card = self._create_stat_pill(_("Stopped"), "0")
        pills_box.append(self.total_vms_card)
        pills_box.append(self.running_vms_card)
        pills_box.append(self.stopped_vms_card)
        left_col.append(pills_box)

        summary_body.append(left_col)

        # Divider
        summary_body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        # Right column: CPU / Memory / Storage progress bars
        right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right_col.set_hexpand(True)
        self.overview_cpu_bar = self._create_resource_bar(_("CPU"))
        self.overview_mem_bar = self._create_resource_bar(_("Memory"))
        self.overview_storage_bar = self._create_resource_bar(_("Storage"))
        right_col.append(self.overview_cpu_bar)
        right_col.append(self.overview_mem_bar)
        right_col.append(self.overview_storage_bar)
        summary_body.append(right_col)

        self.host_summary_card = self._create_esxi_card(_("Host Summary"), summary_body)
        outer.append(self.host_summary_card)

        # Multi-VM Live Status Table below Host Summary Card
        self.host_vm_table = self._create_vm_table(_("Virtual Machines"))
        outer.append(self.host_vm_table)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(outer)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "overview")

    def _setup_host_manage_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        self.manage_caps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.manage_caps_card = self._create_esxi_card(_("System & Hypervisor Capabilities"), self.manage_caps_box)
        box.append(self.manage_caps_card)

        self.manage_firmware_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.manage_firmware_card = self._create_esxi_card(_("Firmware (UEFI / OVMF)"), self.manage_firmware_box)
        box.append(self.manage_firmware_card)

        self.manage_settings_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.manage_settings_card = self._create_esxi_card(_("Host Configuration"), self.manage_settings_box)
        box.append(self.manage_settings_card)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(box)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "host_manage")

    def _setup_host_monitor_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        bars_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.monitor_cpu_bar = self._create_resource_bar(_("CPU Allocation"))
        self.monitor_mem_bar = self._create_resource_bar(_("Memory Usage"))
        self.monitor_storage_bar = self._create_resource_bar(_("Storage Usage"))
        bars_box.append(self.monitor_cpu_bar)
        bars_box.append(self.monitor_mem_bar)
        bars_box.append(self.monitor_storage_bar)
        self.monitor_util_card = self._create_esxi_card(_("Live Resource Utilization"), bars_box)
        box.append(self.monitor_util_card)

        self.monitor_breakdown_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.monitor_breakdown_card = self._create_esxi_card(_("VM Resource Allocation Breakdown"), self.monitor_breakdown_box)
        box.append(self.monitor_breakdown_card)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(box)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "host_monitor")

    def _setup_vms_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        self.vms_table = self._create_vm_table(_("Virtual Machines"))
        self.vm_list_box = self.vms_table.list_box
        box.append(self.vms_table)

        self.content_stack.add_named(box, "vms")

    def _setup_storage_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        storage_summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.storage_page_bar = self._create_resource_bar(_("Local Datastore"))
        storage_summary.append(self.storage_page_bar)
        self.storage_host_card = self._create_esxi_card(_("Host Storage Usage"), storage_summary)
        box.append(self.storage_host_card)

        self.storage_vm_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.storage_vms_card = self._create_esxi_card(_("VM Disk Allocations"), self.storage_vm_list_box)
        box.append(self.storage_vms_card)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(box)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "storage")

    def _setup_networking_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        self.network_switches_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.network_switches_card = self._create_esxi_card(_("Virtual Switches"), self.network_switches_box)
        box.append(self.network_switches_card)

        self.network_vms_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.network_vms_card = self._create_esxi_card(_("VM Network Assignments"), self.network_vms_box)
        box.append(self.network_vms_card)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(box)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "networking")

    # ------------------------------------------------------------------
    # VM Detail Page & New VM Wizard
    # ------------------------------------------------------------------

    def _setup_vm_detail_page(self) -> None:
        self.detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.detail_header = Adw.HeaderBar()
        self.detail_header.add_css_class("esxi-sub-header")
        self.detail_back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self.detail_back_btn.set_tooltip_text(_("Back to Overview"))
        self.detail_back_btn.connect("clicked", lambda _: self._show_overview())
        self.detail_header.pack_start(self.detail_back_btn)
        self.detail_box.append(self.detail_header)

        self.detail_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.detail_content.set_margin_top(14)
        self.detail_content.set_margin_bottom(14)
        self.detail_content.set_margin_start(16)
        self.detail_content.set_margin_end(16)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.detail_content)
        scrolled.set_vexpand(True)
        self.detail_box.append(scrolled)

        self.content_stack.add_named(self.detail_box, "detail")

    def _setup_new_vm_wizard(self) -> None:
        self.wizard = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        wizard_header = Adw.HeaderBar()
        wizard_header.add_css_class("esxi-sub-header")
        self.wizard_title_widget = Adw.WindowTitle.new(_("New Virtual Machine"), "")
        wizard_header.set_title_widget(self.wizard_title_widget)
        wizard_back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        wizard_back_btn.set_tooltip_text(_("Back to Overview"))
        wizard_back_btn.connect("clicked", lambda _: self._show_overview())
        wizard_header.pack_start(wizard_back_btn)
        self.wizard.append(wizard_header)

        wizard_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        wizard_box.set_margin_top(16)
        wizard_box.set_margin_bottom(16)
        wizard_box.set_margin_start(20)
        wizard_box.set_margin_end(20)

        self.wizard_name = self._create_entry_row(_("Name"), _("My VM"))
        wizard_box.append(self.wizard_name)

        self.wizard_os_type = Adw.ComboRow()
        self.wizard_os_type.set_title(_("Operating System"))
        os_model = Gtk.StringList.new([_("Linux"), _("Windows"), _("BSD"), _("Other")])
        self.wizard_os_type.set_model(os_model)
        wizard_box.append(self.wizard_os_type)

        self.wizard_firmware = Adw.ComboRow()
        self.wizard_firmware.set_title(_("Firmware"))
        firmware_model = Gtk.StringList.new([_("UEFI"), _("BIOS")])
        self.wizard_firmware.set_model(firmware_model)
        wizard_box.append(self.wizard_firmware)

        self.wizard_network = Adw.ComboRow()
        self.wizard_network.set_title(_("Network Mode"))
        network_model = Gtk.StringList.new([_("User NAT (Internet access)"), _("Isolated (No network)")])
        self.wizard_network.set_model(network_model)
        wizard_box.append(self.wizard_network)

        self.wizard_iso = self._create_entry_row(_("ISO Image (Optional)"), _("Path to ISO file"))
        iso_btn = Gtk.Button.new_from_icon_name("document-open-symbolic")
        iso_btn.set_valign(Gtk.Align.CENTER)
        iso_btn.connect("clicked", self._on_iso_select)
        self.wizard_iso.add_suffix(iso_btn)
        wizard_box.append(self.wizard_iso)

        self.wizard_vcpus = Adw.SpinRow()
        self.wizard_vcpus.set_title(_("vCPUs"))
        self.wizard_vcpus.set_range(1, 256)
        self.wizard_vcpus.set_value(2)
        wizard_box.append(self.wizard_vcpus)

        self.wizard_memory = Adw.SpinRow()
        self.wizard_memory.set_title(_("Memory (MB)"))
        self.wizard_memory.set_range(256, 1048576)
        adj = self.wizard_memory.get_adjustment()
        adj.set_step_increment(128)
        adj.set_page_increment(1024)
        self.wizard_memory.set_value(2048)
        wizard_box.append(self.wizard_memory)

        self.wizard_disk = Adw.SpinRow()
        self.wizard_disk.set_title(_("Disk Size (GB)"))
        self.wizard_disk.set_range(1, 1048576)
        adj = self.wizard_disk.get_adjustment()
        adj.set_step_increment(1)
        adj.set_page_increment(10)
        self.wizard_disk.set_value(20)
        wizard_box.append(self.wizard_disk)

        self.wizard_username = self._create_entry_row(_("Username"), "user", "user")
        wizard_box.append(self.wizard_username)

        self.wizard_password = self._create_password_entry_row(_("Password (Optional)"), _("Leave empty for no password"))
        wizard_box.append(self.wizard_password)

        self.wizard_hostname = self._create_entry_row(_("Hostname"), "librevm", "librevm")
        wizard_box.append(self.wizard_hostname)

        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        actions_box.set_halign(Gtk.Align.END)

        self.wizard_cancel_btn = Gtk.Button(label=_("Cancel"))
        self.wizard_cancel_btn.connect("clicked", lambda _: self._show_overview())
        actions_box.append(self.wizard_cancel_btn)

        self.wizard_create_btn = Gtk.Button(label=_("Create VM"))
        self.wizard_create_btn.add_css_class("esxi-primary-btn")
        self.wizard_create_btn.connect("clicked", self._on_create_vm)
        actions_box.append(self.wizard_create_btn)
        wizard_box.append(actions_box)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(wizard_box)
        scrolled.set_vexpand(True)
        self.wizard.append(scrolled)

        self.content_stack.add_named(self.wizard, "wizard")

    def _create_entry_row(self, title: str, placeholder: str = "", text: str = "") -> Adw.ActionRow:
        """Create an entry row with placeholder support."""
        row = Adw.ActionRow()
        row.set_title(title)

        entry = Gtk.Entry()
        entry.set_hexpand(True)
        entry.set_valign(Gtk.Align.CENTER)
        entry.set_text(text)
        if placeholder:
            entry.props.placeholder_text = placeholder

        row.add_suffix(entry)
        row.set_activatable_widget(entry)
        row.entry = entry
        return row

    def _create_password_entry_row(self, title: str, placeholder: str = "") -> Adw.ActionRow:
        """Create a password entry row with placeholder support."""
        row = Adw.ActionRow()
        row.set_title(title)

        entry = Gtk.PasswordEntry()
        entry.set_hexpand(True)
        entry.set_valign(Gtk.Align.CENTER)
        if placeholder:
            entry.props.placeholder_text = placeholder

        row.add_suffix(entry)
        row.set_activatable_widget(entry)
        row.entry = entry
        return row

    def _get_entry_text(self, row: Adw.ActionRow) -> str:
        """Read text from an entry or password entry row."""
        entry = getattr(row, "entry", None)
        if entry is not None:
            return entry.get_text()
        return ""

    def _set_entry_text(self, row: Adw.ActionRow, text: str) -> None:
        """Set text on an entry or password entry row."""
        entry = getattr(row, "entry", None)
        if entry is not None:
            entry.set_text(text)

    # ------------------------------------------------------------------
    # Bottom Recent Tasks Panel
    # ------------------------------------------------------------------

    def _setup_recent_tasks_panel(self) -> Gtk.Widget:
        self.recent_tasks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.recent_tasks_box.add_css_class("esxi-tasks-panel")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("esxi-tasks-header")

        self.tasks_header_label = Gtk.Label(label=_("Recent Tasks"))
        self.tasks_header_label.set_halign(Gtk.Align.START)
        self.tasks_header_label.set_hexpand(True)
        header.append(self.tasks_header_label)

        self.tasks_count_label = Gtk.Label(label="0")
        self.tasks_count_label.add_css_class("dim-label")
        header.append(self.tasks_count_label)

        self.tasks_toggle_btn = Gtk.Button.new_from_icon_name("pan-down-symbolic")
        self.tasks_toggle_btn.add_css_class("flat")
        self.tasks_toggle_btn.set_tooltip_text(_("Toggle Recent Tasks"))
        self.tasks_toggle_btn.connect("clicked", self._on_toggle_recent_tasks)
        header.append(self.tasks_toggle_btn)

        self.recent_tasks_box.append(header)

        self.recent_tasks_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        col_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        col_header.add_css_class("esxi-table-header")
        task_cols = [
            (_("Task"), 150, False),
            (_("Target"), 150, True),
            (_("Initiator"), 100, False),
            (_("Queued / Started"), 145, False),
            (_("Result"), 160, True),
            (_("Completed"), 145, False),
        ]
        self._task_col_labels: List[Gtk.Label] = []
        for title, width, expand in task_cols:
            lbl = Gtk.Label(label=title)
            lbl.set_size_request(width, -1)
            lbl.set_halign(Gtk.Align.START)
            lbl.set_hexpand(expand)
            col_header.append(lbl)
            self._task_col_labels.append(lbl)
        self.recent_tasks_body.append(col_header)

        self.recent_tasks_list = Gtk.ListBox()
        self.recent_tasks_list.add_css_class("esxi-table-list")
        self.recent_tasks_list.set_selection_mode(Gtk.SelectionMode.NONE)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.recent_tasks_list)
        scrolled.set_min_content_height(110)
        scrolled.set_max_content_height(155)
        self.recent_tasks_body.append(scrolled)

        self.recent_tasks_box.append(self.recent_tasks_body)
        return self.recent_tasks_box

    def _on_toggle_recent_tasks(self, _button: Gtk.Button) -> None:
        self._tasks_expanded = not self._tasks_expanded
        self.recent_tasks_body.set_visible(self._tasks_expanded)
        icon = "pan-down-symbolic" if self._tasks_expanded else "pan-up-symbolic"
        self.tasks_toggle_btn.set_icon_name(icon)

    # ------------------------------------------------------------------
    # ESXi CSS Theme
    # ------------------------------------------------------------------

    def _setup_css(self) -> None:
        css = b"""
        .esxi-topbar {
            background-color: #2c3b4a;
            border-bottom: 1px solid #1f2a35;
            color: #eef3f7;
            padding: 6px 12px;
            min-height: 44px;
        }
        .esxi-brand-title {
            color: #eef3f7;
            font-size: 16px;
            font-weight: 700;
            margin-right: 6px;
        }
        .esxi-topbar-btn {
            background-color: transparent;
            color: #eef3f7;
            border: 1px solid rgba(238, 243, 247, 0.2);
            border-radius: 3px;
            padding: 4px 10px;
            min-height: 28px;
        }
        .esxi-topbar-btn:hover {
            background-color: #3a4c5e;
        }
        .esxi-host-chip {
            color: #eef3f7;
            padding: 2px 8px;
        }
        .esxi-host-label {
            color: #eef3f7;
            font-size: 12px;
            font-weight: 600;
        }
        .esxi-search {
            background-color: #22303d;
            color: #eef3f7;
            border: 1px solid #405366;
            border-radius: 3px;
            min-height: 28px;
        }
        .esxi-lang-combo button {
            background-color: #22303d;
            color: #eef3f7;
            border: 1px solid #405366;
            border-radius: 3px;
            min-height: 28px;
        }
        .esxi-window-controls button {
            color: #eef3f7;
        }
        .esxi-navigator {
            background-color: #e6ecf0;
            border-right: 1px solid #c2ccd4;
            color: #1f2a35;
        }
        .esxi-nav-header {
            background-color: #dce4ea;
            border-bottom: 1px solid #c2ccd4;
            padding: 8px 12px;
            font-weight: 700;
            font-size: 12px;
            color: #2c3b4a;
        }
        .esxi-nav-list {
            background-color: #e6ecf0;
        }
        .esxi-nav-row {
            padding: 8px 12px;
            border-left: 3px solid transparent;
            color: #1f2a35;
        }
        .esxi-nav-row:hover {
            background-color: #dce4ea;
        }
        .esxi-nav-row:selected {
            background-color: #d4e4f1;
            border-left: 3px solid #1d70b8;
            color: #1d70b8;
            font-weight: 600;
        }
        .esxi-nav-subrow {
            padding-left: 30px;
        }
        .esxi-badge {
            background-color: #1d70b8;
            color: #ffffff;
            border-radius: 10px;
            padding: 1px 7px;
            font-size: 11px;
            font-weight: 700;
        }
        .esxi-main {
            background-color: #dce3e8;
            color: #1f2a35;
        }
        .esxi-toolbar {
            background-color: #eef2f5;
            border-bottom: 1px solid #c2ccd4;
            padding: 6px 12px;
        }
        .esxi-primary-btn {
            background-color: #1d70b8;
            color: #ffffff;
            border: 1px solid #165994;
            border-radius: 3px;
            padding: 5px 12px;
            font-weight: 600;
        }
        .esxi-primary-btn:hover {
            background-color: #18609e;
        }
        .esxi-toolbar-btn {
            background-color: #f5f7f9;
            color: #1f2a35;
            border: 1px solid #c2ccd4;
            border-radius: 3px;
            padding: 5px 10px;
        }
        .esxi-toolbar-btn:hover {
            background-color: #e9eef2;
        }
        .esxi-sub-header {
            background-color: #e9eef2;
            border-bottom: 1px solid #c2ccd4;
            color: #1f2a35;
        }
        .esxi-card {
            background-color: #f5f7f9;
            border: 1px solid #c2ccd4;
            border-radius: 3px;
        }
        .esxi-card-header {
            background-color: #e9eef2;
            border-bottom: 1px solid #c2ccd4;
            padding: 7px 12px;
            font-weight: 700;
            font-size: 13px;
            color: #2c3b4a;
        }
        .esxi-card-body {
            background-color: #f5f7f9;
            padding: 12px;
            color: #1f2a35;
        }
        .esxi-accel-banner {
            background-color: #eef2f5;
            border: 1px solid #d5dde4;
            border-radius: 3px;
            padding: 8px 10px;
        }
        .esxi-accel-title {
            font-weight: 700;
            color: #1f2a35;
        }
        .esxi-stat-pill {
            background-color: #eef2f5;
            border: 1px solid #d5dde4;
            border-radius: 3px;
            padding: 6px 14px;
            min-width: 78px;
        }
        .esxi-metric-title {
            font-weight: 600;
            font-size: 12px;
            color: #2c3b4a;
        }
        .esxi-metric-value {
            font-weight: 700;
            font-size: 12px;
            color: #1f2a35;
        }
        .esxi-progress trough {
            background-color: #d5dde4;
            min-height: 10px;
            border-radius: 2px;
        }
        .esxi-progress progress {
            background-color: #2d74a8;
            min-height: 10px;
            border-radius: 2px;
        }
        .esxi-table-header {
            background-color: #e9eef2;
            border-bottom: 1px solid #c2ccd4;
            padding: 6px 10px;
            font-weight: 700;
            font-size: 12px;
            color: #2c3b4a;
        }
        .esxi-table-list {
            background-color: #f5f7f9;
        }
        .esxi-table-row {
            background-color: #f5f7f9;
            border-bottom: 1px solid #dde4ea;
            padding: 6px 10px;
            color: #1f2a35;
            border-left: 3px solid transparent;
        }
        .esxi-table-row:hover {
            background-color: #eef4f9;
        }
        .esxi-table-row:selected {
            background-color: #d4e4f1;
            border-left: 3px solid #1d70b8;
        }
        .esxi-vm-name {
            font-weight: 600;
            color: #1f2a35;
        }
        .esxi-vm-sub {
            font-size: 11px;
        }
        .esxi-row-btn {
            background-color: #eef2f5;
            color: #1f2a35;
            border: 1px solid #c2ccd4;
            border-radius: 3px;
            padding: 2px 6px;
            min-height: 24px;
        }
        .esxi-row-btn:hover {
            background-color: #dce4ea;
        }
        .esxi-tasks-panel {
            background-color: #f5f7f9;
            border-top: 2px solid #c2ccd4;
        }
        .esxi-tasks-header {
            background-color: #e9eef2;
            border-bottom: 1px solid #c2ccd4;
            padding: 5px 12px;
            font-weight: 700;
            font-size: 12px;
            color: #2c3b4a;
        }
        .esxi-switch-card {
            background-color: #eef2f5;
            border: 1px solid #c2ccd4;
            border-radius: 3px;
            padding: 12px;
        }
        .status-running, .status-succeeded, .dot-running, .dot-succeeded, .success {
            color: #3e9c35;
            font-weight: 600;
        }
        .status-paused, .status-warning, .dot-paused, .dot-warning, .warning {
            color: #d9822b;
            font-weight: 600;
        }
        .status-stopped, .dot-stopped {
            color: #6c7a86;
            font-weight: 600;
        }
        .status-error, .status-failed, .dot-error, .dot-failed, .error {
            color: #c93b3b;
            font-weight: 600;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    # ------------------------------------------------------------------
    # State Update & Rendering
    # ------------------------------------------------------------------

    def _on_state_changed(self) -> None:
        if not self._destroyed:
            self._update_ui()

    def _update_ui(self) -> None:
        self._update_overview()
        self._update_vm_list()
        self._update_host_manage_page()
        self._update_host_monitor_page()
        self._update_storage_page()
        self._update_networking_page()
        self._update_recent_tasks()
        self._update_toolbar_sensitivity()

    def _update_host_uptime_and_storage(self) -> None:
        self.host_uptime_val.set_text(format_duration(get_host_uptime_seconds()))
        storage = get_storage_usage()
        total_gb = storage["total_gb"]
        used_gb = storage["used_gb"]
        free_gb = storage["free_gb"]
        frac = min(1.0, max(0.0, used_gb / total_gb)) if total_gb > 0 else 0.0
        pct = int(round(frac * 100))
        detail = _("{} GB used / {} GB total ({} GB free)").format(used_gb, total_gb, free_gb)
        for bar_widget in (self.overview_storage_bar, self.monitor_storage_bar, self.storage_page_bar):
            bar_widget.progress_bar.set_fraction(frac)
            bar_widget.value_label.set_text(f"{pct}%")
            bar_widget.detail_label.set_text(detail)

    def _update_overview(self) -> None:
        vms = self.state.get_all_vms()
        total = len(vms)
        running = sum(1 for vm in vms if vm.status == VmStatus.RUNNING)
        stopped = sum(1 for vm in vms if vm.status == VmStatus.STOPPED)

        self._update_stat_card(self.total_vms_card, str(total))
        self._update_stat_card(self.running_vms_card, str(running))
        self._update_stat_card(self.stopped_vms_card, str(stopped))
        self.vm_count_badge.set_text(f"{running}/{total}")
        self._update_host_uptime_and_storage()

        hi = self.state.host_info
        if not hi:
            return

        qemu_ver = f" · QEMU {hi.qemu_version}" if hi.qemu_version else ""
        self.host_ver_val.set_text(f"LibreVM {APP_VERSION}{qemu_ver}")

        for css_class in ("success", "warning", "error"):
            self.kvm_status_icon.remove_css_class(css_class)

        if sys.platform == "win32":
            if hi.kvm_available and hi.kvm_accessible:
                self.kvm_status_icon.set_from_icon_name("emblem-ok-symbolic")
                self.kvm_status_icon.add_css_class("success")
                self.kvm_status_title.set_text(_("WHPX Hardware Acceleration"))
                self.kvm_status_subtitle.set_text(_("Ready for virtualization"))
            elif hi.kvm_available:
                self.kvm_status_icon.set_from_icon_name("dialog-warning-symbolic")
                self.kvm_status_icon.add_css_class("warning")
                self.kvm_status_title.set_text(_("Hypervisor Available With Restricted Access"))
                self.kvm_status_subtitle.set_text(_("Check Windows Hypervisor Platform permissions"))
            else:
                self.kvm_status_icon.set_from_icon_name("dialog-error-symbolic")
                self.kvm_status_icon.add_css_class("error")
                self.kvm_status_title.set_text(_("WHPX Not Available"))
                self.kvm_status_subtitle.set_text(_("Enable Windows Hypervisor Platform or use TCG software emulation"))
        else:
            if hi.kvm_available and hi.kvm_accessible:
                self.kvm_status_icon.set_from_icon_name("emblem-ok-symbolic")
                self.kvm_status_icon.add_css_class("success")
                self.kvm_status_title.set_text(_("KVM Hardware Acceleration"))
                self.kvm_status_subtitle.set_text(_("Ready for virtualization"))
            elif hi.kvm_available:
                self.kvm_status_icon.set_from_icon_name("dialog-warning-symbolic")
                self.kvm_status_icon.add_css_class("warning")
                self.kvm_status_title.set_text(_("KVM Available But Not Accessible"))
                self.kvm_status_subtitle.set_text(_("Add user to 'kvm' group: sudo usermod -aG kvm $USER"))
            else:
                self.kvm_status_icon.set_from_icon_name("dialog-error-symbolic")
                self.kvm_status_icon.add_css_class("error")
                self.kvm_status_title.set_text(_("KVM Not Available"))
                self.kvm_status_subtitle.set_text(_("Enable virtualization in BIOS/UEFI and ensure KVM module is loaded"))

        # CPU bar (allocated running vCPUs vs host cores)
        running_vcpus = sum(vm.vcpus for vm in vms if vm.status == VmStatus.RUNNING)
        cpu_frac = min(1.0, running_vcpus / hi.cpu_cores) if hi.cpu_cores > 0 else 0.0
        cpu_pct = int(round(cpu_frac * 100))
        cpu_detail = _("{} running vCPUs / {} host cores").format(running_vcpus, hi.cpu_cores)
        for bar_widget in (self.overview_cpu_bar, self.monitor_cpu_bar):
            bar_widget.progress_bar.set_fraction(cpu_frac)
            bar_widget.value_label.set_text(f"{cpu_pct}%")
            bar_widget.detail_label.set_text(cpu_detail)

        # Memory bar (used host RAM vs total host RAM)
        used_mem_mb = max(0, hi.total_memory_mb - hi.available_memory_mb)
        mem_frac = min(1.0, used_mem_mb / hi.total_memory_mb) if hi.total_memory_mb > 0 else 0.0
        mem_pct = int(round(mem_frac * 100))
        used_gb = used_mem_mb / 1024.0
        total_gb = hi.total_memory_mb / 1024.0
        mem_detail = _("{:.1f} GB used / {:.1f} GB total").format(used_gb, total_gb)
        for bar_widget in (self.overview_mem_bar, self.monitor_mem_bar):
            bar_widget.progress_bar.set_fraction(mem_frac)
            bar_widget.value_label.set_text(f"{mem_pct}%")
            bar_widget.detail_label.set_text(mem_detail)

    def _update_stat_card(self, card: Gtk.Box, value: str) -> None:
        value_label = getattr(card, "value_label", None)
        if value_label:
            value_label.set_text(value)

    def _clear_box(self, box: Gtk.Box) -> None:
        for child in list(box):
            box.remove(child)

    def _populate_vm_table(self, table_card: Gtk.Box, vms: List[VmConfig]) -> None:
        list_box = table_card.list_box
        selected_rows = list_box.get_selected_rows()
        if not selected_rows:
            single = list_box.get_selected_row()
            selected_rows = [single] if single else []
        selected_ids = {
            getattr(row, "vm_id", None)
            for row in selected_rows
            if getattr(row, "vm_id", None) is not None
        }

        for child in list(list_box):
            list_box.remove(child)

        running_count = sum(1 for vm in vms if vm.status == VmStatus.RUNNING)
        table_card.count_label.set_text(_("{} running / {} total").format(running_count, len(vms)))

        if not vms:
            empty_label = Gtk.Label(
                label=_("No virtual machines yet. Click '+ Create / Register VM' to create one.")
            )
            empty_label.add_css_class("dim-label")
            empty_label.set_halign(Gtk.Align.CENTER)
            empty_label.set_valign(Gtk.Align.CENTER)
            empty_label.set_margin_top(32)
            empty_label.set_margin_bottom(32)
            list_box.append(empty_label)
            return

        for vm in vms:
            row = self._create_vm_table_row(vm)
            list_box.append(row)
            if vm.id in selected_ids:
                list_box.select_row(row)

    def _update_vm_list(self) -> None:
        vms = self.state.get_all_vms()
        vms.sort(key=lambda vm: vm.name.lower())

        self._populate_vm_table(self.host_vm_table, vms)
        self._populate_vm_table(self.vms_table, vms)

        if self.search_entry.get_text():
            self._on_search_changed(self.search_entry)

    def _update_host_manage_page(self) -> None:
        hi = self.state.host_info
        self._clear_box(self.manage_caps_box)
        self._clear_box(self.manage_firmware_box)
        self._clear_box(self.manage_settings_box)

        caps_grid = Gtk.Grid()
        caps_grid.set_row_spacing(6)
        caps_grid.set_column_spacing(20)
        caps_rows = [
            (_("Hostname"), get_hostname()),
            (_("Platform"), sys.platform),
            (_("LibreVM Version"), APP_VERSION),
            (_("QEMU Binary"), (hi.qemu_binary if hi and hi.qemu_binary else _("Not detected"))),
            (_("qemu-img Binary"), (hi.qemu_img_binary if hi and hi.qemu_img_binary else _("Not detected"))),
            (_("QEMU Version"), (hi.qemu_version if hi and hi.qemu_version else _("Unknown"))),
            (
                _("Hardware Acceleration"),
                (_("Enabled") if hi and hi.kvm_available and hi.kvm_accessible else _("Unavailable / Software")),
            ),
        ]
        for idx, (k, v) in enumerate(caps_rows):
            kl = Gtk.Label(label=k)
            kl.add_css_class("dim-label")
            kl.set_halign(Gtk.Align.START)
            vl = Gtk.Label(label=v)
            vl.set_halign(Gtk.Align.START)
            vl.set_selectable(True)
            caps_grid.attach(kl, 0, idx, 1, 1)
            caps_grid.attach(vl, 1, idx, 1, 1)
        self.manage_caps_box.append(caps_grid)

        if hi and (hi.ovmf_code_paths or hi.ovmf_vars_paths):
            for path in hi.ovmf_code_paths:
                lbl = Gtk.Label(label=f"OVMF CODE: {path}")
                lbl.set_halign(Gtk.Align.START)
                lbl.add_css_class("monospace")
                self.manage_firmware_box.append(lbl)
            for path in hi.ovmf_vars_paths:
                lbl = Gtk.Label(label=f"OVMF VARS: {path}")
                lbl.set_halign(Gtk.Align.START)
                lbl.add_css_class("monospace")
                self.manage_firmware_box.append(lbl)
        else:
            empty_fw = Gtk.Label(label=_("No UEFI/OVMF firmware images detected."))
            empty_fw.add_css_class("dim-label")
            empty_fw.set_halign(Gtk.Align.START)
            self.manage_firmware_box.append(empty_fw)

        settings_grid = Gtk.Grid()
        settings_grid.set_row_spacing(6)
        settings_grid.set_column_spacing(20)
        settings_rows = [
            (_("Core Binary"), self.state.core_binary),
            (_("Active Language"), (self.lang_combo.get_active_id() or "en").upper()),
            (_("Host Operator"), get_host_label()),
        ]
        for idx, (k, v) in enumerate(settings_rows):
            kl = Gtk.Label(label=k)
            kl.add_css_class("dim-label")
            kl.set_halign(Gtk.Align.START)
            vl = Gtk.Label(label=v)
            vl.set_halign(Gtk.Align.START)
            settings_grid.attach(kl, 0, idx, 1, 1)
            settings_grid.attach(vl, 1, idx, 1, 1)
        self.manage_settings_box.append(settings_grid)

    def _update_host_monitor_page(self) -> None:
        vms = self.state.get_all_vms()
        self._clear_box(self.monitor_breakdown_box)

        total_vcpus = sum(vm.vcpus for vm in vms)
        running_vcpus = sum(vm.vcpus for vm in vms if vm.status == VmStatus.RUNNING)
        total_ram_mb = sum(vm.memory_mb for vm in vms)
        running_ram_mb = sum(vm.memory_mb for vm in vms if vm.status == VmStatus.RUNNING)
        total_disk_gb = sum(vm.disk_size_gb for vm in vms)

        summary = Gtk.Label(
            label=_("Provisioned: {} vCPUs ({} active) · {:.1f} GB RAM ({:.1f} GB active) · {} GB Disk").format(
                total_vcpus, running_vcpus, total_ram_mb / 1024.0, running_ram_mb / 1024.0, total_disk_gb
            )
        )
        summary.set_halign(Gtk.Align.START)
        summary.add_css_class("esxi-metric-value")
        self.monitor_breakdown_box.append(summary)

        if not vms:
            empty = Gtk.Label(label=_("No virtual machines to monitor."))
            empty.add_css_class("dim-label")
            empty.set_halign(Gtk.Align.START)
            self.monitor_breakdown_box.append(empty)
            return

        for vm in sorted(vms, key=lambda x: x.name.lower()):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("esxi-table-row")
            dot = Gtk.Label(label="●")
            dot.add_css_class(f"dot-{vm.status.value}")
            row.append(dot)

            name = Gtk.Label(label=vm.name)
            name.set_hexpand(True)
            name.set_halign(Gtk.Align.START)
            row.append(name)

            stats = Gtk.Label(
                label=f"{vm.vcpus} vCPU · {vm.memory_mb} MB · {vm.disk_size_gb} GB · {self.state.get_vm_uptime(vm.id)}"
            )
            stats.add_css_class("monospace")
            row.append(stats)
            self.monitor_breakdown_box.append(row)

    def _update_storage_page(self) -> None:
        vms = sorted(self.state.get_all_vms(), key=lambda x: x.name.lower())
        self._clear_box(self.storage_vm_list_box)

        if not vms:
            empty = Gtk.Label(label=_("No virtual machine disks allocated yet."))
            empty.add_css_class("dim-label")
            empty.set_halign(Gtk.Align.START)
            self.storage_vm_list_box.append(empty)
            return

        for vm in vms:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("esxi-table-row")

            name = Gtk.Label(label=vm.name)
            name.add_css_class("esxi-vm-name")
            name.set_size_request(180, -1)
            name.set_halign(Gtk.Align.START)
            row.append(name)

            disk = Gtk.Label(label=f"{vm.disk_size_gb} GB")
            disk.set_size_request(80, -1)
            disk.set_halign(Gtk.Align.START)
            row.append(disk)

            iso = Gtk.Label(label=vm.iso_path or _("No ISO attached"))
            iso.add_css_class("dim-label")
            iso.set_hexpand(True)
            iso.set_halign(Gtk.Align.START)
            iso.set_ellipsize(3)
            row.append(iso)

            fw = Gtk.Label(label=vm.firmware.value.upper())
            fw.set_size_request(60, -1)
            row.append(fw)

            self.storage_vm_list_box.append(row)

    def _update_networking_page(self) -> None:
        vms = sorted(self.state.get_all_vms(), key=lambda x: x.name.lower())
        self._clear_box(self.network_switches_box)
        self._clear_box(self.network_vms_box)

        nat_vms = [vm for vm in vms if vm.network_mode == NetworkMode.USER_NAT]
        iso_vms = [vm for vm in vms if vm.network_mode == NetworkMode.ISOLATED]

        switches = [
            (_("vSwitch0 — User NAT"), _("Outbound internet access via QEMU user-mode NAT"), len(nat_vms)),
            (_("vSwitch1 — Isolated"), _("Isolated private network (no external access)"), len(iso_vms)),
        ]
        for title, desc, count in switches:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.add_css_class("esxi-switch-card")
            box.set_hexpand(True)
            t_lbl = Gtk.Label(label=title)
            t_lbl.add_css_class("esxi-accel-title")
            t_lbl.set_halign(Gtk.Align.START)
            box.append(t_lbl)
            d_lbl = Gtk.Label(label=desc)
            d_lbl.add_css_class("dim-label")
            d_lbl.set_halign(Gtk.Align.START)
            d_lbl.set_wrap(True)
            box.append(d_lbl)
            c_lbl = Gtk.Label(label=_("Attached VMs: {}").format(count))
            c_lbl.set_halign(Gtk.Align.START)
            box.append(c_lbl)
            self.network_switches_box.append(box)

        if not vms:
            empty = Gtk.Label(label=_("No virtual machines attached to switches."))
            empty.add_css_class("dim-label")
            empty.set_halign(Gtk.Align.START)
            self.network_vms_box.append(empty)
            return

        for vm in vms:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("esxi-table-row")

            name = Gtk.Label(label=vm.name)
            name.add_css_class("esxi-vm-name")
            name.set_size_request(180, -1)
            name.set_halign(Gtk.Align.START)
            row.append(name)

            mode_label = (
                _("User NAT") if vm.network_mode == NetworkMode.USER_NAT else _("Isolated")
            )
            mode = Gtk.Label(label=mode_label)
            mode.set_size_request(130, -1)
            mode.set_halign(Gtk.Align.START)
            row.append(mode)

            status = Gtk.Label(label=_(vm.status.value.capitalize()))
            status.add_css_class(f"status-{vm.status.value}")
            status.set_size_request(90, -1)
            status.set_halign(Gtk.Align.START)
            row.append(status)

            console = Gtk.Label(label=self.state.get_vm_console_label(vm.id))
            console.add_css_class("monospace")
            console.set_hexpand(True)
            console.set_halign(Gtk.Align.START)
            row.append(console)

            self.network_vms_box.append(row)

    def _update_recent_tasks(self) -> None:
        tasks = self.state.get_recent_tasks()
        self.tasks_count_label.set_text(str(len(tasks)))

        for child in list(self.recent_tasks_list):
            self.recent_tasks_list.remove(child)

        if not tasks:
            empty = Gtk.Label(label=_("No recent tasks."))
            empty.add_css_class("dim-label")
            empty.set_halign(Gtk.Align.CENTER)
            empty.set_margin_top(16)
            empty.set_margin_bottom(16)
            self.recent_tasks_list.append(empty)
            return

        for task in tasks:
            self.recent_tasks_list.append(self._create_task_row(task))

    def _create_task_row(self, task: TaskRecord) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.add_css_class("esxi-table-row")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        task_lbl = Gtk.Label(label=_(task.task))
        task_lbl.set_size_request(150, -1)
        task_lbl.set_halign(Gtk.Align.START)
        task_lbl.set_ellipsize(3)
        box.append(task_lbl)

        target_lbl = Gtk.Label(label=task.target)
        target_lbl.set_size_request(150, -1)
        target_lbl.set_hexpand(True)
        target_lbl.set_halign(Gtk.Align.START)
        target_lbl.set_ellipsize(3)
        box.append(target_lbl)

        init_lbl = Gtk.Label(label=task.initiator)
        init_lbl.set_size_request(100, -1)
        init_lbl.set_halign(Gtk.Align.START)
        box.append(init_lbl)

        start_lbl = Gtk.Label(label=task.started_at)
        start_lbl.set_size_request(145, -1)
        start_lbl.set_halign(Gtk.Align.START)
        start_lbl.add_css_class("monospace")
        box.append(start_lbl)

        result_text = _(task.result) if task.result in ("Running", "Completed", "Failed") else task.result
        res_lbl = Gtk.Label(label=result_text)
        res_lbl.set_size_request(160, -1)
        res_lbl.set_hexpand(True)
        res_lbl.set_halign(Gtk.Align.START)
        res_lbl.set_ellipsize(3)
        if task.status == "succeeded":
            res_lbl.add_css_class("status-succeeded")
        elif task.status == "failed":
            res_lbl.add_css_class("status-failed")
        else:
            res_lbl.add_css_class("status-paused")
        box.append(res_lbl)

        comp_lbl = Gtk.Label(label=task.completed_at)
        comp_lbl.set_size_request(145, -1)
        comp_lbl.set_halign(Gtk.Align.START)
        comp_lbl.add_css_class("monospace")
        box.append(comp_lbl)

        row.set_child(box)
        return row

    # ------------------------------------------------------------------
    # Search, Toolbar & Actions Menu Handlers
    # ------------------------------------------------------------------

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text().lower().strip()
        for list_box in (self.host_vm_table.list_box, self.vms_table.list_box):
            for child in list(list_box):
                vm_id = getattr(child, "vm_id", None)
                if vm_id is not None:
                    vm = self.state.get_vm(vm_id)
                    visible = bool(vm and (not query or query in vm.name.lower()))
                    child.set_visible(visible)

    def _on_toolbar_refresh(self, _button: Gtk.Button) -> None:
        self.state.refresh_host_info()
        self.state.refresh_vms()
        self.state.refresh_running_telemetry()

    def _on_toolbar_shutdown(self, _button: Gtk.Button) -> None:
        running = [vm for vm in self._get_selected_vms() if vm.status == VmStatus.RUNNING]
        for vm in running:
            self._stop_vm_by_id(vm.id, force=False)

    def _on_toolbar_reboot(self, _button: Gtk.Button) -> None:
        running = [vm for vm in self._get_selected_vms() if vm.status == VmStatus.RUNNING]
        for vm in running:
            self._reboot_vm_by_id(vm.id)

    def _on_action_start(self, _button: Gtk.Button) -> None:
        self.actions_popover.popdown()
        stopped = [vm for vm in self._get_selected_vms() if vm.status != VmStatus.RUNNING]
        for vm in stopped:
            self._start_vm_by_id(vm.id)

    def _on_action_force_stop(self, _button: Gtk.Button) -> None:
        self.actions_popover.popdown()
        running = [vm for vm in self._get_selected_vms() if vm.status == VmStatus.RUNNING]
        for vm in running:
            self._stop_vm_by_id(vm.id, force=True)

    def _on_action_console(self, _button: Gtk.Button) -> None:
        self.actions_popover.popdown()
        running = [vm for vm in self._get_selected_vms() if vm.status == VmStatus.RUNNING]
        for vm in running:
            self._open_console_by_id(vm.id)

    def _on_action_snapshots(self, _button: Gtk.Button) -> None:
        self.actions_popover.popdown()
        selected = self._get_selected_vms()
        if selected:
            self._show_snapshots(selected[0])

    def _on_action_details(self, _button: Gtk.Button) -> None:
        self.actions_popover.popdown()
        selected = self._get_selected_vms()
        if selected:
            self._show_vm_detail(selected[0].id)

    def _on_action_delete(self, _button: Gtk.Button) -> None:
        self.actions_popover.popdown()
        selected = self._get_selected_vms()
        if len(selected) == 1:
            self._confirm_delete(selected[0])
        elif len(selected) > 1:
            self._confirm_delete_multiple(selected)

    def _on_help_clicked(self, _button: Gtk.Button) -> None:
        body = _(
            "LibreVM {} — Virtual Machine Manager powered by QEMU/KVM.\n\n"
            "• Use the left Navigator to switch between Host, Virtual Machines, Storage, and Networking.\n"
            "• Select one or more VMs in the table to power on, shut down, reboot, open console, or manage snapshots.\n"
            "• Double-click a VM row to inspect full specifications."
        ).format(APP_VERSION)
        dialog = Adw.MessageDialog.new(self, _("About LibreVM"), body)
        dialog.add_response("ok", _("OK"))
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.present()

    # ------------------------------------------------------------------
    # VM Detail View
    # ------------------------------------------------------------------

    def _show_vm_detail(self, vm_id: str) -> None:
        vm = self.state.get_vm(vm_id)
        if not vm:
            return

        self._current_detail_vm_id = vm_id
        self._refresh_vm_detail(vm_id)
        self.content_stack.set_visible_child_name("detail")
        self._update_toolbar_sensitivity()

    def _build_vm_detail(self, vm: VmConfig) -> None:
        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        status_box.set_margin_top(12)
        status_box.set_margin_bottom(12)
        status_box.set_margin_start(14)
        status_box.set_margin_end(14)

        status_icon = Gtk.Image.new_from_icon_name(self._get_status_icon(vm.status))
        status_icon.set_pixel_size(28)
        status_box.append(status_icon)

        status_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        status_title = Gtk.Label(label=_("Status"))
        status_title.add_css_class("esxi-metric-title")
        status_title.set_halign(Gtk.Align.START)
        status_text_box.append(status_title)

        status_value = Gtk.Label(label=_(vm.status.value.capitalize()))
        status_value.add_css_class(f"status-{vm.status.value}")
        status_value.set_halign(Gtk.Align.START)
        status_text_box.append(status_value)

        status_box.append(status_text_box)
        self.detail_content.append(self._create_card(status_box))

        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions_box.set_halign(Gtk.Align.START)

        if vm.status == VmStatus.RUNNING:
            stop_btn = Gtk.Button(label=_("Stop"))
            stop_btn.add_css_class("esxi-toolbar-btn")
            stop_btn.connect("clicked", lambda btn: self._on_stop_vm(vm.id, False, btn))
            actions_box.append(stop_btn)

            reboot_btn = Gtk.Button(label=_("Reboot"))
            reboot_btn.add_css_class("esxi-toolbar-btn")
            reboot_btn.connect("clicked", lambda btn: self._on_reboot_vm(vm.id, btn))
            actions_box.append(reboot_btn)

            force_stop_btn = Gtk.Button(label=_("Force Stop"))
            force_stop_btn.add_css_class("destructive-action")
            force_stop_btn.connect("clicked", lambda btn: self._on_stop_vm(vm.id, True, btn))
            actions_box.append(force_stop_btn)

            console_btn = Gtk.Button(label=_("Open Console"))
            console_btn.add_css_class("esxi-primary-btn")
            console_btn.connect("clicked", lambda btn: self._on_open_console(vm.id, btn))
            actions_box.append(console_btn)
        else:
            start_btn = Gtk.Button(label=_("Start"))
            start_btn.add_css_class("esxi-primary-btn")
            start_btn.connect("clicked", lambda btn: self._on_start_vm(vm.id, btn))
            actions_box.append(start_btn)

            console_btn = Gtk.Button(label=_("Open Console"))
            console_btn.add_css_class("esxi-toolbar-btn")
            console_btn.set_sensitive(False)
            console_btn.set_tooltip_text(_("VM must be running to open console"))
            actions_box.append(console_btn)

        snapshot_btn = Gtk.Button(label=_("Snapshots"))
        snapshot_btn.add_css_class("esxi-toolbar-btn")
        snapshot_btn.connect("clicked", lambda _: self._show_snapshots(vm))
        actions_box.append(snapshot_btn)

        delete_btn = Gtk.Button(label=_("Delete"))
        delete_btn.add_css_class("destructive-action")
        delete_btn.connect("clicked", lambda _: self._confirm_delete(vm))
        actions_box.append(delete_btn)

        self.detail_content.append(actions_box)

        specs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(20)
        grid.set_column_homogeneous(False)

        specs = [
            (_("OS Type"), vm.os_type.value.capitalize()),
            (_("Firmware"), vm.firmware.value.upper()),
            (_("vCPUs"), str(vm.vcpus)),
            (_("Memory"), f"{vm.memory_mb} MB"),
            (_("Disk Size"), f"{vm.disk_size_gb} GB"),
            (_("Network"), _(vm.network_mode.value.replace('-', ' ').title())),
            (_("Console / Port"), self.state.get_vm_console_label(vm.id)),
            (_("Uptime"), self.state.get_vm_uptime(vm.id)),
            (_("ISO"), vm.iso_path or _("None")),
            (_("Username"), vm.identity.username),
            (_("Hostname"), vm.identity.hostname),
        ]

        for i, (label, value) in enumerate(specs):
            label_widget = Gtk.Label(label=label)
            label_widget.add_css_class("dim-label")
            label_widget.set_halign(Gtk.Align.START)
            grid.attach(label_widget, 0, i, 1, 1)

            value_widget = Gtk.Label(label=value)
            value_widget.set_halign(Gtk.Align.START)
            value_widget.set_selectable(True)
            grid.attach(value_widget, 1, i, 1, 1)

        specs_box.append(grid)
        self.detail_content.append(self._create_esxi_card(_("Specifications"), specs_box))

    def _get_status_icon(self, status: VmStatus) -> str:
        icons = {
            VmStatus.RUNNING: "media-playback-start-symbolic",
            VmStatus.STOPPED: "media-playback-stop-symbolic",
            VmStatus.PAUSED: "media-playback-pause-symbolic",
            VmStatus.ERROR: "dialog-error-symbolic",
        }
        return icons.get(status, "dialog-question-symbolic")

    def _show_overview(self) -> None:
        self._current_detail_vm_id = None
        self.content_stack.set_visible_child_name("overview")
        if "host" in self._nav_rows:
            self.navigator_list.select_row(self._nav_rows["host"])
        self._update_toolbar_sensitivity()

    def _on_new_vm(self, _button: Optional[Gtk.Button]) -> None:
        self._current_detail_vm_id = None
        self._reset_wizard()
        self.content_stack.set_visible_child_name("wizard")
        self._update_toolbar_sensitivity()

    # ------------------------------------------------------------------
    # Language Switching (Safe, no locale.setlocale)
    # ------------------------------------------------------------------

    def _retranslate_static_ui(self) -> None:
        self.set_title(_("LibreVM"))
        self.brand_title.set_text(_("LibreVM"))
        self.nav_toggle_btn.set_tooltip_text(_("Toggle Navigator"))
        self.search_entry.set_placeholder_text(_("Search VMs..."))
        self.lang_combo.set_tooltip_text(_("Language"))
        self.help_btn.set_label(_("Help"))
        self.help_btn.set_tooltip_text(_("Help & About"))

        self.nav_header_label.set_text(_("Navigator"))
        nav_texts = {
            "host": _("Host"),
            "host_manage": _("Manage"),
            "host_monitor": _("Monitor"),
            "vms": _("Virtual Machines"),
            "storage": _("Storage"),
            "networking": _("Networking"),
        }
        for nav_id, text in nav_texts.items():
            if nav_id in self._nav_labels:
                self._nav_labels[nav_id].set_text(text)

        self.toolbar_create_btn.set_label(_("+ Create / Register VM"))
        self.toolbar_shutdown_btn.set_label(_("Shut down"))
        self.toolbar_reboot_btn.set_label(_("Reboot"))
        self.toolbar_refresh_btn.set_label(_("Refresh"))
        self.toolbar_actions_btn.set_label(_("Actions"))
        self.action_start_btn.set_label(_("Start"))
        self.action_force_stop_btn.set_label(_("Force Stop"))
        self.action_console_btn.set_label(_("Open Console"))
        self.action_snapshots_btn.set_label(_("Snapshots"))
        self.action_details_btn.set_label(_("View Details"))
        self.action_delete_btn.set_label(_("Delete"))

        self.host_summary_card.header_label.set_text(_("Host Summary"))
        self.host_name_key.set_text(_("Hostname"))
        self.host_ver_key.set_text(_("Version"))
        self.host_uptime_key.set_text(_("Uptime"))
        self.total_vms_card.title_label.set_text(_("Total VMs"))
        self.running_vms_card.title_label.set_text(_("Running"))
        self.stopped_vms_card.title_label.set_text(_("Stopped"))
        self.overview_cpu_bar.title_label.set_text(_("CPU"))
        self.overview_mem_bar.title_label.set_text(_("Memory"))
        self.overview_storage_bar.title_label.set_text(_("Storage"))
        self.host_vm_table.header_label.set_text(_("Virtual Machines"))
        self.vms_table.header_label.set_text(_("Virtual Machines"))

        col_titles = [
            _("Status"),
            _("Name"),
            _("vCPU"),
            _("RAM"),
            _("Disk"),
            _("Console / Port"),
            _("Uptime"),
            _("Quick Actions"),
        ]
        for labels in self._table_header_labels:
            for lbl, text in zip(labels, col_titles):
                lbl.set_text(text)

        self.manage_caps_card.header_label.set_text(_("System & Hypervisor Capabilities"))
        self.manage_firmware_card.header_label.set_text(_("Firmware (UEFI / OVMF)"))
        self.manage_settings_card.header_label.set_text(_("Host Configuration"))
        self.monitor_util_card.header_label.set_text(_("Live Resource Utilization"))
        self.monitor_breakdown_card.header_label.set_text(_("VM Resource Allocation Breakdown"))
        self.monitor_cpu_bar.title_label.set_text(_("CPU Allocation"))
        self.monitor_mem_bar.title_label.set_text(_("Memory Usage"))
        self.monitor_storage_bar.title_label.set_text(_("Storage Usage"))
        self.storage_host_card.header_label.set_text(_("Host Storage Usage"))
        self.storage_page_bar.title_label.set_text(_("Local Datastore"))
        self.storage_vms_card.header_label.set_text(_("VM Disk Allocations"))
        self.network_switches_card.header_label.set_text(_("Virtual Switches"))
        self.network_vms_card.header_label.set_text(_("VM Network Assignments"))

        self.tasks_header_label.set_text(_("Recent Tasks"))
        self.tasks_toggle_btn.set_tooltip_text(_("Toggle Recent Tasks"))
        task_titles = [
            _("Task"),
            _("Target"),
            _("Initiator"),
            _("Queued / Started"),
            _("Result"),
            _("Completed"),
        ]
        for lbl, text in zip(self._task_col_labels, task_titles):
            lbl.set_text(text)

        self.wizard_title_widget.set_title(_("New Virtual Machine"))
        self.wizard_name.set_title(_("Name"))
        self.wizard_os_type.set_title(_("Operating System"))
        self.wizard_firmware.set_title(_("Firmware"))
        self.wizard_network.set_title(_("Network Mode"))
        self.wizard_iso.set_title(_("ISO Image (Optional)"))
        self.wizard_vcpus.set_title(_("vCPUs"))
        self.wizard_memory.set_title(_("Memory (MB)"))
        self.wizard_disk.set_title(_("Disk Size (GB)"))
        self.wizard_username.set_title(_("Username"))
        self.wizard_password.set_title(_("Password (Optional)"))
        self.wizard_hostname.set_title(_("Hostname"))
        self.wizard_cancel_btn.set_label(_("Cancel"))
        self.wizard_create_btn.set_label(_("Create VM"))

    def _on_language_changed(self, combo: Gtk.ComboBoxText) -> None:
        """Change the application language safely using gettext.translation."""
        lang = combo.get_active_id()
        if lang:
            setup_gettext(lang)
            self._retranslate_static_ui()
            self._update_ui()
            if (
                self._current_detail_vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(self._current_detail_vm_id)

    # ------------------------------------------------------------------
    # Wizard Actions
    # ------------------------------------------------------------------

    def _reset_wizard(self) -> None:
        self._set_entry_text(self.wizard_name, "")
        self.wizard_os_type.set_selected(0)
        self.wizard_firmware.set_selected(0)
        self.wizard_network.set_selected(0)
        self._set_entry_text(self.wizard_iso, "")
        self.wizard_vcpus.set_value(2)
        self.wizard_memory.set_value(2048)
        self.wizard_disk.set_value(20)
        self._set_entry_text(self.wizard_username, "user")
        self._set_entry_text(self.wizard_password, "")
        self._set_entry_text(self.wizard_hostname, "librevm")

    def _on_iso_select(self, _button: Gtk.Button) -> None:
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Select ISO Image"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        iso_filter = Gtk.FileFilter.new()
        iso_filter.set_name(_("ISO Images"))
        iso_filter.add_pattern("*.iso")
        iso_filter.add_pattern("*.ISO")
        filters.append(iso_filter)
        dialog.set_filters(filters)
        dialog.open(self, None, self._on_iso_selected)

    def _on_iso_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.open_finish(result)
            if file:
                path = file.get_path()
                if path:
                    self._set_entry_text(self.wizard_iso, path)
        except GLib.Error:
            pass

    def _on_create_vm(self, _button: Gtk.Button) -> None:
        name = self._get_entry_text(self.wizard_name).strip()
        if not name:
            self._show_error(_("Please enter a name for the VM"))
            return

        os_types = [OsType.LINUX, OsType.WINDOWS, OsType.BSD, OsType.OTHER]
        firmware_types = [FirmwareType.UEFI, FirmwareType.BIOS]
        network_modes = [NetworkMode.USER_NAT, NetworkMode.ISOLATED]

        create_btn = _button
        create_btn.set_sensitive(False)
        create_btn.set_label(_("Creating..."))

        def on_create_done(vm_id: Optional[str]) -> None:
            create_btn.set_sensitive(True)
            create_btn.set_label(_("Create VM"))
            if vm_id:
                self._show_overview()
            else:
                error = self.state.get_last_error()
                msg = _("Failed to create VM: {}").format(error) if error else _("Failed to create VM")
                self._show_error(msg)

        self.state.create_vm(
            name=name,
            os_type=os_types[self.wizard_os_type.get_selected()],
            vcpus=int(self.wizard_vcpus.get_value()),
            memory_mb=int(self.wizard_memory.get_value()),
            disk_size_gb=int(self.wizard_disk.get_value()),
            network_mode=network_modes[self.wizard_network.get_selected()],
            firmware=firmware_types[self.wizard_firmware.get_selected()],
            iso_path=self._get_entry_text(self.wizard_iso).strip() or None,
            username=self._get_entry_text(self.wizard_username).strip() or "user",
            password=self._get_entry_text(self.wizard_password),
            hostname=self._get_entry_text(self.wizard_hostname).strip() or "librevm",
            callback=on_create_done,
        )

    # ------------------------------------------------------------------
    # VM Power & Console Operations
    # ------------------------------------------------------------------

    def _start_vm_by_id(self, vm_id: str, button: Optional[Gtk.Button] = None) -> None:
        orig_label = button.get_label() if button else None
        if button:
            button.set_sensitive(False)
            if orig_label:
                button.set_label(_("Starting..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            if button:
                button.set_sensitive(True)
                if orig_label:
                    button.set_label(orig_label)
            if success:
                self.state.refresh_running_telemetry()
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                msg = _("Failed to start VM: {}").format(error) if error else _("Failed to start VM")
                self._show_error(msg)

        self.state.start_vm(vm_id, callback=on_done)

    def _stop_vm_by_id(
        self,
        vm_id: str,
        force: bool = False,
        button: Optional[Gtk.Button] = None,
    ) -> None:
        orig_label = button.get_label() if button else None
        if button:
            button.set_sensitive(False)
            if orig_label:
                button.set_label(_("Stopping...") if not force else _("Force Stopping..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            if button:
                button.set_sensitive(True)
                if orig_label:
                    button.set_label(orig_label)
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                msg = _("Failed to stop VM: {}").format(error) if error else _("Failed to stop VM")
                self._show_error(msg)

        self.state.stop_vm(vm_id, force=force, callback=on_done)

    def _reboot_vm_by_id(self, vm_id: str, button: Optional[Gtk.Button] = None) -> None:
        orig_label = button.get_label() if button else None
        if button:
            button.set_sensitive(False)
            if orig_label:
                button.set_label(_("Rebooting..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            if button:
                button.set_sensitive(True)
                if orig_label:
                    button.set_label(orig_label)
            if success:
                self.state.refresh_running_telemetry()
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                msg = _("Failed to reboot VM: {}").format(error) if error else _("Failed to reboot VM")
                self._show_error(msg)

        self.state.reboot_vm(vm_id, callback=on_done)

    def _open_console_by_id(self, vm_id: str, button: Optional[Gtk.Button] = None) -> None:
        orig_label = button.get_label() if button else None
        if button:
            button.set_sensitive(False)
            if orig_label:
                button.set_label(_("Opening..."))

        def on_done(success: bool) -> None:
            if button:
                button.set_sensitive(True)
                if orig_label:
                    button.set_label(orig_label)
            if not success:
                self._show_error(
                    _(
                        "Failed to open console. Ensure a compatible SPICE viewer "
                        "(remote-viewer, spicy, virt-viewer) or VNC viewer (vncviewer) is installed."
                    )
                )

        def worker():
            success = self.state.open_console(vm_id)
            GLib.idle_add(on_done, success)

        threading.Thread(target=worker, daemon=True).start()

    def _on_start_vm(self, vm_id: str, button: Gtk.Button) -> None:
        self._start_vm_by_id(vm_id, button)

    def _on_stop_vm(self, vm_id: str, force: bool, button: Gtk.Button) -> None:
        self._stop_vm_by_id(vm_id, force=force, button=button)

    def _on_reboot_vm(self, vm_id: str, button: Gtk.Button) -> None:
        self._reboot_vm_by_id(vm_id, button)

    def _on_open_console(self, vm_id: str, button: Gtk.Button) -> None:
        self._open_console_by_id(vm_id, button)

    def _refresh_vm_detail(self, vm_id: str) -> bool:
        """Refresh the VM detail view without duplicating widgets."""
        vm = self.state.get_vm(vm_id)
        if not vm:
            if self._current_detail_vm_id == vm_id:
                self._show_overview()
            return False

        self.detail_header.set_title_widget(Adw.WindowTitle.new(vm.name, vm.id[:8]))
        for child in list(self.detail_content):
            self.detail_content.remove(child)
        self._build_vm_detail(vm)
        return False

    # ------------------------------------------------------------------
    # Snapshot Management Dialog
    # ------------------------------------------------------------------

    def _show_snapshots(self, vm: VmConfig) -> None:
        """Show snapshot management dialog with Create/Restore/Delete actions."""
        dialog = Adw.Dialog.new()
        dialog.set_child(self._build_snapshot_dialog_content(vm))
        dialog.present(self)

    def _build_snapshot_dialog_content(self, vm: VmConfig) -> Gtk.Widget:
        """Build the snapshot management dialog content."""
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        main_box.set_margin_top(24)
        main_box.set_margin_bottom(24)
        main_box.set_margin_start(24)
        main_box.set_margin_end(24)
        main_box.set_size_request(500, 400)

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        title = Gtk.Label(label=_("Snapshots for {}").format(vm.name))
        title.add_css_class("title-2")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        header_box.append(title)

        create_btn = Gtk.Button(label=_("Create Snapshot"))
        create_btn.add_css_class("esxi-primary-btn")
        create_btn.set_sensitive(vm.status == VmStatus.STOPPED)
        if vm.status != VmStatus.STOPPED:
            create_btn.set_tooltip_text(_("VM must be stopped to create snapshot"))
        create_btn.connect("clicked", lambda _: self._on_create_snapshot(vm, main_box))
        header_box.append(create_btn)

        main_box.append(header_box)

        self.snapshot_list_box = Gtk.ListBox()
        self.snapshot_list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.snapshot_list_box)
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        main_box.append(scrolled)

        action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        action_box.set_halign(Gtk.Align.END)

        restore_btn = Gtk.Button(label=_("Restore"))
        restore_btn.add_css_class("esxi-primary-btn")
        restore_btn.set_sensitive(False)
        if vm.status != VmStatus.STOPPED:
            restore_btn.set_tooltip_text(_("VM must be stopped to restore snapshot"))
        restore_btn.connect("clicked", lambda _: self._on_restore_snapshot(vm, main_box))
        action_box.append(restore_btn)

        delete_btn = Gtk.Button(label=_("Delete"))
        delete_btn.add_css_class("destructive-action")
        delete_btn.set_sensitive(False)
        if vm.status != VmStatus.STOPPED:
            delete_btn.set_tooltip_text(_("VM must be stopped to delete snapshot"))
        delete_btn.connect("clicked", lambda _: self._on_delete_snapshot(vm, main_box))
        action_box.append(delete_btn)

        close_btn = Gtk.Button(label=_("Close"))
        close_btn.connect("clicked", lambda _: self._close_snapshot_dialog(main_box))
        action_box.append(close_btn)

        main_box.append(action_box)

        main_box.vm = vm
        main_box.restore_btn = restore_btn
        main_box.delete_btn = delete_btn
        main_box.close_btn = close_btn
        main_box.create_btn = create_btn

        def on_row_selected(_listbox: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]) -> None:
            has_selection = row is not None and hasattr(row, "snapshot_name")
            is_stopped = main_box.vm.status == VmStatus.STOPPED
            main_box.restore_btn.set_sensitive(has_selection and is_stopped)
            main_box.delete_btn.set_sensitive(has_selection and is_stopped)

            if not is_stopped:
                main_box.restore_btn.set_tooltip_text(_("VM must be stopped to restore snapshot"))
                main_box.delete_btn.set_tooltip_text(_("VM must be stopped to delete snapshot"))
            else:
                main_box.restore_btn.set_tooltip_text(None)
                main_box.delete_btn.set_tooltip_text(None)

        self.snapshot_list_box.connect("row-selected", on_row_selected)

        def on_snapshots_loaded(snapshots: List[Dict[str, Any]]) -> None:
            self._populate_snapshot_list(snapshots, main_box)

        self.state.list_snapshots(vm.id, callback=on_snapshots_loaded)

        return main_box

    def _populate_snapshot_list(self, snapshots: List[Dict[str, Any]], dialog_box: Gtk.Box) -> None:
        """Populate the snapshot list box."""
        for child in list(self.snapshot_list_box):
            self.snapshot_list_box.remove(child)

        dialog_box.restore_btn.set_sensitive(False)
        dialog_box.delete_btn.set_sensitive(False)

        if not snapshots:
            empty_label = Gtk.Label(label=_("No snapshots yet. Create one to save VM state."))
            empty_label.add_css_class("dim-label")
            empty_label.set_halign(Gtk.Align.CENTER)
            empty_label.set_valign(Gtk.Align.CENTER)
            empty_label.set_margin_top(48)
            empty_label.set_margin_bottom(48)
            self.snapshot_list_box.append(empty_label)
            return

        for snap in snapshots:
            row = Gtk.ListBoxRow()
            row.snapshot_name = snap.get("name", "")
            row.add_css_class("esxi-table-row")

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            box.set_margin_start(10)
            box.set_margin_end(10)

            icon = Gtk.Image.new_from_icon_name("system-save-symbolic")
            icon.set_pixel_size(22)
            box.append(icon)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            name_label = Gtk.Label(label=row.snapshot_name)
            name_label.add_css_class("esxi-vm-name")
            name_label.set_halign(Gtk.Align.START)
            text_box.append(name_label)

            created_at = snap.get("created_at", "")
            if created_at:
                details_label = Gtk.Label(label=_("Created: {}").format(created_at))
            else:
                details_label = Gtk.Label(label=_("Date unknown"))
            details_label.add_css_class("dim-label")
            details_label.set_halign(Gtk.Align.START)
            text_box.append(details_label)

            box.append(text_box)
            row.set_child(box)
            self.snapshot_list_box.append(row)

    def _on_create_snapshot(self, vm: VmConfig, dialog_box: Gtk.Box) -> None:
        dialog = Adw.MessageDialog.new(self, _("Create Snapshot"), _("Enter a name for the snapshot:"))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_default_response("create")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)

        entry = Gtk.Entry()
        entry.set_placeholder_text(_("Snapshot name (e.g., before-update)"))
        entry.set_margin_top(12)
        entry.set_margin_bottom(12)
        entry.set_margin_start(12)
        entry.set_margin_end(12)
        dialog.set_extra_child(entry)

        def on_response(_dlg, response):
            if response == "create":
                name = entry.get_text().strip()
                if not name:
                    self._show_error(_("Please enter a snapshot name"))
                    return

                def on_created(success: bool, error: Optional[str]) -> None:
                    if success:
                        self.state.list_snapshots(
                            vm.id,
                            callback=lambda snaps: self._populate_snapshot_list(snaps, dialog_box),
                        )
                    else:
                        msg = _("Failed to create snapshot: {}").format(error) if error else _("Failed to create snapshot")
                        self._show_error(msg)

                self.state.create_snapshot(vm.id, name, callback=on_created)

        dialog.connect("response", on_response)
        dialog.present()

    def _on_restore_snapshot(self, vm: VmConfig, dialog_box: Gtk.Box) -> None:
        selected_row = self.snapshot_list_box.get_selected_row()
        if not selected_row or not hasattr(selected_row, "snapshot_name"):
            return

        snap_name = selected_row.snapshot_name

        dialog = Adw.MessageDialog.new(
            self,
            _("Restore Snapshot"),
            _("Are you sure you want to restore snapshot '{}'? This will revert the VM to that state.").format(snap_name),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restore", _("Restore"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dlg, response):
            if response == "restore":
                def on_restored(success: bool, error: Optional[str]) -> None:
                    if success:
                        self._close_snapshot_dialog(dialog_box)
                        if (
                            self._current_detail_vm_id == vm.id
                            and self.content_stack.get_visible_child_name() == "detail"
                        ):
                            self._refresh_vm_detail(vm.id)
                    else:
                        msg = _("Failed to restore snapshot: {}").format(error) if error else _("Failed to restore snapshot")
                        self._show_error(msg)

                self.state.apply_snapshot(vm.id, snap_name, callback=on_restored)

        dialog.connect("response", on_response)
        dialog.present()

    def _on_delete_snapshot(self, vm: VmConfig, dialog_box: Gtk.Box) -> None:
        selected_row = self.snapshot_list_box.get_selected_row()
        if not selected_row or not hasattr(selected_row, "snapshot_name"):
            return

        snap_name = selected_row.snapshot_name

        dialog = Adw.MessageDialog.new(
            self,
            _("Delete Snapshot"),
            _("Are you sure you want to delete snapshot '{}'? This action cannot be undone.").format(snap_name),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dlg, response):
            if response == "delete":
                def on_deleted(success: bool, error: Optional[str]) -> None:
                    if success:
                        self.state.list_snapshots(
                            vm.id,
                            callback=lambda snaps: self._populate_snapshot_list(snaps, dialog_box),
                        )
                    else:
                        msg = _("Failed to delete snapshot: {}").format(error) if error else _("Failed to delete snapshot")
                        self._show_error(msg)

                self.state.delete_snapshot(vm.id, snap_name, callback=on_deleted)

        dialog.connect("response", on_response)
        dialog.present()

    def _close_snapshot_dialog(self, dialog_box: Gtk.Box) -> None:
        parent = dialog_box.get_parent()
        while parent:
            if hasattr(parent, "close"):
                parent.close()
                break
            parent = parent.get_parent()

    # ------------------------------------------------------------------
    # Delete & Error Dialogs
    # ------------------------------------------------------------------

    def _confirm_delete(self, vm: VmConfig) -> None:
        dialog = Adw.MessageDialog.new(
            self,
            _("Delete Virtual Machine"),
            _("Are you sure you want to delete '{}'? This action cannot be undone.").format(vm.name),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self._on_delete_response, vm.id)
        dialog.present()

    def _confirm_delete_multiple(self, vms: List[VmConfig]) -> None:
        names = ", ".join(vm.name for vm in vms)
        dialog = Adw.MessageDialog.new(
            self,
            _("Delete Virtual Machines"),
            _("Are you sure you want to delete {} VMs ({})? This action cannot be undone.").format(len(vms), names),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dlg, response):
            if response == "delete":
                for vm in vms:
                    self.state.delete_vm(
                        vm.id,
                        callback=lambda ok, err, name=vm.name: (
                            None
                            if ok
                            else self._show_error(
                                _("Failed to delete VM '{}': {}").format(name, err or _("Unknown error"))
                            )
                        ),
                    )

        dialog.connect("response", on_response)
        dialog.present()

    def _on_delete_response(self, _dialog: Adw.MessageDialog, response: str, vm_id: str) -> None:
        if response == "delete":
            def on_deleted(success: bool, error: Optional[str]) -> None:
                if success:
                    self._show_overview()
                else:
                    msg = _("Failed to delete VM: {}").format(error) if error else _("Failed to delete VM")
                    self._show_error(msg)

            self.state.delete_vm(vm_id, callback=on_deleted)

    def _show_error(self, message: str) -> None:
        dialog = Adw.MessageDialog.new(self, _("Error"), message)
        dialog.add_response("ok", _("OK"))
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.present()


class LibreVMApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.connect("activate", self.on_activate)

    def on_activate(self, app: Adw.Application) -> None:
        window = LibreVMWindow(app)
        window.present()


_translator: gettext.NullTranslations = gettext.NullTranslations()


def _find_locale_dir(lang: Optional[str] = None) -> Optional[str]:
    """Locate a compiled gettext locale directory."""
    candidates: List[Path] = []
    env_locale_dir = os.environ.get("LIBREVM_LOCALE_DIR")
    if env_locale_dir:
        candidates.append(Path(env_locale_dir))
    here = Path(__file__).resolve().parent
    candidates.extend(
        [
            here.parent / "locale",
            here.parent.parent / "po" / "locale",
            here / "locale",
            Path("/opt/librevm/share/locale"),
            Path("/usr/share/locale"),
        ]
    )
    languages = [lang] if lang else None
    for candidate in candidates:
        if candidate.is_dir():
            if gettext.find(TRANSLATION_DOMAIN, localedir=str(candidate), languages=languages):
                return str(candidate)
    for candidate in candidates:
        if candidate.is_dir():
            return str(candidate)
    return None


def setup_gettext(lang: Optional[str] = None) -> None:
    """Initialize module-level gettext translation without calling locale.setlocale."""
    global _translator
    localedir = _find_locale_dir(lang)
    languages = [lang] if lang else None
    _translator = gettext.translation(
        TRANSLATION_DOMAIN,
        localedir=localedir,
        languages=languages,
        fallback=True,
    )


def _(text: str) -> str:
    return _translator.gettext(text)


def main() -> int:
    setup_gettext()
    app = LibreVMApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
