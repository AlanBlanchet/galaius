use super::{cut, fitting, halved, Book, Desk, Heard, Press, Shape, TILE};

/// A document of pages of these sizes, each with its left half filled with red.
fn made(sizes: &[(u32, u32)]) -> Vec<u8> {
    let mut parts = vec!["<</Type/Catalog/Pages 2 0 R>>".to_owned()];
    let kids = (0..sizes.len()).map(|at| format!("{} 0 R ", 3 + at * 2)).collect::<String>();
    parts.push(format!("<</Type/Pages/Count {}/Kids[{kids}]>>", sizes.len()));
    for (at, (width, height)) in sizes.iter().enumerate() {
        let ink = format!("1 0 0 rg 0 0 {} {height} re f", width / 2);
        parts.push(format!("<</Type/Page/Parent 2 0 R/MediaBox[0 0 {width} {height}]/Contents {} 0 R/Resources<<>>>>", 4 + at * 2));
        parts.push(format!("<</Length {}>>stream\n{ink}\nendstream", ink.len()));
    }
    let (mut whole, mut places) = ("%PDF-1.4\n".to_owned(), String::new());
    for (at, part) in parts.iter().enumerate() {
        places += &format!("{:010} 00000 n \n", whole.len());
        whole += &format!("{} 0 obj{part}\nendobj\n", at + 1);
    }
    let table = whole.len();
    (whole + &format!("xref\n0 {}\n0000000000 65535 f \n{places}trailer<</Size {}/Root 1 0 R>>\nstartxref\n{table}\n%%EOF", parts.len() + 1, parts.len() + 1)).into_bytes()
}

#[test]
fn a_page_is_drawn_whole_in_blue_green_red() {
    let book = Book::open(made(&[(100, 60)])).unwrap();
    assert_eq!(book.shapes(), [Shape { width: 100.0, height: 60.0 }]);
    let sheet = Press::new(&book).draw(0, 2.0).unwrap();
    assert_eq!((sheet.width, sheet.height, sheet.tiles.len()), (200, 120, 1));
    let at = |x: usize, y: usize| &sheet.tiles[0].pixels[(y * 200 + x) * 4..][..4];
    assert_eq!((at(10, 60), at(190, 60)), (&[0, 0, 255, 255][..], &[255; 4][..]));
    assert!(Press::new(&book).draw(1, 2.0).is_none());
}

#[test]
fn what_is_no_document_does_not_open() {
    let whole = made(&[(100, 60)]);
    for bytes in [Vec::new(), b"hello".to_vec(), whole[..40].to_vec()] {
        assert!(Book::open(bytes).is_none());
    }
}

#[test]
fn a_page_is_never_drawn_past_what_a_card_and_a_memory_hold() {
    assert_eq!(fitting(595.0, 842.0, 2.0), Some(2.0));
    for (width, height, scale) in [(595.0, 842.0, 50.0), (20_000.0, 100.0, 1.0), (14_400.0, 14_400.0, 3.0)] {
        let fits = fitting(width, height, scale).unwrap();
        assert!(width.max(height) * fits <= 8193.0 && width * height * fits * fits <= 24.1e6, "{width} {height} {fits}");
    }
    assert_eq!([(0.0, 10.0, 1.0), (10.0, 10.0, 0.0), (f32::NAN, 1.0, 1.0)].map(|(width, height, scale)| fitting(width, height, scale)), [None; 3]);
}

#[test]
fn tiles_hold_every_pixel_once() {
    let (width, height) = (TILE + 3, TILE * 2 + 1);
    let whole: Vec<u8> = (0..width * height).flat_map(|at| (at as u32).to_le_bytes()).collect();
    let tiles = cut(&whole, width, height);
    assert_eq!(tiles.len(), 6);
    let mut seen = 0;
    for tile in &tiles {
        assert_eq!(tile.pixels.len(), tile.width * tile.height * 4);
        for (at, pixel) in tile.pixels.chunks_exact(4).enumerate() {
            let place = (tile.y + at / tile.width) * width + tile.x + at % tile.width;
            assert_eq!(u32::from_le_bytes([pixel[0], pixel[1], pixel[2], pixel[3]]) as usize, place);
            seen += 1;
        }
    }
    assert_eq!(seen, width * height);
}

#[test]
fn the_desk_opens_draws_and_says_what_it_could_not() {
    let (desk, heard) = Desk::open(made(&[(100, 60), (60, 100)]));
    assert!(matches!(heard.recv_blocking(), Ok(Heard::Open(shapes)) if shapes.len() == 2));
    desk.draw(1, 1.0);
    desk.draw(7, 1.0);
    assert!(matches!(heard.recv_blocking(), Ok(Heard::Drawn(sheet)) if (sheet.page, sheet.width, sheet.height) == (1, 60, 100)));
    assert_eq!(heard.recv_blocking(), Ok(Heard::Blank(7)));
    drop(desk);
    // Its thread ends with it.
    assert!(heard.recv_blocking().is_err());
    let (_desk, heard) = Desk::open(b"no".to_vec());
    assert_eq!(heard.recv_blocking(), Ok(Heard::Unread));
}

#[test]
fn a_picture_is_halved_to_its_mean_odd_edges_included() {
    let whole: Vec<u8> = [0u8, 100, 200, 40, 60, 20].iter().flat_map(|grey| [*grey, *grey, *grey, 255]).collect();
    let (half, wide, high) = halved(&whole, 3, 2);
    assert_eq!((half, wide, high), (vec![50, 50, 50, 255, 110, 110, 110, 255], 2, 1));
    let (one, wide, high) = halved(&[7, 8, 9, 255], 1, 1);
    assert_eq!((one, wide, high), (vec![7, 8, 9, 255], 1, 1));
}
