# LibreVM — Modern Sanal Makine Yöneticisi

[English Version](README.md) | **Türkçe**

LibreVM, katmanlı mimari ile geliştirilmiş modern, güvenli ve kullanıcı dostu bir sanal makine yöneticisidir.

## 🏗️ Mimari

| Katman | Teknoloji | Sorumluluk |
|--------|-----------|------------|
| **Çekirdek** | Rust 1.82+ | KVM/QEMU yönetimi, güvenli depolama, disk/snapshot işlemleri, offline kimlik sağlayıcı |
| **Masaüstü Arayüzü** | Python 3.10+, GTK4, Libadwaita 1.5+ | Adw.NavigationSplitView tabanlı profesyonel gri/antrasit temalı arayüz |
| **Sistem Entegrasyonu** | POSIX Shell | Başlatıcı betik, masaüstü girişi, uygulama simgesi, CLI argüman yönlendirme |
| **Test & CI** | GitHub Actions | `cargo fmt/clippy/test`, `shellcheck`, `msgfmt --check`, headless GUI testleri (xvfb/dbus) |

## ✨ Özellikler

### Sanallaştırma Motoru (Rust Çekirdeği)
- **Donanım Tespiti**: CPU çekirdek sayısı, RAM (MiB), `/dev/kvm` erişimi, QEMU ikilileri, OVMF UEFI firmware yolları
- **Güvenli Depolama**: XDG uyumlu dizinler (`~/.local/share/librevm/vms`, `~/.config/librevm`) 0700 izinleriyle; symlink ve path traversal koruması
- **VM Yapılandırması**: `vm.toml` şeması (ID, ad, OS türü, vCPU, RAM, disk, ağ modu: `isolated`/`user-nat`, UEFI/BIOS, ISO yolu, yerel kimlik profili)
- **Disk Yönetimi**: `qcow2` oluşturma, bilgi okuma, genişletme, snapshot (oluştur/listele/uygula/sil) — `qemu-img` JSON API ile
- **Çevrimdışı Kimlik**: NoCloud (`cidata`) `user-data`/`meta-data` ve `seed.iso` (SHA-512 crypt, 16 karakter rastgele tuz)
- **QEMU Süreç Yönetimi**: Güvenli argüman üretimi, süreç grubu (`setsid`), QMP Unix soketi, temiz ACPI kapatma, zorla durdurma, yetim süreç koruması
- **JSON CLI**: `librevm-core --json <komut>` ile tipli veri alışverişi (`host-info`, `list`, `create`, `start`, `stop`, `delete`, `snapshot`, `telemetry`)

### Masaüstü Arayüzü (Python GTK4/Libadwaita)
- **Genişletilebilir Sol Navigasyon**: VM listesi, durum rozetleri (Çalışıyor/Durduruldu/Hata), hızlı arama
- **Sistem Genel Bakış Paneli**: Host KVM durumu, toplam/aktif VM sayısı, canlı CPU/RAM göstergeleri
- **Çoklu VM Kontrol**: Yeni VM sihirbazı (ISO seçimi, CPU/RAM/Disk kaydırıcıları, ağ izolasyonu, yerel kullanıcı/parola)
- **Konsol Erişimi**: SPICE üzerinden `remote-viewer`, `spicy`, `virt-viewer` (VNC için `vncviewer`) ile "Konsolu Aç" düğmesi
- **Snapshot Yönetimi**: Oluştur/Geri Yükle/Sil düğmeleri, onay diyaloğu, yalnızca durdurulmuş VM'lerde etkin
- **Tema & Dil**: Açık/Koyu/Sistem teması (`Adw.StyleManager`); Türkçe/İngilizce anlık dil geçişi (`gettext`)
- **Arka Plan İş Parçacıkları**: Uzun süreli işlemlerde arayüz donmaz (`threading` + `GLib.idle_add`), anlaşılır hata toast'ları

### Sistem Entegrasyonu
- `usr/bin/librevm`: `shellcheck --severity=style` uyumlu başlatıcı (yerel `target/release|debug` ve sistem yolları)
- `usr/share/applications/librevm.desktop`: Masaüstü girişi

