# LibreVM

> **Status:** Active Development (`v0.2.0`) — Core virtualization engine, GTK4/Libadwaita UI, packaging, and localization.

**LibreVM** is a modern, offline-first virtual machine manager for Linux built with **Rust** and **GTK4 / Libadwaita**. Inspired by classic hypervisor workflows, it combines a clean, distraction-free monochrome interface with independent multi-VM management and strict local isolation—with zero cloud account requirements.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Linux](https://img.shields.io/badge/Platform-Linux%20(KVM)-lightgrey.svg)](#system-requirements)
[![UI: GTK4 / Libadwaita](https://img.shields.io/badge/UI-GTK4%20%2F%20Libadwaita-4a86cf.svg)](#architecture)

---

## Key Design Goals

- **Offline-First & Local-Only:** No online accounts, telemetry, or external cloud dependencies. Virtual machine profiles and credentials remain completely local and isolated from the host environment.
- **Clean, Monochrome GTK4 / Libadwaita UI:** A structured single-screen system overview dashboard paired with a collapsible sidebar for effortless multi-VM switching, supporting Light, Dark, and System themes.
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
│   ├── bin/librevm                     # POSIX shell launcher
│   └── share/
│       ├── librevm/                    # Python GTK4/Libadwaita GUI
│       │   ├── __init__.py
│       │   ├── librevm_state.py        # State management & IPC
│       │   └── librevm_gui.py          # Adw.NavigationSplitView UI
│       ├── applications/
│       │   └── librevm.desktop         # Desktop entry
│       └── icons/hicolor/scalable/apps/
│           └── librevm.svg             # Monochrome application icon
├── packaging/
│   ├── deb/                            # Debian/Ubuntu packaging (symlink/copy to debian/)
│   └── arch/PKGBUILD                   # Arch Linux PKGBUILD
├── po/
│   ├── en.po                           # English translation catalog
│   └── tr.po                           # Turkish translation catalog
├── tests/
│   ├── gui_smoke.py                    # GTK4 window smoke test
│   └── test_state.py                   # Python unit tests
├── .github/workflows/ci.yml            # GitHub Actions CI pipeline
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

- `librevm_state.py` – Thread-safe state cache, background `librevm-core` subprocess calls, GLib idle callbacks
- `librevm_gui.py` – `Adw.NavigationSplitView` with:
  - **Sidebar:** Searchable VM list with status badges
  - **Overview:** Host KVM status, VM counts, CPU/Memory/KVM resource cards
  - **Wizard:** Full VM creation (ISO, CPU/RAM/Disk sliders, Network mode, Local identity)
  - **Detail:** Start/Stop/Force-Stop/Snapshots/Delete actions, spec grid
  - **Theming:** Light/Dark/System via `Adw.StyleManager`
  - **i18n:** Gettext with TR/EN support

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