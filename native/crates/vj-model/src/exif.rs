//! Take location out of a photo, without touching the picture: a port of
//! the server's `apps/files/exif.py`, held to it by fixtures the Python
//! computes (`server/scripts/exif_fixtures.py`). A photo attached in the app
//! loses its GPS IFD (emptied in place, so no other offset moves) and its
//! XMP; the image data, date taken, camera and orientation stay byte for
//! byte. Anything that isn't a JPEG, PNG or WebP comes back unchanged.

#[derive(Debug, PartialEq, Eq)]
pub struct BadImage;

const GPS_POINTER: u16 = 0x8825;
const XMP_JPEG: &[u8] = b"http://ns.adobe.com/xap/1.0/\0";
const XMP_EXTENDED: &[u8] = b"http://ns.adobe.com/xmp/extension/\0";
const PNG_DROPPED: [&[u8]; 4] = [
    b"XML:com.adobe.xmp\0",
    b"Raw profile type exif\0",
    b"Raw profile type APP1\0",
    b"Raw profile type xmp\0",
];

/// Whether vJournal keeps this file, as the server's
/// `apps.files.attaching.check` decides: images and PDFs, up to 25 MB, that
/// start the way their kind does. Err is a message for the person.
pub fn check_attachment(name: &str, data: &[u8]) -> Result<(), String> {
    let ext = name
        .rsplit_once('.')
        .map(|(_, e)| e.to_ascii_lowercase())
        .unwrap_or_default();
    if ext == "heic" {
        return Err("vJournal can't take HEIC photos yet. Share it as a JPEG (most phones do that when sharing).".into());
    }
    let magic: &[&[u8]] = match ext.as_str() {
        "png" => &[b"\x89PNG\r\n\x1a\n"],
        "jpg" | "jpeg" => &[b"\xff\xd8\xff"],
        "gif" => &[b"GIF87a", b"GIF89a"],
        "webp" => &[b"RIFF"],
        "pdf" => &[b"%PDF-"],
        _ => {
            return Err(
                "vJournal keeps images (PNG, JPEG, GIF, WebP) and PDFs. That file isn't one."
                    .into(),
            )
        }
    };
    if data.len() > crate::MAX_ATTACHMENT_BYTES {
        return Err(format!(
            "That file is bigger than {} MB.",
            crate::MAX_ATTACHMENT_BYTES / 1024 / 1024
        ));
    }
    if data.is_empty() {
        return Err("That file is empty.".into());
    }
    if !magic.iter().any(|m| data.starts_with(m))
        || (ext == "webp" && data.get(8..12) != Some(b"WEBP"))
    {
        return Err(format!(
            "That file doesn't look like a {}.",
            ext.to_ascii_uppercase()
        ));
    }
    Ok(())
}

pub fn strip_location(data: &[u8]) -> Result<Vec<u8>, BadImage> {
    if data.starts_with(b"\xff\xd8\xff") {
        jpeg(data)
    } else if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        png(data)
    } else if data.len() >= 12 && &data[..4] == b"RIFF" && &data[8..12] == b"WEBP" {
        webp(data)
    } else {
        Ok(data.to_vec())
    }
}

fn type_size(kind: u16) -> usize {
    match kind {
        3 | 8 => 2,
        4 | 9 | 11 | 13 => 4,
        5 | 10 | 12 => 8,
        _ => 1,
    }
}

struct Order(bool); // true: little-endian ("II")
impl Order {
    fn u16(&self, b: &[u8], at: usize) -> Option<u16> {
        let x: [u8; 2] = b.get(at..at + 2)?.try_into().ok()?;
        Some(if self.0 {
            u16::from_le_bytes(x)
        } else {
            u16::from_be_bytes(x)
        })
    }
    fn u32(&self, b: &[u8], at: usize) -> Option<u32> {
        let x: [u8; 4] = b.get(at..at + 4)?.try_into().ok()?;
        Some(if self.0 {
            u32::from_le_bytes(x)
        } else {
            u32::from_be_bytes(x)
        })
    }
}

