# LibreVM — Modern Sanal Makine Yöneticisi (`v1.4.1`)

[English Version](README.md) | **Türkçe**

[![Sürüm: v1.4.1](https://img.shields.io/badge/Release-v1.4.1-1d70b8.svg)](https://github.com/winexee/LibreVM/releases/latest)
[![Lisans: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

LibreVM, **VMware ESXi Host Client** tarzı arayüzü, Rust tabanlı sanallaştırma çekirdeği ve çevrimdışı `.deb` paketleme desteği ile geliştirilmiş modern, güvenli ve kullanıcı dostu bir sanal makine yöneticisidir.

## ⬇️ İndirme (`v1.4.1`)

Hazır çevrimdışı kurulum paketleri ve doğrulama özetleri [GitHub Releases](https://github.com/winexee/LibreVM/releases/latest) sayfasında yayınlanır:

| Platform | Paket Türü | Doğrudan İndirme |
|----------|------------|------------------|
| **Ubuntu 24.04 LTS (x86_64)** | Çevrimdışı `.deb` paketi | [`librevm_1.4.1-1_amd64_ubuntu2404.deb`](https://github.com/winexee/LibreVM/releases/latest/download/librevm_1.4.1-1_amd64_ubuntu2404.deb) |
| **Debian 12 Bookworm (x86_64)** | Çevrimdışı `.deb` paketi | [`librevm_1.4.1-1_amd64_debian12.deb`](https://github.com/winexee/LibreVM/releases/latest/download/librevm_1.4.1-1_amd64_debian12.deb) |
| **Debian 13 Trixie (x86_64)** | Çevrimdışı `.deb` paketi | [`librevm_1.4.1-1_amd64_debian13.deb`](https://github.com/winexee/LibreVM/releases/latest/download/librevm_1.4.1-1_amd64_debian13.deb) |
| **Windows 10/11 (x64)** | Çevrimdışı Inno Setup kurulumu (gömülü GTK4/Libadwaita arayüz çalışma zamanı) | [`LibreVM-1.4.1-windows-x64-setup.exe`](https://github.com/winexee/LibreVM/releases/latest/download/LibreVM-1.4.1-windows-x64-setup.exe) |
| **Doğrulama Özeti** | SHA-256 listesi | [`SHA256SUMS.txt`](https://github.com/winexee/LibreVM/releases/latest/download/SHA256SUMS.txt) |

### Çevrimdışı `.deb` Kurulumu (Linux)

```bash
# İndirme bütünlüğünü doğrula (isteğe bağlı)
sha256sum -c SHA256SUMS.txt --ignore-missing

# Çevrimdışı paketi kur (QEMU/OVMF/xorriso/Libadwaita harici indirme gerektirmez)
sudo dpkg -i librevm_1.4.1-1_amd64_*.deb
```

### Paketleme ve Platform Sınırlamaları

- **Çevrimdışı `/opt/librevm` Çalışma Zamanı Paketi:** `.deb` paketleri `librevm-core`, `qemu-system-x86_64`, `qemu-img`, `xorriso`, SPICE istemcisi, OVMF UEFI firmware, QEMU BIOS/ROM verileri, GTK4/Libadwaita/PyGObject kütüphaneleri/typelib'leri ve derlenmiş `.mo` çevirilerini `/opt/librevm` altında taşır.
- **Paket Dışında Bırakılan Temel Sistem Bileşenleri:** ABI ve sürücü uyumluluğu nedeniyle `libc6`, Linux çekirdeği `/dev/kvm`, ana bilgisayar GPU/OpenGL/Vulkan/X11/Wayland sürücüleri, `dbus` ve sistem `python3` çalışma zamanı hedef işletim sisteminden sağlanır. Debian 12 (Bookworm) Libadwaita 1.2 sunduğu için bazı güncel Libadwaita bileşenleri `>= 1.5` (Ubuntu 24.04 / Debian 13) hedefler.
- **Windows x64 Durumu:** `LibreVM-1.4.1-windows-x64-setup.exe` paketi penceresiz `librevm.exe` başlatıcısını (gömülü çok boyutlu `librevm.ico` ve tek örnek kilidiyle), `librevm-core.exe` ikilisini, gömülü MSYS2 UCRT64 Python + GTK4/Libadwaita çalışma zamanını ve x86_64 QEMU (`qemu-system-x86_64.exe`, `qemu-img.exe`, EDK2 UEFI firmware `edk2-x86_64-code.fd` / `edk2-i386-vars.fd`) bileşenlerini birlikte taşır. Windows çekirdek arka ucu **WHPX** donanım hızlandırmasını (`optionalfeatures.exe` veya `DISM /online /Enable-Feature /FeatureName:HypervisorPlatform /All` ile açılır; gerekirse `LIBREVM_WHPX_IRQCHIP=off|on|split|default` ile ayarlanabilir; kapalıysa otomatik çok iş parçacıklı **TCG** geri dönüşü yapılır), `127.0.0.1` **TCP QMP** yaşam döngüsü yönetimini (`start`/`stop`/`reboot`/`telemetry`), Win32 `LockFileEx` dosya kilitlemeyi, her VM klasörüne yazılabilir `OVMF_VARS.fd` kopyalamayı ve yerel GTK/SDL (veya `127.0.0.1` VNC) konsolunu destekler. Kalan platform notları: Linux KVM en yüksek performanslı birincil platform olmayı sürdürür; Windows'ta Linux kimlik otomasyonu (`seed.iso`) için parola/SSH anahtarı girildiğinde `xorriso` gerekir; dosya izolasyonu POSIX `0600` yerine kullanıcı profili (`%LOCALAPPDATA%`) ACL'lerine dayanır.

## 🏗️ Mimari

| Katman | Teknoloji | Sorumluluk |
|--------|-----------|------------|
| **Çekirdek** | Rust 1.82+ | KVM/QEMU yönetimi, güvenli depolama, disk/snapshot işlemleri, offline kimlik sağlayıcı |
| **Masaüstü Arayüzü** | Python 3.10+, GTK4, Libadwaita 1.5+ | VMware ESXi Host Client tarzı arayüz, çoklu VM durum tablosu ve Son Görevler paneli |
| **Sistem Entegrasyonu** | POSIX Shell / Windows CMD | `/opt/librevm` destekli başlatıcı, masaüstü girişi, uygulama simgesi, CLI yönlendirme |
| **Test & CI / Release** | GitHub Actions | `cargo fmt/clippy/test`, `shellcheck`, `msgfmt --check`, headless GUI testleri, çevrimdışı `.deb` ve Windows sürüm boru hattı |

## ✨ Özellikler

### Sanallaştırma Motoru (Rust Çekirdeği)
- **Donanım Tespiti**: CPU çekirdek sayısı, RAM (MiB), `/dev/kvm` erişimi, QEMU ikilileri, OVMF UEFI firmware yolları
- **Güvenli Depolama**: XDG uyumlu dizinler (`~/.local/share/librevm/vms`, `~/.config/librevm`) 0700 izinleriyle; symlink ve path traversal koruması
- **VM Yapılandırması**: `vm.toml` şeması (ID, ad, OS türü, vCPU, RAM, disk, ağ modu: `isolated`/`user-nat`, UEFI/BIOS, ISO yolu, yerel kimlik profili)
- **Disk Yönetimi**: `qcow2` oluşturma, bilgi okuma, genişletme, snapshot (oluştur/listele/uygula/sil) — `qemu-img` JSON API ile
- **Çevrimdışı Kimlik**: NoCloud (`cidata`) `user-data`/`meta-data` ve `seed.iso` (SHA-512 crypt, 16 karakter rastgele tuz)
- **QEMU Süreç Yönetimi**: Güvenli argüman üretimi, süreç grubu (`setsid`), QMP Unix soketi, temiz ACPI kapatma, zorla durdurma, yetim süreç koruması
- **JSON CLI**: `librevm-core --json <komut>` ile tipli veri alışverişi (`host-info`, `list`, `create`, `update`, `start`, `stop`, `delete`, `snapshot`, `telemetry`)
- **Sonradan Donanım Güncelleme (`update`)**: Durdurulmuş VM'lerde vCPU, RAM, firmware (`uefi`/`bios`), ISO takma/çıkarma (`--iso` / `--eject-iso`) ve güvenli disk büyütme (`qemu-img resize`; çalışan VM değişiklikleri ve disk küçültme kesin olarak reddedilir)

### Masaüstü Arayüzü (Python GTK4/Libadwaita — ESXi Tarzı)
- **Dikdörtgen Pencere & Sade Üst Çubuk**: Keskin dikdörtgen pencere/diyalog çerçevesi (`border-radius: 0px`), solda yalnızca `librevm.svg` simgesi + `LibreVM` başlığı + Gezgin daraltma düğmesi; sağda yalnızca pencere kontrolleri
- **Simge Raylı Sol Gezgin**: `~54px` simge-only ray moduna daralır; `Ana Bilgisayar` üstünde canlı VM listesi (durum noktası, vCPU/RAM/disk bilgisi, doğrudan Başlat/Durdur/Konsol/Ayarları Düzenle), açılır-kapanır `Ana Bilgisayar` (`▸`/`▾` → `Yönet` / `İzle`), `Depolama`, `Ağ`, `Ayarlar` (anında ve kalıcı Sistem/Açık/Koyu tema + Türkçe/English dil) ve `Hakkında`
- **Ayrı Modal Pencereler**: VirtualBox tarzı ayrı **Yeni Sanal Makine Oluştur** penceresi (Genel, renkli RAM güvenlik çubuklu Donanım, `qcow2` Depolama, opsiyonel Linux Kimlik/Otomasyon) ve **VM Ayarlarını Düzenle** penceresi
- **Eylem Araç Çubuğu & Çoklu VM Tablosu**: `+ VM Oluştur / Kaydet`, `Kapat`, `Yeniden Başlat`, `Yenile` ve `İşlemler` menüsü; 8 sütunlu çoklu seçimli canlı durum tablosu ve 5 saniyelik arka plan telemetri yenilemesi
- **Son Görevler Paneli**: Alt kısımda sabit, daraltılabilir 6 sütunlu canlı görev izleyici (`Görev`, `Hedef`, `Başlatan`, `Sırada / Başlangıç`, `Sonuç`, `Tamamlandı`)
- **Konsol & Snapshot Yönetimi**: SPICE üzerinden `remote-viewer`, `spicy`, `virt-viewer` (VNC için `vncviewer`); durdurulmuş VM'lerde Snapshot Oluştur/Geri Yükle/Sil
- **Yerelleştirme (i18n)**: 263 çevrilmiş ileti ile tam Türkçe/İngilizce desteği; başlangıçta kayıtlı tercih veya sistem dili (`Turkish_*` / `tr_*`) widget'lar oluşturulmadan önce yüklenir ve `Ayarlar`'dan anında değiştirilebilir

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
librevm --cli --json update --id <vm-id> --vcpus 6 --memory-mb 8192 --disk-size-gb 50 --firmware uefi --iso /path/to/ubuntu.iso
librevm --cli --json update --id <vm-id> --eject-iso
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
│   ├── __init__.py                     # Paket sürümü (1.4.1)
│   ├── librevm.svg                     # Tek renkli uygulama simgesi
│   ├── librevm_gui.py                  # ESXi tarzı ana GTK4/Libadwaita penceresi
│   └── librevm_state.py                # Thread-safe durum önbelleği, görev izleyici, IPC
├── usr/bin/librevm                     # POSIX Shell başlatıcı (/opt/librevm destekli)
├── usr/share/applications/librevm.desktop
├── usr/share/icons/hicolor/scalable/apps/librevm.svg
├── tests/
│   ├── gui_smoke.py                    # Headless ESXi GUI duman testleri
│   └── test_state.py                   # Python durum ve görev birim testleri
├── packaging/
│   ├── deb/                            # Debian/Ubuntu paketleme ve build-offline-deb.sh
│   │   ├── control, rules, changelog, copyright, build-offline-deb.sh
│   │   └── (çevrimdışı /opt/librevm .deb veya standart dpkg-buildpackage)
│   ├── arch/PKGBUILD                   # Arch Linux paketleme
│   └── windows/                        # Windows Inno Setup (librevm.iss) ve librevm.cmd
├── po/
│   ├── tr.po                           # Türkçe çeviri (263 ileti)
│   └── en.po                           # İngilizce şablon (263 ileti)
├── Dockerfile                          # Konteyner derlemesi
├── .github/workflows/
│   ├── ci.yml                          # GitHub Actions CI
│   └── release.yml                     # Çoklu dağıtım çevrimdışı .deb + Windows sürüm boru hattı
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

Dil değiştirme: Sol Gezgin'deki `Ayarlar` sayfasından anında ve kalıcı geçiş (`settings.json`).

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