## 📦 Kurulum

### Geliştirme Ortamından (Kaynak Kod)
```bash
# Rust çekirdeğini derle
cargo build --release --workspace

# Python modülleri zaten kaynak ağacında
# Başlatıcı betik: usr/bin/librevm
# Masaüstü girişi: usr/share/applications/librevm.desktop
```

### Debian/Ubuntu (.deb)
```bash
# Paketleme dizini: packaging/deb/ (dpkg-buildpackage öncesi kök dizine debian/ olarak kopyalayın veya sembolik bağ oluşturun)
ln -s packaging/deb debian
dpkg-buildpackage -us -uc
# Çalışma zamanı bağımlılıkları: python3, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.5), qemu-system-x86, qemu-utils, ovmf, xorriso, dbus, xdg-utils
# Derleme bağımlılıkları: cargo, rustc, gettext, debhelper-compat (= 13)
# Önerilen: virt-viewer | spice-client-gtk | remote-viewer | tigervnc-viewer
```

### Arch Linux (PKGBUILD)
```bash
# Paketleme dizini: packaging/arch/
# Çalışma zamanı bağımlılıkları: python, python-gobject, gtk4, libadwaita>=1.5, qemu-system-x86, qemu-utils, ovmf, xorriso, dbus, xdg-utils
# Derleme bağımlılıkları: cargo, rust, gettext
```

## 🚀 Kullanım

```bash
# GUI başlat
librevm

# CLI modu (Rust çekirdeğine doğrudan; --json ile JSON çıktısı)
librevm --cli --json host-info
librevm --cli --json list
librevm --cli --json create --name "Ubuntu VM" --os-type linux --vcpus 4 --memory-mb 4096 --disk-size-gb 30 --iso-path /path/to/ubuntu.iso
librevm --cli --json start --id <vm-id>
librevm --cli --json stop --id <vm-id> [--force]
librevm --cli --json delete --id <vm-id>
librevm --cli --json snapshot --id <vm-id> create --name "before-update"
librevm --cli --json snapshot --id <vm-id> list
librevm --cli --json snapshot --id <vm-id> apply --name "before-update"
librevm --cli --json snapshot --id <vm-id> delete --name "before-update"
librevm --cli --json telemetry --id <vm-id>
librevm --cli --json disk-info --id <vm-id>
```

## 🔧 Geliştirme

### Gereksinimler
- Rust 1.82+ (`rustup` önerilir)
- Python 3.10+ ve `gi` (GTK4 4.12+, Libadwaita 1.5+)
- QEMU/KVM, OVMF, xorriso, `gettext` (`msgfmt`)
- `shellcheck` (betik linting)

### Testleri Çalıştırma
```bash
# Rust testleri
cargo test --workspace

# Python sözdizimi ve birim testleri
python3 -m py_compile usr/share/librevm/*.py tests/*.py
python3 -m pytest tests/test_state.py -v

# Çeviri dosyalarının doğrulanması
for po in po/*.po; do msgfmt --check -o /dev/null "$po"; done

# Shell betik linting
shellcheck --severity=style usr/bin/librevm

# Headless GUI testleri
NO_AT_BRIDGE=1 GSK_RENDERER=cairo xvfb-run -a -s "-screen 0 1280x800x24" dbus-run-session -- python3 -m pytest tests/gui_smoke.py -v
```

### Kod Standartları
```bash
# Biçimlendirme kontrolü
cargo fmt --all -- --check

# Clippy linting (hata olarak)
cargo clippy --workspace --all-targets -- -D warnings
```

## 📁 Proje Yapısı