/// (offset, tag, type, count) of each entry the IFD at `offset` has.
fn entries(b: &[u8], o: &Order, offset: usize) -> Vec<(usize, u16, u16, u32)> {
    let Some(count) = o.u16(b, offset) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for i in 0..count as usize {
        let at = offset + 2 + i * 12;
        if at + 12 > b.len() {
            break;
        }
        let (Some(tag), Some(kind), Some(n)) = (o.u16(b, at), o.u16(b, at + 2), o.u32(b, at + 4))
        else {
            break;
        };
        out.push((at, tag, kind, n));
    }
    out
}

fn tiff(block: &[u8]) -> Vec<u8> {
    let mut out = block.to_vec();
    if block.len() < 8 || !(block.starts_with(b"II") || block.starts_with(b"MM")) {
        return out;
    }
    let o = Order(block.starts_with(b"II"));
    let Some(ifd0) = o.u32(block, 4) else {
        return out;
    };
    let gps = entries(block, &o, ifd0 as usize)
        .into_iter()
        .find(|e| e.1 == GPS_POINTER)
        .and_then(|(at, ..)| o.u32(block, at + 8))
        .map(|p| p as usize)
        .filter(|&p| p > 0 && p < block.len());
    if let Some(gps) = gps {
        let found = entries(block, &o, gps);
        for &(at, _, kind, n) in &found {
            let size = type_size(kind) * n as usize;
            if size > 4 {
                if let Some(p) = o.u32(block, at + 8).map(|p| p as usize) {
                    if p > 0 && p + size <= out.len() {
                        out[p..p + size].fill(0);
                    }
                }
            }
        }
        let end = gps + 2 + found.len() * 12;
        out[gps..end.min(block.len())].fill(0);
    }
    out
}

fn jpeg(data: &[u8]) -> Result<Vec<u8>, BadImage> {
    let mut out = data[..2].to_vec();
    let mut at = 2;
    while at + 4 <= data.len() {
        if data[at] != 0xff {
            return Err(BadImage);
        }
        let marker = data[at + 1];
        if marker == 0xda {
            out.extend_from_slice(&data[at..]);
            return Ok(out);
        }
        if (0xd0..=0xd9).contains(&marker) || marker == 0x01 {
            out.extend_from_slice(&data[at..at + 2]);
            at += 2;
            continue;
        }
        let length = u16::from_be_bytes([data[at + 2], data[at + 3]]) as usize;
        let segment = data.get(at..at + 2 + length).ok_or(BadImage)?;
        let body = &segment[4.min(segment.len())..];
        if marker == 0xe1 && body.starts_with(b"Exif\0\0") {
            out.extend_from_slice(&segment[..10]);
            out.extend_from_slice(&tiff(&body[6..]));
        } else if marker == 0xe1 && (body.starts_with(XMP_JPEG) || body.starts_with(XMP_EXTENDED)) {
            // XMP repeats the location.
        } else {
            out.extend_from_slice(segment);
        }
        at += 2 + length;
    }
    out.extend_from_slice(&data[at.min(data.len())..]);
    Ok(out)
}

fn png_chunk(out: &mut Vec<u8>, kind: &[u8], body: &[u8]) {
    out.extend_from_slice(&(body.len() as u32).to_be_bytes());
    out.extend_from_slice(kind);
    out.extend_from_slice(body);
    let mut crc = crc32fast_like(kind);
    crc = crc_update(crc, body);
    out.extend_from_slice(&(!crc).to_be_bytes());
}

// CRC-32 (the PNG one), without a dependency.
fn crc_table() -> [u32; 256] {
    let mut t = [0u32; 256];
    for (n, v) in t.iter_mut().enumerate() {
        let mut c = n as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 {
                0xedb8_8320 ^ (c >> 1)
            } else {
                c >> 1
            };
        }
        *v = c;
    }
    t
}
fn crc_update(mut c: u32, bytes: &[u8]) -> u32 {
    let t = crc_table();
    for &b in bytes {
        c = t[((c ^ b as u32) & 0xff) as usize] ^ (c >> 8);
    }
    c
}
fn crc32fast_like(bytes: &[u8]) -> u32 {
    crc_update(0xffff_ffff, bytes)
}

