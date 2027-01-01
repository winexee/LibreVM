#!/usr/bin/env python3
import ast
import ctypes
import gettext
import io
import os
import re
import shutil
import struct
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, GLib, Gdk, Gio

from librevm_state import (
    LibreVMState,
    VmConfig,
    VmStatus,
    NetworkMode,
    NicModel,
    PortForwardRule,
    FirmwareType,
    OsType,
    HostInfo,
    TaskRecord,
    format_duration,
    generate_random_mac,
    get_default_vms_dir,
    get_host_label,
    get_host_uptime_seconds,
    get_hostname,
    get_startup_log_path,
    get_storage_usage,
    get_vm_stderr_log_path,
    load_settings,
    normalize_language_code,
    normalize_theme,
    read_log_tail,
    resolve_startup_language,
    save_settings,
    validate_mac_address,
    validate_port_forward_rule,
)

try:
    from . import __version__ as APP_VERSION
except ImportError:
    try:
        from __init__ import __version__ as APP_VERSION
    except ImportError:
        APP_VERSION = "1.2.0"

APP_ID = "org.librevm.LibreVM"
TRANSLATION_DOMAIN = "librevm"
GITHUB_URL = "https://github.com/winexee/LibreVM"

NAV_EXPANDED_WIDTH = 264
NAV_RAIL_WIDTH = 54


# ------------------------------------------------------------------
# Translation / Localization Engine
# ------------------------------------------------------------------

_translator: gettext.NullTranslations = gettext.NullTranslations()
_active_language: Optional[str] = None
_po_cache: Dict[str, gettext.GNUTranslations] = {}


def _compile_po_to_mo_bytes(po_path: Path) -> Optional[bytes]:
    """Parse a .po catalog and compile it into in-memory GNU .mo bytes."""
    try:
        entries: Dict[str, str] = {}
        msgid: Optional[str] = None
        msgstr: Optional[str] = None
        mode: Optional[str] = None

        for raw in po_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("msgid "):
                if msgid is not None and msgstr is not None:
                    entries[msgid] = msgstr
                msgid = ast.literal_eval(line[6:].strip())
                msgstr = None
                mode = "id"
            elif line.startswith("msgstr "):
                msgstr = ast.literal_eval(line[7:].strip())
                mode = "str"
            elif line.startswith('"'):
                val = ast.literal_eval(line)
                if mode == "id" and msgid is not None:
                    msgid += val
                elif mode == "str" and msgstr is not None:
                    msgstr += val

        if msgid is not None and msgstr is not None:
            entries[msgid] = msgstr

        if not entries:
            return None

        keys = sorted(entries.keys())
        ids = b""
        strs = b""
        offsets: List[Tuple[int, int, int, int]] = []
        for k in keys:
            kb = k.encode("utf-8")
            vb = entries[k].encode("utf-8")
            offsets.append((len(ids), len(kb), len(strs), len(vb)))
            ids += kb + b"\0"
            strs += vb + b"\0"

        keystart = 7 * 4 + 16 * len(keys)
        valstart = keystart + len(ids)
        koffsets: List[int] = []
        voffsets: List[int] = []
        for o1, l1, o2, l2 in offsets:
            koffsets.extend([l1, o1 + keystart])
            voffsets.extend([l2, o2 + valstart])

        header = struct.pack(
            "Iiiiiii",
            0x950412DE,
            0,
            len(keys),
            7 * 4,
            7 * 4 + len(keys) * 8,
            0,
            0,
        )
        return (
            header
            + struct.pack(f"{len(koffsets)}i", *koffsets)
            + struct.pack(f"{len(voffsets)}i", *voffsets)
            + ids
            + strs
        )
    except Exception:
        return None


def _load_po_fallback(lang: str) -> Optional[gettext.GNUTranslations]:
    """Load translations directly from repo po/<lang>.po when compiled .mo is absent."""
    if lang in _po_cache:
        return _po_cache[lang]
    here = Path(__file__).resolve().parent
    candidates = [
        here.parent.parent.parent / "po" / f"{lang}.po",
        here.parent.parent / "po" / f"{lang}.po",
        here / "po" / f"{lang}.po",
    ]
    for po_path in candidates:
        if po_path.is_file():
            mo_bytes = _compile_po_to_mo_bytes(po_path)
            if mo_bytes:
                trans = gettext.GNUTranslations(io.BytesIO(mo_bytes))
                _po_cache[lang] = trans
                return trans
    return None


