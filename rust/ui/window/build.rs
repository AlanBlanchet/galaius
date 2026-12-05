//! Linux: GPUI links `libxkbcommon-x11` by its development name (`libxkbcommon-x11.so`), which only a `-dev` package
//! installs; a computer with the library but not that package still links: the name points at the runtime file, in
//! OUT_DIR. Windows: the mark is the program's icon resource 1, the one GPUI gives its window (taskbar, Alt+Tab) and the
//! Start menu shows.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    // A build script runs on the computer that builds, for the target it builds: read the target, never `cfg`.
    match std::env::var("CARGO_CFG_TARGET_OS").as_deref() {
        #[cfg(unix)]
        Ok("linux") => link_xkbcommon(),
        Ok("windows") => icon_resource(),
        _ => {}
    }
}

fn icon_resource() {
    let icon = std::path::Path::new(&std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR")).join("brand").join("icon.ico");
    println!("cargo:rerun-if-changed={}", icon.display());
    let script = std::path::PathBuf::from(std::env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("icon.rc");
    std::fs::write(&script, format!("1 ICON \"{}\"\n", icon.display().to_string().replace('\\', "/"))).expect("OUT_DIR is writable");
    embed_resource::compile(&script, embed_resource::NONE).manifest_optional().expect("the icon resource compiles");
}

#[cfg(unix)]
fn link_xkbcommon() {
    let folders = ["/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/lib64", "/usr/lib"];
    for name in ["xkbcommon-x11", "xkbcommon"] {
        let dev = format!("lib{name}.so");
        if folders.iter().any(|folder| std::path::Path::new(folder).join(&dev).exists()) {
            continue;
        }
        let Some(runtime) = folders.iter().map(|folder| std::path::Path::new(folder).join(format!("{dev}.0"))).find(|path| path.exists()) else { continue };
        let out = std::path::PathBuf::from(std::env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("link");
        std::fs::create_dir_all(&out).expect("OUT_DIR is writable");
        let link = out.join(&dev);
        let _ = std::fs::remove_file(&link);
        std::os::unix::fs::symlink(runtime, &link).expect("a link in OUT_DIR");
        println!("cargo:rustc-link-search=native={}", out.display());
    }
}
