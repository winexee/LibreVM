#!/usr/bin/env python3
import gettext
import locale
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, GLib, Gdk, Gio, GObject

from librevm_state import (
    LibreVMState,
    VmConfig,
    VmStatus,
    NetworkMode,
    FirmwareType,
    OsType,
    HostInfo,
    IdentityProfile,
)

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

        self._setup_ui()
        self._setup_css()

        self.state.refresh_host_info()
        self.state.refresh_vms()

    def _setup_ui(self) -> None:
        self.split_view = Adw.NavigationSplitView()
        self.set_content(self.split_view)

        self._setup_sidebar()
        self._setup_content()

    def _setup_sidebar(self) -> None:
        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        sidebar_box.add_css_class("sidebar")

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle.new(_("Virtual Machines"), ""))
        sidebar_box.append(header)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Search VMs..."))
        self.search_entry.connect("search-changed", self._on_search_changed)
        sidebar_box.append(self.search_entry)

        separator = Gtk.Separator()
        sidebar_box.append(separator)

        self.vm_list_box = Gtk.ListBox()
        self.vm_list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.vm_list_box.connect("row-selected", self._on_vm_selected)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.vm_list_box)
        scrolled.set_vexpand(True)
        sidebar_box.append(scrolled)

        footer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer_box.add_css_class("sidebar-footer")
        footer_box.set_margin_top(6)
        footer_box.set_margin_bottom(6)
        footer_box.set_margin_start(12)
        footer_box.set_margin_end(12)

        new_vm_btn = Gtk.Button(label=_("New VM"))
        new_vm_btn.add_css_class("suggested-action")
        new_vm_btn.connect("clicked", self._on_new_vm)
        footer_box.append(new_vm_btn)

        # Language selector
        self.lang_combo = Gtk.ComboBoxText()
        self.lang_combo.append("en", _("English"))
        self.lang_combo.append("tr", _("Türkçe"))
        current_locale = (locale.getlocale()[0] or "en")[:2].lower()
        self.lang_combo.set_active_id(current_locale if current_locale in ("en", "tr") else "en")
        self.lang_combo.connect("changed", self._on_language_changed)
        footer_box.append(self.lang_combo)

        sidebar_box.append(footer_box)

        sidebar_page = Adw.NavigationPage.new(sidebar_box, _("Virtual Machines"))
        self.split_view.set_sidebar(sidebar_page)
        self.split_view.set_min_sidebar_width(280)
        self.split_view.set_max_sidebar_width(350)

    def _setup_content(self) -> None:
        self.content_stack = Gtk.Stack()
        self.content_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.content_stack.set_transition_duration(200)

        self._setup_overview_page()
        self._setup_vm_detail_page()
        self._setup_new_vm_wizard()

        content_page = Adw.NavigationPage.new(self.content_stack, _("LibreVM"))
        self.split_view.set_content(content_page)
        self.content_stack.set_visible_child_name("overview")

    def _setup_overview_page(self) -> None:
        overview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        overview_box.set_margin_top(24)
        overview_box.set_margin_bottom(24)
        overview_box.set_margin_start(24)
        overview_box.set_margin_end(24)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle.new(_("System Overview"), _("Host & VMs Summary")))
        overview_box.append(header)

        self.host_status_card = self._create_host_status_card()
        overview_box.append(self.host_status_card)

        stats_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        stats_box.set_halign(Gtk.Align.CENTER)

        self.total_vms_card = self._create_stat_card(_("Total VMs"), "0", "system-run-symbolic")
        self.running_vms_card = self._create_stat_card(_("Running"), "0", "media-playback-start-symbolic")
        self.stopped_vms_card = self._create_stat_card(_("Stopped"), "0", "media-playback-stop-symbolic")

        stats_box.append(self.total_vms_card)
        stats_box.append(self.running_vms_card)
        stats_box.append(self.stopped_vms_card)
        overview_box.append(stats_box)

        resources_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        resources_box.set_halign(Gtk.Align.CENTER)

        self.cpu_card = self._create_resource_card(_("CPU Cores"), "0", "cpu-symbolic")
        self.memory_card = self._create_resource_card(_("Memory"), "0 GB / 0 GB", "memory-symbolic")
        self.kvm_card = self._create_resource_card(_("KVM"), _("Unknown"), "drive-harddisk-symbolic")

        resources_box.append(self.cpu_card)
        resources_box.append(self.memory_card)
        resources_box.append(self.kvm_card)
        overview_box.append(resources_box)

        self.content_stack.add_named(overview_box, "overview")

    def _create_card(self, child: Gtk.Widget) -> Gtk.Box:
        """Create a styled card container."""
        card = Gtk.Box()
        card.add_css_class("card")
        card.append(child)
        return card

    def _create_host_status_card(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)

        self.kvm_status_icon = Gtk.Image.new_from_icon_name("dialog-question-symbolic")
        self.kvm_status_icon.set_pixel_size(32)
        box.append(self.kvm_status_icon)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.kvm_status_title = Gtk.Label(label=_("Checking KVM..."))
        self.kvm_status_title.add_css_class("title-3")
        self.kvm_status_title.set_halign(Gtk.Align.START)
        text_box.append(self.kvm_status_title)

        self.kvm_status_subtitle = Gtk.Label(label="")
        self.kvm_status_subtitle.add_css_class("dim-label")
        self.kvm_status_subtitle.set_halign(Gtk.Align.START)
        text_box.append(self.kvm_status_subtitle)

        box.append(text_box)
        return self._create_card(box)

    def _create_stat_card(self, title: str, value: str, icon_name: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)

        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(24)
        box.append(icon)

        value_label = Gtk.Label(label=value)
        value_label.add_css_class("title-1")
        value_label.set_halign(Gtk.Align.CENTER)
        box.append(value_label)

        title_label = Gtk.Label(label=title)
        title_label.add_css_class("dim-label")
        title_label.set_halign(Gtk.Align.CENTER)
        box.append(title_label)

        card = self._create_card(box)
        card.value_label = value_label  # Store reference for updates
        return card

    def _create_resource_card(self, title: str, value: str, icon_name: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)

        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(24)
        box.append(icon)

        value_label = Gtk.Label(label=value)
        value_label.add_css_class("title-1")
        value_label.set_halign(Gtk.Align.CENTER)
        box.append(value_label)

        title_label = Gtk.Label(label=title)
        title_label.add_css_class("dim-label")
        title_label.set_halign(Gtk.Align.CENTER)
        box.append(title_label)

        card = self._create_card(box)
        card.value_label = value_label  # Store reference for updates
        return card

    def _setup_vm_detail_page(self) -> None:
        self.detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.detail_header = Adw.HeaderBar()
        self.detail_back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self.detail_back_btn.connect("clicked", lambda _: self._show_overview())
        self.detail_header.pack_start(self.detail_back_btn)
        self.detail_box.append(self.detail_header)

        self.detail_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.detail_content.set_margin_top(24)
        self.detail_content.set_margin_bottom(24)
        self.detail_content.set_margin_start(24)
        self.detail_content.set_margin_end(24)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.detail_content)
        scrolled.set_vexpand(True)
        self.detail_box.append(scrolled)

        self.content_stack.add_named(self.detail_box, "detail")

    def _setup_new_vm_wizard(self) -> None:
        self.wizard = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        wizard_header = Adw.HeaderBar()
        wizard_header.set_title_widget(Adw.WindowTitle.new(_("New Virtual Machine"), ""))
        wizard_back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        wizard_back_btn.set_tooltip_text(_("Back to Overview"))
        wizard_back_btn.connect("clicked", lambda _: self._show_overview())
        wizard_header.pack_start(wizard_back_btn)
        self.wizard.append(wizard_header)

        wizard_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        wizard_box.set_margin_top(24)
        wizard_box.set_margin_bottom(24)
        wizard_box.set_margin_start(24)
        wizard_box.set_margin_end(24)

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

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: self._show_overview())
        actions_box.append(cancel_btn)

        create_btn = Gtk.Button(label=_("Create VM"))
        create_btn.add_css_class("suggested-action")
        create_btn.connect("clicked", self._on_create_vm)
        actions_box.append(create_btn)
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

    def _setup_css(self) -> None:
        css = b"""
        .sidebar { background-color: @theme_bg_color; }
        .sidebar-footer { background-color: @theme_bg_color; border-top: 1px solid @borders; }
        .vm-row { padding: 12px; }
        .vm-row:selected { background-color: @theme_selected_bg_color; }
        .status-running { color: @success_color; font-weight: bold; }
        .status-stopped { color: @error_color; font-weight: bold; }
        .status-paused { color: @warning_color; font-weight: bold; }
        .status-error { color: @error_color; font-weight: bold; }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _on_state_changed(self) -> None:
        self._update_ui()

    def _update_ui(self) -> None:
        self._update_overview()
        self._update_vm_list()

    def _update_overview(self) -> None:
        vms = self.state.get_all_vms()
        total = len(vms)
        running = sum(1 for vm in vms if vm.status == VmStatus.RUNNING)
        stopped = sum(1 for vm in vms if vm.status == VmStatus.STOPPED)

        self._update_stat_card(self.total_vms_card, str(total))
        self._update_stat_card(self.running_vms_card, str(running))
        self._update_stat_card(self.stopped_vms_card, str(stopped))

        hi = self.state.host_info
        if not hi:
            return

        for css_class in ("success", "warning", "error"):
            self.kvm_status_icon.remove_css_class(css_class)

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

        self._update_stat_card(self.cpu_card, str(hi.cpu_cores))
        self._update_stat_card(self.memory_card, f"{hi.available_memory_mb // 1024} GB / {hi.total_memory_mb // 1024} GB")
        self._update_stat_card(self.kvm_card, _("Yes") if hi.kvm_available else _("No"))

    def _update_stat_card(self, card: Gtk.Box, value: str) -> None:
        value_label = getattr(card, "value_label", None)
        if value_label:
            value_label.set_text(value)

    def _update_vm_list(self) -> None:
        selected_row = self.vm_list_box.get_selected_row()
        selected_id = getattr(selected_row, "vm_id", None) if selected_row else None

        children = list(self.vm_list_box)
        for child in children:
            self.vm_list_box.remove(child)

        vms = self.state.get_all_vms()
        vms.sort(key=lambda vm: vm.name.lower())

        for vm in vms:
            row = self._create_vm_row(vm)
            self.vm_list_box.append(row)
            if vm.id == selected_id:
                self.vm_list_box.select_row(row)

        if not vms:
            empty_label = Gtk.Label(label=_("No virtual machines yet. Click 'New VM' to create one."))
            empty_label.add_css_class("dim-label")
            empty_label.set_halign(Gtk.Align.CENTER)
            empty_label.set_valign(Gtk.Align.CENTER)
            empty_label.set_margin_top(48)
            empty_label.set_margin_bottom(48)
            self.vm_list_box.append(empty_label)
        elif self.search_entry.get_text():
            self._on_search_changed(self.search_entry)

    def _create_vm_row(self, vm: VmConfig) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.add_css_class("vm-row")
        row.vm_id = vm.id

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)

        icon_name = self._get_vm_icon(vm)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(32)
        box.append(icon)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        name_label = Gtk.Label(label=vm.name)
        name_label.add_css_class("title-4")
        name_label.set_halign(Gtk.Align.START)
        text_box.append(name_label)

        details = f"{vm.vcpus} vCPU · {vm.memory_mb // 1024} GB RAM · {vm.disk_size_gb} GB"
        details_label = Gtk.Label(label=details)
        details_label.add_css_class("dim-label")
        details_label.set_halign(Gtk.Align.START)
        text_box.append(details_label)

        box.append(text_box)

        status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        status_box.set_halign(Gtk.Align.END)

        status_label = Gtk.Label(label=_(vm.status.value.capitalize()))
        status_label.add_css_class(f"status-{vm.status.value}")
        status_box.append(status_label)

        box.append(status_box)
        row.set_child(box)
        return row

    def _get_vm_icon(self, vm: VmConfig) -> str:
        if vm.os_type == OsType.WINDOWS:
            return "computer-symbolic"
        elif vm.os_type == OsType.BSD:
            return "drive-harddisk-symbolic"
        return "computer-symbolic"

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text().lower()
        children = list(self.vm_list_box)
        for child in children:
            if hasattr(child, 'vm_id'):
                vm = self.state.get_vm(child.vm_id)
                if vm and query in vm.name.lower():
                    child.set_visible(True)
                else:
                    child.set_visible(False)

    def _on_vm_selected(self, list_box: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        if row and hasattr(row, 'vm_id'):
            self._show_vm_detail(row.vm_id)

    def _show_vm_detail(self, vm_id: str) -> None:
        vm = self.state.get_vm(vm_id)
        if not vm:
            return

        self._current_detail_vm_id = vm_id
        self._refresh_vm_detail(vm_id)
        self.content_stack.set_visible_child_name("detail")

    def _build_vm_detail(self, vm: VmConfig) -> None:
        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        status_box.set_margin_top(16)
        status_box.set_margin_bottom(16)
        status_box.set_margin_start(16)
        status_box.set_margin_end(16)

        status_icon = Gtk.Image.new_from_icon_name(self._get_status_icon(vm.status))
        status_icon.set_pixel_size(32)
        status_box.append(status_icon)

        status_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        status_title = Gtk.Label(label=_("Status"))
        status_title.add_css_class("title-3")
        status_title.set_halign(Gtk.Align.START)
        status_text_box.append(status_title)

        status_value = Gtk.Label(label=_(vm.status.value.capitalize()))
        status_value.add_css_class(f"status-{vm.status.value}")
        status_value.set_halign(Gtk.Align.START)
        status_text_box.append(status_value)

        status_box.append(status_text_box)
        self.detail_content.append(self._create_card(status_box))

        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        actions_box.set_halign(Gtk.Align.CENTER)

        if vm.status == VmStatus.RUNNING:
            stop_btn = Gtk.Button(label=_("Stop"))
            stop_btn.connect("clicked", lambda _: self._on_stop_vm(vm.id, False, stop_btn))
            actions_box.append(stop_btn)

            force_stop_btn = Gtk.Button(label=_("Force Stop"))
            force_stop_btn.add_css_class("destructive-action")
            force_stop_btn.connect("clicked", lambda _: self._on_stop_vm(vm.id, True, force_stop_btn))
            actions_box.append(force_stop_btn)

            # Console button - only for running VMs
            console_btn = Gtk.Button(label=_("Open Console"))
            console_btn.add_css_class("suggested-action")
            console_btn.connect("clicked", lambda _: self._on_open_console(vm.id, console_btn))
            actions_box.append(console_btn)
        else:
            start_btn = Gtk.Button(label=_("Start"))
            start_btn.add_css_class("suggested-action")
            start_btn.connect("clicked", lambda _: self._on_start_vm(vm.id, start_btn))
            actions_box.append(start_btn)

            # Console button disabled for stopped VMs
            console_btn = Gtk.Button(label=_("Open Console"))
            console_btn.set_sensitive(False)
            console_btn.set_tooltip_text(_("VM must be running to open console"))
            actions_box.append(console_btn)

        snapshot_btn = Gtk.Button(label=_("Snapshots"))
        snapshot_btn.connect("clicked", lambda _: self._show_snapshots(vm))
        actions_box.append(snapshot_btn)

        delete_btn = Gtk.Button(label=_("Delete"))
        delete_btn.add_css_class("destructive-action")
        delete_btn.connect("clicked", lambda _: self._confirm_delete(vm))
        actions_box.append(delete_btn)

        self.detail_content.append(actions_box)

        specs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        specs_box.set_margin_top(16)
        specs_box.set_margin_bottom(16)
        specs_box.set_margin_start(16)
        specs_box.set_margin_end(16)

        specs_title = Gtk.Label(label=_("Specifications"))
        specs_title.add_css_class("title-3")
        specs_title.set_halign(Gtk.Align.START)
        specs_box.append(specs_title)

        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(16)
        grid.set_column_homogeneous(False)

        specs = [
            (_("OS Type"), vm.os_type.value.capitalize()),
            (_("Firmware"), vm.firmware.value.upper()),
            (_("vCPUs"), str(vm.vcpus)),
            (_("Memory"), f"{vm.memory_mb} MB"),
            (_("Disk Size"), f"{vm.disk_size_gb} GB"),
            (_("Network"), _(vm.network_mode.value.replace('-', ' ').title())),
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
            value_widget.set_halign(Gtk.Align.END)
            grid.attach(value_widget, 1, i, 1, 1)

        specs_box.append(grid)
        self.detail_content.append(self._create_card(specs_box))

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
        self.vm_list_box.unselect_all()

    def _on_new_vm(self, _button: Gtk.Button) -> None:
        self._current_detail_vm_id = None
        self._reset_wizard()
        self.content_stack.set_visible_child_name("wizard")

    def _on_language_changed(self, combo: Gtk.ComboBoxText) -> None:
        """Change the application language safely using gettext.translation."""
        lang = combo.get_active_id()
        if lang:
            setup_gettext(lang)
            self.set_title(_("LibreVM"))
            self._update_ui()
            if (
                self._current_detail_vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(self._current_detail_vm_id)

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

        # Disable the create button during operation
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

    def _on_start_vm(self, vm_id: str, button: Gtk.Button) -> None:
        button.set_sensitive(False)
        button.set_label(_("Starting..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            button.set_sensitive(True)
            button.set_label(_("Start"))
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                msg = _("Failed to start VM: {}").format(error) if error else _("Failed to start VM")
                self._show_error(msg)

        self.state.start_vm(vm_id, callback=on_done)

    def _on_stop_vm(self, vm_id: str, force: bool, button: Gtk.Button) -> None:
        button.set_sensitive(False)
        button.set_label(_("Stopping...") if not force else _("Force Stopping..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            button.set_sensitive(True)
            button.set_label(_("Stop") if not force else _("Force Stop"))
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                msg = _("Failed to stop VM: {}").format(error) if error else _("Failed to stop VM")
                self._show_error(msg)

        self.state.stop_vm(vm_id, force=force, callback=on_done)

    def _on_open_console(self, vm_id: str, button: Gtk.Button) -> None:
        button.set_sensitive(False)
        button.set_label(_("Opening..."))

        def on_done(success: bool) -> None:
            button.set_sensitive(True)
            button.set_label(_("Open Console"))
            if not success:
                self._show_error(_("Failed to open console. Ensure a compatible SPICE viewer (remote-viewer, spicy, virt-viewer) or VNC viewer (vncviewer) is installed."))

        def worker():
            success = self.state.open_console(vm_id)
            GLib.idle_add(on_done, success)

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_vm_detail(self, vm_id: str) -> bool:
        """Refresh the VM detail view without duplicating widgets."""
        vm = self.state.get_vm(vm_id)
        if not vm:
            if self._current_detail_vm_id == vm_id:
                self._show_overview()
            return False

        self.detail_header.set_title_widget(Adw.WindowTitle.new(vm.name, vm.id[:8]))
        children = list(self.detail_content)
        for child in children:
            self.detail_content.remove(child)
        self._build_vm_detail(vm)
        return False

    def _show_snapshots(self, vm: VmConfig) -> None:
        """Show snapshot management dialog with Create/Restore/Delete actions."""
        # Create a custom dialog with list view and action buttons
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
        header_box.append(title)

        # Create snapshot button (only if VM is stopped)
        create_btn = Gtk.Button(label=_("Create Snapshot"))
        create_btn.add_css_class("suggested-action")
        create_btn.set_sensitive(vm.status == VmStatus.STOPPED)
        if vm.status != VmStatus.STOPPED:
            create_btn.set_tooltip_text(_("VM must be stopped to create snapshot"))
        create_btn.connect("clicked", lambda _: self._on_create_snapshot(vm, main_box))
        header_box.append(create_btn)

        main_box.append(header_box)

        # Snapshot list
        self.snapshot_list_box = Gtk.ListBox()
        self.snapshot_list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.snapshot_list_box)
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        main_box.append(scrolled)

        # Action buttons at bottom
        action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        action_box.set_halign(Gtk.Align.END)

        restore_btn = Gtk.Button(label=_("Restore"))
        restore_btn.add_css_class("suggested-action")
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

        # Store references for later use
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

        # Load snapshots
        def on_snapshots_loaded(snapshots: List[Dict[str, Any]]) -> None:
            self._populate_snapshot_list(snapshots, main_box)

        self.state.list_snapshots(vm.id, callback=on_snapshots_loaded)

        return main_box

    def _populate_snapshot_list(self, snapshots: List[Dict[str, Any]], dialog_box: Gtk.Box) -> None:
        """Populate the snapshot list box."""
        children = list(self.snapshot_list_box)
        for child in children:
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
            row.add_css_class("vm-row")

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(12)
            box.set_margin_end(12)

            icon = Gtk.Image.new_from_icon_name("system-save-symbolic")
            icon.set_pixel_size(24)
            box.append(icon)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            name_label = Gtk.Label(label=row.snapshot_name)
            name_label.add_css_class("title-4")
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
        """Create a new snapshot."""
        # Show a dialog to enter snapshot name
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

        def on_response(dialog, response):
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
        """Restore selected snapshot."""
        selected_row = self.snapshot_list_box.get_selected_row()
        if not selected_row or not hasattr(selected_row, 'snapshot_name'):
            return

        snap_name = selected_row.snapshot_name

        dialog = Adw.MessageDialog.new(
            self,
            _("Restore Snapshot"),
            _("Are you sure you want to restore snapshot '{}'? This will revert the VM to that state.").format(snap_name)
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restore", _("Restore"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(dialog, response):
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
        """Delete selected snapshot."""
        selected_row = self.snapshot_list_box.get_selected_row()
        if not selected_row or not hasattr(selected_row, 'snapshot_name'):
            return

        snap_name = selected_row.snapshot_name

        dialog = Adw.MessageDialog.new(
            self,
            _("Delete Snapshot"),
            _("Are you sure you want to delete snapshot '{}'? This action cannot be undone.").format(snap_name)
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(dialog, response):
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
        """Close the snapshot dialog by finding its parent dialog."""
        # Navigate up the widget hierarchy to find the Adw.Dialog
        parent = dialog_box.get_parent()
        while parent:
            if hasattr(parent, 'close'):
                parent.close()
                break
            parent = parent.get_parent()

    def _confirm_delete(self, vm: VmConfig) -> None:
        dialog = Adw.MessageDialog.new(
            self,
            _("Delete Virtual Machine"),
            _("Are you sure you want to delete '{}'? This action cannot be undone.").format(vm.name)
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self._on_delete_response, vm.id)
        dialog.present()

    def _on_delete_response(self, dialog: Adw.MessageDialog, response: str, vm_id: str) -> None:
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
    candidates = [
        Path(__file__).parent.parent.parent / "po" / "locale",
        Path(__file__).parent / "locale",
        Path("/usr/share/locale"),
    ]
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
