//! Windows: the mark is the program's icon resource 1 (taskbar, Alt+Tab, Start menu). The version the installers name
//! (`GALAIUS_DESKTOP_VERSION`, set by the build that packages it) is compiled in: a change of it rebuilds.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-env-changed=GALAIUS_DESKTOP_VERSION");
    // A build script runs on the computer that builds, for the target it builds: read the target, never `cfg`.
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        let icon = std::path::Path::new(&std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR")).join("../window/brand/icon.ico");
        println!("cargo:rerun-if-changed={}", icon.display());
        let script = std::path::PathBuf::from(std::env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("icon.rc");
        std::fs::write(&script, format!("1 ICON \"{}\"\n", icon.display().to_string().replace('\\', "/"))).expect("OUT_DIR is writable");
        embed_resource::compile(&script, embed_resource::NONE).manifest_optional().expect("the icon resource compiles");
    }
}