```
librevm/
├── Cargo.toml                          # Cargo workspace
├── crates/librevm-core/                # Rust çekirdeği
│   ├── Cargo.toml
│   ├── src/
│   │   ├── lib.rs                      # Kütüphane kökü
│   │   ├── main.rs                     # JSON CLI giriş noktası
│   │   ├── sys.rs                      # Donanım/KVM/OVMF tespiti
│   │   ├── storage.rs                  # Güvenli XDG depolama, atomik yazım
│   │   ├── model.rs                    # VM yapılandırma modeli (serde)
│   │   ├── disk.rs                     # qemu-img disk/snapshot yönetimi
│   │   ├── identity.rs                 # NoCloud cidata, SHA-512 crypt, seed ISO
│   │   └── hypervisor.rs               # QEMU argümanları, QMP, SPICE, süreç yönetimi
│   └── tests/integration.rs            # Entegrasyon testleri
├── usr/share/librevm/                  # Python GUI modülleri
│   ├── __init__.py                     # Paket sürümü (0.2.0)
│   ├── librevm_gui.py                  # Ana GTK4/Libadwaita penceresi
│   └── librevm_state.py                # Thread-safe durum önbelleği, IPC
├── usr/bin/librevm                     # POSIX Shell başlatıcı
├── usr/share/applications/librevm.desktop
├── usr/share/icons/hicolor/scalable/apps/librevm.svg
├── tests/
│   ├── gui_smoke.py                    # Headless GUI duman testleri
│   └── test_state.py                   # Python durum birim testleri
├── packaging/
│   ├── deb/                            # Debian/Ubuntu paketleme
│   │   ├── control, rules, changelog, copyright
│   │   └── (debian/ olarak kopyalanıp dpkg-buildpackage ile .deb üretir)
│   └── arch/PKGBUILD                   # Arch Linux paketleme
├── po/
│   ├── tr.po                           # Türkçe çeviri (gettext)
│   └── en.po                           # İngilizce şablon
├── Dockerfile                          # Konteyner derlemesi
├── .github/workflows/ci.yml            # GitHub Actions CI
├── README.md                           # İngilizce belgeler
├── README.tr.md                        # Bu dosya
└── LICENSE                             # MIT Lisansı
```

## 🔒 Güvenlik

- **Depolama İzolasyonu**: Tüm VM verileri `~/.local/share/librevm/vms/<id>/` altında 0700 izinleriyle
- **Symlink Koruması**: `symlink_metadata` ve `O_NOFOLLOW` ile sembolik bağlantı takibi engellenir
- **Path Traversal**: `..` içeren yollar reddedilir
- **Parola Güvenliği**: CLI argümanı olarak **asla** geçirilmez; `stdin` (`--password-stdin`) ile alınır
- **SHA-512 Crypt**: Linux `/etc/shadow` uyumlu `$6$` hash, 16 karakter rastgele tuz
- **Seed ISO İzolasyonu**: Sadece `user-data`/`meta-data` geçici `.cidata-staging` klasöründen paketlenir, `seed.iso` 0600 izinli
- **QEMU Argüman Kaçışı**: Virgül, eşittir, tersbölü karakterleri `qemu_escape()` ile güvenli hale getirilir
- **Süreç Doğrulama**: Durdurma/silme öncesi `/proc/<pid>/cmdline` ile VM yolu doğrulanır

## 🌐 Yerelleştirme

Desteklenen diller:
- **English (en)** — Varsayılan
- **Türkçe (tr)** — Tam çeviri

Dil değiştirme: Arayüz alt kısmındaki dil seçicisinden anlık geçiş (tam etki için yeniden başlatma önerilir).

## 📄 Lisans

MIT Lisansı — detaylar için [LICENSE](LICENSE) dosyasına bakın.

## 🤝 Katkıda Bulunma

1. Fork yapın
2. Özellik dalı oluşturun (`git checkout -b feature/yeni-ozellik`)
3. Değişikliklerinizi commit edin (`git commit -am 'Yeni özellik: ...'`)
4. Dalı pushlayın (`git push origin feature/yeni-ozellik`)
5. Pull Request açın

Kod standartları: `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets -- -D warnings`, `shellcheck --severity=style usr/bin/librevm`

## 📞 İletişim

- **Proje**: https://github.com/winexee/librevm
- **Sorunlar**: https://github.com/winexee/librevm/issues
- **Geliştiriciler**: LibreVM Developers <dev@librevm.org>