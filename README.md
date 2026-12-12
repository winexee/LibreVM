# LibreVM

> **Status:** Early Development (`v0.1.0-dev`) — Core architecture and UI scaffolding are currently under active development.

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
  - `qemu-system-x86` & `qemu-utils` (`qemu-img`)
  - `gtk4` (`>= 4.12`) & `libadwaita` (`>= 1.4`)
- **Build Dependencies:**
  - Rust toolchain (`rustc` & `cargo >= 1.82`)

---

## Building from Source

```bash
git clone [https://github.com/winexee/librevm.git](https://github.com/winexee/librevm.git)
cd librevm
cargo build --release
