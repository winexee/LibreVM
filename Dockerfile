FROM rust:1.93-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    pkg-config \
    libssl-dev \
    libgtk-4-dev \
    libadwaita-1-dev \
    libglib2.0-dev \
    qemu-system-x86 \
    qemu-utils \
    ovmf \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY Cargo.toml Cargo.lock ./
COPY crates ./crates

RUN cargo build --workspace --release

FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgtk-4-1 \
    libadwaita-1-0 \
    libglib2.0-0 \
    qemu-system-x86 \
    qemu-utils \
    ovmf \
    python3 \
    python3-gi \
    gir1.2-gtk-4.0 \
    gir1.2-adw-1 \
    dbus \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/target/release/librevm-core /usr/bin/librevm-core
COPY usr/share/librevm /usr/share/librevm
COPY usr/bin/librevm /usr/bin/librevm
COPY usr/share/applications/librevm.desktop /usr/share/applications/librevm.desktop

RUN chmod +x /usr/bin/librevm /usr/bin/librevm-core

ENV PYTHONPATH=/usr/share/librevm

ENTRYPOINT ["/usr/bin/librevm"]
CMD ["--gui"]