def _find_locale_dir(lang: Optional[str] = None) -> Optional[str]:
    """Locate a compiled gettext locale directory containing librevm.mo."""
    candidates: List[Path] = []
    env_locale_dir = os.environ.get("LIBREVM_LOCALE_DIR")
    if env_locale_dir:
        candidates.append(Path(env_locale_dir))
    here = Path(__file__).resolve().parent
    candidates.extend(
        [
            here.parent / "locale",
            here.parent.parent.parent / "build" / "windows" / "locale",
            here.parent.parent.parent / "po" / "locale",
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
    return None


def setup_gettext(lang: Optional[str] = None) -> str:
    """Initialize module-level gettext translation cleanly without calling locale.setlocale.

    Always passes an explicit language list (never `languages=None`) so Windows
    environments without `LANG`/`LC_MESSAGES` load the resolved locale properly.
    """
    global _translator, _active_language
    resolved = normalize_language_code(lang) or resolve_startup_language()
    _active_language = resolved

    localedir = _find_locale_dir(resolved)
    if localedir is not None:
        try:
            _translator = gettext.translation(
                TRANSLATION_DOMAIN,
                localedir=localedir,
                languages=[resolved],
                fallback=False,
            )
            return resolved
        except OSError:
            pass

    po_trans = _load_po_fallback(resolved)
    if po_trans is not None:
        _translator = po_trans
        return resolved

    _translator = gettext.NullTranslations()
    return resolved


def get_active_language() -> str:
    """Return the currently active UI language code ('en' or 'tr')."""
    if _active_language in ("en", "tr"):
        return _active_language
    return resolve_startup_language()


def _(text: str) -> str:
    return _translator.gettext(text)


# ------------------------------------------------------------------
# Shared UI & Formatting Helpers
# ------------------------------------------------------------------

def _format_ram(memory_mb: int) -> str:
    if memory_mb >= 1024 and memory_mb % 1024 == 0:
        return f"{memory_mb // 1024} GB"
    if memory_mb >= 1024:
        return f"{memory_mb / 1024.0:.1f} GB"
    return f"{memory_mb} MB"


def _slugify_vm_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-").lower()
    return cleaned or "new-vm"


def _resolve_icon_name(candidates: List[str], fallback: str = "applications-system-symbolic") -> str:
    """Return the first symbolic icon name present in the active icon theme."""
    try:
        display = Gdk.Display.get_default()
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            for name in candidates:
                if theme.has_icon(name):
                    return name
    except Exception:
        pass
    return candidates[0] if candidates else fallback


def _create_icon_button_content(icon_name: str, label_text: str) -> Tuple[Gtk.Box, Gtk.Image, Gtk.Label]:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    box.set_halign(Gtk.Align.CENTER)
    icon = Gtk.Image.new_from_icon_name(icon_name)
    icon.set_pixel_size(14)
    lbl = Gtk.Label(label=label_text)
    box.append(icon)
    box.append(lbl)
    return box, icon, lbl


def _ram_safety_state(memory_mb: int, total_host_mb: int) -> Tuple[float, str, str]:
    """Return (fraction, css_class, localized_status_text) for a RAM allocation."""
    host_mb = total_host_mb if total_host_mb > 0 else 16384
    frac = min(1.0, max(0.0, memory_mb / float(host_mb)))
    if frac <= 0.50:
        return frac, "ram-safe", _("Safe memory allocation ({:.0f}% of host RAM)").format(frac * 100)
    if frac <= 0.75:
        return frac, "ram-warning", _("High memory allocation ({:.0f}% of host RAM)").format(frac * 100)
    return frac, "ram-critical", _("Critical memory allocation ({:.0f}% of host RAM)").format(frac * 100)


# ------------------------------------------------------------------
# Application CSS (Rectangular Frame + Light/Dark Themes + Buttons)
# ------------------------------------------------------------------

APP_CSS = """
/* Sharp rectangular windows, headers, dialogs, and popovers */
window,
window.csd,
window.background,
decoration,
headerbar,
dialog,
popover,
popover > contents,
popover > arrow,
.dialog-vbox {
    border-radius: 0px;
}

/* Top header bar (clean ESXi slate) */
.esxi-topbar {
    background-color: #243342;
    border-bottom: 1px solid #18232d;
    color: #eef3f7;
    padding: 5px 10px;
    min-height: 42px;
}
.esxi-brand-title {
    color: #f3f7fa;
    font-size: 15px;
    font-weight: 700;
    margin-right: 4px;
}
.esxi-topbar-btn {
    background-color: rgba(255, 255, 255, 0.06);
    color: #eef3f7;
    border: 1px solid rgba(238, 243, 247, 0.22);
    border-radius: 2px;
    padding: 4px 8px;
    min-height: 28px;
    min-width: 30px;
}
.esxi-topbar-btn:hover {
    background-color: #35495c;
    border-color: rgba(238, 243, 247, 0.36);
}
.esxi-topbar-btn:active {
    background-color: #1c2936;
}
.esxi-window-controls button {
    color: #eef3f7;
    border-radius: 0px;
}
.esxi-window-controls button:hover {
    background-color: rgba(255, 255, 255, 0.14);
}

/* Left Navigator (Light mode defaults) */
.esxi-navigator {
    background-color: #e6ecf0;
    border-right: 1px solid #c0cbd3;
    color: #1c2732;
}
.esxi-navigator-collapsed {
    min-width: 54px;
}
.esxi-nav-header {
    background-color: #dbe3e9;
    border-bottom: 1px solid #c0cbd3;
    padding: 7px 12px;
    font-weight: 700;
    font-size: 11px;
    letter-spacing: 0.5px;
    color: #2c3b4a;
}
.esxi-nav-list {
    background-color: transparent;
}
.esxi-nav-row {
    padding: 7px 10px;
    border-left: 3px solid transparent;
    color: #1c2732;
    border-radius: 0px;
}
.esxi-nav-row:hover {
    background-color: #d9e2e9;
}
.esxi-nav-row:selected {
    background-color: #cfe1f1;
    border-left: 3px solid #1d70b8;
    color: #124e82;
    font-weight: 600;
}
.esxi-nav-subrow {
    padding-left: 28px;
}
.esxi-navigator-collapsed .esxi-nav-row,
.esxi-navigator-collapsed .esxi-nav-subrow {
    padding: 8px 0px;
}
.esxi-nav-icon {
    color: #243342;
    opacity: 1.0;
}
.esxi-nav-row:selected .esxi-nav-icon {
    color: #124e82;
}
.esxi-nav-expand-btn {
    background-color: transparent;
    border: none;
    box-shadow: none;
    padding: 0px 4px;
    min-width: 20px;
    min-height: 20px;
    color: #2c3b4a;
    font-weight: 700;
    border-radius: 2px;
}
.esxi-nav-expand-btn:hover {
    background-color: rgba(29, 112, 184, 0.14);
    color: #1d70b8;
}
.esxi-badge {
    background-color: #1d70b8;
    color: #ffffff;
    border-radius: 2px;
    padding: 1px 6px;
    font-size: 11px;
    font-weight: 700;
}

/* Sidebar VM list cards */
.esxi-nav-vm-container {
    background-color: #edf1f4;
    border-top: 1px solid #cdd6dd;
    border-bottom: 1px solid #cdd6dd;
    padding: 4px 6px;
}
.esxi-navigator-collapsed .esxi-nav-vm-container {
    padding: 4px 2px;
}
.esxi-nav-vm-item {
    background-color: #f7f9fb;
    border: 1px solid #ccd5dc;
    border-radius: 2px;
    padding: 6px 8px;
    margin: 2px 0px;
}
.esxi-nav-vm-item:hover {
    border-color: #1d70b8;
    background-color: #eef5fb;
}
.esxi-nav-vm-name-btn {
    background: transparent;
    border: none;
    box-shadow: none;
    padding: 0px;
    min-height: 18px;
    color: #1c2732;
    font-weight: 600;
    font-size: 12px;
}
.esxi-nav-vm-name-btn:hover {
    color: #1d70b8;
}
.esxi-nav-vm-specs {
    font-size: 11px;
    color: #4f5f6d;
}
.esxi-nav-vm-btn {
    background-color: #e9eff4;
    color: #1f2a35;
    border: 1px solid #c0cbd3;
    border-radius: 2px;
    padding: 2px 5px;
    min-height: 22px;
    min-width: 24px;
}
.esxi-nav-vm-btn:hover {
    background-color: #d6e2ec;
    border-color: #8ca2b5;
}
.esxi-nav-vm-btn:disabled {
    opacity: 0.42;
}
.esxi-nav-vm-rail-btn {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 4px;
    min-width: 36px;
    min-height: 30px;
}
.esxi-nav-vm-rail-btn:hover {
    background-color: #d6e2ec;
    border-color: #9cb0c1;
}

/* Main workspace & toolbar */
.esxi-main {
    background-color: #dce3e8;
    color: #1c2732;
}
.esxi-toolbar {
    background-color: #f0f3f6;
    border-bottom: 1px solid #c0cbd3;
    padding: 7px 14px;
}

/* Modern crisp buttons */
.esxi-primary-btn {
    background-color: #1d70b8;
    color: #ffffff;
    border: 1px solid #15568f;
    border-radius: 2px;
    padding: 5px 14px;
    min-height: 32px;
    font-weight: 600;
}
.esxi-primary-btn:hover {
    background-color: #175d9b;
    border-color: #104575;
}
.esxi-primary-btn:active {
    background-color: #114b7d;
}
.esxi-primary-btn:disabled {
    background-color: #8db3d4;
    border-color: #7ca4c7;
    color: #eef4fa;
}

.esxi-success-btn {
    background-color: #2e8540;
    color: #ffffff;
    border: 1px solid #226630;
    border-radius: 2px;
    padding: 5px 14px;
    min-height: 32px;
    font-weight: 600;
}
.esxi-success-btn:hover {
    background-color: #256e35;
}
.esxi-success-btn:active {
    background-color: #1d572a;
}
.esxi-success-btn:disabled {
    opacity: 0.45;
}

.esxi-danger-btn {
    background-color: #c93b3b;
    color: #ffffff;
    border: 1px solid #a12b2b;
    border-radius: 2px;
    padding: 5px 14px;
    min-height: 32px;
    font-weight: 600;
}
.esxi-danger-btn:hover {
    background-color: #ad2f2f;
}
.esxi-danger-btn:active {
    background-color: #8f2424;
}
.esxi-danger-btn:disabled {
    opacity: 0.45;
}

.esxi-toolbar-btn,
.esxi-toolbar-btn > button {
    background-color: #ffffff;
    color: #1c2732;
    border: 1px solid #b9c6d0;
    border-radius: 2px;
    padding: 5px 12px;
    min-height: 32px;
    font-weight: 500;
}
.esxi-toolbar-btn:hover,
.esxi-toolbar-btn > button:hover {
    background-color: #e6edf3;
    border-color: #8fa4b5;
}
.esxi-toolbar-btn:active,
.esxi-toolbar-btn > button:active {
    background-color: #d6e1ea;
}
.esxi-toolbar-btn:disabled,
.esxi-toolbar-btn > button:disabled {
    background-color: #eceff2;
    color: #8a97a3;
    border-color: #d2dae0;
}

/* Clean borderless flat toolbar buttons */
.esxi-flat-toolbar-btn {
    background-color: transparent;
    color: #1c2732;
    border: none;
    box-shadow: none;
    border-radius: 2px;
    padding: 5px 10px;
    min-height: 30px;
    font-weight: 500;
}
.esxi-flat-toolbar-btn:hover {
    background-color: rgba(29, 112, 184, 0.10);
    color: #15568f;
}
.esxi-flat-toolbar-btn:active {
    background-color: rgba(29, 112, 184, 0.18);
}
.esxi-flat-toolbar-btn:disabled {
    opacity: 0.42;
}

/* Hover-revealed '...' row action menu button */
.vm-row-more-btn,
.vm-row-more-btn > button {
    background-color: transparent;
    color: #34475a;
    border: none;
    box-shadow: none;
    border-radius: 2px;
    padding: 2px 6px;
    min-height: 26px;
    min-width: 26px;
    opacity: 0;
    transition: opacity 120ms ease;
}
.vm-row-more-btn.vm-row-more-visible,
.vm-row-more-btn.vm-row-more-visible > button,
.esxi-table-row:hover .vm-row-more-btn,
.esxi-table-row:hover .vm-row-more-btn > button,
.esxi-table-row:selected .vm-row-more-btn,
.esxi-table-row:selected .vm-row-more-btn > button,
.esxi-nav-vm-item:hover .vm-row-more-btn,
.esxi-nav-vm-item:hover .vm-row-more-btn > button,
.vm-row-more-btn:focus-within,
.vm-row-more-btn:focus-within > button {
    opacity: 1;
}
.vm-row-more-btn > button:hover {
    background-color: rgba(29, 112, 184, 0.12);
    color: #15568f;
}
.vm-menu-item {
    padding: 5px 10px;
    border-radius: 2px;
    min-height: 28px;
}

/* Segmented option buttons (Settings & Dialogs) */
.esxi-segment-btn {
    background-color: #ffffff;
    color: #1c2732;
    border: 1px solid #b9c6d0;
    border-radius: 2px;
    padding: 6px 16px;
    min-height: 32px;
    font-weight: 500;
}
.esxi-segment-btn:hover {
    background-color: #e9f0f6;
}
.esxi-segment-btn:checked {
    background-color: #1d70b8;
    color: #ffffff;
    border-color: #15568f;
    font-weight: 600;
}

/* Cards, headers, tables */
.esxi-sub-header {
    background-color: #e9eef2;
    border-bottom: 1px solid #c0cbd3;
    color: #1c2732;
}
.esxi-card {
    background-color: #f8fafb;
    border: 1px solid #c0cbd3;
    border-radius: 2px;
}
.esxi-card-header {
    background-color: #e8eef3;
    border-bottom: 1px solid #c0cbd3;
    padding: 8px 14px;
    font-weight: 700;
    font-size: 13px;
    color: #243342;
}
.esxi-card-body {
    background-color: #f8fafb;
    padding: 14px;
    color: #1c2732;
}
.esxi-accel-banner {
    background-color: #eef2f5;
    border: 1px solid #d2dbe2;
    border-radius: 2px;
    padding: 8px 10px;
}
.esxi-accel-title {
    font-weight: 700;
    color: #1c2732;
}
.esxi-stat-pill {
    background-color: #eef2f5;
    border: 1px solid #d2dbe2;
    border-radius: 2px;
    padding: 6px 14px;
    min-width: 78px;
}
.esxi-metric-title {
    font-weight: 600;
    font-size: 12px;
    color: #243342;
}
.esxi-metric-value {
    font-weight: 700;
    font-size: 12px;
    color: #1c2732;
}
.esxi-progress trough {
    background-color: #d4dde4;
    min-height: 10px;
    border-radius: 2px;
}
.esxi-progress progress {
    background-color: #1d70b8;
    min-height: 10px;
    border-radius: 2px;
}
.ram-safe progress {
    background-color: #2e8540;
}
.ram-warning progress {
    background-color: #d9822b;
}
.ram-critical progress {
    background-color: #c93b3b;
}

.esxi-table-header {
    background-color: #e8eef3;
    border-bottom: 1px solid #c0cbd3;
    padding: 7px 10px;
    font-weight: 700;
    font-size: 12px;
    color: #243342;
}
.esxi-table-list {
    background-color: #f8fafb;
}
.esxi-table-row {
    background-color: #f8fafb;
    border-bottom: 1px solid #dde4ea;
    padding: 6px 10px;
    color: #1c2732;
    border-left: 3px solid transparent;
}
.esxi-table-row:hover {
    background-color: #edf4fa;
}
.esxi-table-row:selected {
    background-color: #d2e4f3;
    border-left: 3px solid #1d70b8;
}
.esxi-vm-name {
    font-weight: 600;
    color: #1c2732;
}
.esxi-vm-sub {
    font-size: 11px;
}
.esxi-row-btn {
    background-color: #ffffff;
    color: #1c2732;
    border: 1px solid #bac6d0;
    border-radius: 2px;
    padding: 3px 8px;
    min-height: 28px;
    min-width: 28px;
}
.esxi-row-btn:hover {
    background-color: #e3ecf3;
    border-color: #8ba2b5;
}
.esxi-row-btn:active {
    background-color: #d1dfeb;
}
.esxi-row-btn:disabled {
    background-color: #f0f3f5;
    color: #9aa6b1;
    border-color: #d7dfe6;
}
.esxi-row-btn-start {
    color: #236e33;
    border-color: #9bc4a3;
}
.esxi-row-btn-start:hover {
    background-color: #e3f4e7;
    border-color: #2e8540;
}
.esxi-row-btn-stop {
    color: #a82d2d;
    border-color: #d9a7a7;
}
.esxi-row-btn-stop:hover {
    background-color: #faeaea;
    border-color: #c93b3b;
}

.esxi-tasks-panel {
    background-color: #f8fafb;
    border-top: 2px solid #c0cbd3;
}
.esxi-tasks-header {
    background-color: #e8eef3;
    border-bottom: 1px solid #c0cbd3;
    padding: 5px 12px;
    font-weight: 700;
    font-size: 12px;
    color: #243342;
}
.esxi-switch-card {
    background-color: #eef2f5;
    border: 1px solid #c0cbd3;
    border-radius: 2px;
    padding: 12px;
}

/* Modal dialog styling */
.librevm-modal-header {
    background-color: #243342;
    color: #eef3f7;
    border-bottom: 1px solid #18232d;
    padding: 10px 16px;
}
.librevm-modal-title {
    color: #f4f8fb;
    font-size: 15px;
    font-weight: 700;
}
.librevm-modal-subtitle {
    color: #b7c8d8;
    font-size: 12px;
}
.librevm-modal-tabs {
    background-color: #e8eef3;
    border-bottom: 1px solid #c0cbd3;
    padding: 6px 14px 0px 14px;
}
.librevm-tab-btn {
    background-color: transparent;
    color: #2c3b4a;
    border: none;
    border-bottom: 3px solid transparent;
    border-radius: 0px;
    padding: 8px 14px;
    font-weight: 600;
    box-shadow: none;
}
.librevm-tab-btn:hover {
    background-color: rgba(29, 112, 184, 0.08);
}
.librevm-tab-btn:checked {
    color: #1d70b8;
    border-bottom: 3px solid #1d70b8;
    background-color: #f8fafb;
}
.librevm-modal-body {
    background-color: #f4f7f9;
    color: #1c2732;
}
.librevm-modal-footer {
    background-color: #e8eef3;
    border-top: 1px solid #c0cbd3;
    padding: 10px 16px;
}
.librevm-info-banner {
    background-color: #e7f1fa;
    border: 1px solid #b5d1ea;
    border-radius: 2px;
    padding: 8px 12px;
    color: #184266;
}
.librevm-warn-banner {
    background-color: #fdf2e6;
    border: 1px solid #e7bf8e;
    border-radius: 2px;
    padding: 8px 12px;
    color: #7c470b;
    font-weight: 600;
}

/* Status & semantic colors */
.status-running, .status-succeeded, .dot-running, .dot-succeeded, .success {
    color: #2e8540;
    font-weight: 600;
}
.status-paused, .status-warning, .dot-paused, .dot-warning, .warning {
    color: #d9822b;
    font-weight: 600;
}
.status-stopped, .dot-stopped {
    color: #6b7885;
    font-weight: 600;
}
.status-error, .status-failed, .dot-error, .dot-failed, .error {
    color: #c93b3b;
    font-weight: 600;
}

/* ------------------------------------------------------------------ */
/* Dark Theme Overrides (active when .librevm-dark is set on window)  */
/* ------------------------------------------------------------------ */
.librevm-dark .esxi-topbar,
.librevm-dark .librevm-modal-header {
    background-color: #161d24;
    border-bottom-color: #0e1318;
}
.librevm-dark .esxi-navigator {
    background-color: #1d242b;
    border-right-color: #2e3842;
    color: #e3ebf2;
}
.librevm-dark .esxi-nav-header {
    background-color: #181f26;
    border-bottom-color: #2e3842;
    color: #9fb1c2;
}
.librevm-dark .esxi-nav-row {
    color: #e3ebf2;
}
.librevm-dark .esxi-nav-row:hover {
    background-color: #27313b;
}
.librevm-dark .esxi-nav-row:selected {
    background-color: #1e354c;
    border-left-color: #4ea1eb;
    color: #79bfff;
}
.librevm-dark .esxi-nav-icon {
    color: #d4e0ec;
}
.librevm-dark .esxi-nav-row:selected .esxi-nav-icon {
    color: #79bfff;
}
.librevm-dark .esxi-nav-expand-btn {
    color: #c7d6e4;
}
.librevm-dark .esxi-nav-vm-container {
    background-color: #181f26;
    border-top-color: #2c3640;
    border-bottom-color: #2c3640;
}
.librevm-dark .esxi-nav-vm-item {
    background-color: #222b34;
    border-color: #34404c;
}
.librevm-dark .esxi-nav-vm-item:hover {
    border-color: #4ea1eb;
    background-color: #283542;
}
.librevm-dark .esxi-nav-vm-name-btn {
    color: #e6eef5;
}
.librevm-dark .esxi-nav-vm-specs {
    color: #9fb1c2;
}
.librevm-dark .esxi-nav-vm-btn,
.librevm-dark .esxi-row-btn,
.librevm-dark .esxi-toolbar-btn,
.librevm-dark .esxi-toolbar-btn > button,
.librevm-dark .esxi-segment-btn {
    background-color: #27313b;
    color: #e6eef5;
    border-color: #3b4957;
}
.librevm-dark .esxi-nav-vm-btn:hover,
.librevm-dark .esxi-row-btn:hover,
.librevm-dark .esxi-toolbar-btn:hover,
.librevm-dark .esxi-toolbar-btn > button:hover,
.librevm-dark .esxi-segment-btn:hover {
    background-color: #323f4d;
    border-color: #556a7e;
}
.librevm-dark .esxi-segment-btn:checked {
    background-color: #1d70b8;
    color: #ffffff;
    border-color: #4ea1eb;
}
.librevm-dark .esxi-flat-toolbar-btn {
    background-color: transparent;
    color: #e6eef5;
}
.librevm-dark .esxi-flat-toolbar-btn:hover {
    background-color: rgba(78, 161, 235, 0.16);
    color: #8bc6ff;
}
.librevm-dark .vm-row-more-btn,
.librevm-dark .vm-row-more-btn > button {
    color: #c7d6e4;
}
.librevm-dark .vm-row-more-btn > button:hover {
    background-color: rgba(78, 161, 235, 0.18);
    color: #8bc6ff;
}
.librevm-dark .esxi-main,
.librevm-dark .librevm-modal-body {
    background-color: #151b21;
    color: #e6eef5;
}
.librevm-dark .esxi-toolbar,
.librevm-dark .esxi-sub-header,
.librevm-dark .librevm-modal-tabs,
.librevm-dark .librevm-modal-footer {
    background-color: #1d242b;
    border-color: #2e3842;
    color: #e6eef5;
}
.librevm-dark .librevm-tab-btn {
    color: #b7c8d8;
}
.librevm-dark .librevm-tab-btn:checked {
    color: #6ab4f7;
    border-bottom-color: #4ea1eb;
    background-color: #232c35;
}
.librevm-dark .esxi-card,
.librevm-dark .esxi-card-body,
.librevm-dark .esxi-table-list,
.librevm-dark .esxi-table-row,
.librevm-dark .esxi-tasks-panel {
    background-color: #1e262e;
    border-color: #303b46;
    color: #e6eef5;
}
.librevm-dark .esxi-card-header,
.librevm-dark .esxi-table-header,
.librevm-dark .esxi-tasks-header {
    background-color: #252f39;
    border-bottom-color: #35414d;
    color: #dce7f2;
}
.librevm-dark .esxi-table-row:hover {
    background-color: #26323e;
}
.librevm-dark .esxi-table-row:selected {
    background-color: #1d364f;
    border-left-color: #4ea1eb;
}
.librevm-dark .esxi-vm-name,
.librevm-dark .esxi-accel-title,
.librevm-dark .esxi-metric-title,
.librevm-dark .esxi-metric-value {
    color: #eef4fa;
}
.librevm-dark .esxi-accel-banner,
.librevm-dark .esxi-stat-pill,
.librevm-dark .esxi-switch-card {
    background-color: #242e38;
    border-color: #35424f;
}
.librevm-dark .esxi-progress trough {
    background-color: #2e3944;
}
.librevm-dark .librevm-info-banner {
    background-color: #1b2e42;
    border-color: #2c4e70;
    color: #c5e1fa;
}
.librevm-dark .librevm-warn-banner {
    background-color: #3d2b16;
    border-color: #704b1d;
    color: #ffd59e;
}
.librevm-dark .status-running,
.librevm-dark .status-succeeded,
.librevm-dark .dot-running,
.librevm-dark .dot-succeeded,
.librevm-dark .success {
    color: #52c468;
}
.librevm-dark .status-stopped,
.librevm-dark .dot-stopped {
    color: #96a4b2;
}
.status-paused,
.dot-paused {
    color: #b7791f;
}
.librevm-dark .status-paused,
.librevm-dark .dot-paused {
    color: #f0b44c;
}
.librevm-log-view {
    font-family: monospace;
    font-size: 11.5px;
    padding: 8px;
}
.librevm-validation-banner {
    padding: 8px 12px;
    border-top: 1px solid #d2dbe4;
    border-radius: 0px;
    background-color: #f4f7fa;
}
.librevm-validation-banner.validation-ok {
    background-color: #edf7f0;
    border-top-color: #b7dfc2;
    color: #1e6b34;
}
.librevm-validation-banner.validation-warning {
    background-color: #fff6e5;
    border-top-color: #e6c37a;
    color: #7c4d00;
}
.librevm-validation-banner.validation-error {
    background-color: #fdeeee;
    border-top-color: #e3a7a7;
    color: #9d1c1c;
}
.librevm-dark .librevm-validation-banner {
    background-color: #1f2832;
    border-top-color: #34414f;
    color: #d6e1ec;
}
.librevm-dark .librevm-validation-banner.validation-ok {
    background-color: #193022;
    border-top-color: #2c5b3d;
    color: #9ee2b0;
}
.librevm-dark .librevm-validation-banner.validation-warning {
    background-color: #3b2c15;
    border-top-color: #72521e;
    color: #ffd799;
}
.librevm-dark .librevm-validation-banner.validation-error {
    background-color: #3c1c1e;
    border-top-color: #753035;
    color: #ffb8bc;
}
.librevm-validation-summary {
    font-weight: 600;
    font-size: 12px;
}
.librevm-validation-item {
    font-size: 11.5px;
}
"""


# ------------------------------------------------------------------
# Smart OS Profiles, ISO Filename Detection & Live Validation Banner
# ------------------------------------------------------------------

@dataclass(frozen=True)
class OsProfileSpec:
    profile_id: str
    label: str
    os_type: OsType
    default_vcpus: int
    default_ram_mb: int
    default_disk_gb: int
    default_firmware: FirmwareType
    default_network: NetworkMode
    description: str


OS_PROFILES: List[OsProfileSpec] = [
    OsProfileSpec(
        profile_id="ubuntu",
        label="Ubuntu",
        os_type=OsType.LINUX,
        default_vcpus=2,
        default_ram_mb=2048,
        default_disk_gb=25,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Ubuntu Desktop / Server (UEFI, User NAT, cloud-init supported)",
    ),
    OsProfileSpec(
        profile_id="debian",
        label="Debian",
        os_type=OsType.LINUX,
        default_vcpus=2,
        default_ram_mb=2048,
        default_disk_gb=20,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Debian Linux (lightweight defaults, UEFI, cloud-init supported)",
    ),
    OsProfileSpec(
        profile_id="fedora",
        label="Fedora",
        os_type=OsType.LINUX,
        default_vcpus=2,
        default_ram_mb=4096,
        default_disk_gb=30,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Fedora Workstation / Server (UEFI, 4 GB RAM recommended, cloud-init supported)",
    ),
    OsProfileSpec(
        profile_id="arch",
        label="Arch Linux",
        os_type=OsType.LINUX,
        default_vcpus=2,
        default_ram_mb=2048,
        default_disk_gb=20,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Arch Linux rolling release (UEFI recommended)",
    ),
    OsProfileSpec(
        profile_id="windows-10",
        label="Windows 10",
        os_type=OsType.WINDOWS,
        default_vcpus=4,
        default_ram_mb=4096,
        default_disk_gb=50,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Windows 10 x64 (4 vCPU, 4 GB RAM, 50 GB disk, UEFI recommended)",
    ),
    OsProfileSpec(
        profile_id="windows-11",
        label="Windows 11",
        os_type=OsType.WINDOWS,
        default_vcpus=4,
        default_ram_mb=4096,
        default_disk_gb=64,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Windows 11 x64 (4 vCPU, 4 GB RAM, 64 GB disk, UEFI; TPM 2.0 / Secure Boot not auto-attached yet)",
    ),
    OsProfileSpec(
        profile_id="freebsd",
        label="FreeBSD",
        os_type=OsType.BSD,
        default_vcpus=2,
        default_ram_mb=2048,
        default_disk_gb=20,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="FreeBSD x64 (UEFI or BIOS, User NAT)",
    ),
    OsProfileSpec(
        profile_id="macos",
        label="macOS",
        os_type=OsType.OTHER,
        default_vcpus=4,
        default_ram_mb=4096,
        default_disk_gb=64,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="macOS guest profile (UEFI, 4 vCPU, 4 GB RAM, 64 GB disk)",
    ),
    OsProfileSpec(
        profile_id="other-linux",
        label="Other Linux",
        os_type=OsType.LINUX,
        default_vcpus=2,
        default_ram_mb=2048,
        default_disk_gb=20,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Generic 64-bit Linux distribution (UEFI, cloud-init supported)",
    ),
    OsProfileSpec(
        profile_id="other",
        label="Other",
        os_type=OsType.OTHER,
        default_vcpus=2,
        default_ram_mb=2048,
        default_disk_gb=20,
        default_firmware=FirmwareType.UEFI,
        default_network=NetworkMode.USER_NAT,
        description="Generic 64-bit operating system profile (UEFI, User NAT)",
    ),
]

OS_TYPE_CATEGORIES: List[Tuple[Optional[str], str]] = [
    (None, "Select"),
    ("linux", "Linux"),
    ("macos", "macOS"),
    ("windows", "Windows"),
]

OS_VERSIONS_BY_CATEGORY: Dict[Optional[str], List[str]] = {
    None: ["ubuntu", "debian", "fedora", "arch", "windows-11", "windows-10", "freebsd", "other"],
    "linux": ["ubuntu", "debian", "fedora", "arch", "freebsd", "other-linux"],
    "macos": ["macos", "other"],
    "windows": ["windows-11", "windows-10", "other"],
}

_PROFILE_CATEGORY_MAP: Dict[str, str] = {
    "ubuntu": "linux",
    "debian": "linux",
    "fedora": "linux",
    "arch": "linux",
    "freebsd": "linux",
    "other-linux": "linux",
    "windows-11": "windows",
    "windows-10": "windows",
    "macos": "macos",
}

_ISO_PROFILE_PATTERNS: List[Tuple[str, Tuple[str, ...]]] = [
    ("windows-11", ("win11", "win 11", "win_11", "win-11", "windows11", "windows 11", "windows_11", "windows-11", "w11")),
    ("windows-10", ("win10", "win 10", "win_10", "win-10", "windows10", "windows 10", "windows_10", "windows-10", "w10")),
    ("ubuntu", ("ubunt", "kubuntu", "xubuntu", "lubuntu", "edubuntu", "linuxmint", "mint", "pop-os", "pop_os")),
    ("debian", ("debi", "debian")),
    ("fedora", ("fedor", "fedora")),
    ("arch", ("archlinux", "arch-", "arch_", "arch ", "endeavour", "manjaro", "cachyos")),
    ("macos", ("macos", "mac os", "osx", "os x", "sonoma", "sequoia", "ventura", "monterey", "bigsur")),
    ("freebsd", ("freebsd",)),
]


def get_os_profile_by_id(profile_id: Optional[str]) -> Optional[OsProfileSpec]:
    if not profile_id:
        return None
    for spec in OS_PROFILES:
        if spec.profile_id == profile_id:
            return spec
    return None


def get_os_profile_index(profile_id: str) -> Optional[int]:
    for idx, spec in enumerate(OS_PROFILES):
        if spec.profile_id == profile_id:
            return idx
    return None


def detect_os_from_text(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Infer (os_category, profile_id) from a VM name or ISO filename."""
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return None, None
    for profile_id, keywords in _ISO_PROFILE_PATTERNS:
        if any(kw in cleaned for kw in keywords):
            return _PROFILE_CATEGORY_MAP.get(profile_id), profile_id
    # Broad category-only fallbacks
    if "windows" in cleaned or re.search(r"\bwin\b", cleaned):
        return "windows", None
    if "mac" in cleaned:
        return "macos", "macos"
    if "linux" in cleaned:
        return "linux", None
    if cleaned == "arch":
        return "linux", "arch"
    return None, None


def detect_os_profile_from_iso(iso_path: str) -> Optional[OsProfileSpec]:
    """Heuristically infer an OS profile solely from the ISO filename."""
    cleaned = (iso_path or "").strip()
    if not cleaned:
        return None
    filename = Path(cleaned).name
    if not filename:
        return None
    _cat, profile_id = detect_os_from_text(filename)
    return get_os_profile_by_id(profile_id)


def describe_vm_os(vm: VmConfig) -> Tuple[str, str]:
    """Return (os_type_display, os_version_display) for a VM."""
    spec = get_os_profile_by_id(vm.os_profile)
    if spec is not None:
        cat = _PROFILE_CATEGORY_MAP.get(spec.profile_id)
        if cat == "macos":
            return "macOS", _(spec.label)
        if cat == "windows":
            return "Windows", _(spec.label)
        if cat == "linux":
            return "Linux", _(spec.label)
        return _("Other"), _(spec.label)
    type_map = {
        OsType.LINUX: "Linux",
        OsType.WINDOWS: "Windows",
        OsType.BSD: "BSD",
        OsType.OTHER: _("Other"),
    }
    return type_map.get(vm.os_type, _("Other")), _("Not specified")


def _has_cloud_init_iso_tool() -> bool:
    if shutil.which("xorriso") or shutil.which("genisoimage"):
        return True
    if sys.platform == "win32":
        exe_dir = Path(sys.executable).resolve().parent
        for cand in (exe_dir / "xorriso.exe", exe_dir.parent / "bin" / "xorriso.exe"):
            if cand.is_file():
                return True
    return False


class ValidationBanner(Gtk.Box):
    """VirtualBox-inspired live multi-issue validation strip (blocking errors + warnings)."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("librevm-validation-banner")
        self.errors: List[str] = []
        self.warnings: List[str] = []

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
        self.icon.set_pixel_size(16)
        top_row.append(self.icon)

        self.summary_label = Gtk.Label(label="")
        self.summary_label.add_css_class("librevm-validation-summary")
        self.summary_label.set_halign(Gtk.Align.START)
        self.summary_label.set_hexpand(True)
        self.summary_label.set_wrap(True)
        top_row.append(self.summary_label)

        self.append(top_row)

        self.details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.details_box.set_margin_start(24)
        self.append(self.details_box)

    def set_issues(
        self,
        errors: List[str],
        warnings: List[str],
        ok_text: str,
    ) -> None:
        self.errors = list(errors)
        self.warnings = list(warnings)

        for cls in ("validation-ok", "validation-warning", "validation-error"):
            self.remove_css_class(cls)
        for cls in ("error", "warning", "success"):
            self.summary_label.remove_css_class(cls)

        for child in list(self.details_box):
            self.details_box.remove(child)

        if self.errors:
            self.add_css_class("validation-error")
            self.summary_label.add_css_class("error")
            self.icon.set_from_icon_name("dialog-error-symbolic")
            if len(self.errors) == 1 and not self.warnings:
                self.summary_label.set_text(self.errors[0])
                self.details_box.set_visible(False)
            else:
                parts = [_("{} error(s)").format(len(self.errors))]
                if self.warnings:
                    parts.append(_("{} warning(s)").format(len(self.warnings)))
                self.summary_label.set_text(" · ".join(parts))
                for err in self.errors:
                    self._append_item(f"✕ {err}")
                for warn in self.warnings:
                    self._append_item(f"▲ {warn}")
                self.details_box.set_visible(True)
        elif self.warnings:
            self.add_css_class("validation-warning")
            self.summary_label.add_css_class("warning")
            self.icon.set_from_icon_name("dialog-warning-symbolic")
            if len(self.warnings) == 1:
                self.summary_label.set_text(self.warnings[0])
                self.details_box.set_visible(False)
            else:
                self.summary_label.set_text(
                    _("{} warning(s) detected").format(len(self.warnings))
                )
                for warn in self.warnings:
                    self._append_item(f"▲ {warn}")
                self.details_box.set_visible(True)
        else:
            self.add_css_class("validation-ok")
            self.summary_label.add_css_class("success")
            self.icon.set_from_icon_name("emblem-ok-symbolic")
            self.summary_label.set_text(ok_text)
            self.details_box.set_visible(False)

        all_lines = [f"Error: {e}" for e in self.errors] + [f"Warning: {w}" for w in self.warnings]
        self.set_tooltip_text("\n".join(all_lines) if all_lines else ok_text)

    def _append_item(self, text: str) -> None:
        lbl = Gtk.Label(label=text)
        lbl.add_css_class("librevm-validation-item")
        lbl.set_halign(Gtk.Align.START)
        lbl.set_xalign(0.0)
        lbl.set_wrap(True)
        self.details_box.append(lbl)


class NewVmDialog(Gtk.Window):
    """Separate VirtualBox-style modal window for creating a new virtual machine."""

    def __init__(self, parent: "LibreVMWindow"):
        super().__init__(transient_for=parent, modal=True)
        self.parent_window = parent
        self.set_title(_("New Virtual Machine"))
        self.set_default_size(680, 580)
        self.set_resizable(True)
        if parent.has_css_class("librevm-dark"):
            self.add_css_class("librevm-dark")

        host_info = parent.state.host_info
        self._host_cores = host_info.cpu_cores if (host_info and host_info.cpu_cores > 0) else 8
        self._host_ram_mb = (
            host_info.total_memory_mb
            if (host_info and host_info.total_memory_mb > 0)
            else 16384
        )
        self._host_free_gb = (
            host_info.storage_free_gb
            if (host_info and host_info.storage_free_gb is not None)
            else None
        )
        self._syncing = False
        self._programmatic_update = False
        self._updating_os_combos = False
        self._user_modified: Set[str] = set()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(root)

        # Section Tabs (starts directly without dark header banner)
        tabs_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tabs_bar.add_css_class("librevm-modal-tabs")

        self.section_stack = Gtk.Stack()
        self.section_stack.set_vexpand(True)
        self.section_stack.add_css_class("librevm-modal-body")

        tab_defs = [
            ("general", _("1. General")),
            ("hardware", _("2. Hardware")),
            ("storage", _("3. Storage")),
            ("identity", _("4. Identity / Automation")),
        ]
        self._tab_buttons: Dict[str, Gtk.ToggleButton] = {}
        first_tab: Optional[Gtk.ToggleButton] = None
        for tab_id, tab_title in tab_defs:
            btn = Gtk.ToggleButton(label=tab_title)
            btn.add_css_class("librevm-tab-btn")
            if first_tab is None:
                first_tab = btn
                btn.set_active(True)
            else:
                btn.set_group(first_tab)
            btn.connect("toggled", self._on_tab_toggled, tab_id)
            tabs_bar.append(btn)
            self._tab_buttons[tab_id] = btn
        root.append(tabs_bar)

        self.section_stack.add_named(self._build_general_tab(), "general")
        self.section_stack.add_named(self._build_hardware_tab(), "hardware")
        self.section_stack.add_named(self._build_storage_tab(), "storage")
        self.section_stack.add_named(self._build_identity_tab(), "identity")
        self.section_stack.set_visible_child_name("general")
        root.append(self.section_stack)

        # Live Multi-Issue Validation Strip (VirtualBox-style)
        self.validation_banner = ValidationBanner()
        self.validation_label = self.validation_banner.summary_label
        root.append(self.validation_banner)

        # Footer Bar: Cancel + Create
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.add_css_class("librevm-modal-footer")

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)

        self.cancel_btn = Gtk.Button(label=_("Cancel"))
        self.cancel_btn.add_css_class("esxi-toolbar-btn")
        self.cancel_btn.connect("clicked", lambda _: self.close())
        footer.append(self.cancel_btn)

        self.create_btn = Gtk.Button(label=_("Create"))
        self.create_btn.add_css_class("esxi-primary-btn")
        self.create_btn.connect("clicked", self._on_create_clicked)
        footer.append(self.create_btn)
        root.append(footer)

        self._update_location_preview()
        self._update_profile_note()
        self._update_ram_visuals()
        self._update_identity_sensitivity()
        self._validate()

    def _on_tab_toggled(self, button: Gtk.ToggleButton, tab_id: str) -> None:
        if button.get_active():
            self.section_stack.set_visible_child_name(tab_id)

    def _wrap_tab_page(self, content: Gtk.Widget) -> Gtk.ScrolledWindow:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_child(content)
        return scrolled

    def _build_general_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)

        grid = Gtk.Grid()
        grid.set_row_spacing(12)
        grid.set_column_spacing(16)

        # VM Name
        name_lbl = Gtk.Label(label=_("VM Name"))
        name_lbl.set_halign(Gtk.Align.START)
        self.name_entry = Gtk.Entry()
        self.name_entry.set_hexpand(True)
        self.name_entry.set_placeholder_text(_("e.g., Ubuntu Server 24.04"))
        self.name_entry.connect("changed", self._on_name_changed)
        grid.attach(name_lbl, 0, 0, 1, 1)
        grid.attach(self.name_entry, 1, 0, 1, 1)

        # Save Location Preview
        loc_lbl = Gtk.Label(label=_("Storage Location"))
        loc_lbl.set_halign(Gtk.Align.START)
        self.location_preview_label = Gtk.Label(label="")
        self.location_preview_label.add_css_class("monospace")
        self.location_preview_label.add_css_class("dim-label")
        self.location_preview_label.set_halign(Gtk.Align.START)
        self.location_preview_label.set_ellipsize(3)
        grid.attach(loc_lbl, 0, 1, 1, 1)
        grid.attach(self.location_preview_label, 1, 1, 1, 1)

        # Dual OS Selection: 1) Operating System Type  2) Version / Distribution
        os_type_lbl = Gtk.Label(label=_("Operating System Type"))
        os_type_lbl.set_halign(Gtk.Align.START)
        self.os_type_dropdown = Gtk.DropDown.new_from_strings(
            [_(label) for _key, label in OS_TYPE_CATEGORIES]
        )
        self.os_type_dropdown.set_selected(0)
        self.os_type_dropdown.set_hexpand(True)
        self.os_type_dropdown.connect("notify::selected", self._on_os_type_changed)
        grid.attach(os_type_lbl, 0, 2, 1, 1)
        grid.attach(self.os_type_dropdown, 1, 2, 1, 1)

        os_ver_lbl = Gtk.Label(label=_("Version / Distribution"))
        os_ver_lbl.set_halign(Gtk.Align.START)
        self._version_option_ids: List[Optional[str]] = [None]
        self.os_version_dropdown = Gtk.DropDown.new_from_strings([_("Select")])
        self.os_version_dropdown.set_hexpand(True)
        self._rebuild_version_options(None, preserve_profile_id=None)
        self.os_version_dropdown.connect("notify::selected", self._on_os_version_changed)
        grid.attach(os_ver_lbl, 0, 3, 1, 1)
        grid.attach(self.os_version_dropdown, 1, 3, 1, 1)

        # Profile description hint
        self.profile_note_label = Gtk.Label(label="")
        self.profile_note_label.add_css_class("dim-label")
        self.profile_note_label.set_halign(Gtk.Align.START)
        self.profile_note_label.set_xalign(0.0)
        self.profile_note_label.set_wrap(True)
        grid.attach(self.profile_note_label, 1, 4, 1, 1)

        # Network Mode
        net_lbl = Gtk.Label(label=_("Network Mode"))
        net_lbl.set_halign(Gtk.Align.START)
        self.network_dropdown = Gtk.DropDown.new_from_strings(
            [_("User NAT (Internet access)"), _("Isolated (No network)")]
        )
        self.network_dropdown.set_selected(0)
        self.network_dropdown.set_hexpand(True)
        self.network_dropdown.connect("notify::selected", self._on_network_changed)
        grid.attach(net_lbl, 0, 5, 1, 1)
        grid.attach(self.network_dropdown, 1, 5, 1, 1)

        # ISO Image Selector
        iso_lbl = Gtk.Label(label=_("ISO Image (Optional)"))
        iso_lbl.set_halign(Gtk.Align.START)
        iso_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        iso_box.set_hexpand(True)
        self.iso_entry = Gtk.Entry()
        self.iso_entry.set_hexpand(True)
        self.iso_entry.set_placeholder_text(_("Path to installer ISO file"))
        self.iso_entry.connect("changed", self._on_iso_changed)
        iso_box.append(self.iso_entry)

        iso_browse_btn = Gtk.Button(label=_("Browse"))
        iso_browse_btn.add_css_class("esxi-toolbar-btn")
        iso_browse_btn.connect("clicked", self._on_iso_browse)
        iso_box.append(iso_browse_btn)

        iso_clear_btn = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        iso_clear_btn.add_css_class("esxi-row-btn")
        iso_clear_btn.set_tooltip_text(_("Clear ISO"))
        iso_clear_btn.connect("clicked", lambda _: self.iso_entry.set_text(""))
        iso_box.append(iso_clear_btn)

        grid.attach(iso_lbl, 0, 6, 1, 1)
        grid.attach(iso_box, 1, 6, 1, 1)

        # ISO Auto-Detection Info Banner (hidden until filename matches a profile)
        self.iso_detect_label = Gtk.Label(label="")
        self.iso_detect_label.add_css_class("librevm-info-banner")
        self.iso_detect_label.set_halign(Gtk.Align.FILL)
        self.iso_detect_label.set_xalign(0.0)
        self.iso_detect_label.set_wrap(True)
        self.iso_detect_label.set_visible(False)
        grid.attach(self.iso_detect_label, 1, 7, 1, 1)

        box.append(grid)
        return self._wrap_tab_page(box)

    def _build_hardware_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)

        # vCPU Section
        vcpu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vcpu_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vcpu_title = Gtk.Label(label=_("Processor (vCPU Cores)"))
        vcpu_title.add_css_class("esxi-metric-title")
        vcpu_title.set_halign(Gtk.Align.START)
        vcpu_title.set_hexpand(True)
        vcpu_header.append(vcpu_title)

        max_vcpus = max(self._host_cores, 16)
        self.vcpu_host_info = Gtk.Label(
            label=_("Host CPU limit: {} logical cores").format(self._host_cores)
        )
        self.vcpu_host_info.add_css_class("dim-label")
        vcpu_header.append(self.vcpu_host_info)
        vcpu_box.append(vcpu_header)

        vcpu_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.vcpu_adj = Gtk.Adjustment(value=2, lower=1, upper=max_vcpus, step_increment=1, page_increment=2)
        self.vcpu_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.vcpu_adj)
        self.vcpu_scale.set_digits(0)
        self.vcpu_scale.set_draw_value(False)
        self.vcpu_scale.set_hexpand(True)
        vcpu_controls.append(self.vcpu_scale)

        self.vcpu_spin = Gtk.SpinButton(adjustment=self.vcpu_adj, climb_rate=1, digits=0)
        self.vcpu_spin.set_size_request(90, -1)
        vcpu_controls.append(self.vcpu_spin)
        vcpu_box.append(vcpu_controls)
        box.append(vcpu_box)

        # Memory (RAM) Section
        ram_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ram_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ram_title = Gtk.Label(label=_("Memory (RAM)"))
        ram_title.add_css_class("esxi-metric-title")
        ram_title.set_halign(Gtk.Align.START)
        ram_title.set_hexpand(True)
        ram_header.append(ram_title)

        self.ram_summary_label = Gtk.Label(label="2048 MB (2.0 GB)")
        self.ram_summary_label.add_css_class("esxi-metric-value")
        self.ram_summary_label.add_css_class("monospace")
        ram_header.append(self.ram_summary_label)
        ram_box.append(ram_header)

        ram_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        max_ram_mb = max(self._host_ram_mb, 8192)
        self.ram_adj = Gtk.Adjustment(value=2048, lower=256, upper=max_ram_mb, step_increment=256, page_increment=1024)
        self.ram_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.ram_adj)
        self.ram_scale.set_digits(0)
        self.ram_scale.set_draw_value(False)
        self.ram_scale.set_hexpand(True)
        ram_controls.append(self.ram_scale)

        self.ram_spin = Gtk.SpinButton(adjustment=self.ram_adj, climb_rate=256, digits=0)
        self.ram_spin.set_size_request(110, -1)
        ram_controls.append(self.ram_spin)
        ram_box.append(ram_controls)

        self.ram_safety_bar = Gtk.ProgressBar()
        self.ram_safety_bar.add_css_class("esxi-progress")
        ram_box.append(self.ram_safety_bar)

        self.ram_safety_label = Gtk.Label(label="")
        self.ram_safety_label.set_halign(Gtk.Align.START)
        ram_box.append(self.ram_safety_label)
        box.append(ram_box)

        self.ram_adj.connect("value-changed", self._on_ram_changed)
        self.vcpu_adj.connect("value-changed", self._on_vcpu_changed)

        # Firmware Section
        fw_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        fw_lbl = Gtk.Label(label=_("Firmware"))
        fw_lbl.add_css_class("esxi-metric-title")
        fw_lbl.set_halign(Gtk.Align.START)
        fw_lbl.set_size_request(120, -1)
        fw_box.append(fw_lbl)

        self.firmware_dropdown = Gtk.DropDown.new_from_strings([_("UEFI"), _("BIOS")])
        self.firmware_dropdown.set_selected(0)
        self.firmware_dropdown.set_hexpand(True)
        self.firmware_dropdown.connect("notify::selected", self._on_firmware_changed)
        fw_box.append(self.firmware_dropdown)
        box.append(fw_box)

        return self._wrap_tab_page(box)

    def _build_storage_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)

        # Disk Mode Selector: Create New vs Import Existing Disk Image
        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.disk_mode_new_btn = Gtk.ToggleButton(label=_("Create New Disk"))
        self.disk_mode_new_btn.add_css_class("esxi-segment-btn")
        self.disk_mode_new_btn.set_active(True)
        self.disk_mode_import_btn = Gtk.ToggleButton(
            label=_("Import Existing Disk (VDI / VMDK / VHDX / qcow2)")
        )
        self.disk_mode_import_btn.add_css_class("esxi-segment-btn")
        self.disk_mode_import_btn.set_group(self.disk_mode_new_btn)
        self.disk_mode_new_btn.connect("toggled", lambda _: self._on_disk_mode_toggled())
        self.disk_mode_import_btn.connect("toggled", lambda _: self._on_disk_mode_toggled())
        mode_row.append(self.disk_mode_new_btn)
        mode_row.append(self.disk_mode_import_btn)
        box.append(mode_row)

        self.new_disk_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        disk_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        disk_title = Gtk.Label(label=_("Virtual Hard Disk Size (GB)"))
        disk_title.add_css_class("esxi-metric-title")
        disk_title.set_halign(Gtk.Align.START)
        disk_title.set_hexpand(True)
        disk_header.append(disk_title)

        self.disk_summary_label = Gtk.Label(label="25 GB (qcow2)")
        self.disk_summary_label.add_css_class("esxi-metric-value")
        self.disk_summary_label.add_css_class("monospace")
        disk_header.append(self.disk_summary_label)
        self.new_disk_box.append(disk_header)

        disk_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.disk_adj = Gtk.Adjustment(value=25, lower=1, upper=2048, step_increment=1, page_increment=10)
        self.disk_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.disk_adj)
        self.disk_scale.set_digits(0)
        self.disk_scale.set_draw_value(False)
        self.disk_scale.set_hexpand(True)
        disk_controls.append(self.disk_scale)

        self.disk_spin = Gtk.SpinButton(adjustment=self.disk_adj, climb_rate=5, digits=0)
        self.disk_spin.set_size_request(100, -1)
        disk_controls.append(self.disk_spin)
        self.new_disk_box.append(disk_controls)
        box.append(self.new_disk_box)

        self.disk_adj.connect("value-changed", self._on_disk_changed)

        # Import Disk Section (shown when Import Existing Disk is active)
        self.import_disk_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        imp_lbl = Gtk.Label(label=_("Source Disk Image"))
        imp_lbl.add_css_class("esxi-metric-title")
        imp_lbl.set_halign(Gtk.Align.START)
        self.import_disk_box.append(imp_lbl)

        imp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.import_disk_entry = Gtk.Entry()
        self.import_disk_entry.set_hexpand(True)
        self.import_disk_entry.set_placeholder_text(
            _("Path to VDI, VMDK, VHDX, raw, or qcow2 image")
        )
        self.import_disk_entry.connect("changed", lambda _: self._validate())
        imp_row.append(self.import_disk_entry)

        imp_browse_btn = Gtk.Button(label=_("Browse"))
        imp_browse_btn.add_css_class("esxi-toolbar-btn")
        imp_browse_btn.connect("clicked", self._on_import_disk_browse)
        imp_row.append(imp_browse_btn)
        self.import_disk_box.append(imp_row)

        imp_hint = Gtk.Label(
            label=_(
                "The selected image will be validated and converted into a managed qcow2 disk "
                "inside the VM folder; the original file is not modified."
            )
        )
        imp_hint.add_css_class("dim-label")
        imp_hint.set_halign(Gtk.Align.START)
        imp_hint.set_wrap(True)
        self.import_disk_box.append(imp_hint)
        self.import_disk_box.set_visible(False)
        box.append(self.import_disk_box)

        free_gb_display = (
            self._host_free_gb
            if self._host_free_gb is not None
            else get_storage_usage()["free_gb"]
        )
        qcow_banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        qcow_banner.add_css_class("librevm-info-banner")
        qcow_title = Gtk.Label(label=_("Format: QCOW2 (Thin-provisioned copy-on-write disk)"))
        qcow_title.set_halign(Gtk.Align.START)
        qcow_title.add_css_class("esxi-metric-title")
        qcow_desc = Gtk.Label(
            label=_(
                "Disk space grows on demand up to the configured limit. "
                "Host free space: {} GB. You can expand this disk later when the VM is stopped."
            ).format(free_gb_display)
        )
        qcow_desc.set_halign(Gtk.Align.START)
        qcow_desc.set_wrap(True)
        qcow_banner.append(qcow_title)
        qcow_banner.append(qcow_desc)
        box.append(qcow_banner)

        return self._wrap_tab_page(box)

    def _build_identity_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)

        self.identity_note_label = Gtk.Label(
            label=_("Optional cloud-init unattended setup for Linux VMs. Leave password empty if not needed.")
        )
        self.identity_note_label.add_css_class("librevm-info-banner")
        self.identity_note_label.set_halign(Gtk.Align.FILL)
        self.identity_note_label.set_xalign(0.0)
        self.identity_note_label.set_wrap(True)
        box.append(self.identity_note_label)

        self.identity_fields_grid = Gtk.Grid()
        self.identity_fields_grid.set_row_spacing(12)
        self.identity_fields_grid.set_column_spacing(16)

        user_lbl = Gtk.Label(label=_("Username"))
        user_lbl.set_halign(Gtk.Align.START)
        self.username_entry = Gtk.Entry()
        self.username_entry.set_hexpand(True)
        self.username_entry.set_text("user")
        self.identity_fields_grid.attach(user_lbl, 0, 0, 1, 1)
        self.identity_fields_grid.attach(self.username_entry, 1, 0, 1, 1)

        host_lbl = Gtk.Label(label=_("Hostname"))
        host_lbl.set_halign(Gtk.Align.START)
        self.hostname_entry = Gtk.Entry()
        self.hostname_entry.set_hexpand(True)
        self.hostname_entry.set_text("librevm")
        self.identity_fields_grid.attach(host_lbl, 0, 1, 1, 1)
        self.identity_fields_grid.attach(self.hostname_entry, 1, 1, 1, 1)

        pw_lbl = Gtk.Label(label=_("Password (Optional)"))
        pw_lbl.set_halign(Gtk.Align.START)
        self.password_entry = Gtk.PasswordEntry()
        self.password_entry.set_hexpand(True)
        self.password_entry.props.placeholder_text = _("Leave empty for no password")
        self.password_entry.connect("changed", lambda _: self._validate())
        self.identity_fields_grid.attach(pw_lbl, 0, 2, 1, 1)
        self.identity_fields_grid.attach(self.password_entry, 1, 2, 1, 1)

        self.passwordless_sudo_check = Gtk.CheckButton(
            label=_("Enable passwordless sudo (disabled by default for security)")
        )
        self.passwordless_sudo_check.set_active(False)
        self.identity_fields_grid.attach(self.passwordless_sudo_check, 0, 3, 2, 1)

        box.append(self.identity_fields_grid)
        return self._wrap_tab_page(box)

    def _selected_os_category(self) -> Optional[str]:
        idx = int(self.os_type_dropdown.get_selected())
        if 0 <= idx < len(OS_TYPE_CATEGORIES):
            return OS_TYPE_CATEGORIES[idx][0]
        return None

    def _category_index(self, category: Optional[str]) -> int:
        for idx, (key, _label) in enumerate(OS_TYPE_CATEGORIES):
            if key == category:
                return idx
        return 0

    def _selected_profile_id(self) -> Optional[str]:
        idx = int(self.os_version_dropdown.get_selected())
        if 0 <= idx < len(self._version_option_ids):
            return self._version_option_ids[idx]
        return None

    def _selected_profile(self) -> Optional[OsProfileSpec]:
        return get_os_profile_by_id(self._selected_profile_id())

    def _effective_os_type(self) -> OsType:
        profile = self._selected_profile()
        if profile is not None:
            return profile.os_type
        cat = self._selected_os_category()
        if cat == "windows":
            return OsType.WINDOWS
        if cat == "macos":
            return OsType.OTHER
        return OsType.LINUX

    def _rebuild_version_options(
        self, category: Optional[str], preserve_profile_id: Optional[str] = None
    ) -> None:
        option_ids: List[Optional[str]] = [None]
        labels: List[str] = [_("Select")]
        for pid in OS_VERSIONS_BY_CATEGORY.get(category, OS_VERSIONS_BY_CATEGORY[None]):
            spec = get_os_profile_by_id(pid)
            if spec is not None:
                option_ids.append(pid)
                labels.append(_(spec.label))

        target_idx = (
            option_ids.index(preserve_profile_id)
            if (preserve_profile_id and preserve_profile_id in option_ids)
            else 0
        )

        prev_guard = self._updating_os_combos
        prev_prog = self._programmatic_update
        self._updating_os_combos = True
        self._programmatic_update = True
        try:
            if option_ids != self._version_option_ids:
                self._version_option_ids = option_ids
                self.os_version_dropdown.set_model(Gtk.StringList.new(labels))
            if int(self.os_version_dropdown.get_selected()) != target_idx:
                self.os_version_dropdown.set_selected(target_idx)
        finally:
            self._programmatic_update = prev_prog
            self._updating_os_combos = prev_guard

    def _set_os_selection_programmatically(
        self, category: Optional[str], profile_id: Optional[str]
    ) -> None:
        if self._updating_os_combos:
            return
        prev_prog = self._programmatic_update
        self._updating_os_combos = True
        self._programmatic_update = True
        try:
            if "os_type" not in self._user_modified:
                target_type_idx = self._category_index(category)
                if int(self.os_type_dropdown.get_selected()) != target_type_idx:
                    self.os_type_dropdown.set_selected(target_type_idx)
                self._rebuild_version_options(category, preserve_profile_id=None)

            active_cat = self._selected_os_category()
            if "os_version" not in self._user_modified:
                if profile_id and profile_id in self._version_option_ids:
                    target_ver_idx = self._version_option_ids.index(profile_id)
                    if int(self.os_version_dropdown.get_selected()) != target_ver_idx:
                        self.os_version_dropdown.set_selected(target_ver_idx)
                elif profile_id is None:
                    if int(self.os_version_dropdown.get_selected()) != 0:
                        self.os_version_dropdown.set_selected(0)
                elif active_cat is None:
                    self._rebuild_version_options(None, preserve_profile_id=profile_id)
        finally:
            self._programmatic_update = prev_prog
            self._updating_os_combos = False

    def _update_profile_note(self) -> None:
        profile = self._selected_profile()
        if profile is not None:
            self.profile_note_label.set_text(_(profile.description))
        elif self._selected_os_category() == "macos":
            self.profile_note_label.set_text(
                _("macOS guest profile (UEFI, 4 vCPU, 4 GB RAM, 64 GB disk)")
            )
        elif self._selected_os_category() == "windows":
            self.profile_note_label.set_text(
                _("Select a Windows version to apply recommended vCPU, RAM, and disk defaults.")
            )
        elif self._selected_os_category() == "linux":
            self.profile_note_label.set_text(
                _("Select a Linux distribution to apply recommended defaults.")
            )
        else:
            self.profile_note_label.set_text(
                _("Type a VM name (e.g. Debian, Ubuntu, Win11, macOS) or choose OS type and version.")
            )

    def _on_name_changed(self, _entry: Gtk.Entry) -> None:
        if not self._programmatic_update:
            self._user_modified.add("name")
        name_text = self.name_entry.get_text().strip()
        if not name_text:
            if "os_type" not in self._user_modified and "os_version" not in self._user_modified:
                self._set_os_selection_programmatically(None, None)
                self._update_profile_note()
                self._update_identity_sensitivity()
        else:
            cat, pid = detect_os_from_text(name_text)
            if cat is not None or pid is not None:
                self._set_os_selection_programmatically(cat, pid)
                if pid is not None and self._selected_profile_id() == pid:
                    spec = get_os_profile_by_id(pid)
                    if spec is not None:
                        self._apply_profile_defaults(spec, respect_user_overrides=True)
                self._update_profile_note()
                self._update_identity_sensitivity()
                self._update_ram_visuals()
        self._update_location_preview()
        self._validate()

    def _on_vcpu_changed(self, _adj: Gtk.Adjustment) -> None:
        if not self._programmatic_update:
            self._user_modified.add("vcpus")
        self._validate()

    def _on_ram_changed(self, _adj: Gtk.Adjustment) -> None:
        if not self._programmatic_update:
            self._user_modified.add("ram")
        self._update_ram_visuals()
        self._validate()

    def _on_firmware_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        if not self._programmatic_update:
            self._user_modified.add("firmware")
        self._validate()

    def _on_network_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        if not self._programmatic_update:
            self._user_modified.add("network")
        self._validate()

    def _update_location_preview(self) -> None:
        slug = _slugify_vm_name(self.name_entry.get_text())
        preview_path = get_default_vms_dir() / slug
        self.location_preview_label.set_text(str(preview_path))

    def _apply_profile_defaults(self, profile: OsProfileSpec, respect_user_overrides: bool) -> None:
        self._programmatic_update = True
        try:
            if not respect_user_overrides or "vcpus" not in self._user_modified:
                self.vcpu_adj.set_value(min(profile.default_vcpus, int(self.vcpu_adj.get_upper())))
            if not respect_user_overrides or "ram" not in self._user_modified:
                self.ram_adj.set_value(min(profile.default_ram_mb, int(self.ram_adj.get_upper())))
            if not respect_user_overrides or "disk" not in self._user_modified:
                self.disk_adj.set_value(profile.default_disk_gb)
                self.disk_summary_label.set_text(f"{profile.default_disk_gb} GB (qcow2)")
            if not respect_user_overrides or "firmware" not in self._user_modified:
                self.firmware_dropdown.set_selected(
                    0 if profile.default_firmware == FirmwareType.UEFI else 1
                )
            if not respect_user_overrides or "network" not in self._user_modified:
                self.network_dropdown.set_selected(
                    0 if profile.default_network == NetworkMode.USER_NAT else 1
                )
        finally:
            self._programmatic_update = False

    def _on_os_type_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        if self._updating_os_combos:
            return
        self._updating_os_combos = True
        try:
            if not self._programmatic_update:
                self._user_modified.add("os_type")
                self._user_modified.discard("os_version")
            cat = self._selected_os_category()
            current_pid = self._selected_profile_id()
            self._rebuild_version_options(cat, preserve_profile_id=current_pid)
            profile = self._selected_profile()
            if profile is not None:
                self._apply_profile_defaults(profile, respect_user_overrides=True)
            self._update_profile_note()
            self._update_identity_sensitivity()
            self._update_ram_visuals()
            self._validate()
        finally:
            self._updating_os_combos = False

    def _on_os_version_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        if self._updating_os_combos:
            return
        self._updating_os_combos = True
        try:
            if not self._programmatic_update:
                self._user_modified.add("os_version")
            pid = self._selected_profile_id()
            profile = get_os_profile_by_id(pid)
            if profile is not None:
                # If user picked a version while OS Type was still "Select", sync OS Type automatically
                if self._selected_os_category() is None and pid in _PROFILE_CATEGORY_MAP:
                    target_cat = _PROFILE_CATEGORY_MAP[pid]
                    prev_prog = self._programmatic_update
                    self._programmatic_update = True
                    try:
                        target_type_idx = self._category_index(target_cat)
                        if int(self.os_type_dropdown.get_selected()) != target_type_idx:
                            self.os_type_dropdown.set_selected(target_type_idx)
                        self._rebuild_version_options(target_cat, preserve_profile_id=pid)
                    finally:
                        self._programmatic_update = prev_prog
                self._apply_profile_defaults(profile, respect_user_overrides=self._programmatic_update)
            self._update_profile_note()
            self._update_identity_sensitivity()
            self._update_ram_visuals()
            self._validate()
        finally:
            self._updating_os_combos = False

    def _on_iso_changed(self, _entry: Gtk.Entry) -> None:
        iso_path = self.iso_entry.get_text().strip()
        self._apply_iso_auto_detection(iso_path)
        self._validate()

    def _apply_iso_auto_detection(self, iso_path: str) -> None:
        detected = detect_os_profile_from_iso(iso_path)
        if detected is None:
            self.iso_detect_label.set_visible(False)
            self.iso_detect_label.set_text("")
            return

        preserved_custom = bool(
            self._user_modified.intersection(
                {"os_type", "os_version", "vcpus", "ram", "disk", "firmware", "network"}
            )
        )

        if "os_type" not in self._user_modified and "os_version" not in self._user_modified:
            cat = _PROFILE_CATEGORY_MAP.get(detected.profile_id)
            self._set_os_selection_programmatically(cat, detected.profile_id)
            self._apply_profile_defaults(detected, respect_user_overrides=True)
            self._update_profile_note()
            self._update_identity_sensitivity()
            self._update_ram_visuals()

        if preserved_custom:
            self.iso_detect_label.set_text(
                _("Detected '{}' from ISO filename (your custom selections were preserved).").format(
                    _(detected.label)
                )
            )
        else:
            self.iso_detect_label.set_text(
                _("Detected '{}' from ISO filename and applied recommended defaults.").format(
                    _(detected.label)
                )
            )
        self.iso_detect_label.set_visible(True)

    def _update_identity_sensitivity(self) -> None:
        is_linux = self._effective_os_type() == OsType.LINUX
        self.identity_fields_grid.set_sensitive(is_linux)
        if is_linux:
            self.identity_note_label.set_text(
                _("Optional cloud-init unattended setup for Linux VMs. Leave password empty if not needed.")
            )
        else:
            self.identity_note_label.set_text(
                _("Cloud-init identity automation is only used for Linux VMs.")
            )

    def _update_ram_visuals(self) -> None:
        ram_mb = int(self.ram_adj.get_value())
        self.ram_summary_label.set_text(f"{ram_mb} MB ({ram_mb / 1024.0:.1f} GB)")
        frac, css_class, msg = _ram_safety_state(ram_mb, self._host_ram_mb)
        for cls in ("ram-safe", "ram-warning", "ram-critical"):
            self.ram_safety_bar.remove_css_class(cls)
        self.ram_safety_bar.add_css_class(css_class)
        self.ram_safety_bar.set_fraction(frac)
        self.ram_safety_label.set_text(msg)

    def _on_disk_changed(self, _adj: Gtk.Adjustment) -> None:
        if not self._programmatic_update:
            self._user_modified.add("disk")
        disk_gb = int(self.disk_adj.get_value())
        self.disk_summary_label.set_text(f"{disk_gb} GB (qcow2)")
        self._validate()

    def _on_disk_mode_toggled(self) -> None:
        importing = self.disk_mode_import_btn.get_active()
        self.new_disk_box.set_visible(not importing)
        self.import_disk_box.set_visible(importing)
        self._validate()

    def _on_import_disk_browse(self, _button: Gtk.Button) -> None:
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Select Disk Image to Import"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        disk_filter = Gtk.FileFilter.new()
        disk_filter.set_name(_("Virtual Disk Images (VDI, VMDK, VHDX, qcow2, raw)"))
        for pat in ("*.vdi", "*.vmdk", "*.vhdx", "*.qcow2", "*.raw", "*.img"):
            disk_filter.add_pattern(pat)
            disk_filter.add_pattern(pat.upper())
        filters.append(disk_filter)
        dialog.set_filters(filters)
        dialog.open(self, None, self._on_import_disk_selected)

    def _on_import_disk_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.open_finish(result)
            if file:
                path = file.get_path()
                if path:
                    self.import_disk_entry.set_text(path)
        except GLib.Error:
            pass

    def _on_iso_browse(self, _button: Gtk.Button) -> None:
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
                    self.iso_entry.set_text(path)
        except GLib.Error:
            pass

    def _collect_validation_issues(self) -> Tuple[List[str], List[str]]:
        errors: List[str] = []
        warnings: List[str] = []

        name = self.name_entry.get_text().strip()
        if not name:
            errors.append(_("Please enter a name for the VM"))

        iso_path = self.iso_entry.get_text().strip()
        if iso_path and not Path(iso_path).is_file():
            errors.append(_("ISO file does not exist: {}").format(iso_path))

        if hasattr(self, "disk_mode_import_btn") and self.disk_mode_import_btn.get_active():
            import_path = self.import_disk_entry.get_text().strip()
            if not import_path:
                errors.append(_("Please choose a source disk image to import"))
            elif not Path(import_path).is_file():
                errors.append(_("Source disk image does not exist: {}").format(import_path))

        profile = self._selected_profile()
        eff_os_type = self._effective_os_type()
        firmware = FirmwareType.UEFI if self.firmware_dropdown.get_selected() == 0 else FirmwareType.BIOS
        ram_mb = int(self.ram_adj.get_value())
        vcpus = int(self.vcpu_adj.get_value())
        disk_gb = int(self.disk_adj.get_value())
        host_info = self.parent_window.state.host_info

        if vcpus > self._host_cores:
            warnings.append(
                _("vCPU count ({}) exceeds host logical cores ({}).").format(vcpus, self._host_cores)
            )
        if self._host_ram_mb > 0 and ram_mb > int(self._host_ram_mb * 0.75):
            warnings.append(_("Warning: RAM allocation exceeds 75% of host memory"))

        if host_info is not None:
            if firmware == FirmwareType.UEFI and (
                not host_info.ovmf_code_paths or not host_info.ovmf_vars_paths
            ):
                warnings.append(
                    _("UEFI is selected, but OVMF/EDK2 firmware was not detected on this host.")
                )
            if (
                host_info.storage_free_gb is not None
                and disk_gb > host_info.storage_free_gb
            ):
                warnings.append(
                    _("Requested disk size ({} GB) exceeds available host storage ({:.1f} GB).").format(
                        disk_gb, host_info.storage_free_gb
                    )
                )
            if not (host_info.kvm_available and host_info.kvm_accessible):
                if sys.platform == "win32":
                    warnings.append(
                        _("WHPX hardware acceleration is unavailable; VM will run with slower TCG software emulation.")
                    )
                else:
                    warnings.append(
                        _("KVM hardware acceleration is unavailable; VM will run with slower TCG software emulation.")
                    )

        if profile is not None and profile.profile_id == "windows-11":
            warnings.append(
                _("Windows 11: TPM 2.0 and Secure Boot are not yet attached automatically by LibreVM.")
            )

        if eff_os_type != OsType.LINUX and self.password_entry.get_text():
            warnings.append(_("Cloud-init identity automation is only used for Linux VMs."))
        elif eff_os_type == OsType.LINUX and self.password_entry.get_text() and not _has_cloud_init_iso_tool():
            warnings.append(
                _("Cloud-init password was set, but 'xorriso' or 'genisoimage' was not found on this host.")
            )

        return errors, warnings

    def _validate(self) -> bool:
        errors, warnings = self._collect_validation_issues()
        self.validation_banner.set_issues(
            errors=errors,
            warnings=warnings,
            ok_text=_("Ready to create virtual machine"),
        )
        valid = len(errors) == 0
        self.create_btn.set_sensitive(valid)
        return valid

    def _on_create_clicked(self, _button: Gtk.Button) -> None:
        if not self._validate():
            return

        profile = self._selected_profile()
        os_type = self._effective_os_type()
        os_profile_id = profile.profile_id if profile is not None else self._selected_os_category()
        firmware = FirmwareType.UEFI if self.firmware_dropdown.get_selected() == 0 else FirmwareType.BIOS
        network_mode = NetworkMode.USER_NAT if self.network_dropdown.get_selected() == 0 else NetworkMode.ISOLATED

        self.create_btn.set_sensitive(False)
        self.create_btn.set_label(_("Creating..."))

        def on_done(vm_id: Optional[str]) -> None:
            if vm_id:
                self.close()
            else:
                self.create_btn.set_sensitive(True)
                self.create_btn.set_label(_("Create"))
                error = self.parent_window.state.get_last_error()
                msg = _("Failed to create VM: {}").format(error) if error else _("Failed to create VM")
                self.validation_banner.set_issues([msg], [], "")

        import_disk_arg = (
            self.import_disk_entry.get_text().strip() or None
            if hasattr(self, "disk_mode_import_btn") and self.disk_mode_import_btn.get_active()
            else None
        )

        self.parent_window.state.create_vm(
            name=self.name_entry.get_text().strip(),
            os_type=os_type,
            os_profile=os_profile_id,
            vcpus=int(self.vcpu_adj.get_value()),
            memory_mb=int(self.ram_adj.get_value()),
            disk_size_gb=int(self.disk_adj.get_value()),
            network_mode=network_mode,
            firmware=firmware,
            import_disk=import_disk_arg,
            iso_path=self.iso_entry.get_text().strip() or None,
            username=self.username_entry.get_text().strip() or "user",
            password=self.password_entry.get_text() if os_type == OsType.LINUX else "",
            hostname=self.hostname_entry.get_text().strip() or "librevm",
            passwordless_sudo=bool(self.passwordless_sudo_check.get_active()) if os_type == OsType.LINUX else False,
            callback=on_done,
        )


