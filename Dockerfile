FROM rust:1.93-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    pkg-config \
    gettext \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY Cargo.toml Cargo.lock* ./
COPY crates ./crates
COPY po ./po

RUN cargo build --workspace --release \
    && for lang in en tr; do \
        mkdir -p "/app/locale/${lang}/LC_MESSAGES" \
        && msgfmt --check -o "/app/locale/${lang}/LC_MESSAGES/librevm.mo" "po/${lang}.po"; \
    done

FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgtk-4-1 \
    libadwaita-1-0 \
    libglib2.0-0 \
    qemu-system-x86 \
    qemu-utils \
    ovmf \
    xorriso \
    python3 \
    python3-gi \
    gir1.2-gtk-4.0 \
    gir1.2-adw-1 \
    dbus \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/target/release/librevm-core /usr/bin/librevm-core
COPY --from=builder /app/locale /usr/share/locale
COPY usr/share/librevm /usr/share/librevm
COPY usr/bin/librevm /usr/bin/librevm
COPY usr/share/applications/librevm.desktop /usr/share/applications/librevm.desktop
COPY usr/share/icons/hicolor/scalable/apps/librevm.svg /usr/share/icons/hicolor/scalable/apps/librevm.svg

RUN chmod +x /usr/bin/librevm /usr/bin/librevm-core

ENV PYTHONPATH=/usr/share/librevm

ENTRYPOINT ["/usr/bin/librevm"]
CMD ["--gui"]
