//! The desktop shell's tests: the files he gives, and the icon a window manager shows.

use super::{content, Desktop, Left, Path, Shell, FILE_BYTES};

#[test]
fn the_icon_draws_the_mark_on_its_tile() {
    let icon = Desktop::icon().expect("the icon draws");
    let at = |x: u32, y: u32| icon.get_pixel(x, y).0;
    // The tile's light ground near an edge, its rounded corner clear, the accent at the centre.
    assert_eq!(at(64, 6), [0xf0, 0xf3, 0xf8, 0xff]);
    assert_eq!(at(0, 0)[3], 0);
    let [red, green, blue, alpha] = at(64, 63);
    assert!(alpha == 0xff && blue > red && blue > green, "{:?}", at(64, 63));
}

#[test]
fn a_file_he_gives_is_read_whole_and_one_left_out_says_why() {
    let folder = std::env::temp_dir().join(format!("galaius-given-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let (full, empty, large) = (folder.join("l'été.pdf"), folder.join("empty.txt"), folder.join("large.bin"));
    std::fs::write(&full, b"%PDF").unwrap();
    std::fs::write(&empty, b"").unwrap();
    std::fs::File::create(&large).unwrap().set_len(FILE_BYTES + 1).unwrap();
    let read = [&full, &empty, &folder, &large, &folder.join("gone.txt")].map(|path| content(path));
    assert_eq!(read, [Ok(b"%PDF".to_vec()), Ok(Vec::new()), Err(Left::Folder), Err(Left::Large), Err(Left::Unread)]);
    #[cfg(unix)]
    assert_eq!(content(Path::new("/dev/zero")), Err(Left::Unread));
    std::fs::remove_dir_all(&folder).unwrap();
}