# ------------------------------------------------------------------
# Modal Window: Edit VM Hardware Settings
# ------------------------------------------------------------------

class EditVmDialog(Gtk.Window):
    """Modal window to edit stopped VM hardware settings (vCPU, RAM, Disk grow, ISO, Firmware)."""

    def __init__(self, parent: "LibreVMWindow", vm: VmConfig):
        super().__init__(transient_for=parent, modal=True)
        self.parent_window = parent
        self.vm = vm
        self._initial_iso = vm.iso_path or ""
        self._iso_ejected = False
        self.set_title(_("Edit VM Settings — {}").format(vm.name))
        self.set_default_size(600, 500)
        self.set_resizable(True)
        if parent.has_css_class("librevm-dark"):
            self.add_css_class("librevm-dark")

        host_info = parent.state.host_info
        self._host_cores = host_info.cpu_cores if (host_info and host_info.cpu_cores > 0) else 8
        self._host_ram_mb = (
            host_info.total_memory_mb
            if (host_info and host_info.total_memory_mb > 0)
            else 16384
        )
        self._is_editable = vm.status == VmStatus.STOPPED

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(root)

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.add_css_class("librevm-modal-header")
        icon = Gtk.Image.new_from_icon_name("preferences-system-symbolic")
        icon.set_pixel_size(24)
        header.append(icon)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        title_lbl = Gtk.Label(label=_("Edit Settings: {}").format(vm.name))
        title_lbl.add_css_class("librevm-modal-title")
        title_lbl.set_halign(Gtk.Align.START)
        sub_lbl = Gtk.Label(label=_("Modify vCPU, memory, firmware, ISO image, or expand virtual disk"))
        sub_lbl.add_css_class("librevm-modal-subtitle")
        sub_lbl.set_halign(Gtk.Align.START)
        title_box.append(title_lbl)
        title_box.append(sub_lbl)
        header.append(title_box)
        root.append(header)

        # Body
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_margin_top(16)
        body.set_margin_bottom(16)
        body.set_margin_start(20)
        body.set_margin_end(20)

        if not self._is_editable:
            self.running_warn_label = Gtk.Label(
                label=_("This virtual machine is currently running. Shut it down before changing hardware settings.")
            )
            self.running_warn_label.add_css_class("librevm-warn-banner")
            self.running_warn_label.set_halign(Gtk.Align.FILL)
            self.running_warn_label.set_xalign(0.0)
            self.running_warn_label.set_wrap(True)
            body.append(self.running_warn_label)
        else:
            self.running_warn_label = None

        self.form_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.form_box.set_sensitive(self._is_editable)

        # vCPU
        vcpu_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vcpu_lbl = Gtk.Label(label=_("vCPUs"))
        vcpu_lbl.add_css_class("esxi-metric-title")
        vcpu_lbl.set_halign(Gtk.Align.START)
        vcpu_lbl.set_hexpand(True)
        vcpu_head.append(vcpu_lbl)
        vcpu_limit = Gtk.Label(label=_("Host CPU limit: {} logical cores").format(self._host_cores))
        vcpu_limit.add_css_class("dim-label")
        vcpu_head.append(vcpu_limit)
        self.form_box.append(vcpu_head)

        vcpu_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        max_vcpus = max(self._host_cores, vm.vcpus, 16)
        self.vcpu_adj = Gtk.Adjustment(value=vm.vcpus, lower=1, upper=max_vcpus, step_increment=1, page_increment=2)
        self.vcpu_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.vcpu_adj)
        self.vcpu_scale.set_digits(0)
        self.vcpu_scale.set_draw_value(False)
        self.vcpu_scale.set_hexpand(True)
        self.vcpu_spin = Gtk.SpinButton(adjustment=self.vcpu_adj, climb_rate=1, digits=0)
        self.vcpu_spin.set_size_request(90, -1)
        vcpu_row.append(self.vcpu_scale)
        vcpu_row.append(self.vcpu_spin)
        self.form_box.append(vcpu_row)
        self.vcpu_adj.connect("value-changed", lambda _: self._validate())

        # Memory
        ram_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ram_lbl = Gtk.Label(label=_("Memory (RAM)"))
        ram_lbl.add_css_class("esxi-metric-title")
        ram_lbl.set_halign(Gtk.Align.START)
        ram_lbl.set_hexpand(True)
        ram_head.append(ram_lbl)
        self.ram_summary_label = Gtk.Label(label=f"{vm.memory_mb} MB")
        self.ram_summary_label.add_css_class("esxi-metric-value")
        self.ram_summary_label.add_css_class("monospace")
        ram_head.append(self.ram_summary_label)
        self.form_box.append(ram_head)

        ram_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        max_ram_mb = max(self._host_ram_mb, vm.memory_mb, 8192)
        self.ram_adj = Gtk.Adjustment(
            value=vm.memory_mb, lower=256, upper=max_ram_mb, step_increment=256, page_increment=1024
        )
        self.ram_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.ram_adj)
        self.ram_scale.set_digits(0)
        self.ram_scale.set_draw_value(False)
        self.ram_scale.set_hexpand(True)
        self.ram_spin = Gtk.SpinButton(adjustment=self.ram_adj, climb_rate=256, digits=0)
        self.ram_spin.set_size_request(110, -1)
        ram_row.append(self.ram_scale)
        ram_row.append(self.ram_spin)
        self.form_box.append(ram_row)

        self.ram_safety_bar = Gtk.ProgressBar()
        self.ram_safety_bar.add_css_class("esxi-progress")
        self.form_box.append(self.ram_safety_bar)

        self.ram_safety_label = Gtk.Label(label="")
        self.ram_safety_label.set_halign(Gtk.Align.START)
        self.form_box.append(self.ram_safety_label)
        self.ram_adj.connect("value-changed", lambda _: (self._update_ram_visuals(), self._validate()))

        # Disk Size (Grow-Only)
        disk_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        disk_lbl = Gtk.Label(label=_("Disk Size (GB)"))
        disk_lbl.add_css_class("esxi-metric-title")
        disk_lbl.set_halign(Gtk.Align.START)
        disk_lbl.set_hexpand(True)
        disk_head.append(disk_lbl)
        disk_hint = Gtk.Label(
            label=_("Current: {} GB (expand only; shrinking disabled)").format(vm.disk_size_gb)
        )
        disk_hint.add_css_class("dim-label")
        disk_head.append(disk_hint)
        self.form_box.append(disk_head)

        disk_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        max_disk_gb = max(2048, vm.disk_size_gb + 512)
        self.disk_adj = Gtk.Adjustment(
            value=vm.disk_size_gb,
            lower=vm.disk_size_gb,
            upper=max_disk_gb,
            step_increment=1,
            page_increment=10,
        )
        self.disk_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.disk_adj)
        self.disk_scale.set_digits(0)
        self.disk_scale.set_draw_value(False)
        self.disk_scale.set_hexpand(True)
        self.disk_spin = Gtk.SpinButton(adjustment=self.disk_adj, climb_rate=5, digits=0)
        self.disk_spin.set_size_request(100, -1)
        disk_row.append(self.disk_scale)
        disk_row.append(self.disk_spin)
        self.form_box.append(disk_row)
        self.disk_adj.connect("value-changed", lambda _: self._validate())

        # Firmware
        fw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        fw_lbl = Gtk.Label(label=_("Firmware"))
        fw_lbl.add_css_class("esxi-metric-title")
        fw_lbl.set_halign(Gtk.Align.START)
        fw_lbl.set_size_request(110, -1)
        self.firmware_dropdown = Gtk.DropDown.new_from_strings([_("UEFI"), _("BIOS")])
        self.firmware_dropdown.set_selected(0 if vm.firmware == FirmwareType.UEFI else 1)
        self.firmware_dropdown.set_hexpand(True)
        self.firmware_dropdown.connect("notify::selected", lambda *_: self._validate())
        fw_row.append(fw_lbl)
        fw_row.append(self.firmware_dropdown)
        self.form_box.append(fw_row)

        # ISO Attach / Change / Eject
        iso_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        iso_lbl = Gtk.Label(label=_("ISO Image"))
        iso_lbl.add_css_class("esxi-metric-title")
        iso_lbl.set_halign(Gtk.Align.START)
        iso_lbl.set_size_request(110, -1)
        iso_row.append(iso_lbl)

        self.iso_entry = Gtk.Entry()
        self.iso_entry.set_hexpand(True)
        self.iso_entry.set_text(self._initial_iso)
        self.iso_entry.set_placeholder_text(_("No ISO attached"))
        self.iso_entry.connect("changed", self._on_iso_text_changed)
        iso_row.append(self.iso_entry)

        browse_btn = Gtk.Button(label=_("Browse"))
        browse_btn.add_css_class("esxi-toolbar-btn")
        browse_btn.connect("clicked", self._on_iso_browse)
        iso_row.append(browse_btn)

        self.eject_iso_btn = Gtk.Button(label=_("Eject ISO"))
        self.eject_iso_btn.add_css_class("esxi-toolbar-btn")
        self.eject_iso_btn.connect("clicked", self._on_eject_iso)
        iso_row.append(self.eject_iso_btn)
        self.form_box.append(iso_row)

        # Boot Order (Up / Down)
        boot_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        boot_lbl = Gtk.Label(label=_("Boot Order"))
        boot_lbl.add_css_class("esxi-metric-title")
        boot_lbl.set_halign(Gtk.Align.START)
        boot_section.append(boot_lbl)

        self._boot_order: List[str] = list(vm.boot_order) if vm.boot_order else ["cdrom", "disk"]
        for dev in ("cdrom", "disk", "network"):
            if dev not in self._boot_order:
                self._boot_order.append(dev)

        boot_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.boot_order_list = Gtk.ListBox()
        self.boot_order_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.boot_order_list.add_css_class("boxed-list")
        self.boot_order_list.set_hexpand(True)
        boot_row.append(self.boot_order_list)

        boot_btns = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        boot_btns.set_valign(Gtk.Align.CENTER)
        self.boot_up_btn = Gtk.Button(label=_("Move Up"))
        self.boot_up_btn.add_css_class("esxi-toolbar-btn")
        self.boot_up_btn.connect("clicked", lambda _: self._move_boot_device(-1))
        boot_btns.append(self.boot_up_btn)

        self.boot_down_btn = Gtk.Button(label=_("Move Down"))
        self.boot_down_btn.add_css_class("esxi-toolbar-btn")
        self.boot_down_btn.connect("clicked", lambda _: self._move_boot_device(1))
        boot_btns.append(self.boot_down_btn)
        boot_row.append(boot_btns)
        boot_section.append(boot_row)
        self.form_box.append(boot_section)
        self._rebuild_boot_order_list(0)

        # Network Adapter (NIC Model + MAC)
        nic_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        nic_lbl = Gtk.Label(label=_("NIC Model"))
        nic_lbl.add_css_class("esxi-metric-title")
        nic_lbl.set_halign(Gtk.Align.START)
        nic_lbl.set_size_request(110, -1)
        self._nic_models = [NicModel.VIRTIO_NET, NicModel.E1000E, NicModel.RTL8139]
        self.nic_model_dropdown = Gtk.DropDown.new_from_strings(
            ["virtio-net-pci", "e1000e", "rtl8139"]
        )
        nic_idx = self._nic_models.index(vm.nic_model) if vm.nic_model in self._nic_models else 0
        self.nic_model_dropdown.set_selected(nic_idx)
        self.nic_model_dropdown.set_hexpand(True)
        nic_row.append(nic_lbl)
        nic_row.append(self.nic_model_dropdown)
        self.form_box.append(nic_row)

        mac_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mac_lbl = Gtk.Label(label=_("MAC Address"))
        mac_lbl.add_css_class("esxi-metric-title")
        mac_lbl.set_halign(Gtk.Align.START)
        mac_lbl.set_size_request(110, -1)
        mac_row.append(mac_lbl)

        self.mac_entry = Gtk.Entry()
        self.mac_entry.set_hexpand(True)
        self.mac_entry.set_text(vm.mac_address or "")
        self.mac_entry.set_placeholder_text(_("Automatic (e.g. 52:54:00:xx:xx:xx)"))
        self.mac_entry.connect("changed", lambda _: self._validate())
        mac_row.append(self.mac_entry)

        self.mac_generate_btn = Gtk.Button(label=_("Generate"))
        self.mac_generate_btn.add_css_class("esxi-toolbar-btn")
        self.mac_generate_btn.connect("clicked", lambda _: self.mac_entry.set_text(generate_random_mac()))
        mac_row.append(self.mac_generate_btn)
        self.form_box.append(mac_row)

        body.append(self.form_box)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.add_css_class("librevm-modal-body")
        scrolled.set_child(body)
        root.append(scrolled)

        # Live Multi-Issue Validation Strip
        self.validation_banner = ValidationBanner()
        self.status_label = self.validation_banner.summary_label
        root.append(self.validation_banner)

        # Footer
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.add_css_class("librevm-modal-footer")

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)

        self.cancel_btn = Gtk.Button(label=_("Cancel"))
        self.cancel_btn.add_css_class("esxi-toolbar-btn")
        self.cancel_btn.connect("clicked", lambda _: self.close())
        footer.append(self.cancel_btn)

        self.save_btn = Gtk.Button(label=_("Save Changes"))
        self.save_btn.add_css_class("esxi-primary-btn")
        self.save_btn.set_sensitive(self._is_editable)
        self.save_btn.connect("clicked", self._on_save_clicked)
        footer.append(self.save_btn)
        root.append(footer)

        self._update_ram_visuals()
        self._update_eject_sensitivity()
        self._validate()

    def _update_ram_visuals(self) -> None:
        ram_mb = int(self.ram_adj.get_value())
        self.ram_summary_label.set_text(f"{ram_mb} MB ({ram_mb / 1024.0:.1f} GB)")
        frac, css_class, msg = _ram_safety_state(ram_mb, self._host_ram_mb)
        for cls in ("ram-safe", "ram-warning", "ram-critical"):
            self.ram_safety_bar.remove_css_class(cls)
        self.ram_safety_bar.add_css_class(css_class)
        self.ram_safety_bar.set_fraction(frac)
        self.ram_safety_label.set_text(msg)

    def _update_eject_sensitivity(self) -> None:
        has_iso = bool(self.iso_entry.get_text().strip())
        self.eject_iso_btn.set_sensitive(self._is_editable and has_iso)

    def _on_iso_text_changed(self, _entry: Gtk.Entry) -> None:
        if self.iso_entry.get_text().strip():
            self._iso_ejected = False
        self._update_eject_sensitivity()
        self._validate()

    def _boot_device_label(self, dev: str) -> str:
        mapping = {
            "cdrom": _("CD-ROM / ISO"),
            "disk": _("Hard Disk (virtio-blk)"),
            "network": _("Network (PXE)"),
        }
        return mapping.get(dev, dev)

    def _rebuild_boot_order_list(self, select_idx: int = 0) -> None:
        for child in list(self.boot_order_list):
            self.boot_order_list.remove(child)
        for idx, dev in enumerate(self._boot_order):
            row = Gtk.ListBoxRow()
            row.boot_device = dev
            lbl = Gtk.Label(label=f"{idx + 1}. {self._boot_device_label(dev)}")
            lbl.set_halign(Gtk.Align.START)
            lbl.set_margin_top(4)
            lbl.set_margin_bottom(4)
            lbl.set_margin_start(8)
            lbl.set_margin_end(8)
            row.set_child(lbl)
            self.boot_order_list.append(row)
        target = self.boot_order_list.get_row_at_index(
            max(0, min(select_idx, len(self._boot_order) - 1))
        )
        if target is not None:
            self.boot_order_list.select_row(target)

    def _move_boot_device(self, delta: int) -> None:
        row = self.boot_order_list.get_selected_row()
        if row is None:
            return
        idx = row.get_index()
        new_idx = idx + delta
        if not (0 <= new_idx < len(self._boot_order)):
            return
        self._boot_order[idx], self._boot_order[new_idx] = (
            self._boot_order[new_idx],
            self._boot_order[idx],
        )
        self._rebuild_boot_order_list(new_idx)
        self._validate()

    def _on_eject_iso(self, _button: Gtk.Button) -> None:
        self._iso_ejected = True
        self.iso_entry.set_text("")
        self._update_eject_sensitivity()
        self._validate()

    def _collect_validation_issues(self) -> Tuple[List[str], List[str]]:
        errors: List[str] = []
        warnings: List[str] = []

        if not self._is_editable:
            errors.append(
                _("This virtual machine is currently running. Shut it down before changing hardware settings.")
            )

        new_vcpus = int(self.vcpu_adj.get_value())
        new_ram = int(self.ram_adj.get_value())
        new_disk = int(self.disk_adj.get_value())
        new_fw = FirmwareType.UEFI if self.firmware_dropdown.get_selected() == 0 else FirmwareType.BIOS
        new_iso = self.iso_entry.get_text().strip()
        host_info = self.parent_window.state.host_info

        if new_disk < self.vm.disk_size_gb:
            errors.append(
                _("Disk shrinking is not allowed ({} GB -> {} GB).").format(self.vm.disk_size_gb, new_disk)
            )

        if new_iso and not Path(new_iso).is_file():
            if new_iso != self._initial_iso:
                errors.append(_("ISO file does not exist: {}").format(new_iso))
            else:
                warnings.append(
                    _("Attached ISO file no longer exists on disk; eject or replace it before starting.")
                )

        mac_raw = self.mac_entry.get_text().strip()
        if mac_raw and validate_mac_address(mac_raw) is None:
            errors.append(
                _("Invalid MAC address '{}'. Use unicast format 52:54:00:xx:xx:xx.").format(mac_raw)
            )

        if new_vcpus > self._host_cores:
            warnings.append(
                _("vCPU count ({}) exceeds host logical cores ({}).").format(new_vcpus, self._host_cores)
            )
        if self._host_ram_mb > 0 and new_ram > int(self._host_ram_mb * 0.75):
            warnings.append(_("Warning: RAM allocation exceeds 75% of host memory"))

        if host_info is not None:
            if new_fw == FirmwareType.UEFI and (
                not host_info.ovmf_code_paths or not host_info.ovmf_vars_paths
            ):
                warnings.append(
                    _("UEFI is selected, but OVMF/EDK2 firmware was not detected on this host.")
                )
            additional_gb = max(0, new_disk - self.vm.disk_size_gb)
            if (
                host_info.storage_free_gb is not None
                and additional_gb > 0
                and additional_gb > host_info.storage_free_gb
            ):
                warnings.append(
                    _("Requested disk expansion (+{} GB) exceeds available host storage ({:.1f} GB).").format(
                        additional_gb, host_info.storage_free_gb
                    )
                )
            if not (host_info.kvm_available and host_info.kvm_accessible):
                if sys.platform == "win32":
                    warnings.append(
                        _("WHPX hardware acceleration is unavailable; VM will run with slower TCG software emulation.")
                    )
                else:
                    warnings.append(
                        _("KVM hardware acceleration is unavailable; VM will run with slower TCG software emulation.")
                    )

        if self.vm.os_profile == "windows-11":
            warnings.append(
                _("Windows 11: TPM 2.0 and Secure Boot are not yet attached automatically by LibreVM.")
            )

        return errors, warnings

    def _validate(self) -> bool:
        errors, warnings = self._collect_validation_issues()
        self.validation_banner.set_issues(
            errors=errors,
            warnings=warnings,
            ok_text=_("Ready to save changes"),
        )
        valid = len(errors) == 0 and self._is_editable
        self.save_btn.set_sensitive(valid)
        return valid

    def _on_disk_mode_toggled(self) -> None:
        importing = self.disk_mode_import_btn.get_active()
        self.new_disk_box.set_visible(not importing)
        self.import_disk_box.set_visible(importing)
        self._validate()

    def _on_import_disk_browse(self, _button: Gtk.Button) -> None:
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Select Disk Image to Import"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        disk_filter = Gtk.FileFilter.new()
        disk_filter.set_name(_("Virtual Disk Images (VDI, VMDK, VHDX, qcow2, raw)"))
        for pat in ("*.vdi", "*.vmdk", "*.vhdx", "*.qcow2", "*.raw", "*.img"):
            disk_filter.add_pattern(pat)
            disk_filter.add_pattern(pat.upper())
        filters.append(disk_filter)
        dialog.set_filters(filters)
        dialog.open(self, None, self._on_import_disk_selected)

    def _on_import_disk_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.open_finish(result)
            if file:
                path = file.get_path()
                if path:
                    self.import_disk_entry.set_text(path)
        except GLib.Error:
            pass

    def _on_iso_browse(self, _button: Gtk.Button) -> None:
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
                    self._iso_ejected = False
                    self.iso_entry.set_text(path)
        except GLib.Error:
            pass

    def _on_save_clicked(self, _button: Gtk.Button) -> None:
        if not self._is_editable:
            return

        new_iso = self.iso_entry.get_text().strip()
        if new_iso and not Path(new_iso).is_file():
            self.status_label.set_text(_("ISO file does not exist: {}").format(new_iso))
            self.status_label.add_css_class("error")
            return

        new_vcpus = int(self.vcpu_adj.get_value())
        new_ram = int(self.ram_adj.get_value())
        new_disk = int(self.disk_adj.get_value())
        new_fw = FirmwareType.UEFI if self.firmware_dropdown.get_selected() == 0 else FirmwareType.BIOS
        new_nic = self._nic_models[int(self.nic_model_dropdown.get_selected())]
        new_mac_raw = self.mac_entry.get_text().strip()
        if new_mac_raw and validate_mac_address(new_mac_raw) is None:
            self._validate()
            return

        eject_iso = False
        iso_arg: Optional[str] = None
        if not new_iso and (self._initial_iso or self._iso_ejected):
            eject_iso = True
        elif new_iso and new_iso != self._initial_iso:
            iso_arg = new_iso

        mac_arg: Optional[str] = None
        if new_mac_raw != (self.vm.mac_address or ""):
            mac_arg = new_mac_raw

        self.save_btn.set_sensitive(False)
        self.save_btn.set_label(_("Saving..."))
        self.status_label.remove_css_class("error")
        self.status_label.set_text(_("Applying hardware settings..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            if success:
                self.parent_window._update_ui()
                if (
                    self.parent_window._current_detail_vm_id == self.vm.id
                    and self.parent_window.content_stack.get_visible_child_name() == "detail"
                ):
                    self.parent_window._refresh_vm_detail(self.vm.id)
                self.close()
            else:
                self.save_btn.set_sensitive(True)
                self.save_btn.set_label(_("Save Changes"))
                msg = _("Failed to update VM: {}").format(error) if error else _("Failed to update VM")
                self.validation_banner.set_issues([msg], [], "")

        self.parent_window.state.update_vm(
            vm_id=self.vm.id,
            vcpus=new_vcpus,
            memory_mb=new_ram,
            disk_size_gb=new_disk,
            firmware=new_fw,
            boot_order=list(self._boot_order),
            nic_model=new_nic,
            mac_address=mac_arg,
            iso_path=iso_arg,
            eject_iso=eject_iso,
            callback=on_done,
        )


# ------------------------------------------------------------------
# Modal Window: Interactive Network & Port Forwarding Editor
# ------------------------------------------------------------------

class NetworkEditDialog(Gtk.Window):
    """Modal editor for VM network mode, NIC model, MAC address, and NAT port forwarding."""

    def __init__(self, parent: "LibreVMWindow", vm: VmConfig):
        super().__init__(transient_for=parent, modal=True)
        self.parent_window = parent
        self.vm = vm
        self._is_editable = vm.status == VmStatus.STOPPED
        self._rules: List[PortForwardRule] = [
            PortForwardRule.from_dict(r.to_dict()) for r in vm.port_forwards
        ]
        self._nic_models = [NicModel.VIRTIO_NET, NicModel.E1000E, NicModel.RTL8139]

        self.set_title(_("Network & Port Forwarding — {}").format(vm.name))
        self.set_default_size(680, 560)
        self.set_resizable(True)
        if parent.has_css_class("librevm-dark"):
            self.add_css_class("librevm-dark")

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(root)

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.add_css_class("librevm-modal-header")
        icon = Gtk.Image.new_from_icon_name("network-wired-symbolic")
        icon.set_pixel_size(24)
        header.append(icon)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        title_lbl = Gtk.Label(label=_("Network Settings: {}").format(vm.name))
        title_lbl.add_css_class("librevm-modal-title")
        title_lbl.set_halign(Gtk.Align.START)
        sub_lbl = Gtk.Label(
            label=_("Configure network mode, NIC model, MAC address, and User NAT port forwarding")
        )
        sub_lbl.add_css_class("librevm-modal-subtitle")
        sub_lbl.set_halign(Gtk.Align.START)
        title_box.append(title_lbl)
        title_box.append(sub_lbl)
        header.append(title_box)
        root.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(14)
        body.set_margin_bottom(14)
        body.set_margin_start(18)
        body.set_margin_end(18)

        self.form_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.form_box.set_sensitive(self._is_editable)

        # Mode + NIC + MAC grid
        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(12)

        mode_lbl = Gtk.Label(label=_("Network Mode"))
        mode_lbl.set_halign(Gtk.Align.START)
        self.mode_dropdown = Gtk.DropDown.new_from_strings(
            [_("User NAT (Internet access)"), _("Isolated (No network)")]
        )
        self.mode_dropdown.set_selected(0 if vm.network_mode == NetworkMode.USER_NAT else 1)
        self.mode_dropdown.set_hexpand(True)
        self.mode_dropdown.connect("notify::selected", lambda *_: self._on_mode_changed())
        grid.attach(mode_lbl, 0, 0, 1, 1)
        grid.attach(self.mode_dropdown, 1, 0, 1, 1)

        nic_lbl = Gtk.Label(label=_("NIC Model"))
        nic_lbl.set_halign(Gtk.Align.START)
        self.nic_dropdown = Gtk.DropDown.new_from_strings(
            ["virtio-net-pci", "e1000e", "rtl8139"]
        )
        nic_idx = self._nic_models.index(vm.nic_model) if vm.nic_model in self._nic_models else 0
        self.nic_dropdown.set_selected(nic_idx)
        self.nic_dropdown.set_hexpand(True)
        grid.attach(nic_lbl, 0, 1, 1, 1)
        grid.attach(self.nic_dropdown, 1, 1, 1, 1)

        mac_lbl = Gtk.Label(label=_("MAC Address"))
        mac_lbl.set_halign(Gtk.Align.START)
        mac_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        mac_box.set_hexpand(True)
        self.mac_entry = Gtk.Entry()
        self.mac_entry.set_hexpand(True)
        self.mac_entry.set_text(vm.mac_address or "")
        self.mac_entry.set_placeholder_text(_("Automatic (e.g. 52:54:00:xx:xx:xx)"))
        self.mac_entry.connect("changed", lambda _: self._validate())
        mac_box.append(self.mac_entry)

        gen_btn = Gtk.Button(label=_("Generate"))
        gen_btn.add_css_class("esxi-toolbar-btn")
        gen_btn.connect("clicked", lambda _: self.mac_entry.set_text(generate_random_mac()))
        mac_box.append(gen_btn)
        grid.attach(mac_lbl, 0, 2, 1, 1)
        grid.attach(mac_box, 1, 2, 1, 1)
        self.form_box.append(grid)

        # Port Forwarding Section
        self.pf_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pf_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pf_title = Gtk.Label(label=_("NAT Port Forwarding Rules"))
        pf_title.add_css_class("esxi-metric-title")
        pf_title.set_halign(Gtk.Align.START)
        pf_title.set_hexpand(True)
        pf_head.append(pf_title)

        # Quick templates
        for preset_label, rule_name, proto, hport, gport in (
            (_("+ SSH (2222→22)"), "ssh", "tcp", 2222, 22),
            (_("+ HTTP (8080→80)"), "http", "tcp", 8080, 80),
            (_("+ RDP (13389→3389)"), "rdp", "tcp", 13389, 3389),
        ):
            pbtn = Gtk.Button(label=preset_label)
            pbtn.add_css_class("esxi-row-btn")
            pbtn.connect(
                "clicked",
                lambda _b, n=rule_name, pr=proto, hp=hport, gp=gport: self._add_preset_rule(
                    n, pr, hp, gp
                ),
            )
            pf_head.append(pbtn)
        self.pf_section.append(pf_head)

        self.pf_isolated_note = Gtk.Label(
            label=_("Port forwarding is only available in User NAT mode.")
        )
        self.pf_isolated_note.add_css_class("librevm-info-banner")
        self.pf_isolated_note.set_halign(Gtk.Align.FILL)
        self.pf_isolated_note.set_xalign(0.0)
        self.pf_section.append(self.pf_isolated_note)

        # Add custom rule row
        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.pf_name_entry = Gtk.Entry()
        self.pf_name_entry.set_placeholder_text(_("Name (e.g. ssh)"))
        self.pf_name_entry.set_size_request(110, -1)
        add_row.append(self.pf_name_entry)

        self.pf_proto_dropdown = Gtk.DropDown.new_from_strings(["tcp", "udp"])
        self.pf_proto_dropdown.set_selected(0)
        add_row.append(self.pf_proto_dropdown)

        self.pf_host_ip_entry = Gtk.Entry()
        self.pf_host_ip_entry.set_text("127.0.0.1")
        self.pf_host_ip_entry.set_size_request(110, -1)
        self.pf_host_ip_entry.connect("changed", lambda _: self._validate())
        add_row.append(self.pf_host_ip_entry)

        self.pf_host_port_spin = Gtk.SpinButton.new_with_range(1, 65535, 1)
        self.pf_host_port_spin.set_value(2222)
        self.pf_host_port_spin.set_tooltip_text(_("Host Port"))
        add_row.append(self.pf_host_port_spin)

        arrow_lbl = Gtk.Label(label="→")
        add_row.append(arrow_lbl)

        self.pf_guest_port_spin = Gtk.SpinButton.new_with_range(1, 65535, 1)
        self.pf_guest_port_spin.set_value(22)
        self.pf_guest_port_spin.set_tooltip_text(_("Guest Port"))
        add_row.append(self.pf_guest_port_spin)

        self.pf_add_btn = Gtk.Button(label=_("Add Rule"))
        self.pf_add_btn.add_css_class("esxi-toolbar-btn")
        self.pf_add_btn.connect("clicked", self._on_add_rule)
        add_row.append(self.pf_add_btn)
        self.pf_section.append(add_row)

        self.pf_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.pf_section.append(self.pf_list_box)
        self.form_box.append(self.pf_section)

        body.append(self.form_box)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.add_css_class("librevm-modal-body")
        scrolled.set_child(body)
        root.append(scrolled)

        self.validation_banner = ValidationBanner()
        root.append(self.validation_banner)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.add_css_class("librevm-modal-footer")
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)

        self.cancel_btn = Gtk.Button(label=_("Cancel"))
        self.cancel_btn.add_css_class("esxi-toolbar-btn")
        self.cancel_btn.connect("clicked", lambda _: self.close())
        footer.append(self.cancel_btn)

        self.save_btn = Gtk.Button(label=_("Save Network Settings"))
        self.save_btn.add_css_class("esxi-primary-btn")
        self.save_btn.connect("clicked", self._on_save_clicked)
        footer.append(self.save_btn)
        root.append(footer)

        self._rebuild_rules_list()
        self._on_mode_changed()

    def _selected_mode(self) -> NetworkMode:
        return NetworkMode.USER_NAT if self.mode_dropdown.get_selected() == 0 else NetworkMode.ISOLATED

    def _on_mode_changed(self) -> None:
        is_nat = self._selected_mode() == NetworkMode.USER_NAT
        self.pf_isolated_note.set_visible(not is_nat)
        self.pf_name_entry.set_sensitive(is_nat)
        self.pf_proto_dropdown.set_sensitive(is_nat)
        self.pf_host_ip_entry.set_sensitive(is_nat)
        self.pf_host_port_spin.set_sensitive(is_nat)
        self.pf_guest_port_spin.set_sensitive(is_nat)
        self.pf_add_btn.set_sensitive(is_nat)
        self.pf_list_box.set_sensitive(is_nat)
        self._validate()

    def _add_preset_rule(self, name: str, proto: str, host_port: int, guest_port: int) -> None:
        if self._selected_mode() != NetworkMode.USER_NAT:
            return
        candidate = PortForwardRule(
            name=name,
            protocol=proto,
            host_ip="127.0.0.1",
            host_port=host_port,
            guest_port=guest_port,
        )
        if any(r.name == candidate.name for r in self._rules):
            return
        self._rules.append(candidate)
        self._rebuild_rules_list()
        self._validate()

    def _on_add_rule(self, _btn: Gtk.Button) -> None:
        proto = "tcp" if self.pf_proto_dropdown.get_selected() == 0 else "udp"
        rule = PortForwardRule(
            name=self.pf_name_entry.get_text().strip(),
            protocol=proto,
            host_ip=self.pf_host_ip_entry.get_text().strip() or "127.0.0.1",
            host_port=int(self.pf_host_port_spin.get_value()),
            guest_port=int(self.pf_guest_port_spin.get_value()),
        )
        err = validate_port_forward_rule(rule)
        if err:
            self.validation_banner.set_issues([_(err)], [], "")
            return
        self._rules.append(rule)
        self.pf_name_entry.set_text("")
        self._rebuild_rules_list()
        self._validate()

    def _on_remove_rule(self, idx: int) -> None:
        if 0 <= idx < len(self._rules):
            self._rules.pop(idx)
            self._rebuild_rules_list()
            self._validate()

    def _rebuild_rules_list(self) -> None:
        for child in list(self.pf_list_box):
            self.pf_list_box.remove(child)
        if not self._rules:
            empty = Gtk.Label(label=_("No port forwarding rules configured."))
            empty.add_css_class("dim-label")
            empty.set_halign(Gtk.Align.START)
            self.pf_list_box.append(empty)
            return
        for idx, rule in enumerate(self._rules):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("esxi-table-row")
            lbl = Gtk.Label(
                label=f"{rule.name}  ({rule.protocol.upper()})  {rule.host_ip}:{rule.host_port} → :{rule.guest_port}"
            )
            lbl.add_css_class("monospace")
            lbl.set_halign(Gtk.Align.START)
            lbl.set_hexpand(True)
            row.append(lbl)

            del_btn = Gtk.Button(label=_("Remove"))
            del_btn.add_css_class("esxi-row-btn")
            del_btn.connect("clicked", lambda _b, i=idx: self._on_remove_rule(i))
            row.append(del_btn)
            self.pf_list_box.append(row)

    def _collect_validation_issues(self) -> Tuple[List[str], List[str]]:
        errors: List[str] = []
        warnings: List[str] = []

        if not self._is_editable:
            errors.append(
                _("Shut down the VM before changing NIC model, MAC, or port forwarding. Use the Cable Connected toggle on the Networking page for live link changes.")
            )

        mac_raw = self.mac_entry.get_text().strip()
        if mac_raw and validate_mac_address(mac_raw) is None:
            errors.append(
                _("Invalid MAC address '{}'. Use unicast format 52:54:00:xx:xx:xx.").format(mac_raw)
            )

        mode = self._selected_mode()
        if mode == NetworkMode.USER_NAT:
            seen_names: Set[str] = set()
            seen_bindings: List[Tuple[str, str, int]] = []
            has_wildcard = self.pf_host_ip_entry.get_text().strip() == "0.0.0.0"
            for r in self._rules:
                err = validate_port_forward_rule(r)
                if err:
                    errors.append(err)
                if r.name in seen_names:
                    errors.append(_("Duplicate port forwarding rule name: '{}'").format(r.name))
                seen_names.add(r.name)
                for p, ip, port in seen_bindings:
                    if p == r.protocol and port == r.host_port and (ip == r.host_ip or ip == "0.0.0.0" or r.host_ip == "0.0.0.0"):
                        errors.append(
                            _("Conflicting port forwarding binding on {} {}:{}").format(
                                r.protocol.upper(), r.host_ip, r.host_port
                            )
                        )
                seen_bindings.append((r.protocol, r.host_ip, r.host_port))
                if r.host_ip == "0.0.0.0":
                    has_wildcard = True
            if has_wildcard:
                warnings.append(
                    _("Security warning: Binding port forwarding to 0.0.0.0 exposes the guest port to your local network; prefer 127.0.0.1.")
                )
        elif self._rules:
            warnings.append(
                _("Existing port forwarding rules will be cleared when saving in Isolated mode.")
            )

        return errors, warnings

    def _validate(self) -> bool:
        errors, warnings = self._collect_validation_issues()
        self.validation_banner.set_issues(
            errors=errors,
            warnings=warnings,
            ok_text=_("Ready to save network settings"),
        )
        valid = len(errors) == 0 and self._is_editable
        self.save_btn.set_sensitive(valid)
        return valid

    def _on_save_clicked(self, _btn: Gtk.Button) -> None:
        if not self._validate():
            return
        mode = self._selected_mode()
        nic = self._nic_models[int(self.nic_dropdown.get_selected())]
        mac_raw = self.mac_entry.get_text().strip()
        rules_to_save = list(self._rules) if mode == NetworkMode.USER_NAT else []

        self.save_btn.set_sensitive(False)
        self.save_btn.set_label(_("Saving..."))

        def on_done(success: bool, error: Optional[str]) -> None:
            if success:
                self.parent_window._update_ui()
                self.close()
            else:
                self.save_btn.set_sensitive(True)
                self.save_btn.set_label(_("Save Network Settings"))
                msg = _("Failed to update VM: {}").format(error) if error else _("Failed to update VM")
                self.validation_banner.set_issues([msg], [], "")

        self.parent_window.state.update_vm(
            vm_id=self.vm.id,
            network_mode=mode,
            nic_model=nic,
            mac_address=mac_raw,
            port_forwards=rules_to_save,
            callback=on_done,
        )


# ------------------------------------------------------------------
# Modal Window: Clone Virtual Machine (Full / Linked)
# ------------------------------------------------------------------

class CloneVmDialog(Gtk.Window):
    """Modal dialog for creating a Full or Linked clone of a stopped VM."""

    def __init__(self, parent: "LibreVMWindow", vm: VmConfig):
        super().__init__(transient_for=parent, modal=True)
        self.parent_window = parent
        self.vm = vm
        self._is_cloneable = vm.status == VmStatus.STOPPED

        self.set_title(_("Clone Virtual Machine — {}").format(vm.name))
        self.set_default_size(520, 380)
        self.set_resizable(True)
        if parent.has_css_class("librevm-dark"):
            self.add_css_class("librevm-dark")

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.add_css_class("librevm-modal-header")
        icon = Gtk.Image.new_from_icon_name("edit-copy-symbolic")
        icon.set_pixel_size(24)
        header.append(icon)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        title_lbl = Gtk.Label(label=_("Clone VM: {}").format(vm.name))
        title_lbl.add_css_class("librevm-modal-title")
        title_lbl.set_halign(Gtk.Align.START)
        sub_lbl = Gtk.Label(
            label=_("Create an independent full clone or a space-saving linked clone")
        )
        sub_lbl.add_css_class("librevm-modal-subtitle")
        sub_lbl.set_halign(Gtk.Align.START)
        title_box.append(title_lbl)
        title_box.append(sub_lbl)
        header.append(title_box)
        root.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(16)
        body.set_margin_bottom(16)
        body.set_margin_start(18)
        body.set_margin_end(18)
        body.set_vexpand(True)

        name_lbl = Gtk.Label(label=_("New VM Name"))
        name_lbl.add_css_class("esxi-metric-title")
        name_lbl.set_halign(Gtk.Align.START)
        body.append(name_lbl)

        self.name_entry = Gtk.Entry()
        self.name_entry.set_text(f"{vm.name} Clone")
        self.name_entry.connect("changed", lambda _: self._validate())
        body.append(self.name_entry)

        type_lbl = Gtk.Label(label=_("Clone Type"))
        type_lbl.add_css_class("esxi-metric-title")
        type_lbl.set_halign(Gtk.Align.START)
        body.append(type_lbl)

        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.full_btn = Gtk.ToggleButton(label=_("Full Clone (Independent Copy)"))
        self.full_btn.add_css_class("esxi-segment-btn")
        self.full_btn.set_active(True)
        self.linked_btn = Gtk.ToggleButton(label=_("Linked Clone (Shared Base Disk)"))
        self.linked_btn.add_css_class("esxi-segment-btn")
        self.linked_btn.set_group(self.full_btn)
        self.full_btn.connect("toggled", lambda _: self._on_type_changed())
        self.linked_btn.connect("toggled", lambda _: self._on_type_changed())
        mode_row.append(self.full_btn)
        mode_row.append(self.linked_btn)
        body.append(mode_row)

        self.type_note_label = Gtk.Label(label="")
        self.type_note_label.add_css_class("librevm-info-banner")
        self.type_note_label.set_halign(Gtk.Align.FILL)
        self.type_note_label.set_xalign(0.0)
        self.type_note_label.set_wrap(True)
        body.append(self.type_note_label)

        root.append(body)

        self.validation_banner = ValidationBanner()
        root.append(self.validation_banner)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.add_css_class("librevm-modal-footer")
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)

        self.cancel_btn = Gtk.Button(label=_("Cancel"))
        self.cancel_btn.add_css_class("esxi-toolbar-btn")
        self.cancel_btn.connect("clicked", lambda _: self.close())
        footer.append(self.cancel_btn)

        self.clone_btn = Gtk.Button(label=_("Clone"))
        self.clone_btn.add_css_class("esxi-primary-btn")
        self.clone_btn.connect("clicked", self._on_clone_clicked)
        footer.append(self.clone_btn)
        root.append(footer)

        self._on_type_changed()

    def _on_type_changed(self) -> None:
        if self.linked_btn.get_active():
            self.type_note_label.set_text(
                _(
                    "Linked clone creates a thin qcow2 overlay pointing to the source VM's disk. "
                    "The source VM cannot be deleted, resized, or rolled back while linked clones exist."
                )
            )
        else:
            self.type_note_label.set_text(
                _(
                    "Full clone copies the entire disk into an independent qcow2 image with a fresh MAC address. "
                    "Conversion runs in the background so the interface stays responsive."
                )
            )
        self._validate()

    def _validate(self) -> bool:
        errors: List[str] = []
        warnings: List[str] = []
        if not self._is_cloneable:
            errors.append(_("Shut down the source VM before cloning."))
        if not self.name_entry.get_text().strip():
            errors.append(_("Please enter a name for the cloned VM."))
        if self.linked_btn.get_active():
            warnings.append(
                _("Linked clone depends on '{}' staying intact on disk.").format(self.vm.name)
            )
        self.validation_banner.set_issues(
            errors=errors,
            warnings=warnings,
            ok_text=_("Ready to clone virtual machine"),
        )
        valid = len(errors) == 0
        self.clone_btn.set_sensitive(valid)
        return valid

    def _on_clone_clicked(self, _btn: Gtk.Button) -> None:
        if not self._validate():
            return
        new_name = self.name_entry.get_text().strip()
        linked = bool(self.linked_btn.get_active())

        self.clone_btn.set_sensitive(False)
        self.clone_btn.set_label(_("Cloning..."))

        def on_done(new_id: Optional[str], error: Optional[str]) -> None:
            if new_id:
                self.parent_window._update_ui()
                self.close()
            else:
                self.clone_btn.set_sensitive(True)
                self.clone_btn.set_label(_("Clone"))
                msg = _("Failed to clone VM: {}").format(error) if error else _("Failed to clone VM")
                self.validation_banner.set_issues([msg], [], "")

        self.parent_window.state.clone_vm(
            self.vm.id, new_name, linked=linked, callback=on_done
        )


