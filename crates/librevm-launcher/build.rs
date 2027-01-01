#[cfg(not(windows))]
fn main() {}

#[cfg(windows)]
fn main() {
    use std::env;
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::process::Command;

    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR"));
    let ico_path = manifest_dir
        .join("..")
        .join("..")
        .join("packaging")
        .join("windows")
        .join("librevm.ico");

    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed={}", ico_path.display());

    if !ico_path.is_file() {
        panic!("Windows icon file not found at {}", ico_path.display());
    }

    let ico_abs = fs::canonicalize(&ico_path).unwrap_or(ico_path);
    // Strip extended-length \\?\ prefix if present so rc.exe accepts the path
    let ico_str = ico_abs.to_string_lossy().to_string();
    let ico_clean = ico_str.strip_prefix(r"\\?\").unwrap_or(&ico_str);
    let ico_rc_escaped = ico_clean.replace('\\', "\\\\");

    let pkg_version = env::var("CARGO_PKG_VERSION").unwrap_or_else(|_| "1.1.0".to_string());
    let mut parts = pkg_version
        .split('.')
        .map(|s| s.parse::<u16>().unwrap_or(0));
    let major = parts.next().unwrap_or(1);
    let minor = parts.next().unwrap_or(0);
    let patch = parts.next().unwrap_or(0);

    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR"));
    let rc_path = out_dir.join("librevm.rc");
    let res_path = out_dir.join("librevm.res");

    let rc_content = format!(
        r#"1 ICON "{ico}"

1 VERSIONINFO
FILEVERSION {major},{minor},{patch},0
PRODUCTVERSION {major},{minor},{patch},0
FILEFLAGSMASK 0x3fL
FILEFLAGS 0x0L
FILEOS 0x40004L
FILETYPE 0x1L
FILESUBTYPE 0x0L
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904b0"
        BEGIN
            VALUE "CompanyName", "LibreVM Developers"
            VALUE "FileDescription", "LibreVM Virtual Machine Manager"
            VALUE "FileVersion", "{ver}"
            VALUE "InternalName", "librevm"
            VALUE "LegalCopyright", "MIT License"
            VALUE "OriginalFilename", "librevm.exe"
            VALUE "ProductName", "LibreVM"
            VALUE "ProductVersion", "{ver}"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x409, 1200
    END
END
"#,
        ico = ico_rc_escaped,
        major = major,
        minor = minor,
        patch = patch,
        ver = pkg_version,
    );

    fs::write(&rc_path, rc_content).expect("failed to write librevm.rc");

    let target_env = env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();
    if target_env == "gnu" {
        let windres = find_windres().expect("windres not found in PATH for GNU Windows target");
        let status = Command::new(windres)
            .args(["-i", &rc_path.to_string_lossy(), "-O", "coff", "-o"])
            .arg(&res_path)
            .status()
            .expect("failed to execute windres");
        assert!(status.success(), "windres failed with status {status}");
    } else {
        let rc_exe = find_rc_exe().expect(
            "Windows SDK rc.exe not found in PATH or Windows Kits; install Windows 10/11 SDK",
        );
        let status = Command::new(rc_exe)
            .args(["/nologo", "/fo"])
            .arg(&res_path)
            .arg(&rc_path)
            .status()
            .expect("failed to execute rc.exe");
        assert!(status.success(), "rc.exe failed with status {status}");
    }

    assert!(
        Path::new(&res_path).is_file(),
        "compiled resource file missing at {}",
        res_path.display()
    );
    println!("cargo:rustc-link-arg-bins={}", res_path.display());

    fn find_windres() -> Option<PathBuf> {
        for cand in ["x86_64-w64-mingw32-windres", "windres"] {
            if Command::new(cand).arg("--version").output().is_ok() {
                return Some(PathBuf::from(cand));
            }
        }
        None
    }

    fn find_rc_exe() -> Option<PathBuf> {
        if Command::new("rc.exe").arg("/?").output().is_ok() {
            return Some(PathBuf::from("rc.exe"));
        }
        let arch = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
            Ok("aarch64") => "arm64",
            Ok("x86") => "x86",
            _ => "x64",
        };
        if let (Ok(sdk_dir), Ok(sdk_ver)) =
            (env::var("WindowsSdkDir"), env::var("WindowsSDKVersion"))
        {
            let cand = PathBuf::from(sdk_dir)
                .join("bin")
                .join(sdk_ver.trim_end_matches('\\'))
                .join(arch)
                .join("rc.exe");
            if cand.is_file() {
                return Some(cand);
            }
        }
        let kits_bin = PathBuf::from(r"C:\Program Files (x86)\Windows Kits\10\bin");
        if let Ok(entries) = fs::read_dir(&kits_bin) {
            let mut versions: Vec<PathBuf> = entries
                .filter_map(|e| e.ok().map(|entry| entry.path()))
                .filter(|p| p.is_dir())
                .collect();
            versions.sort();
            for ver_dir in versions.into_iter().rev() {
                let cand = ver_dir.join(arch).join("rc.exe");
                if cand.is_file() {
                    return Some(cand);
                }
            }
        }
        None
    }
}