fn png(data: &[u8]) -> Result<Vec<u8>, BadImage> {
    let mut out = data[..8].to_vec();
    let mut at = 8;
    while at + 12 <= data.len() {
        let length = u32::from_be_bytes(data[at..at + 4].try_into().unwrap()) as usize;
        let kind = &data[at + 4..at + 8];
        let end = at + 12 + length;
        if end > data.len() {
            return Err(BadImage);
        }
        let body = &data[at + 8..at + 8 + length];
        if kind == b"eXIf" {
            png_chunk(&mut out, kind, &tiff(body));
        } else if matches!(kind, b"iTXt" | b"tEXt" | b"zTXt")
            && PNG_DROPPED.iter().any(|p| body.starts_with(p))
        {
            // XMP, or EXIF the old way: either can hold the location.
        } else {
            out.extend_from_slice(&data[at..end]);
        }
        at = end;
        if kind == b"IEND" {
            break;
        }
    }
    out.extend_from_slice(&data[at..]);
    Ok(out)
}

fn webp(data: &[u8]) -> Result<Vec<u8>, BadImage> {
    let mut chunks: Vec<(&[u8], Vec<u8>)> = Vec::new();
    let mut at = 12;
    while at + 8 <= data.len() {
        let kind = &data[at..at + 4];
        let length = u32::from_le_bytes(data[at + 4..at + 8].try_into().unwrap()) as usize;
        let body = data.get(at + 8..at + 8 + length).ok_or(BadImage)?;
        let mut body = body.to_vec();
        if kind == b"EXIF" {
            let head = if body.starts_with(b"Exif\0\0") { 6 } else { 0 };
            let stripped = tiff(&body[head..]);
            body.truncate(head);
            body.extend_from_slice(&stripped);
        }
        if kind != b"XMP " {
            chunks.push((kind, body));
        }
        at += 8 + length + (length & 1);
    }
    let mut out = Vec::new();
    for (kind, mut body) in chunks {
        if kind == b"VP8X" && !body.is_empty() {
            body[0] &= !0x04; // no XMP any more
        }
        out.extend_from_slice(kind);
        out.extend_from_slice(&(body.len() as u32).to_le_bytes());
        out.extend_from_slice(&body);
        if body.len() & 1 == 1 {
            out.push(0);
        }
    }
    let mut file = b"RIFF".to_vec();
    file.extend_from_slice(&(4 + out.len() as u32).to_le_bytes());
    file.extend_from_slice(b"WEBP");
    file.extend_from_slice(&out);
    Ok(file)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn images() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../server/apps/files/tests/images")
    }

    #[test]
    fn strips_exactly_what_the_server_strips() {
        let fixtures: serde_json::Value =
            serde_json::from_str(include_str!("../tests/server-exif-fixtures.json")).unwrap();
        let rows = fixtures.as_array().unwrap();
        assert!(rows.len() >= 3);
        for row in rows {
            let data = std::fs::read(images().join(row["image"].as_str().unwrap())).unwrap();
            assert_eq!(crate::hash(&data), row["input_sha256"].as_str().unwrap());
            let out = strip_location(&data).unwrap();
            assert_eq!(
                crate::hash(&out),
                row["output_sha256"].as_str().unwrap(),
                "{row}"
            );
            assert_eq!(strip_location(&out).unwrap(), out);
        }
    }

    #[test]
    fn only_images_and_pdfs_it_can_read() {
        let jpeg = std::fs::read(images().join("gps.jpg")).unwrap();
        assert!(check_attachment("Beach.JPG", &jpeg).is_ok());
        assert!(check_attachment("a.pdf", b"%PDF-1.7").is_ok());
        for (name, data, why) in [
            ("a.heic", &b"x"[..], "HEIC"),
            ("a.html", b"<html>", "images"),
            ("a.png", &jpeg[..], "look like a PNG"),
            ("a.webp", b"RIFF\0\0\0\0WAVE", "look like a WEBP"),
            ("a.jpg", b"", "empty"),
        ] {
            assert!(
                check_attachment(name, data).unwrap_err().contains(why),
                "{name}"
            );
        }
    }
    #[test]
    fn anything_else_is_left_alone_and_damage_is_an_error() {
        assert_eq!(strip_location(b"%PDF-1.7").unwrap(), b"%PDF-1.7");
        let jpeg = std::fs::read(images().join("gps.jpg")).unwrap();
        assert_eq!(strip_location(&jpeg[..40]), Err(BadImage));
    }
}
