#!/usr/bin/env bash
# Build a self-contained offline Debian package (.deb) for LibreVM.
# Usage: packaging/deb/build-offline-deb.sh <version> <distro_tag>
# Example: packaging/deb/build-offline-deb.sh 1.4.0 ubuntu2404
# Output:  dist/librevm_<version>-1_amd64_<distro_tag>.deb

set -euo pipefail

VERSION="${1:-1.4.0}"
DISTRO_TAG="${2:-ubuntu2404}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
OUT_DIR="${REPO_ROOT}/dist"
OUT_DEB="${OUT_DIR}/librevm_${VERSION}-1_amd64_${DISTRO_TAG}.deb"

WORK_DIR="$(mktemp -d)"
PKG_DIR="${WORK_DIR}/librevm_${VERSION}-1_amd64"
cleanup() {
    rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

mkdir -p "${OUT_DIR}" "${PKG_DIR}/DEBIAN"
mkdir -p \
    "${PKG_DIR}/usr/bin" \
    "${PKG_DIR}/usr/share/librevm" \
    "${PKG_DIR}/usr/share/applications" \
    "${PKG_DIR}/usr/share/icons/hicolor/scalable/apps" \
    "${PKG_DIR}/opt/librevm/bin" \
    "${PKG_DIR}/opt/librevm/lib/girepository-1.0" \
    "${PKG_DIR}/opt/librevm/lib/python3/dist-packages" \
    "${PKG_DIR}/opt/librevm/share/OVMF" \
    "${PKG_DIR}/opt/librevm/share/qemu" \
    "${PKG_DIR}/opt/librevm/share/librevm"

echo "==> Building librevm-core (${VERSION}, ${DISTRO_TAG})..."
cd "${REPO_ROOT}"
if [ -f Cargo.lock ]; then
    cargo build --release --locked --workspace
else
    cargo build --release --workspace
fi

echo "==> Compiling gettext localization catalogs..."
for lang in en tr; do
    mkdir -p \
        "${PKG_DIR}/usr/share/locale/${lang}/LC_MESSAGES" \
        "${PKG_DIR}/opt/librevm/share/locale/${lang}/LC_MESSAGES"
    msgfmt --check -o "${PKG_DIR}/usr/share/locale/${lang}/LC_MESSAGES/librevm.mo" "po/${lang}.po"
    cp -f "${PKG_DIR}/usr/share/locale/${lang}/LC_MESSAGES/librevm.mo" \
        "${PKG_DIR}/opt/librevm/share/locale/${lang}/LC_MESSAGES/librevm.mo"
done

echo "==> Installing standard LibreVM files..."
install -Dm755 "usr/bin/librevm" "${PKG_DIR}/usr/bin/librevm"
install -Dm755 "target/release/librevm-core" "${PKG_DIR}/usr/bin/librevm-core"
install -Dm755 "target/release/librevm-core" "${PKG_DIR}/opt/librevm/bin/librevm-core"

install -Dm644 "usr/share/librevm/__init__.py" "${PKG_DIR}/usr/share/librevm/__init__.py"
install -Dm755 "usr/share/librevm/librevm_gui.py" "${PKG_DIR}/usr/share/librevm/librevm_gui.py"
install -Dm644 "usr/share/librevm/librevm_state.py" "${PKG_DIR}/usr/share/librevm/librevm_state.py"
install -Dm644 "usr/share/librevm/librevm.svg" "${PKG_DIR}/usr/share/librevm/librevm.svg"
install -Dm644 "usr/share/librevm/librevm.png" "${PKG_DIR}/usr/share/librevm/librevm.png"

install -Dm644 "usr/share/librevm/__init__.py" "${PKG_DIR}/opt/librevm/share/librevm/__init__.py"
install -Dm755 "usr/share/librevm/librevm_gui.py" "${PKG_DIR}/opt/librevm/share/librevm/librevm_gui.py"
install -Dm644 "usr/share/librevm/librevm_state.py" "${PKG_DIR}/opt/librevm/share/librevm/librevm_state.py"
install -Dm644 "usr/share/librevm/librevm.svg" "${PKG_DIR}/opt/librevm/share/librevm/librevm.svg"
install -Dm644 "usr/share/librevm/librevm.png" "${PKG_DIR}/opt/librevm/share/librevm/librevm.png"

install -Dm644 "usr/share/applications/librevm.desktop" \
    "${PKG_DIR}/usr/share/applications/librevm.desktop"
install -Dm644 "usr/share/icons/hicolor/scalable/apps/librevm.svg" \
    "${PKG_DIR}/usr/share/icons/hicolor/scalable/apps/librevm.svg"
for icon_sz in 16 24 32 48 64 128 256; do
    install -Dm644 "usr/share/icons/hicolor/${icon_sz}x${icon_sz}/apps/librevm.png" \
        "${PKG_DIR}/usr/share/icons/hicolor/${icon_sz}x${icon_sz}/apps/librevm.png"
done

echo "==> Bundling runtime binaries into /opt/librevm/bin..."
for req_bin in qemu-system-x86_64 qemu-img xorriso; do
    bin_path="$(command -v "${req_bin}" || true)"
    if [ -z "${bin_path}" ]; then
        echo "ERROR: Required runtime binary not found: ${req_bin}" >&2
        exit 1
    fi
    install -Dm755 "${bin_path}" "${PKG_DIR}/opt/librevm/bin/${req_bin}"
done

for opt_bin in spicy remote-viewer; do
    bin_path="$(command -v "${opt_bin}" || true)"
    if [ -n "${bin_path}" ]; then
        install -Dm755 "${bin_path}" "${PKG_DIR}/opt/librevm/bin/${opt_bin}"
    fi
done

echo "==> Bundling OVMF firmware and QEMU BIOS/ROM data..."
for ovmf_dir in /usr/share/OVMF /usr/share/ovmf; do
    if [ -d "${ovmf_dir}" ]; then
        while IFS= read -r -d '' fd_file; do
            cp -fL "${fd_file}" "${PKG_DIR}/opt/librevm/share/OVMF/$(basename "${fd_file}")"
        done < <(find "${ovmf_dir}" -maxdepth 2 -type f -o -type l | grep -z '\.fd$' || true)
    fi
done

for data_dir in /usr/share/qemu /usr/share/seabios /usr/share/ipxe; do
    if [ -d "${data_dir}" ]; then
        cp -aL "${data_dir}/." "${PKG_DIR}/opt/librevm/share/qemu/" 2>/dev/null || true
    fi
done

echo "==> Bundling GObject Introspection typelibs and PyGObject bindings..."
for gi_dir in /usr/lib/x86_64-linux-gnu/girepository-1.0 /usr/lib/girepository-1.0; do
    if [ -d "${gi_dir}" ]; then
        cp -aL "${gi_dir}/." "${PKG_DIR}/opt/librevm/lib/girepository-1.0/" 2>/dev/null || true
    fi
done

for py_pkg in gi cairo pygtkcompat; do
    if [ -e "/usr/lib/python3/dist-packages/${py_pkg}" ]; then
        cp -a "/usr/lib/python3/dist-packages/${py_pkg}" \
            "${PKG_DIR}/opt/librevm/lib/python3/dist-packages/"
    fi
done
find "${PKG_DIR}/opt/librevm/lib/python3/dist-packages" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

is_excluded_lib() {
    local base="$1"
    case "${base}" in
        libc.so* | libm.so* | libdl.so* | libpthread.so* | librt.so* | libresolv.so* | \
        ld-linux* | linux-vdso* | \
        libGL.so* | libEGL.so* | libGLX.so* | libGLdispatch.so* | \
        libvulkan.so* | libdrm.so* | libgbm.so* | \
        libwayland-*.so* | libX11.so* | libX11-xcb.so* | libxcb*.so* | libXext.so*)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

copy_lib_file() {
    local lib_path="$1"
    local base
    base="$(basename "${lib_path}")"
    if is_excluded_lib "${base}"; then
        return 0
    fi
    if [ ! -e "${PKG_DIR}/opt/librevm/lib/${base}" ] && [ -r "${lib_path}" ]; then
        cp -fL "${lib_path}" "${PKG_DIR}/opt/librevm/lib/${base}"
    fi
}

collect_ldd_deps() {
    local target="$1"
    local line lib_path
    [ -f "${target}" ] || return 0
    while IFS= read -r line; do
        lib_path=""
        if [[ "${line}" =~ =\>[[:space:]]+(/[^[:space:]]+) ]]; then
            lib_path="${BASH_REMATCH[1]}"
        elif [[ "${line}" =~ ^[[:space:]]*(/[^[:space:]]+) ]]; then
            lib_path="${BASH_REMATCH[1]}"
        fi
        if [ -n "${lib_path}" ] && [ -f "${lib_path}" ]; then
            copy_lib_file "${lib_path}"
        fi
    done < <(ldd "${target}" 2>/dev/null || true)
}

echo "==> Collecting shared library dependencies into /opt/librevm/lib..."
for bin_file in "${PKG_DIR}/opt/librevm/bin/"*; do
    collect_ldd_deps "${bin_file}"
done

for lib_pattern in \
    "libgtk-4.so*" \
    "libadwaita-1.so*" \
    "libgirepository-1.0.so*" \
    "libgraphene-1.0.so*" \
    "libspice-client-gtk-3.0.so*" \
    "libspice-client-glib-2.0.so*"; do
    while IFS= read -r -d '' found_lib; do
        copy_lib_file "${found_lib}"
        collect_ldd_deps "${found_lib}"
    done < <(find /usr/lib/x86_64-linux-gnu -maxdepth 1 \( -type f -o -type l \) -name "${lib_pattern}" -print0 2>/dev/null || true)
done

while IFS= read -r -d '' py_so; do
    collect_ldd_deps "${py_so}"
done < <(find "${PKG_DIR}/opt/librevm/lib/python3/dist-packages" -type f -name '*.so' -print0 2>/dev/null || true)

# Second pass to capture transitive non-excluded dependencies
while IFS= read -r -d '' bundled_so; do
    collect_ldd_deps "${bundled_so}"
done < <(find "${PKG_DIR}/opt/librevm/lib" -maxdepth 1 -type f -name '*.so*' -print0 2>/dev/null || true)

INSTALLED_SIZE="$(du -sk "${PKG_DIR}" | awk '{print $1}')"

cat > "${PKG_DIR}/DEBIAN/control" <<EOF
Package: librevm
Version: ${VERSION}-1
Section: utils
Priority: optional
Architecture: amd64
Maintainer: LibreVM Developers <dev@librevm.org>
Installed-Size: ${INSTALLED_SIZE}
Depends: libc6, python3, dbus
Recommends: virt-viewer | spice-client-gtk | tigervnc-viewer
Homepage: https://github.com/winexee/LibreVM
Description: Virtual Machine Manager with ESXi-style GTK4/Libadwaita UI and Rust core
 LibreVM is an offline-first virtual machine manager powered by QEMU/KVM
 with a Rust core engine and an ESXi-inspired GTK4/Libadwaita desktop UI.
 .
 This offline package bundles QEMU, OVMF firmware, xorriso, SPICE client,
 GTK4/Libadwaita/PyGObject runtime libraries, and compiled localization
 catalogs under /opt/librevm for target distribution ${DISTRO_TAG}.
EOF

cat > "${PKG_DIR}/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
EOF
chmod 0755 "${PKG_DIR}/DEBIAN/postinst"

echo "==> Building ${OUT_DEB}..."
dpkg-deb --build --root-owner-group "${PKG_DIR}" "${OUT_DEB}"
ls -lh "${OUT_DEB}"