# ------------------------------------------------------------------
# Modal Window: About Virtual Machine
# ------------------------------------------------------------------

class AboutVmDialog(Gtk.Window):
    """Structured read-only specification sheet for a virtual machine."""

    def __init__(self, parent: "LibreVMWindow", vm: VmConfig):
        super().__init__(transient_for=parent, modal=True)
        self.parent_window = parent
        self.vm = vm
        self.set_title(_("About Virtual Machine — {}").format(vm.name))
        self.set_default_size(560, 480)
        self.set_resizable(True)
        if parent.has_css_class("librevm-dark"):
            self.add_css_class("librevm-dark")

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(root)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.add_css_class("librevm-modal-body")

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_margin_top(18)
        body.set_margin_bottom(18)
        body.set_margin_start(20)
        body.set_margin_end(20)

        # Title strip with logo, VM name, and live status badge
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        top_row.append(parent._create_brand_icon(36))

        name_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        name_col.set_hexpand(True)
        title_lbl = Gtk.Label(label=vm.name)
        title_lbl.add_css_class("title-3")
        title_lbl.set_halign(Gtk.Align.START)
        name_col.append(title_lbl)

        id_lbl = Gtk.Label(label=f"ID: {vm.id}")
        id_lbl.add_css_class("monospace")
        id_lbl.add_css_class("dim-label")
        id_lbl.set_halign(Gtk.Align.START)
        id_lbl.set_selectable(True)
        name_col.append(id_lbl)
        top_row.append(name_col)

        status_badge = Gtk.Label(label=_(vm.status.value.capitalize()))
        status_badge.add_css_class(f"status-{vm.status.value}")
        status_badge.set_valign(Gtk.Align.CENTER)
        top_row.append(status_badge)
        body.append(top_row)

        # Specification grid
        os_type_str, os_ver_str = describe_vm_os(vm)
        os_display = f"{os_type_str} — {os_ver_str}" if os_ver_str else os_type_str

        disk_cache = parent.state.vm_disk_info.get(vm.id) or {}
        actual_bytes = disk_cache.get("actual_size_bytes", disk_cache.get("actual_size"))
        virtual_bytes = disk_cache.get("virtual_size_bytes", disk_cache.get("virtual_size"))
        if actual_bytes is not None and virtual_bytes is not None:
            disk_display = f"{_format_bytes_gb(int(actual_bytes))} / {_format_bytes_gb(int(virtual_bytes))} (qcow2)"
        else:
            disk_display = f"— / {vm.disk_size_gb} GB (qcow2)"
        if vm.backing_vm_id:
            disk_display += f" · {_('Linked clone backed by VM {}').format(vm.backing_vm_id[:8])}"

        hi = parent.state.host_info
        if hi and hi.kvm_available and hi.kvm_accessible:
            accel_str = "WHPX" if sys.platform == "win32" else "KVM"
        else:
            accel_str = _("TCG (Software)")
        console_label = parent.state.get_vm_console_label(vm.id)
        video_console_display = _("16 MB (QEMU VGA) · Console: {} · Accelerator: {}").format(
            console_label if console_label != "—" else _("Stopped"),
            accel_str,
        )

        fw_display = f"{vm.firmware.value.upper()} ({' → '.join(vm.boot_order) if vm.boot_order else 'cdrom → disk'})"

        if vm.network_mode == NetworkMode.USER_NAT:
            link_str = _("Connected") if vm.link_up else _("Disconnected")
            net_display = (
                f"{_('User NAT')} · {vm.nic_model.value} · "
                f"MAC: {vm.mac_address or _('Auto')} · {link_str}"
            )
            if vm.port_forwards:
                net_display += f" · {_('{} rule(s)').format(len(vm.port_forwards))}"
        else:
            net_display = _("Isolated (No network)")

        self.spec_rows: List[Tuple[str, str]] = [
            (_("Operating System"), os_display),
            (_("Disk (Actual / Virtual)"), disk_display),
            (_("Memory (RAM)"), f"{vm.memory_mb} MB ({_format_ram(vm.memory_mb)})"),
            (_("Processor (vCPU)"), f"{vm.vcpus} vCPU"),
            (_("Video Memory / Console & Accelerator"), video_console_display),
            (_("Firmware"), fw_display),
            (_("Network"), net_display),
            (_("ISO Image"), vm.iso_path or _("None")),
        ]

        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(18)
        for row_idx, (key, val) in enumerate(self.spec_rows):
            kl = Gtk.Label(label=key)
            kl.add_css_class("esxi-metric-title")
            kl.set_halign(Gtk.Align.START)
            kl.set_valign(Gtk.Align.START)
            vl = Gtk.Label(label=val)
            vl.set_halign(Gtk.Align.START)
            vl.set_xalign(0.0)
            vl.set_wrap(True)
            vl.set_selectable(True)
            vl.set_hexpand(True)
            grid.attach(kl, 0, row_idx, 1, 1)
            grid.attach(vl, 1, row_idx, 1, 1)

        card = parent._create_esxi_card(_("Virtual Machine Specifications"), grid)
        body.append(card)
        scrolled.set_child(body)
        root.append(scrolled)

        # Footer
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.add_css_class("librevm-modal-footer")
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)

        self.edit_btn = Gtk.Button(label=_("Edit"))
        self.edit_btn.add_css_class("esxi-toolbar-btn")
        self.edit_btn.connect("clicked", self._on_edit_clicked)
        footer.append(self.edit_btn)

        self.close_btn = Gtk.Button(label=_("Close"))
        self.close_btn.add_css_class("esxi-primary-btn")
        self.close_btn.connect("clicked", lambda _: self.close())
        footer.append(self.close_btn)
        root.append(footer)

    def _on_edit_clicked(self, _btn: Gtk.Button) -> None:
        vm = self.vm
        self.close()
        self.parent_window._open_edit_vm_dialog(vm)


