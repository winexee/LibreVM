# LibreVM

> **Status:** Release (`v1.2.0`) — Rust virtualization core, VMware ESXi Host Client-style GTK4/Libadwaita UI, offline `.deb` bundles, Windows installer, and EN/TR localization.

**LibreVM** is a modern, offline-first virtual machine manager built with **Rust** and **GTK4 / Libadwaita**. Inspired by the **VMware ESXi Host Client**, it combines a sharp rectangular frame, simplified dark-slate header, collapsible icon-only rail Navigator, live Multi-VM Status Table, modal VM creation & hardware editing dialogs, and bottom Recent Tasks monitor with independent multi-VM management and strict local isolation—with zero cloud account requirements.

[![Release: v1.2.0](https://img.shields.io/badge/Release-v1.2.0-1d70b8.svg)](https://github.com/winexee/LibreVM/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Linux](https://img.shields.io/badge/Platform-Linux%20(KVM)-lightgrey.svg)](#system-requirements)
[![UI: GTK4 / Libadwaita](https://img.shields.io/badge/UI-GTK4%20%2F%20Libadwaita-4a86cf.svg)](#architecture)

---

## Downloads (`v1.2.0`)

Pre-built offline installers and checksums are published on [GitHub Releases](https://github.com/winexee/LibreVM/releases/latest):

| Platform | Package | Direct Download |
| :--- | :--- | :--- |
| **Ubuntu 24.04 LTS (x86_64)** | Offline `.deb` bundle | [`librevm_1.2.0-1_amd64_ubuntu2404.deb`](https://github.com/winexee/LibreVM/releases/latest/download/librevm_1.2.0-1_amd64_ubuntu2404.deb) |
| **Debian 12 Bookworm (x86_64)** | Offline `.deb` bundle | [`librevm_1.2.0-1_amd64_debian12.deb`](https://github.com/winexee/LibreVM/releases/latest/download/librevm_1.2.0-1_amd64_debian12.deb) |
| **Debian 13 Trixie (x86_64)** | Offline `.deb` bundle | [`librevm_1.2.0-1_amd64_debian13.deb`](https://github.com/winexee/LibreVM/releases/latest/download/librevm_1.2.0-1_amd64_debian13.deb) |
| **Windows 10/11 (x64)** | Self-contained Inno Setup installer (bundled GTK4/Libadwaita UI runtime) | [`LibreVM-1.2.0-windows-x64-setup.exe`](https://github.com/winexee/LibreVM/releases/latest/download/LibreVM-1.2.0-windows-x64-setup.exe) |
| **Checksums** | SHA-256 manifest | [`SHA256SUMS.txt`](https://github.com/winexee/LibreVM/releases/latest/download/SHA256SUMS.txt) |

### Offline `.deb` Installation (Linux)

```bash
# Verify download integrity (optional)
sha256sum -c SHA256SUMS.txt --ignore-missing

# Install offline bundle (no external download of QEMU/OVMF/xorriso/Libadwaita required)
sudo dpkg -i librevm_1.2.0-1_amd64_*.deb
```

### Packaging & Platform Notes

- **Offline `/opt/librevm` Runtime Bundle:** The `.deb` packages bundle `librevm-core`, `qemu-system-x86_64`, `qemu-img`, `xorriso`, SPICE console viewer, OVMF UEFI firmware, QEMU BIOS/ROM data, GTK4/Libadwaita/PyGObject libraries & typelibs, and compiled `.mo` translations under `/opt/librevm`.
- **Host Components Intentionally Not Bundled:** For ABI and driver compatibility, `libc6`, Linux kernel `/dev/kvm`, host GPU/OpenGL/Vulkan/X11/Wayland drivers, `dbus`, and host `python3` are provided by the target host OS. Note that Debian 12 (Bookworm) ships Libadwaita 1.2 while some modern Libadwaita widgets target `>= 1.5` (Ubuntu 24.04 / Debian 13).
- **Windows x64 Status:** `LibreVM-1.2.0-windows-x64-setup.exe` bundles the windowless `librevm.exe` launcher (with embedded multi-size `librevm.ico` and single-instance mutex), `librevm-core.exe`, a self-contained MSYS2 UCRT64 Python + GTK4/Libadwaita runtime, and bundled x86_64 QEMU (`qemu-system-x86_64.exe`, `qemu-img.exe`, and EDK2 UEFI firmware `edk2-x86_64-code.fd` / `edk2-i386-vars.fd`). On Windows, `librevm-core` runs QEMU with **WHPX** hardware acceleration when Windows Hypervisor Platform is enabled (via `optionalfeatures.exe` or `DISM /online /Enable-Feature /FeatureName:HypervisorPlatform /All`; optional `LIBREVM_WHPX_IRQCHIP=off|on|split|default` override for Windows 10/11 tuning) or automatically falls back to multi-threaded **TCG** software emulation, controls VMs over localhost **TCP QMP** (`127.0.0.1`), enforces exclusive VM locks via Win32 `LockFileEx`, copies `edk2-i386-vars.fd` into a writable per-VM `OVMF_VARS.fd`, and opens native GTK/SDL (or localhost VNC) displays. Remaining platform notes: Linux KVM remains the fastest execution path; cloud-init `seed.iso` generation on Windows requires `xorriso` when unattended Linux credentials are provided; and Windows relies on per-user `%LOCALAPPDATA%` profile ACLs rather than POSIX `0600` file modes.

---

## Key Design Goals

- **Offline-First & Local-Only:** No online accounts, telemetry, or external cloud dependencies. Virtual machine profiles and credentials remain completely local and isolated from the host environment.
- **Refined VMware ESXi Host Client-Style UI:** Sharp rectangular frame (`border-radius: 0px`), simplified dark slate-navy header bar, collapsible **icon-only rail Navigator** (`Virtual Machines` list above `Host` with live status dots, vCPU/RAM/disk specs & inline Start/Stop/Console/Edit actions; collapsible `Host` -> `Manage` / `Monitor`; `Storage`, `Networking`, `Settings` with persisted Light/Dark/System theme & EN/TR language, and `About`), global **Action Toolbar**, **Multi-VM Live Status Table**, VirtualBox-style modal **New VM** & **Edit VM Settings** dialogs, and a pinned collapsible **Recent Tasks** panel.
- **Post-Creation Hardware Editing & Safe Disk Growth:** Modify stopped VM vCPU, RAM, firmware (`UEFI`/`BIOS`), ISO media (attach/replace/eject), and grow `qcow2` disks (`qemu-img resize`) via `librevm-core update` or the GUI Edit Settings dialog, while strictly blocking running-VM hardware edits and disk shrinking.
- **Direct QEMU / KVM Control:** Hardware-accelerated virtualization powered by QEMU and KVM with granular CPU, RAM, storage, and network configuration per machine.
- **Safe Host Hygiene:** Strict file permission enforcement, isolated VM storage directories, and clean process lifecycle management without leaving orphaned background processes.

---

## Architecture

| Layer | Technology | Responsibility |
| :--- | :--- | :--- |
| **Core & Process Engine** | Rust | VM lifecycle control, QEMU/KVM argument generation, `qemu-img` disk operations, and state/telemetry tracking |
| **Desktop Interface** | GTK4 & Libadwaita | Overview dashboard, collapsible navigation sidebar, VM creation wizard, and live resource monitors |
| **Hypervisor Backend** | QEMU / KVM | Full hardware-assisted virtualization (`x86_64` / `aarch64` guests) |

---

## System Requirements

- **OS:** Modern Linux distribution (Ubuntu 24.04+, Debian 13+, Fedora, Arch Linux)
- **Hardware:** CPU with hardware virtualization support (`Intel VT-x` or `AMD-V`) and `/dev/kvm` access
- **Runtime Dependencies:**
  - `qemu-system-x86`, `qemu-utils` (`qemu-img`), `ovmf`, `xorriso`
  - `gtk4` (`>= 4.12`), `libadwaita` (`>= 1.5`), `python3` (`>= 3.10`), `python3-gi`
- **Build Dependencies:**
  - Rust toolchain (`rustc` & `cargo >= 1.82`)
  - `gettext` (`msgfmt` for compiling translation catalogs)

---

## Building from Source

```bash
git clone https://github.com/winexee/librevm.git
cd librevm
cargo build --release
```

The resulting binary will be at `target/release/librevm-core`. The launcher script and GUI are installed via packaging.

---

## Project Structure

```
librevm/
├── Cargo.toml                          # Workspace root
├── crates/
│   └── librevm-core/                   # Rust core library & CLI
│       ├── Cargo.toml
│       ├── src/
│       │   ├── lib.rs                  # Public API exports
│       │   ├── main.rs                 # JSON CLI entry point
│       │   ├── sys.rs                  # Hardware/KVM detection
│       │   ├── storage.rs              # Secure XDG storage & permissions
│       │   ├── model.rs                # VM config model (vm.toml)
│       │   ├── disk.rs                 # qemu-img disk & snapshot ops
│       │   ├── identity.rs             # Offline NoCloud identity (cidata)
│       │   └── hypervisor.rs           # QEMU process & QMP management
│       └── tests/
│           └── integration.rs          # Rust integration tests
├── usr/
│   ├── bin/librevm                     # POSIX shell launcher (supports /opt/librevm bundles)
│   └── share/
│       ├── librevm/                    # Python GTK4/Libadwaita GUI
│       │   ├── __init__.py             # Package version (1.2.0)
│       │   ├── librevm.svg             # Monochrome application icon
│       │   ├── librevm_state.py        # State cache, task tracker & IPC
│       │   └── librevm_gui.py          # ESXi-style GTK4/Libadwaita UI
│       ├── applications/
│       │   └── librevm.desktop         # Desktop entry
│       └── icons/hicolor/scalable/apps/
│           └── librevm.svg             # Hicolor monochrome icon
├── packaging/
│   ├── deb/                            # Debian/Ubuntu packaging & build-offline-deb.sh
│   ├── arch/PKGBUILD                   # Arch Linux PKGBUILD
│   └── windows/                        # Windows Inno Setup (librevm.iss) & librevm.cmd
├── po/
│   ├── en.po                           # English translation catalog (263 messages)
│   └── tr.po                           # Turkish translation catalog (263 messages)
├── tests/
│   ├── gui_smoke.py                    # GTK4 ESXi UI smoke test
│   └── test_state.py                   # Python state & task unit tests
├── .github/workflows/
│   ├── ci.yml                          # GitHub Actions CI pipeline
│   └── release.yml                     # Multi-distro offline .deb + Windows release pipeline
└── Dockerfile                          # Container build
```

---

## Core Components

### `librevm-core` (Rust)

The core provides a **JSON CLI** for all VM operations, designed for consumption by the Python GUI:

```bash
librevm-core --json host-info
librevm-core --json list
librevm-core --json create --name "My VM" --vcpus 4 --memory-mb 4096
librevm-core --json update --id <vm-id> --vcpus 6 --memory-mb 8192 --disk-size-gb 40 --firmware uefi --iso /path/to/os.iso
librevm-core --json update --id <vm-id> --eject-iso
librevm-core --json start --id <vm-id>
librevm-core --json stop --id <vm-id>
librevm-core --json snapshot --id <vm-id> create --name "snapshot-1"
librevm-core --json telemetry --id <vm-id>
```

**Key modules:**
- `sys.rs` – Host CPU/RAM, `/dev/kvm`, QEMU/OVMF detection
- `storage.rs` – XDG dirs (`~/.local/share/librevm/vms`), `0700` perms, symlink/path traversal protection
- `model.rs` – `vm.toml` schema with validation
- `disk.rs` – `qemu-img` create/info/resize/snapshot (no shell injection)
- `identity.rs` – NoCloud `user-data`/`meta-data` + seed ISO generation
- `hypervisor.rs` – QEMU arg building, daemonized process, QMP `query-status`/`system_powerdown`

### `usr/share/librevm` (Python GTK4/Libadwaita)

- `librevm_state.py` – Thread-safe state cache, background `librevm-core` subprocess calls, per-VM runtime tracking (`vm_displays`, `vm_started_at`, `reboot_vm`), live `TaskRecord` / `recent_tasks` monitoring, and GLib idle callbacks
- `librevm_gui.py` – Refined VMware ESXi Host Client-style desktop UI with:
  - **Rectangular Frame & Simplified Header:** Sharp rectangular window corners (`border-radius: 0px`) with `librevm.svg` logo, `LibreVM` brand title, Navigator rail toggle on the left, and native window controls on the right
  - **Icon-Only Rail Navigator:** Collapses smoothly to a `~54px` icon-only rail with tooltips; places created **Virtual Machines** above **Host** (status dot, vCPU/RAM/disk summary, inline Start/Stop/Console/Edit actions), adds a collapsible `Host` (`▸`/`▾`) tree (`Manage`, `Monitor`), `Storage`, `Networking`, `Settings` (Theme + Language persistence), and `About`
  - **Action Toolbar & Multi-VM Table:** `+ Create / Register VM`, `Shut down`, `Reboot`, `Refresh`, and `Actions` popover (`Start`, `Force Stop`, `Open Console`, `Edit Settings`, `Snapshots`, `View Details`, `Delete`) alongside the 8-column multi-selection VM table
  - **Recent Tasks Panel:** Pinned collapsible 6-column live task log (`Task`, `Target`, `Initiator`, `Queued / Started`, `Result`, `Completed`)
  - **Modal Dialogs & Snapshots:** Separate VirtualBox-style modal **Create New Virtual Machine** window (General, Hardware with colored RAM safety bar, Storage, optional Linux cloud-init) and **Edit VM Settings** dialog, plus VM details and snapshot manager
  - **i18n & Startup Locale:** Full EN/TR gettext catalogs (263 translated messages) loaded before widget creation from saved user settings or OS locale (including Windows `Turkish_*` / `tr_*`), with instant runtime switching from Settings

### `usr/bin/librevm` (POSIX Shell)

```sh
#!/bin/sh
# shellcheck --severity=style compliant
# Delegates to librevm-core (CLI) or librevm_gui (GUI)
```

---

## VM Configuration (`vm.toml`)

```toml
id = "uuid-v4"
name = "Ubuntu Server"
os_type = "linux"
vcpus = 4
memory_mb = 4096
disk_size_gb = 30
network_mode = "user-nat"
firmware = "uefi"
iso_path = "/home/user/ubuntu.iso"
identity = { username = "user", password_hash = "$6$...", hostname = "ubuntu-vm", authorized_keys = [] }
created_at = "2024-01-15T10:30:00Z"
updated_at = "2024-01-15T10:30:00Z"
last_state = "stopped"
```

---

## Offline Identity (NoCloud / `cidata`)

Each VM gets an isolated local user without host credential leakage:

- `user-data` – `cloud-config` with username, hashed password, hostname, SSH keys
- `meta-data` – instance-id + local-hostname
- `seed.iso` – Generated via `xorriso`/`genisoimage` attached as secondary CDROM
- Guest consumes on first boot via cloud-init → fully configured local account

---

## Testing

```bash
# Rust
cargo test --workspace

# Python syntax
python3 -m py_compile usr/share/librevm/*.py tests/*.py

# Python unit tests
python3 -m pytest tests/test_state.py -v

# GUI smoke test (headless)
NO_AT_BRIDGE=1 GSK_RENDERER=cairo xvfb-run -a -s "-screen 0 1280x800x24" dbus-run-session -- python3 -m pytest tests/gui_smoke.py -v

# Shell
shellcheck --severity=style usr/bin/librevm
```

---

## CI Pipeline (`.github/workflows/ci.yml`)

1. **Rust** – `cargo fmt --all -- --check`, `cargo clippy -D warnings`, `cargo test`
2. **Shell** – `shellcheck --severity=style usr/bin/librevm`
3. **Localization** – `msgfmt --check` validation on `po/*.po`
4. **Python** – Syntax check, unit tests, headless GUI smoke test via `xvfb-run` + `dbus-run-session`
5. **Build** – Release binary verification (`--json host-info` & `list`)
6. **Docker** – Container build & CLI smoke test (`--cli --json host-info`)

---

## License

MIT License — see [LICENSE](LICENSE) for details.

---

## Contributing

Issues and PRs welcome. Please run the full test suite locally before submitting.