//! GPUI links `libxkbcommon-x11` by its development name (`libxkbcommon-x11.so`), which only a `-dev` package installs;
//! a computer with the library but not that package still links: the name points at the runtime file, in OUT_DIR.

fn main() {
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("linux") {
        return;
    }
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
    println!("cargo:rerun-if-changed=build.rs");
}