def build_snapshot_tree_rows(snapshots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build deterministic depth-first display rows with box-drawing prefixes and Current State."""
    by_name: Dict[str, Dict[str, Any]] = {
        str(s.get("name", "")): s for s in snapshots if s.get("name")
    }
    children: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for snap in snapshots:
        name = str(snap.get("name", ""))
        if not name:
            continue
        parent = snap.get("parent")
        if parent not in by_name or parent == name:
            parent = None
        children.setdefault(parent, []).append(snap)

    rows: List[Dict[str, Any]] = []

    def visit(parent_key: Optional[str], prefix: str, depth: int) -> None:
        siblings = children.get(parent_key, [])
        for idx, snap in enumerate(siblings):
            is_last = idx == len(siblings) - 1
            branch = "" if depth == 0 else ("└─ " if is_last else "├─ ")
            child_prefix = "" if depth == 0 else (prefix + ("   " if is_last else "│  "))
            rows.append(
                {
                    "kind": "snapshot",
                    "prefix": f"{prefix}{branch}",
                    "depth": depth,
                    "snap": snap,
                }
            )
            name = str(snap.get("name", ""))
            has_kids = bool(children.get(name))
            if snap.get("is_current"):
                cur_branch = "├─ " if has_kids else "└─ "
                rows.append(
                    {
                        "kind": "current_state",
                        "prefix": f"{child_prefix}{cur_branch}",
                        "depth": depth + 1,
                        "snap": snap,
                    }
                )
            visit(name, child_prefix, depth + 1)

    visit(None, "", 0)
    return rows


def _format_bytes_gb(num_bytes: Optional[int]) -> str:
    if num_bytes is None or num_bytes < 0:
        return "—"
    gb = num_bytes / (1024.0 * 1024.0 * 1024.0)
    if gb >= 0.1:
        return f"{gb:.1f} GB"
    mb = num_bytes / (1024.0 * 1024.0)
    return f"{mb:.1f} MB"


# ------------------------------------------------------------------
# Main Application Window
# ------------------------------------------------------------------

class LibreVMWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        # Resolve & initialize startup translations BEFORE creating any widgets
        self._settings: Dict[str, Any] = load_settings()
        if _active_language is None:
            setup_gettext(resolve_startup_language())

        super().__init__(application=app)
        self.set_default_size(1200, 800)
        self.set_title(_("LibreVM"))

        self.state = LibreVMState(
            core_binary=os.environ.get("LIBREVM_CORE_BIN") or "librevm-core"
        )
        self.state.add_callback(self._on_state_changed)
        self._current_detail_vm_id: Optional[str] = None
        self._navigator_collapsed: bool = False
        self._host_tree_expanded: bool = False
        self._tasks_expanded: bool = True
        self._poll_source_id: Optional[int] = None
        self._destroyed: bool = False
        self._nav_rows: Dict[str, Gtk.ListBoxRow] = {}
        self._nav_labels: Dict[str, Gtk.Label] = {}
        self._nav_icons: Dict[str, Gtk.Image] = {}
        self._table_header_labels: List[List[Gtk.Label]] = []
        self._active_create_dialog: Optional[NewVmDialog] = None
        self._active_edit_dialog: Optional[EditVmDialog] = None
        self._active_network_dialog: Optional[NetworkEditDialog] = None
        self._active_clone_dialog: Optional[CloneVmDialog] = None
        self._active_about_vm_dialog: Optional[AboutVmDialog] = None
        self._log_source_ids: List[str] = ["startup", "tasks"]
        self._updating_settings_controls: bool = False
        self._style_manager = Adw.StyleManager.get_default()
        self._style_dark_handler_id: Optional[int] = None
        self._css_provider: Optional[Gtk.CssProvider] = None

        self._configure_icon_theme()
        self._setup_css()
        self._apply_theme(self._settings.get("theme", "system"), persist=False)
        self._style_dark_handler_id = self._style_manager.connect(
            "notify::dark", self._on_style_dark_changed
        )

        self._setup_ui()

        self.connect("close-request", self._on_window_cleanup)
        self.connect("destroy", self._on_window_cleanup)

        self.state.refresh_host_info()
        self.state.refresh_vms()
        self._poll_source_id = GLib.timeout_add_seconds(5, self._on_periodic_refresh)

    # ------------------------------------------------------------------
    # Lifecycle, theme & icon setup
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
            here / "librevm.png",
            here / "librevm.svg",
            here.parent.parent.parent / "usr" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "librevm.png",
            here.parent.parent.parent / "usr" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "librevm.svg",
            here.parent / "icons" / "hicolor" / "256x256" / "apps" / "librevm.png",
            here.parent / "icons" / "hicolor" / "scalable" / "apps" / "librevm.svg",
            Path("/opt/librevm/share/librevm/librevm.png"),
            Path("/opt/librevm/share/librevm/librevm.svg"),
            Path("/opt/librevm/share/icons/hicolor/scalable/apps/librevm.svg"),
            Path("/usr/share/librevm/librevm.png"),
            Path("/usr/share/librevm/librevm.svg"),
            Path("/usr/share/icons/hicolor/scalable/apps/librevm.svg"),
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _create_brand_icon(self, pixel_size: int = 24) -> Gtk.Image:
        icon_path = self._resolve_brand_icon_path()
        if icon_path is not None:
            try:
                image = Gtk.Image.new_from_file(str(icon_path))
                image.set_pixel_size(pixel_size)
                return image
            except Exception:
                pass
        image = Gtk.Image.new_from_icon_name("computer-symbolic")
        image.set_pixel_size(pixel_size)
        return image

    def _sync_dark_css_class(self) -> None:
        is_dark = bool(self._style_manager.get_dark())
        targets: List[Optional[Gtk.Widget]] = [
            self,
            self._active_create_dialog,
            self._active_edit_dialog,
            self._active_network_dialog,
            self._active_clone_dialog,
            self._active_about_vm_dialog,
        ]
        for target in targets:
            if target is None:
                continue
            if is_dark:
                target.add_css_class("librevm-dark")
            else:
                target.remove_css_class("librevm-dark")

    def _on_style_dark_changed(self, *_args: Any) -> None:
        if not self._destroyed:
            self._sync_dark_css_class()

    def _apply_theme(self, theme: str, persist: bool = True) -> None:
        normalized = normalize_theme(theme)
        self._settings["theme"] = normalized
        scheme_map = {
            "system": Adw.ColorScheme.DEFAULT,
            "light": Adw.ColorScheme.FORCE_LIGHT,
            "dark": Adw.ColorScheme.FORCE_DARK,
        }
        self._style_manager.set_color_scheme(scheme_map[normalized])
        self._sync_dark_css_class()
        if persist:
            save_settings(self._settings)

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
        if self._style_dark_handler_id is not None:
            try:
                self._style_manager.disconnect(self._style_dark_handler_id)
            except Exception:
                pass
            self._style_dark_handler_id = None
        for dlg in (
            self._active_create_dialog,
            self._active_edit_dialog,
            self._active_network_dialog,
            self._active_clone_dialog,
        ):
            if dlg is not None:
                try:
                    dlg.close()
                    dlg.destroy()
                except Exception:
                    pass
        self._active_create_dialog = None
        self._active_edit_dialog = None
        self._active_network_dialog = None
        self._active_clone_dialog = None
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

        self.main_split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.main_split.set_vexpand(True)
        root_box.append(self.main_split)

        self._setup_navigator()
        self._setup_main_pane()

    def _setup_top_header(self) -> Gtk.Widget:
        handle = Gtk.WindowHandle()
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bar.add_css_class("esxi-topbar")
        self.topbar_box = bar

        # Left side ONLY: LibreVM icon + title + Navigator rail toggle
        self.brand_icon = self._create_brand_icon(24)
        self.brand_icon.add_css_class("esxi-brand-icon")
        bar.append(self.brand_icon)

        self.brand_title = Gtk.Label(label=_("LibreVM"))
        self.brand_title.add_css_class("esxi-brand-title")
        bar.append(self.brand_title)

        self.nav_toggle_btn = Gtk.Button.new_from_icon_name("sidebar-show-symbolic")
        self.nav_toggle_btn.add_css_class("esxi-topbar-btn")
        self.nav_toggle_btn.set_tooltip_text(_("Collapse Navigator"))
        self.nav_toggle_btn.connect("clicked", self._on_toggle_navigator)
        bar.append(self.nav_toggle_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bar.append(spacer)

        # Right side ONLY: native window controls (_, □, ×)
        self.window_controls = Gtk.WindowControls(side=Gtk.PackType.END)
        self.window_controls.add_css_class("esxi-window-controls")
        bar.append(self.window_controls)

        handle.set_child(bar)
        return handle

    # ------------------------------------------------------------------
    # Left Collapsible Navigator (Icon-Only Rail + VMs above Host)
    # ------------------------------------------------------------------

    def _setup_navigator(self) -> None:
        self.navigator_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.navigator_box.add_css_class("esxi-navigator")
        self.navigator_box.set_size_request(NAV_EXPANDED_WIDTH, -1)
        self.navigator_box.set_vexpand(True)

        self.nav_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.nav_header_box.add_css_class("esxi-nav-header")
        self.nav_header_label = Gtk.Label(label=_("Navigator"))
        self.nav_header_label.set_halign(Gtk.Align.START)
        self.nav_header_label.set_hexpand(True)
        self.nav_header_box.append(self.nav_header_label)
        self.navigator_box.append(self.nav_header_box)

        nav_scroll_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Top section: Virtual Machines header row (above Host)
        self.vms_nav_list = Gtk.ListBox()
        self.vms_nav_list.add_css_class("esxi-nav-list")
        self.vms_nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.vms_nav_list.connect("row-selected", self._on_nav_selected)

        self.vm_count_badge = Gtk.Label(label="0/0")
        self.vm_count_badge.add_css_class("esxi-badge")

        vms_row = self._build_nav_row(
            nav_id="vms",
            label_text=_("Virtual Machines"),
            icon_name="system-run-symbolic",
            is_sub=False,
            trailing_widget=self.vm_count_badge,
        )
        self.vms_nav_list.append(vms_row)
        nav_scroll_content.append(self.vms_nav_list)

        # Dynamic VM list directly below Virtual Machines & above Host
        self.nav_vm_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.nav_vm_list_box.add_css_class("esxi-nav-vm-container")
        nav_scroll_content.append(self.nav_vm_list_box)

        # Main navigation tree: Host (collapsible -> Manage, Monitor), Storage, Networking, Settings, About
        self.navigator_list = Gtk.ListBox()
        self.navigator_list.add_css_class("esxi-nav-list")
        self.navigator_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.navigator_list.connect("row-selected", self._on_nav_selected)

        self.host_expand_btn = Gtk.Button(label="▸")
        self.host_expand_btn.add_css_class("esxi-nav-expand-btn")
        self.host_expand_btn.set_tooltip_text(_("Expand / Collapse Host"))
        self.host_expand_btn.connect("clicked", self._on_toggle_host_tree)

        monitor_icon = _resolve_icon_name(
            [
                "power-profile-performance-symbolic",
                "utilities-system-monitor-symbolic",
                "applications-utilities-symbolic",
                "video-display-symbolic",
            ]
        )
        settings_icon = _resolve_icon_name(
            ["preferences-system-symbolic", "emblem-system-symbolic"]
        )
        about_icon = _resolve_icon_name(
            ["help-about-symbolic", "dialog-information-symbolic"]
        )

        nav_items: List[Tuple[str, str, str, bool, Optional[Gtk.Widget]]] = [
            ("host", _("Host"), "computer-symbolic", False, self.host_expand_btn),
            ("host_manage", _("Manage"), "emblem-system-symbolic", True, None),
            ("host_monitor", _("Monitor"), monitor_icon, True, None),
            ("storage", _("Storage"), "drive-harddisk-symbolic", False, None),
            ("networking", _("Networking"), "network-wired-symbolic", False, None),
            ("settings", _("Settings"), settings_icon, False, None),
            ("about", _("About"), about_icon, False, None),
        ]

        for nav_id, label_text, icon_name, is_sub, leading_widget in nav_items:
            row = self._build_nav_row(
                nav_id=nav_id,
                label_text=label_text,
                icon_name=icon_name,
                is_sub=is_sub,
                leading_widget=leading_widget,
            )
            self.navigator_list.append(row)

        nav_scroll_content.append(self.navigator_list)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(nav_scroll_content)
        scrolled.set_vexpand(True)
        self.navigator_box.append(scrolled)

        self.main_split.append(self.navigator_box)
        self._apply_host_tree_visibility()
        self.navigator_list.select_row(self._nav_rows["host"])

    def _build_nav_row(
        self,
        nav_id: str,
        label_text: str,
        icon_name: str,
        is_sub: bool = False,
        leading_widget: Optional[Gtk.Widget] = None,
        trailing_widget: Optional[Gtk.Widget] = None,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.nav_id = nav_id
        row.add_css_class("esxi-nav-row")
        if is_sub:
            row.add_css_class("esxi-nav-subrow")
        row.set_tooltip_text(label_text)

        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row_box.set_valign(Gtk.Align.CENTER)
        row.row_box = row_box

        if leading_widget is not None:
            row_box.append(leading_widget)

        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        icon.add_css_class("esxi-nav-icon")
        row_box.append(icon)
        self._nav_icons[nav_id] = icon

        lbl = Gtk.Label(label=label_text)
        lbl.set_halign(Gtk.Align.START)
        lbl.set_hexpand(True)
        lbl.set_ellipsize(3)
        row_box.append(lbl)
        self._nav_labels[nav_id] = lbl

        if trailing_widget is not None:
            row_box.append(trailing_widget)

        row.set_child(row_box)
        self._nav_rows[nav_id] = row
        return row

    def _apply_host_tree_visibility(self) -> None:
        self.host_expand_btn.set_label("▾" if self._host_tree_expanded else "▸")
        for sub_id in ("host_manage", "host_monitor"):
            row = self._nav_rows.get(sub_id)
            if row is not None:
                row.set_visible(self._host_tree_expanded)

    def _on_toggle_host_tree(self, _button: Optional[Gtk.Button] = None) -> None:
        self._host_tree_expanded = not self._host_tree_expanded
        self._apply_host_tree_visibility()

    def _on_toggle_navigator(self, _button: Optional[Gtk.Button] = None) -> None:
        """Toggle between expanded sidebar and ~54px icon-only rail (never fully hidden)."""
        self._navigator_collapsed = not self._navigator_collapsed
        collapsed = self._navigator_collapsed

        # Sidebar stays visible in both modes!
        self.navigator_box.set_visible(True)
        if collapsed:
            self.navigator_box.add_css_class("esxi-navigator-collapsed")
            self.navigator_box.set_size_request(NAV_RAIL_WIDTH, -1)
            self.nav_toggle_btn.set_tooltip_text(_("Expand Navigator"))
        else:
            self.navigator_box.remove_css_class("esxi-navigator-collapsed")
            self.navigator_box.set_size_request(NAV_EXPANDED_WIDTH, -1)
            self.nav_toggle_btn.set_tooltip_text(_("Collapse Navigator"))

        self.nav_header_box.set_visible(not collapsed)
        self.vm_count_badge.set_visible(not collapsed)
        self.host_expand_btn.set_visible(not collapsed)

        for nav_id, lbl in self._nav_labels.items():
            lbl.set_visible(not collapsed)
            row = self._nav_rows.get(nav_id)
            if row is not None and hasattr(row, "row_box"):
                row.row_box.set_halign(Gtk.Align.CENTER if collapsed else Gtk.Align.FILL)

        self._update_sidebar_vm_list()

    def _select_nav_item(self, nav_id: str) -> None:
        row = self._nav_rows.get(nav_id)
        if row is None:
            return
        if nav_id == "vms":
            self.navigator_list.unselect_all()
            self.vms_nav_list.select_row(row)
        else:
            self.vms_nav_list.unselect_all()
            if nav_id in ("host_manage", "host_monitor") and not self._host_tree_expanded:
                self._host_tree_expanded = True
                self._apply_host_tree_visibility()
            self.navigator_list.select_row(row)

    def _on_nav_selected(self, list_box: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]) -> None:
        if row is None:
            return
        nav_id = getattr(row, "nav_id", None)
        if list_box is self.vms_nav_list:
            self.navigator_list.unselect_all()
        else:
            self.vms_nav_list.unselect_all()

        page_map = {
            "host": "overview",
            "host_manage": "host_manage",
            "host_monitor": "host_monitor",
            "vms": "vms",
            "storage": "storage",
            "networking": "networking",
            "settings": "settings",
            "about": "about",
        }
        target_page = page_map.get(nav_id)
        if target_page and hasattr(self, "content_stack"):
            self._current_detail_vm_id = None
            self.content_stack.set_visible_child_name(target_page)
            self._update_toolbar_sensitivity()

    def _update_sidebar_vm_list(self) -> None:
        """Render the VM list directly above Host in the Navigator."""
        self._clear_box(self.nav_vm_list_box)
        vms = sorted(self.state.get_all_vms(), key=lambda v: v.name.lower())

        if not vms:
            if not self._navigator_collapsed:
                empty_lbl = Gtk.Label(label=_("No virtual machines yet"))
                empty_lbl.add_css_class("dim-label")
                empty_lbl.add_css_class("esxi-nav-vm-specs")
                empty_lbl.set_halign(Gtk.Align.START)
                empty_lbl.set_margin_start(6)
                empty_lbl.set_margin_top(2)
                empty_lbl.set_margin_bottom(2)
                self.nav_vm_list_box.append(empty_lbl)
            return

        for vm in vms:
            ram_str = _format_ram(vm.memory_mb)
            status_text = _(vm.status.value.capitalize())
            specs_line = f"{vm.vcpus} vCPU · {ram_str} · {vm.disk_size_gb} GB"
            tooltip = f"{vm.name} ({status_text}) — {specs_line}"

            if self._navigator_collapsed:
                rail_btn = Gtk.Button()
                rail_btn.vm_id = vm.id
                rail_btn.add_css_class("esxi-nav-vm-rail-btn")
                rail_btn.set_tooltip_text(tooltip)
                rail_btn.set_halign(Gtk.Align.CENTER)

                inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
                inner.set_halign(Gtk.Align.CENTER)
                dot = Gtk.Label(label="●")
                dot.add_css_class(f"dot-{vm.status.value}")
                inner.append(dot)
                vm_icon = Gtk.Image.new_from_icon_name("computer-symbolic")
                vm_icon.set_pixel_size(14)
                vm_icon.add_css_class("esxi-nav-icon")
                inner.append(vm_icon)
                rail_btn.set_child(inner)
                rail_btn.connect("clicked", lambda _btn, vid=vm.id: self._show_vm_detail(vid))
                self.nav_vm_list_box.append(rail_btn)
                continue

            item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            item.vm_id = vm.id
            item.add_css_class("esxi-nav-vm-item")
            item.set_tooltip_text(tooltip)

            # Row 1: status dot + VM name + hover '...' action menu
            top_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            dot = Gtk.Label(label="●")
            dot.add_css_class(f"dot-{vm.status.value}")
            top_line.append(dot)

            name_btn = Gtk.Button()
            name_btn.add_css_class("esxi-nav-vm-name-btn")
            name_btn.set_hexpand(True)
            name_lbl = Gtk.Label(label=vm.name)
            name_lbl.set_halign(Gtk.Align.START)
            name_lbl.set_ellipsize(3)
            name_btn.set_child(name_lbl)
            name_btn.connect("clicked", lambda _btn, vid=vm.id: self._show_vm_detail(vid))
            top_line.append(name_btn)

            more_btn = self._build_vm_action_menu_button(vm)
            top_line.append(more_btn)
            item.append(top_line)

            # Row 2: vCPU / RAM / Disk directly visible
            specs_lbl = Gtk.Label(label=specs_line)
            specs_lbl.add_css_class("esxi-nav-vm-specs")
            specs_lbl.add_css_class("monospace")
            specs_lbl.set_halign(Gtk.Align.START)
            specs_lbl.set_ellipsize(3)
            item.append(specs_lbl)

            self._attach_row_hover_reveal(item, more_btn)
            item.more_menu_btn = more_btn
            self.nav_vm_list_box.append(item)

    # ------------------------------------------------------------------
    # Right Main Pane: Action Toolbar + Content Stack + Recent Tasks
    # ------------------------------------------------------------------

    def _setup_main_pane(self) -> None:
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        main_box.add_css_class("esxi-main")
        main_box.set_hexpand(True)
        main_box.set_vexpand(True)

        main_box.append(self._setup_action_toolbar())

        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.content_stack.set_transition_duration(110)

        self._setup_overview_page()
        self._setup_host_manage_page()
        self._setup_host_monitor_page()
        self._setup_vms_page()
        self._setup_storage_page()
        self._setup_networking_page()
        self._setup_settings_page()
        self._setup_about_page()
        self._setup_vm_detail_page()

        self.content_stack.set_visible_child_name("overview")
        main_box.append(self.content_stack)

        main_box.append(self._setup_recent_tasks_panel())

        self.main_split.append(main_box)
        self._update_toolbar_sensitivity()

    def _setup_action_toolbar(self) -> Gtk.Widget:
        self.action_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.action_toolbar.add_css_class("esxi-toolbar")

        self.toolbar_create_btn = Gtk.Button()
        create_box, _create_icon, self.toolbar_create_label = _create_icon_button_content(
            "list-add-symbolic", _("Create Virtual Machine")
        )
        self.toolbar_create_btn.set_child(create_box)
        self.toolbar_create_btn.add_css_class("flat")
        self.toolbar_create_btn.add_css_class("esxi-flat-toolbar-btn")
        self.toolbar_create_btn.connect("clicked", self._on_new_vm)
        self.action_toolbar.append(self.toolbar_create_btn)

        self.toolbar_shutdown_btn = Gtk.Button()
        sd_box, _sd_icon, self.toolbar_shutdown_label = _create_icon_button_content(
            "system-shutdown-symbolic", _("Stop")
        )
        self.toolbar_shutdown_btn.set_child(sd_box)
        self.toolbar_shutdown_btn.add_css_class("flat")
        self.toolbar_shutdown_btn.add_css_class("esxi-flat-toolbar-btn")
        self.toolbar_shutdown_btn.connect("clicked", self._on_toolbar_shutdown)
        self.action_toolbar.append(self.toolbar_shutdown_btn)

        self.toolbar_reboot_btn = Gtk.Button()
        rb_box, _rb_icon, self.toolbar_reboot_label = _create_icon_button_content(
            "system-reboot-symbolic", _("Reboot")
        )
        self.toolbar_reboot_btn.set_child(rb_box)
        self.toolbar_reboot_btn.add_css_class("flat")
        self.toolbar_reboot_btn.add_css_class("esxi-flat-toolbar-btn")
        self.toolbar_reboot_btn.connect("clicked", self._on_toolbar_reboot)
        self.action_toolbar.append(self.toolbar_reboot_btn)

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

        col_defs = [
            (_("Status"), 105, False),
            (_("Name"), 200, True),
            (_("vCPU"), 52, False),
            (_("RAM"), 72, False),
            (_("Disk"), 68, False),
            (_("Console / Port"), 110, False),
            (_("Uptime"), 90, False),
            ("", 40, False),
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

    def _build_vm_action_menu_button(self, vm: VmConfig) -> Gtk.MenuButton:
        """Create a hover/focus-revealed '...' action menu button for a VM row."""
        more_btn = Gtk.MenuButton()
        more_btn.set_icon_name("view-more-symbolic")
        more_btn.add_css_class("flat")
        more_btn.add_css_class("vm-row-more-btn")
        more_btn.set_tooltip_text(_("VM Actions"))
        more_btn.set_valign(Gtk.Align.CENTER)

        popover = Gtk.Popover()
        popover.set_has_arrow(False)
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        menu_box.set_margin_top(6)
        menu_box.set_margin_bottom(6)
        menu_box.set_margin_start(6)
        menu_box.set_margin_end(6)

        is_running = vm.status == VmStatus.RUNNING
        is_paused = vm.status == VmStatus.PAUSED
        is_active = is_running or is_paused
        is_stopped = vm.status == VmStatus.STOPPED

        menu_items: Dict[str, Gtk.Button] = {}

        def _add_item(
            key: str,
            icon_name: str,
            label_text: str,
            sensitive: bool,
            on_click: Callable[[], None],
            destructive: bool = False,
        ) -> Gtk.Button:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("vm-menu-item")
            if destructive:
                btn.add_css_class("destructive-action")
            btn.set_halign(Gtk.Align.FILL)
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            img = Gtk.Image.new_from_icon_name(icon_name)
            img.set_pixel_size(15)
            lbl = Gtk.Label(label=label_text)
            lbl.set_halign(Gtk.Align.START)
            content.append(img)
            content.append(lbl)
            btn.set_child(content)
            btn.set_sensitive(sensitive)

            def _wrapped(_b: Gtk.Button) -> None:
                popover.popdown()
                on_click()

            btn.connect("clicked", _wrapped)
            btn._menu_label = label_text
            menu_box.append(btn)
            menu_items[key] = btn
            return btn

        _add_item(
            "start",
            "media-playback-start-symbolic",
            _("Start"),
            is_stopped,
            lambda vid=vm.id: self._start_vm_by_id(vid),
        )
        if is_paused:
            _add_item(
                "pause_resume",
                "media-playback-start-symbolic",
                _("Resume"),
                True,
                lambda vid=vm.id: self._resume_vm_by_id(vid),
            )
        else:
            _add_item(
                "pause_resume",
                "media-playback-pause-symbolic",
                _("Pause"),
                is_running,
                lambda vid=vm.id: self._pause_vm_by_id(vid),
            )
        _add_item(
            "console",
            "utilities-terminal-symbolic",
            _("Open Console"),
            is_active,
            lambda vid=vm.id: self._open_console_by_id(vid),
        )
        _add_item(
            "shutdown",
            "system-shutdown-symbolic",
            _("Shut down"),
            is_active,
            lambda vid=vm.id: self._stop_vm_by_id(vid, force=False),
        )
        _add_item(
            "reboot",
            "system-reboot-symbolic",
            _("Reboot"),
            is_running,
            lambda vid=vm.id: self._reboot_vm_by_id(vid),
        )

        menu_box.append(Gtk.Separator())

        _add_item(
            "clone",
            "edit-copy-symbolic",
            _("Clone"),
            is_stopped,
            lambda v=vm: self._open_clone_vm_dialog(v),
        )
        _add_item(
            "snapshots",
            "document-save-symbolic",
            _("Snapshots"),
            True,
            lambda v=vm: self._show_snapshots(v),
        )
        _add_item(
            "edit",
            "emblem-system-symbolic",
            _("Edit"),
            True,
            lambda v=vm: self._open_edit_vm_dialog(v),
        )
        _add_item(
            "about_vm",
            "dialog-information-symbolic",
            _("About Virtual Machine"),
            True,
            lambda v=vm: self._open_about_vm_dialog(v),
        )

        menu_box.append(Gtk.Separator())

        _add_item(
            "delete",
            "user-trash-symbolic",
            _("Delete"),
            is_stopped,
            lambda v=vm: self._confirm_delete(v),
            destructive=True,
        )

        popover.set_child(menu_box)
        more_btn.set_popover(popover)
        more_btn.vm_menu_popover = popover
        more_btn.vm_menu_items = menu_items
        return more_btn

    def _attach_row_hover_reveal(self, container: Gtk.Widget, more_btn: Gtk.MenuButton) -> None:
        """Show the '...' button on row hover, keyboard focus, or while its popover is open."""
        state = {"hover": False, "focus": False, "open": False}

        def _sync() -> None:
            if state["hover"] or state["focus"] or state["open"]:
                more_btn.add_css_class("vm-row-more-visible")
            else:
                more_btn.remove_css_class("vm-row-more-visible")

        motion = Gtk.EventControllerMotion.new()
        motion.connect("enter", lambda *_a: (state.__setitem__("hover", True), _sync()))
        motion.connect("leave", lambda *_a: (state.__setitem__("hover", False), _sync()))
        container.add_controller(motion)

        focus_ctrl = Gtk.EventControllerFocus.new()
        focus_ctrl.connect("enter", lambda *_a: (state.__setitem__("focus", True), _sync()))
        focus_ctrl.connect("leave", lambda *_a: (state.__setitem__("focus", False), _sync()))
        container.add_controller(focus_ctrl)

        pop = more_btn.get_popover()
        if pop is not None:
            pop.connect(
                "notify::visible",
                lambda p, _ps: (state.__setitem__("open", bool(p.get_visible())), _sync()),
            )

    def _create_vm_table_row(self, vm: VmConfig) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.add_css_class("esxi-table-row")
        row.vm_id = vm.id

        gesture = Gtk.GestureClick.new()
        gesture.connect("pressed", self._on_vm_row_clicked, vm.id)
        row.add_controller(gesture)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)

        # 1. Status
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

        # 2. Name
        name_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name_box.set_size_request(200, -1)
        name_box.set_hexpand(True)
        name_lbl = Gtk.Label(label=vm.name)
        name_lbl.add_css_class("esxi-vm-name")
        name_lbl.set_halign(Gtk.Align.START)
        name_lbl.set_ellipsize(3)
        name_box.append(name_lbl)
        os_type_str, os_ver_str = describe_vm_os(vm)
        os_short = os_ver_str if (vm.os_profile and os_ver_str) else os_type_str
        sub = f"{os_short} · {vm.firmware.value.upper()} · {vm.network_mode.value}"
        sub_lbl = Gtk.Label(label=sub)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("esxi-vm-sub")
        sub_lbl.set_halign(Gtk.Align.START)
        name_box.append(sub_lbl)
        box.append(name_box)

        # 3. vCPU
        vcpu_lbl = Gtk.Label(label=str(vm.vcpus))
        vcpu_lbl.set_size_request(52, -1)
        vcpu_lbl.set_halign(Gtk.Align.START)
        box.append(vcpu_lbl)

        # 4. RAM
        ram_lbl = Gtk.Label(label=_format_ram(vm.memory_mb))
        ram_lbl.set_size_request(72, -1)
        ram_lbl.set_halign(Gtk.Align.START)
        box.append(ram_lbl)

        # 5. Disk
        disk_lbl = Gtk.Label(label=f"{vm.disk_size_gb} GB")
        disk_lbl.set_size_request(68, -1)
        disk_lbl.set_halign(Gtk.Align.START)
        box.append(disk_lbl)

        # 6. Console / Port
        console_lbl = Gtk.Label(label=self.state.get_vm_console_label(vm.id))
        console_lbl.set_size_request(110, -1)
        console_lbl.set_halign(Gtk.Align.START)
        console_lbl.add_css_class("monospace")
        box.append(console_lbl)

        # 7. Uptime
        uptime_lbl = Gtk.Label(label=self.state.get_vm_uptime(vm.id))
        uptime_lbl.set_size_request(90, -1)
        uptime_lbl.set_halign(Gtk.Align.START)
        uptime_lbl.add_css_class("monospace")
        box.append(uptime_lbl)

        # 8. Hover/Focus '...' Action Menu
        actions_slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        actions_slot.set_size_request(40, -1)
        actions_slot.set_halign(Gtk.Align.END)
        more_btn = self._build_vm_action_menu_button(vm)
        actions_slot.append(more_btn)
        box.append(actions_slot)

        self._attach_row_hover_reveal(row, more_btn)
        row.more_menu_btn = more_btn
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
        has_active = any(vm.status in (VmStatus.RUNNING, VmStatus.PAUSED) for vm in selected)

        self.toolbar_shutdown_btn.set_sensitive(has_active)
        self.toolbar_reboot_btn.set_sensitive(has_running)

        if has_any:
            self.toolbar_selection_label.set_text(_("{} VM(s) selected").format(len(selected)))
        else:
            self.toolbar_selection_label.set_text("")

    # ------------------------------------------------------------------
    # Pages: Overview, Host Manage, Host Monitor, VMs, Storage, Networking, Settings, About
    # ------------------------------------------------------------------

    def _setup_overview_page(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(12)
        outer.set_margin_bottom(12)
        outer.set_margin_start(14)
        outer.set_margin_end(14)

        summary_body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)

        left_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left_col.set_hexpand(True)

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

        pills_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.total_vms_card = self._create_stat_pill(_("Total VMs"), "0")
        self.running_vms_card = self._create_stat_pill(_("Running"), "0")
        self.stopped_vms_card = self._create_stat_pill(_("Stopped"), "0")
        pills_box.append(self.total_vms_card)
        pills_box.append(self.running_vms_card)
        pills_box.append(self.stopped_vms_card)
        left_col.append(pills_box)

        summary_body.append(left_col)
        summary_body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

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

        # Logs & Diagnostics Card
        logs_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        logs_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.log_source_dropdown = Gtk.DropDown.new_from_strings(
            [_("Startup Log (startup.log)"), _("Recent Tasks")]
        )
        self.log_source_dropdown.set_selected(0)
        self.log_source_dropdown.set_hexpand(True)
        self.log_source_dropdown.connect("notify::selected", lambda *_: self._refresh_log_viewer())
        logs_toolbar.append(self.log_source_dropdown)

        self.log_refresh_btn = Gtk.Button(label=_("Refresh"))
        self.log_refresh_btn.add_css_class("esxi-toolbar-btn")
        self.log_refresh_btn.connect("clicked", lambda _: self._refresh_log_viewer())
        logs_toolbar.append(self.log_refresh_btn)

        self.log_copy_btn = Gtk.Button(label=_("Copy Log"))
        self.log_copy_btn.add_css_class("esxi-toolbar-btn")
        self.log_copy_btn.connect("clicked", self._on_copy_log_clicked)
        logs_toolbar.append(self.log_copy_btn)

        self.export_diag_btn = Gtk.Button(label=_("Export Diagnostics (.zip)"))
        self.export_diag_btn.add_css_class("esxi-primary-btn")
        self.export_diag_btn.connect("clicked", self._on_export_diagnostics_clicked)
        logs_toolbar.append(self.export_diag_btn)
        logs_body.append(logs_toolbar)

        self.log_status_label = Gtk.Label(label="")
        self.log_status_label.add_css_class("dim-label")
        self.log_status_label.set_halign(Gtk.Align.START)
        self.log_status_label.set_wrap(True)
        logs_body.append(self.log_status_label)

        self.log_text_view = Gtk.TextView()
        self.log_text_view.set_editable(False)
        self.log_text_view.set_cursor_visible(False)
        self.log_text_view.set_monospace(True)
        self.log_text_view.add_css_class("librevm-log-view")
        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_min_content_height(180)
        log_scroll.set_max_content_height(280)
        log_scroll.set_child(self.log_text_view)
        logs_body.append(log_scroll)

        self.manage_logs_card = self._create_esxi_card(_("Logs & Diagnostics"), logs_body)
        box.append(self.manage_logs_card)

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
        self.monitor_breakdown_card = self._create_esxi_card(
            _("VM Resource Allocation Breakdown"), self.monitor_breakdown_box
        )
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

    def _setup_settings_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)

        # Appearance / Theme Card
        theme_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.settings_theme_desc = Gtk.Label(
            label=_("Choose how LibreVM looks. Changes apply immediately and are saved automatically.")
        )
        self.settings_theme_desc.add_css_class("dim-label")
        self.settings_theme_desc.set_halign(Gtk.Align.START)
        self.settings_theme_desc.set_wrap(True)
        theme_body.append(self.settings_theme_desc)

        theme_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.theme_buttons: Dict[str, Gtk.ToggleButton] = {}
        current_theme = normalize_theme(self._settings.get("theme", "system"))
        first_theme_btn: Optional[Gtk.ToggleButton] = None
        for theme_id, label_text in (
            ("system", _("System")),
            ("light", _("Light")),
            ("dark", _("Dark")),
        ):
            btn = Gtk.ToggleButton(label=label_text)
            btn.add_css_class("esxi-segment-btn")
            if first_theme_btn is None:
                first_theme_btn = btn
            else:
                btn.set_group(first_theme_btn)
            if theme_id == current_theme:
                btn.set_active(True)
            btn.connect("toggled", self._on_theme_toggled, theme_id)
            theme_row.append(btn)
            self.theme_buttons[theme_id] = btn
        theme_body.append(theme_row)

        self.settings_theme_card = self._create_esxi_card(_("Theme"), theme_body)
        box.append(self.settings_theme_card)

        # Language Card
        lang_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.settings_lang_desc = Gtk.Label(
            label=_("Select the interface language. Changes take effect immediately and persist across restarts.")
        )
        self.settings_lang_desc.add_css_class("dim-label")
        self.settings_lang_desc.set_halign(Gtk.Align.START)
        self.settings_lang_desc.set_wrap(True)
        lang_body.append(self.settings_lang_desc)

        lang_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lang_buttons: Dict[str, Gtk.ToggleButton] = {}
        active_lang = get_active_language()
        first_lang_btn: Optional[Gtk.ToggleButton] = None
        for lang_id, label_text in (
            ("tr", "Türkçe"),
            ("en", "English"),
        ):
            btn = Gtk.ToggleButton(label=label_text)
            btn.add_css_class("esxi-segment-btn")
            if first_lang_btn is None:
                first_lang_btn = btn
            else:
                btn.set_group(first_lang_btn)
            if lang_id == active_lang:
                btn.set_active(True)
            btn.connect("toggled", self._on_language_toggled, lang_id)
            lang_row.append(btn)
            self.lang_buttons[lang_id] = btn
        lang_body.append(lang_row)

        self.settings_lang_card = self._create_esxi_card(_("Language"), lang_body)
        box.append(self.settings_lang_card)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(box)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "settings")

    def _setup_about_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)

        about_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        about_body.set_margin_top(8)
        about_body.set_margin_bottom(8)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        hero.set_valign(Gtk.Align.CENTER)
        self.about_icon = self._create_brand_icon(64)
        hero.append(self.about_icon)

        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.about_title_label = Gtk.Label(label=f"LibreVM {APP_VERSION}")
        self.about_title_label.add_css_class("title-1")
        self.about_title_label.set_halign(Gtk.Align.START)
        hero_text.append(self.about_title_label)

        self.about_desc_label = Gtk.Label(
            label=_(
                "Open-source Virtual Machine Manager powered by QEMU/KVM with a Rust core engine "
                "and an ESXi-inspired GTK4/Libadwaita desktop interface."
            )
        )
        self.about_desc_label.add_css_class("dim-label")
        self.about_desc_label.set_halign(Gtk.Align.START)
        self.about_desc_label.set_wrap(True)
        hero_text.append(self.about_desc_label)
        hero.append(hero_text)
        about_body.append(hero)

        about_body.append(Gtk.Separator())

        meta_grid = Gtk.Grid()
        meta_grid.set_row_spacing(8)
        meta_grid.set_column_spacing(20)

        self.about_ver_key = Gtk.Label(label=_("Version"))
        self.about_ver_key.add_css_class("dim-label")
        self.about_ver_key.set_halign(Gtk.Align.START)
        self.about_ver_val = Gtk.Label(label=APP_VERSION)
        self.about_ver_val.add_css_class("monospace")
        self.about_ver_val.set_halign(Gtk.Align.START)
        meta_grid.attach(self.about_ver_key, 0, 0, 1, 1)
        meta_grid.attach(self.about_ver_val, 1, 0, 1, 1)

        self.about_license_key = Gtk.Label(label=_("License"))
        self.about_license_key.add_css_class("dim-label")
        self.about_license_key.set_halign(Gtk.Align.START)
        self.about_license_val = Gtk.Label(label="MIT License")
        self.about_license_val.set_halign(Gtk.Align.START)
        meta_grid.attach(self.about_license_key, 0, 1, 1, 1)
        meta_grid.attach(self.about_license_val, 1, 1, 1, 1)

        self.about_repo_key = Gtk.Label(label=_("GitHub Repository"))
        self.about_repo_key.add_css_class("dim-label")
        self.about_repo_key.set_halign(Gtk.Align.START)
        self.about_repo_link = Gtk.LinkButton.new_with_label(GITHUB_URL, GITHUB_URL)
        self.about_repo_link.set_halign(Gtk.Align.START)
        meta_grid.attach(self.about_repo_key, 0, 2, 1, 1)
        meta_grid.attach(self.about_repo_link, 1, 2, 1, 1)

        about_body.append(meta_grid)

        self.about_card = self._create_esxi_card(_("About LibreVM"), about_body)
        box.append(self.about_card)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(box)
        scrolled.set_vexpand(True)
        self.content_stack.add_named(scrolled, "about")

    # ------------------------------------------------------------------
    # VM Detail Page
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
    # CSS Loading
    # ------------------------------------------------------------------

    def _setup_css(self) -> None:
        provider = Gtk.CssProvider()
        if hasattr(provider, "load_from_string"):
            provider.load_from_string(APP_CSS)
        else:
            provider.load_from_data(APP_CSS.encode("utf-8"))
        self._css_provider = provider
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
        self._update_sidebar_vm_list()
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
        vms_row = self._nav_rows.get("vms")
        if vms_row is not None:
            vms_row.set_tooltip_text(f"{_('Virtual Machines')} ({running}/{total})")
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
                self.kvm_status_subtitle.set_text(
                    _(
                        "Turn on 'Windows Hypervisor Platform' in optionalfeatures.exe or run "
                        "`DISM /online /Enable-Feature /FeatureName:HypervisorPlatform /All` "
                        "and reboot (otherwise TCG software emulation is used)"
                    )
                )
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
                self.kvm_status_subtitle.set_text(
                    _("Enable virtualization in BIOS/UEFI and ensure KVM module is loaded")
                )

        running_vcpus = sum(vm.vcpus for vm in vms if vm.status == VmStatus.RUNNING)
        cpu_frac = min(1.0, running_vcpus / hi.cpu_cores) if hi.cpu_cores > 0 else 0.0
        cpu_pct = int(round(cpu_frac * 100))
        cpu_detail = _("{} running vCPUs / {} host cores").format(running_vcpus, hi.cpu_cores)
        for bar_widget in (self.overview_cpu_bar, self.monitor_cpu_bar):
            bar_widget.progress_bar.set_fraction(cpu_frac)
            bar_widget.value_label.set_text(f"{cpu_pct}%")
            bar_widget.detail_label.set_text(cpu_detail)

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
            (_("Active Language"), get_active_language().upper()),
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
        self._rebuild_log_source_options()
        self._refresh_log_viewer()

    def _rebuild_log_source_options(self) -> None:
        if not hasattr(self, "log_source_dropdown"):
            return
        prev_idx = int(self.log_source_dropdown.get_selected())
        prev_id = (
            self._log_source_ids[prev_idx]
            if 0 <= prev_idx < len(self._log_source_ids)
            else "startup"
        )
        labels = [_("Startup Log (startup.log)"), _("Recent Tasks")]
        ids = ["startup", "tasks"]
        for vm in sorted(self.state.get_all_vms(), key=lambda x: x.name.lower()):
            labels.append(_("QEMU Log: {}").format(vm.name))
            ids.append(f"vm:{vm.id}")
        self._log_source_ids = ids
        self.log_source_dropdown.set_model(Gtk.StringList.new(labels))
        new_idx = ids.index(prev_id) if prev_id in ids else 0
        self.log_source_dropdown.set_selected(new_idx)

    def _selected_log_source(self) -> str:
        idx = int(self.log_source_dropdown.get_selected())
        if 0 <= idx < len(self._log_source_ids):
            return self._log_source_ids[idx]
        return "startup"

    def _refresh_log_viewer(self) -> None:
        if not hasattr(self, "log_text_view"):
            return
        source = self._selected_log_source()
        if source == "startup":
            path = get_startup_log_path()
            content = read_log_tail(path)
            if not content:
                content = _("No startup log found at {}.").format(path)
        elif source == "tasks":
            tasks = self.state.get_recent_tasks()
            if not tasks:
                content = _("No recent tasks recorded in this session.")
            else:
                lines = [
                    f"[{t.started_at}] {t.task} | {t.target} | {t.status} | {t.result}"
                    for t in tasks
                ]
                content = "\n".join(lines)
        elif source.startswith("vm:"):
            vm_id = source[3:]
            path = get_vm_stderr_log_path(vm_id)
            content = read_log_tail(path)
            if not content:
                content = _("No QEMU stderr log found at {}.").format(path)
        else:
            content = ""
        self.log_text_view.get_buffer().set_text(content)

    def _on_copy_log_clicked(self, _button: Gtk.Button) -> None:
        buf = self.log_text_view.get_buffer()
        start, end = buf.get_bounds()
        text = buf.get_text(start, end, False)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self.log_status_label.set_text(_("Log output copied to clipboard."))

    def _on_export_diagnostics_clicked(self, _button: Gtk.Button) -> None:
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Export Diagnostics Archive (.zip)"))
        dialog.set_initial_name("librevm-diagnostics.zip")
        dialog.save(self, None, self._on_export_diagnostics_selected)

    def _on_export_diagnostics_selected(
        self, dialog: Gtk.FileDialog, result: Gio.AsyncResult
    ) -> None:
        try:
            file = dialog.save_finish(result)
            if not file:
                return
            out_path = file.get_path()
            if not out_path:
                return
            source = self._selected_log_source()
            vm_id = source[3:] if source.startswith("vm:") else None
            exported = self.state.export_diagnostics_zip(Path(out_path), vm_id=vm_id)
            self.log_status_label.set_text(
                _("Diagnostics exported (sensitive fields redacted): {}").format(exported)
            )
        except GLib.Error:
            pass
        except Exception as exc:
            self.log_status_label.set_text(_("Failed to export diagnostics: {}").format(exc))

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
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.vm_id = vm.id
            row.add_css_class("esxi-table-row")

            name_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            name_box.set_size_request(190, -1)
            name = Gtk.Label(label=vm.name)
            name.add_css_class("esxi-vm-name")
            name.set_halign(Gtk.Align.START)
            name.set_ellipsize(3)
            name_box.append(name)

            if vm.backing_vm_id:
                linked_badge = Gtk.Label(label=_("Linked"))
                linked_badge.add_css_class("esxi-badge")
                linked_badge.set_tooltip_text(
                    _("Linked clone backed by VM {}").format(vm.backing_vm_id[:8])
                )
                name_box.append(linked_badge)
            row.append(name_box)

            disk_cache = self.state.vm_disk_info.get(vm.id) or {}
            actual_bytes = disk_cache.get("actual_size_bytes", disk_cache.get("actual_size"))
            virtual_bytes = disk_cache.get("virtual_size_bytes", disk_cache.get("virtual_size"))
            if actual_bytes is not None and virtual_bytes is not None:
                size_text = f"{_format_bytes_gb(int(actual_bytes))} / {_format_bytes_gb(int(virtual_bytes))}"
            else:
                size_text = f"— / {vm.disk_size_gb} GB"
            disk_lbl = Gtk.Label(label=size_text)
            disk_lbl.add_css_class("monospace")
            disk_lbl.set_size_request(145, -1)
            disk_lbl.set_halign(Gtk.Align.START)
            row.append(disk_lbl)

            iso = Gtk.Label(label=vm.iso_path or _("No ISO attached"))
            iso.add_css_class("dim-label")
            iso.set_hexpand(True)
            iso.set_halign(Gtk.Align.START)
            iso.set_ellipsize(3)
            row.append(iso)

            fw = Gtk.Label(label=vm.firmware.value.upper())
            fw.set_size_request(52, -1)
            row.append(fw)

            is_stopped = vm.status == VmStatus.STOPPED
            check_btn = Gtk.Button(label=_("Check Disk"))
            check_btn.add_css_class("esxi-row-btn")
            check_btn.set_sensitive(is_stopped)
            check_btn.connect("clicked", lambda btn, v=vm: self._on_check_disk_clicked(v, btn))
            row.append(check_btn)

            import_btn = Gtk.Button(label=_("Import Disk"))
            import_btn.add_css_class("esxi-row-btn")
            import_btn.set_sensitive(is_stopped)
            import_btn.connect("clicked", lambda _btn, v=vm: self._on_import_disk_for_vm(v))
            row.append(import_btn)

            clone_btn = Gtk.Button(label=_("Clone"))
            clone_btn.add_css_class("esxi-row-btn")
            clone_btn.set_sensitive(is_stopped)
            clone_btn.connect("clicked", lambda _btn, v=vm: self._open_clone_vm_dialog(v))
            row.append(clone_btn)

            self.storage_vm_list_box.append(row)

    def _on_check_disk_clicked(self, vm: VmConfig, button: Gtk.Button) -> None:
        button.set_sensitive(False)

        def on_done(result: Optional[Dict[str, Any]], error: Optional[str]) -> None:
            button.set_sensitive(vm.status == VmStatus.STOPPED)
            if error or result is None:
                self._show_error(
                    _("Disk integrity check failed: {}").format(error)
                    if error
                    else _("Disk integrity check failed")
                )
                return
            if result.get("clean"):
                body = _("Disk image for '{}' is healthy (0 corruptions, 0 leaks).").format(vm.name)
            else:
                body = _(
                    "Disk check for '{}' found {} corruption(s) and {} leak(s)."
                ).format(vm.name, result.get("corruptions", 0), result.get("leaks", 0))
            dlg = Adw.MessageDialog.new(self, _("Disk Integrity Check"), body)
            dlg.add_response("ok", _("OK"))
            dlg.set_default_response("ok")
            dlg.set_close_response("ok")
            dlg.present()

        self.state.check_disk(vm.id, callback=on_done)

    def _on_import_disk_for_vm(self, vm: VmConfig) -> None:
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Import Disk Image into '{}'").format(vm.name))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        disk_filter = Gtk.FileFilter.new()
        disk_filter.set_name(_("Virtual Disk Images (VDI, VMDK, VHDX, qcow2, raw)"))
        for pat in ("*.vdi", "*.vmdk", "*.vhdx", "*.qcow2", "*.raw", "*.img"):
            disk_filter.add_pattern(pat)
            disk_filter.add_pattern(pat.upper())
        filters.append(disk_filter)
        dialog.set_filters(filters)
        dialog.open(self, None, lambda d, res, v=vm: self._on_import_disk_for_vm_selected(v, d, res))

    def _on_import_disk_for_vm_selected(
        self, vm: VmConfig, dialog: Gtk.FileDialog, result: Gio.AsyncResult
    ) -> None:
        try:
            file = dialog.open_finish(result)
            if not file:
                return
            src_path = file.get_path()
            if not src_path:
                return

            def on_done(success: bool, error: Optional[str]) -> None:
                if success:
                    self._update_ui()
                else:
                    self._show_error(
                        _("Failed to import disk: {}").format(error)
                        if error
                        else _("Failed to import disk")
                    )

            self.state.import_disk(vm.id, src_path, callback=on_done)
        except GLib.Error:
            pass

    def _open_clone_vm_dialog(self, vm: VmConfig) -> CloneVmDialog:
        latest = self.state.get_vm(vm.id) or vm
        if self._active_clone_dialog is not None:
            try:
                self._active_clone_dialog.close()
            except Exception:
                pass
            self._active_clone_dialog = None

        dialog = CloneVmDialog(self, latest)
        self._active_clone_dialog = dialog

        def _on_close(_dlg: Gtk.Window) -> bool:
            if self._active_clone_dialog is dialog:
                self._active_clone_dialog = None
            return False

        dialog.connect("close-request", _on_close)
        dialog.connect("destroy", lambda _dlg: setattr(self, "_active_clone_dialog", None))
        dialog.present()
        return dialog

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
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.vm_id = vm.id
            row.add_css_class("esxi-table-row")

            name = Gtk.Label(label=vm.name)
            name.add_css_class("esxi-vm-name")
            name.set_size_request(140, -1)
            name.set_halign(Gtk.Align.START)
            name.set_ellipsize(3)
            row.append(name)

            mode_label = _("User NAT") if vm.network_mode == NetworkMode.USER_NAT else _("Isolated")
            mode = Gtk.Label(label=mode_label)
            mode.set_size_request(95, -1)
            mode.set_halign(Gtk.Align.START)
            row.append(mode)

            nic_lbl = Gtk.Label(
                label=vm.nic_model.value if vm.network_mode == NetworkMode.USER_NAT else "—"
            )
            nic_lbl.add_css_class("monospace")
            nic_lbl.set_size_request(115, -1)
            nic_lbl.set_halign(Gtk.Align.START)
            row.append(nic_lbl)

            mac_lbl = Gtk.Label(
                label=(
                    (vm.mac_address or _("Auto"))
                    if vm.network_mode == NetworkMode.USER_NAT
                    else "—"
                )
            )
            mac_lbl.add_css_class("monospace")
            mac_lbl.set_size_request(140, -1)
            mac_lbl.set_halign(Gtk.Align.START)
            row.append(mac_lbl)

            pf_count = len(vm.port_forwards) if vm.network_mode == NetworkMode.USER_NAT else 0
            pf_lbl = Gtk.Label(label=_("{} rule(s)").format(pf_count))
            pf_lbl.add_css_class("dim-label")
            pf_lbl.set_size_request(85, -1)
            pf_lbl.set_halign(Gtk.Align.START)
            row.append(pf_lbl)

            cable_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            cable_box.set_hexpand(True)
            cable_lbl = Gtk.Label(label=_("Cable"))
            cable_lbl.add_css_class("dim-label")
            cable_box.append(cable_lbl)

            cable_switch = Gtk.Switch()
            cable_switch.set_active(bool(vm.link_up) and vm.network_mode == NetworkMode.USER_NAT)
            cable_switch.set_sensitive(vm.network_mode == NetworkMode.USER_NAT)
            cable_switch.set_tooltip_text(
                _("Connect / disconnect virtual network cable (live when VM is running)")
                if vm.network_mode == NetworkMode.USER_NAT
                else _("No NIC attached in Isolated mode")
            )
            cable_switch.connect(
                "state-set",
                lambda sw, state_val, v=vm: self._on_network_cable_toggled(v, state_val, sw),
            )
            cable_box.append(cable_switch)
            row.append(cable_box)

            edit_net_btn = Gtk.Button(label=_("Edit Network / Ports"))
            edit_net_btn.add_css_class("esxi-row-btn")
            edit_net_btn.connect("clicked", lambda _b, v=vm: self._open_network_edit_dialog(v))
            row.append(edit_net_btn)

            self.network_vms_box.append(row)

    def _on_network_cable_toggled(
        self, vm: VmConfig, active: bool, switch: Gtk.Switch
    ) -> bool:
        latest = self.state.get_vm(vm.id) or vm
        if latest.network_mode != NetworkMode.USER_NAT:
            return True
        if bool(latest.link_up) == bool(active):
            return False

        def on_done(success: bool, error: Optional[str]) -> None:
            if not success:
                switch.set_active(not active)
                self._show_error(
                    _("Failed to change NIC link state: {}").format(error)
                    if error
                    else _("Failed to change NIC link state")
                )

        if latest.status in (VmStatus.RUNNING, VmStatus.PAUSED):
            self.state.set_link(latest.id, active, callback=on_done)
        else:
            self.state.update_vm(vm_id=latest.id, link_up=active, callback=on_done)
        return False

    def _open_network_edit_dialog(self, vm: VmConfig) -> NetworkEditDialog:
        latest = self.state.get_vm(vm.id) or vm
        if self._active_network_dialog is not None:
            try:
                self._active_network_dialog.close()
            except Exception:
                pass
            self._active_network_dialog = None

        dialog = NetworkEditDialog(self, latest)
        self._active_network_dialog = dialog

        def _on_close(_dlg: Gtk.Window) -> bool:
            if self._active_network_dialog is dialog:
                self._active_network_dialog = None
            return False

        dialog.connect("close-request", _on_close)
        dialog.connect("destroy", lambda _dlg: setattr(self, "_active_network_dialog", None))
        dialog.present()
        return dialog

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
    # Toolbar, Dialog & Settings Handlers
    # ------------------------------------------------------------------

    def _on_toolbar_refresh(self, _button: Gtk.Button) -> None:
        self.state.refresh_host_info()
        self.state.refresh_vms()
        self.state.refresh_running_telemetry()

    def _on_toolbar_shutdown(self, _button: Gtk.Button) -> None:
        active = [
            vm for vm in self._get_selected_vms()
            if vm.status in (VmStatus.RUNNING, VmStatus.PAUSED)
        ]
        for vm in active:
            self._stop_vm_by_id(vm.id, force=False)

    def _on_toolbar_reboot(self, _button: Gtk.Button) -> None:
        running = [vm for vm in self._get_selected_vms() if vm.status == VmStatus.RUNNING]
        for vm in running:
            self._reboot_vm_by_id(vm.id)

    def _open_about_vm_dialog(self, vm: VmConfig) -> AboutVmDialog:
        """Open the structured About Virtual Machine dialog."""
        latest = self.state.get_vm(vm.id) or vm
        if latest.id not in self.state.vm_disk_info:
            self.state.refresh_disk_info(latest.id)
        if self._active_about_vm_dialog is not None:
            try:
                self._active_about_vm_dialog.close()
            except Exception:
                pass
            self._active_about_vm_dialog = None

        dialog = AboutVmDialog(self, latest)
        self._active_about_vm_dialog = dialog

        def _on_close(_dlg: Gtk.Window) -> bool:
            if self._active_about_vm_dialog is dialog:
                self._active_about_vm_dialog = None
            return False

        dialog.connect("close-request", _on_close)
        dialog.connect("destroy", lambda _dlg: setattr(self, "_active_about_vm_dialog", None))
        dialog.present()
        return dialog

    def _on_new_vm(self, _button: Optional[Gtk.Button] = None) -> NewVmDialog:
        """Open the separate VirtualBox-style modal Create New VM window."""
        if self._active_create_dialog is not None:
            self._active_create_dialog.present()
            return self._active_create_dialog

        dialog = NewVmDialog(self)
        self._active_create_dialog = dialog

        def _on_close(_dlg: Gtk.Window) -> bool:
            if self._active_create_dialog is dialog:
                self._active_create_dialog = None
            return False

        dialog.connect("close-request", _on_close)
        dialog.connect("destroy", lambda _dlg: setattr(self, "_active_create_dialog", None))
        dialog.present()
        return dialog

    def _open_edit_vm_dialog(self, vm: VmConfig) -> EditVmDialog:
        """Open the modal Edit VM Settings window for the given VM."""
        latest = self.state.get_vm(vm.id) or vm
        if self._active_edit_dialog is not None:
            try:
                self._active_edit_dialog.close()
            except Exception:
                pass
            self._active_edit_dialog = None

        dialog = EditVmDialog(self, latest)
        self._active_edit_dialog = dialog

        def _on_close(_dlg: Gtk.Window) -> bool:
            if self._active_edit_dialog is dialog:
                self._active_edit_dialog = None
            return False

        dialog.connect("close-request", _on_close)
        dialog.connect("destroy", lambda _dlg: setattr(self, "_active_edit_dialog", None))
        dialog.present()
        return dialog

    def _on_theme_toggled(self, button: Gtk.ToggleButton, theme_id: str) -> None:
        if self._updating_settings_controls or not button.get_active():
            return
        self._apply_theme(theme_id, persist=True)

    def _on_language_toggled(self, button: Gtk.ToggleButton, lang_id: str) -> None:
        if self._updating_settings_controls or not button.get_active():
            return
        self.set_language(lang_id, persist=True)

    def set_language(self, lang: str, persist: bool = True) -> None:
        """Switch UI language immediately without calling locale.setlocale."""
        resolved = setup_gettext(lang)
        self._settings["language"] = resolved
        if persist:
            save_settings(self._settings)

        self._updating_settings_controls = True
        try:
            btn = self.lang_buttons.get(resolved)
            if btn is not None and not btn.get_active():
                btn.set_active(True)
        finally:
            self._updating_settings_controls = False

        self._retranslate_static_ui()
        self._update_ui()
        if (
            self._current_detail_vm_id
            and self.content_stack.get_visible_child_name() == "detail"
        ):
            self._refresh_vm_detail(self._current_detail_vm_id)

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
            force_stop_btn.add_css_class("esxi-danger-btn")
            force_stop_btn.connect("clicked", lambda btn: self._on_stop_vm(vm.id, True, btn))
            actions_box.append(force_stop_btn)

            console_btn = Gtk.Button(label=_("Open Console"))
            console_btn.add_css_class("esxi-primary-btn")
            console_btn.connect("clicked", lambda btn: self._on_open_console(vm.id, btn))
            actions_box.append(console_btn)

            pause_btn = Gtk.Button(label=_("Pause"))
            pause_btn.add_css_class("esxi-toolbar-btn")
            pause_btn.connect("clicked", lambda btn: self._pause_vm_by_id(vm.id, btn))
            actions_box.append(pause_btn)
        elif vm.status == VmStatus.PAUSED:
            resume_btn = Gtk.Button(label=_("Resume"))
            resume_btn.add_css_class("esxi-success-btn")
            resume_btn.connect("clicked", lambda btn: self._resume_vm_by_id(vm.id, btn))
            actions_box.append(resume_btn)

            force_stop_btn = Gtk.Button(label=_("Force Stop"))
            force_stop_btn.add_css_class("esxi-danger-btn")
            force_stop_btn.connect("clicked", lambda btn: self._on_stop_vm(vm.id, True, btn))
            actions_box.append(force_stop_btn)
        else:
            start_btn = Gtk.Button(label=_("Start"))
            start_btn.add_css_class("esxi-success-btn")
            start_btn.connect("clicked", lambda btn: self._on_start_vm(vm.id, btn))
            actions_box.append(start_btn)

            console_btn = Gtk.Button(label=_("Open Console"))
            console_btn.add_css_class("esxi-toolbar-btn")
            console_btn.set_sensitive(False)
            console_btn.set_tooltip_text(_("VM must be running to open console"))
            actions_box.append(console_btn)

        edit_btn = Gtk.Button(label=_("Edit Settings"))
        edit_btn.add_css_class("esxi-toolbar-btn")
        edit_btn.connect("clicked", lambda _btn: self._open_edit_vm_dialog(vm))
        actions_box.append(edit_btn)

        snapshot_btn = Gtk.Button(label=_("Snapshots"))
        snapshot_btn.add_css_class("esxi-toolbar-btn")
        snapshot_btn.connect("clicked", lambda _: self._show_snapshots(vm))
        actions_box.append(snapshot_btn)

        delete_btn = Gtk.Button(label=_("Delete"))
        delete_btn.add_css_class("esxi-danger-btn")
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
            (_("Boot Order"), " → ".join(vm.boot_order) if vm.boot_order else "cdrom → disk"),
            (_("vCPUs"), str(vm.vcpus)),
            (_("Memory"), f"{vm.memory_mb} MB ({_format_ram(vm.memory_mb)})"),
            (_("Disk Size"), f"{vm.disk_size_gb} GB"),
            (_("Network"), _(vm.network_mode.value.replace('-', ' ').title())),
            (
                _("NIC Model"),
                vm.nic_model.value if vm.network_mode == NetworkMode.USER_NAT else _("None"),
            ),
            (
                _("MAC Address"),
                (vm.mac_address or _("Auto")) if vm.network_mode == NetworkMode.USER_NAT else _("None"),
            ),
            (_("NAT Port Forwarding Rules"), str(len(vm.port_forwards))),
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
        self._select_nav_item("host")
        self._update_toolbar_sensitivity()

    # ------------------------------------------------------------------
    # Live UI Retranslation
    # ------------------------------------------------------------------

    def _retranslate_static_ui(self) -> None:
        self.set_title(_("LibreVM"))
        self.brand_title.set_text(_("LibreVM"))
        self.nav_toggle_btn.set_tooltip_text(
            _("Expand Navigator") if self._navigator_collapsed else _("Collapse Navigator")
        )

        self.nav_header_label.set_text(_("Navigator"))
        self.host_expand_btn.set_tooltip_text(_("Expand / Collapse Host"))
        nav_texts = {
            "vms": _("Virtual Machines"),
            "host": _("Host"),
            "host_manage": _("Manage"),
            "host_monitor": _("Monitor"),
            "storage": _("Storage"),
            "networking": _("Networking"),
            "settings": _("Settings"),
            "about": _("About"),
        }
        for nav_id, text in nav_texts.items():
            if nav_id in self._nav_labels:
                self._nav_labels[nav_id].set_text(text)
            if nav_id in self._nav_rows:
                self._nav_rows[nav_id].set_tooltip_text(text)

        self.toolbar_create_label.set_text(_("Create Virtual Machine"))
        self.toolbar_shutdown_label.set_text(_("Stop"))
        self.toolbar_reboot_label.set_text(_("Reboot"))
        self._update_toolbar_sensitivity()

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
            "",
        ]
        for labels in self._table_header_labels:
            for lbl, text in zip(labels, col_titles):
                lbl.set_text(text)

        self.manage_caps_card.header_label.set_text(_("System & Hypervisor Capabilities"))
        self.manage_firmware_card.header_label.set_text(_("Firmware (UEFI / OVMF)"))
        self.manage_settings_card.header_label.set_text(_("Host Configuration"))
        self.manage_logs_card.header_label.set_text(_("Logs & Diagnostics"))
        self.log_refresh_btn.set_label(_("Refresh"))
        self.log_copy_btn.set_label(_("Copy Log"))
        self.export_diag_btn.set_label(_("Export Diagnostics (.zip)"))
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

        # Settings page
        self.settings_theme_card.header_label.set_text(_("Theme"))
        self.settings_theme_desc.set_text(
            _("Choose how LibreVM looks. Changes apply immediately and are saved automatically.")
        )
        self.theme_buttons["system"].set_label(_("System"))
        self.theme_buttons["light"].set_label(_("Light"))
        self.theme_buttons["dark"].set_label(_("Dark"))
        self.settings_lang_card.header_label.set_text(_("Language"))
        self.settings_lang_desc.set_text(
            _("Select the interface language. Changes take effect immediately and persist across restarts.")
        )

        # About page
        self.about_card.header_label.set_text(_("About LibreVM"))
        self.about_desc_label.set_text(
            _(
                "Open-source Virtual Machine Manager powered by QEMU/KVM with a Rust core engine "
                "and an ESXi-inspired GTK4/Libadwaita desktop interface."
            )
        )
        self.about_ver_key.set_text(_("Version"))
        self.about_license_key.set_text(_("License"))
        self.about_repo_key.set_text(_("GitHub Repository"))

        self.detail_back_btn.set_tooltip_text(_("Back to Overview"))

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

    def _pause_vm_by_id(self, vm_id: str, button: Optional[Gtk.Button] = None) -> None:
        if button:
            button.set_sensitive(False)

        def on_done(success: bool, error: Optional[str]) -> None:
            if button:
                button.set_sensitive(True)
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                self._show_error(
                    _("Failed to pause VM: {}").format(error) if error else _("Failed to pause VM")
                )

        self.state.pause_vm(vm_id, callback=on_done)

    def _resume_vm_by_id(self, vm_id: str, button: Optional[Gtk.Button] = None) -> None:
        if button:
            button.set_sensitive(False)

        def on_done(success: bool, error: Optional[str]) -> None:
            if button:
                button.set_sensitive(True)
            if success:
                self.state.refresh_running_telemetry()
            if (
                self._current_detail_vm_id == vm_id
                and self.content_stack.get_visible_child_name() == "detail"
            ):
                self._refresh_vm_detail(vm_id)
            if not success:
                self._show_error(
                    _("Failed to resume VM: {}").format(error) if error else _("Failed to resume VM")
                )

        self.state.resume_vm(vm_id, callback=on_done)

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
        dialog = Adw.Dialog.new()
        dialog.set_child(self._build_snapshot_dialog_content(vm))
        dialog.present(self)

    def _build_snapshot_dialog_content(self, vm: VmConfig) -> Gtk.Widget:
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        main_box.set_margin_top(20)
        main_box.set_margin_bottom(20)
        main_box.set_margin_start(20)
        main_box.set_margin_end(20)
        main_box.set_size_request(580, 480)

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

        # Selected Snapshot Details Panel (Description + Hardware + Timestamp)
        detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        detail_box.add_css_class("librevm-info-banner")
        detail_label = Gtk.Label(
            label=_("Select a snapshot in the tree to view its notes and hardware summary.")
        )
        detail_label.set_halign(Gtk.Align.START)
        detail_label.set_xalign(0.0)
        detail_label.set_wrap(True)
        detail_box.append(detail_label)
        main_box.append(detail_box)

        action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_box.set_halign(Gtk.Align.END)

        edit_note_btn = Gtk.Button(label=_("Edit Note"))
        edit_note_btn.add_css_class("esxi-toolbar-btn")
        edit_note_btn.set_sensitive(False)
        edit_note_btn.connect("clicked", lambda _: self._on_edit_snapshot_note(vm, main_box))
        action_box.append(edit_note_btn)

        restore_btn = Gtk.Button(label=_("Restore"))
        restore_btn.add_css_class("esxi-primary-btn")
        restore_btn.set_sensitive(False)
        if vm.status != VmStatus.STOPPED:
            restore_btn.set_tooltip_text(_("VM must be stopped to restore snapshot"))
        restore_btn.connect("clicked", lambda _: self._on_restore_snapshot(vm, main_box))
        action_box.append(restore_btn)

        delete_btn = Gtk.Button(label=_("Delete"))
        delete_btn.add_css_class("esxi-danger-btn")
        delete_btn.set_sensitive(False)
        if vm.status != VmStatus.STOPPED:
            delete_btn.set_tooltip_text(_("VM must be stopped to delete snapshot"))
        delete_btn.connect("clicked", lambda _: self._on_delete_snapshot(vm, main_box))
        action_box.append(delete_btn)

        close_btn = Gtk.Button(label=_("Close"))
        close_btn.add_css_class("esxi-toolbar-btn")
        close_btn.connect("clicked", lambda _: self._close_snapshot_dialog(main_box))
        action_box.append(close_btn)

        main_box.append(action_box)

        main_box.vm = vm
        main_box.detail_label = detail_label
        main_box.edit_note_btn = edit_note_btn
        main_box.restore_btn = restore_btn
        main_box.delete_btn = delete_btn
        main_box.close_btn = close_btn
        main_box.create_btn = create_btn

        def on_row_selected(_listbox: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]) -> None:
            has_selection = row is not None and hasattr(row, "snapshot_name")
            is_stopped = main_box.vm.status == VmStatus.STOPPED
            main_box.edit_note_btn.set_sensitive(has_selection)
            main_box.restore_btn.set_sensitive(has_selection and is_stopped)
            main_box.delete_btn.set_sensitive(has_selection and is_stopped)

            if has_selection:
                snap_data = getattr(row, "snapshot_data", {}) or {}
                desc = snap_data.get("description") or _("No notes added.")
                created = snap_data.get("created_at") or _("Date unknown")
                hw = f"{snap_data.get('vcpus', vm.vcpus)} vCPU · {snap_data.get('memory_mb', vm.memory_mb)} MB · {str(snap_data.get('firmware', vm.firmware.value)).upper()}"
                main_box.detail_label.set_text(
                    f"{row.snapshot_name} — {hw}\n{_('Created: {}').format(created)}\n{_('Notes: {}').format(desc)}"
                )
            else:
                main_box.detail_label.set_text(
                    _("Select a snapshot in the tree to view its notes and hardware summary.")
                )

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
        for child in list(self.snapshot_list_box):
            self.snapshot_list_box.remove(child)

        dialog_box.restore_btn.set_sensitive(False)
        dialog_box.delete_btn.set_sensitive(False)
        if hasattr(dialog_box, "edit_note_btn"):
            dialog_box.edit_note_btn.set_sensitive(False)

        if not snapshots:
            empty_label = Gtk.Label(label=_("No snapshots yet. Create one to save VM state."))
            empty_label.add_css_class("dim-label")
            empty_label.set_halign(Gtk.Align.CENTER)
            empty_label.set_valign(Gtk.Align.CENTER)
            empty_label.set_margin_top(48)
            empty_label.set_margin_bottom(48)
            self.snapshot_list_box.append(empty_label)
            return

        tree_rows = build_snapshot_tree_rows(snapshots)
        for item in tree_rows:
            row = Gtk.ListBoxRow()
            row.add_css_class("esxi-table-row")
            prefix = item["prefix"]
            snap = item["snap"]

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_margin_top(5)
            box.set_margin_bottom(5)
            box.set_margin_start(10)
            box.set_margin_end(10)

            if prefix:
                tree_lbl = Gtk.Label(label=prefix)
                tree_lbl.add_css_class("monospace")
                tree_lbl.add_css_class("dim-label")
                box.append(tree_lbl)

            if item["kind"] == "current_state":
                row.set_selectable(False)
                icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
                icon.set_pixel_size(16)
                icon.add_css_class("success")
                box.append(icon)
                cur_lbl = Gtk.Label(label=_("Current State"))
                cur_lbl.add_css_class("esxi-metric-title")
                cur_lbl.add_css_class("status-running")
                cur_lbl.set_halign(Gtk.Align.START)
                box.append(cur_lbl)
                row.set_child(box)
                self.snapshot_list_box.append(row)
                continue

            row.snapshot_name = snap.get("name", "")
            row.snapshot_data = snap

            icon = Gtk.Image.new_from_icon_name("document-save-symbolic")
            icon.set_pixel_size(20)
            box.append(icon)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_hexpand(True)

            name_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            name_label = Gtk.Label(label=row.snapshot_name)
            name_label.add_css_class("esxi-vm-name")
            name_label.set_halign(Gtk.Align.START)
            name_line.append(name_label)
            if snap.get("is_current"):
                active_badge = Gtk.Label(label=_("Active Branch"))
                active_badge.add_css_class("esxi-badge")
                name_line.append(active_badge)
            text_box.append(name_line)

            desc = (snap.get("description") or "").strip()
            created_at = snap.get("created_at", "")
            sub_parts = []
            if desc:
                sub_parts.append(desc)
            sub_parts.append(_("Created: {}").format(created_at) if created_at else _("Date unknown"))
            details_label = Gtk.Label(label=" · ".join(sub_parts))
            details_label.add_css_class("dim-label")
            details_label.set_halign(Gtk.Align.START)
            details_label.set_ellipsize(3)
            text_box.append(details_label)

            box.append(text_box)
            row.set_child(box)
            self.snapshot_list_box.append(row)

    def _on_create_snapshot(self, vm: VmConfig, dialog_box: Gtk.Box) -> None:
        dialog = Adw.MessageDialog.new(
            self,
            _("Create Snapshot"),
            _("Enter a name and optional note for the snapshot:"),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_default_response("create")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)

        extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        extra.set_margin_top(8)
        extra.set_margin_bottom(8)
        extra.set_margin_start(12)
        extra.set_margin_end(12)

        entry = Gtk.Entry()
        entry.set_placeholder_text(_("Snapshot name (e.g., before-update)"))
        extra.append(entry)

        desc_entry = Gtk.Entry()
        desc_entry.set_placeholder_text(_("Description / Notes (optional)"))
        extra.append(desc_entry)
        dialog.set_extra_child(extra)

        def on_response(_dlg, response):
            if response == "create":
                name = entry.get_text().strip()
                desc = desc_entry.get_text().strip()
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
                        msg = (
                            _("Failed to create snapshot: {}").format(error)
                            if error
                            else _("Failed to create snapshot")
                        )
                        self._show_error(msg)

                self.state.create_snapshot(vm.id, name, description=desc, callback=on_created)

        dialog.connect("response", on_response)
        dialog.present()

    def _on_edit_snapshot_note(self, vm: VmConfig, dialog_box: Gtk.Box) -> None:
        selected_row = self.snapshot_list_box.get_selected_row()
        if not selected_row or not hasattr(selected_row, "snapshot_name"):
            return
        snap_name = selected_row.snapshot_name
        snap_data = getattr(selected_row, "snapshot_data", {}) or {}

        dialog = Adw.MessageDialog.new(
            self,
            _("Edit Snapshot Note"),
            _("Update notes for snapshot '{}':").format(snap_name),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save Changes"))
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        entry = Gtk.Entry()
        entry.set_text(snap_data.get("description") or "")
        entry.set_placeholder_text(_("Description / Notes (optional)"))
        entry.set_margin_top(10)
        entry.set_margin_bottom(10)
        entry.set_margin_start(12)
        entry.set_margin_end(12)
        dialog.set_extra_child(entry)

        def on_response(_dlg, response):
            if response == "save":
                new_desc = entry.get_text().strip()

                def on_edited(success: bool, error: Optional[str]) -> None:
                    if success:
                        self.state.list_snapshots(
                            vm.id,
                            callback=lambda snaps: self._populate_snapshot_list(snaps, dialog_box),
                        )
                    else:
                        msg = (
                            _("Failed to update snapshot note: {}").format(error)
                            if error
                            else _("Failed to update snapshot note")
                        )
                        self._show_error(msg)

                self.state.edit_snapshot(vm.id, snap_name, new_desc, callback=on_edited)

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
                        msg = (
                            _("Failed to restore snapshot: {}").format(error)
                            if error
                            else _("Failed to restore snapshot")
                        )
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
                        msg = (
                            _("Failed to delete snapshot: {}").format(error)
                            if error
                            else _("Failed to delete snapshot")
                        )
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
        self._window: Optional[LibreVMWindow] = None
        self.connect("activate", self.on_activate)

    def on_activate(self, app: Adw.Application) -> None:
        if self._window is not None and not getattr(self._window, "_destroyed", False):
            self._window.present()
            return
        window = LibreVMWindow(app)
        self._window = window
        window.connect("destroy", self._on_window_destroyed)
        window.present()

    def _on_window_destroyed(self, _window: Gtk.Window) -> None:
        self._window = None


def _set_windows_app_user_model_id() -> None:
    """Set explicit Windows AppUserModelID for proper taskbar icon & grouping."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("winexee.LibreVM")
        except Exception:
            pass


def main() -> int:
    _set_windows_app_user_model_id()
    # Load saved user language preference (or system locale) BEFORE constructing any widgets
    setup_gettext(resolve_startup_language())
    app = LibreVMApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
