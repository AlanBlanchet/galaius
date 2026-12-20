//! Windows: the mark is the program's icon resource 1 (taskbar, Alt+Tab, Start menu). The version the installers name
//! (`GALAIUS_DESKTOP_VERSION`, set by the build that packages it) is compiled in: a change of it rebuilds. The client's
//! release keys (`galaius/data/release-keys`) are built in: the app takes an update only from who holds one of them.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=GALAIUS_DESKTOP_VERSION");
    release_keys();
    // A build script runs on the computer that builds, for the target it builds: read the target, never `cfg`.
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        let icon = std::path::Path::new(&std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR")).join("../window/brand/icon.ico");
        println!("cargo:rerun-if-changed={}", icon.display());
        let script = std::path::PathBuf::from(std::env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("icon.rc");
        std::fs::write(&script, format!("1 ICON \"{}\"\n", icon.display().to_string().replace('\\', "/"))).expect("OUT_DIR is writable");
        embed_resource::compile(&script, embed_resource::NONE).manifest_optional().expect("the icon resource compiles");
    }
}

/// `release_keys.rs` in OUT_DIR: `KEYS`, each `*.pub` of the folder (PEM), and `RETIRED`, its `retired.txt`.
fn release_keys() {
    let folder = std::path::Path::new(&std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR")).join("../../../galaius/data/release-keys");
    println!("cargo:rerun-if-changed={}", folder.display());
    let mut files: Vec<_> = std::fs::read_dir(&folder).map(|entries| entries.flatten().map(|entry| entry.path()).collect()).unwrap_or_default();
    files.sort();
    let keys: Vec<String> = files
        .iter()
        .filter(|path| path.extension().is_some_and(|extension| extension == "pub"))
        .filter_map(|path| std::fs::read_to_string(path).ok())
        .collect();
    let retired = std::fs::read_to_string(folder.join("retired.txt")).unwrap_or_default();
    let written = format!("const KEYS: &[&str] = &{keys:?};\nconst RETIRED: &str = {retired:?};\n");
    std::fs::write(std::path::PathBuf::from(std::env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("release_keys.rs"), written)
        .expect("OUT_DIR is writable");
}
