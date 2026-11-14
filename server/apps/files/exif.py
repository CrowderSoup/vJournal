"""Take location out of a photo, without touching the picture.

A phone writes where a photo was taken into its EXIF data (the GPS IFD),
and often again into XMP. Uploading a photo from the phone (vTodo #373)
removes both. Nothing is re-encoded: the image data, the date taken, the
camera and the orientation stay byte for byte.

- JPEG: the APP1 Exif segment's GPS IFD is emptied; XMP APP1 segments
  are dropped.
- PNG: the eXIf chunk's GPS IFD is emptied; XMP text chunks, and EXIF
  kept the old way as a "Raw profile" text chunk, are dropped.
- WebP: the EXIF chunk's GPS IFD is emptied; the XMP chunk is dropped and
  the VP8X header says so.
- Anything else (a PDF, a GIF) comes back as it was.

"Emptied" means the GPS IFD keeps its place but holds no entries, and the
bytes its values used are zeroed: no offset elsewhere in the EXIF moves.

The native app does the same in Rust (vj-model's exif.rs), checked against
fixtures this module computes (scripts/exif_fixtures.py).
"""

from __future__ import annotations

import struct
import zlib

GPS_POINTER = 0x8825
# Bytes per value, by TIFF type.
_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_XMP_JPEG = b"http://ns.adobe.com/xap/1.0/\x00"
_XMP_EXTENDED = b"http://ns.adobe.com/xmp/extension/\x00"
_PNG_DROPPED = (b"XML:com.adobe.xmp\x00", b"Raw profile type exif\x00", b"Raw profile type APP1\x00", b"Raw profile type xmp\x00")


class BadImage(ValueError):
    """The file says it's an image but can't be read as one."""


def strip_location(data: bytes) -> bytes:
    """The photo without where it was taken. Not an image: unchanged."""
    if data[:3] == b"\xff\xd8\xff":
        return _jpeg(data)
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return _png(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp(data)
    return data


# --- TIFF (the inside of EXIF) ------------------------------------------------------


def _tiff(block: bytes) -> bytes:
    """A TIFF header and IFDs, with the GPS IFD emptied."""
    if len(block) < 8 or block[:2] not in (b"II", b"MM"):
        return block
    order = "<" if block[:2] == b"II" else ">"
    out = bytearray(block)
    (ifd0,) = struct.unpack_from(order + "I", block, 4)
    gps = _find_gps(block, order, ifd0)
    if gps is not None:
        _empty_ifd(out, order, gps)
    return bytes(out)


def _entries(block: bytes, order: str, offset: int):
    if offset + 2 > len(block):
        return
    (count,) = struct.unpack_from(order + "H", block, offset)
    for i in range(count):
        at = offset + 2 + i * 12
        if at + 12 > len(block):
            return
        tag, kind, n = struct.unpack_from(order + "HHI", block, at)
        yield at, tag, kind, n


def _find_gps(block: bytes, order: str, ifd0: int) -> int | None:
    for at, tag, _kind, _n in _entries(block, order, ifd0):
        if tag == GPS_POINTER:
            (pointer,) = struct.unpack_from(order + "I", block, at + 8)
            return pointer if 0 < pointer < len(block) else None
    return None


def _empty_ifd(out: bytearray, order: str, offset: int) -> None:
    """Zero every value the IFD's entries hold or point at, then its
    entries, and say it has none."""
    block = bytes(out)
    entries = list(_entries(block, order, offset))
    for at, _tag, kind, n in entries:
        size = _TYPE_SIZE.get(kind, 1) * n
        if size > 4:
            (pointer,) = struct.unpack_from(order + "I", block, at + 8)
            if 0 < pointer and pointer + size <= len(out):
                out[pointer : pointer + size] = bytes(size)
    end = min(offset + 2 + len(entries) * 12, len(out))
    out[offset:end] = bytes(end - offset)


# --- JPEG -------------------------------------------------------------------------


def _jpeg(data: bytes) -> bytes:
    out = bytearray(data[:2])
    at = 2
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            raise BadImage("not a JPEG segment")
        marker = data[at + 1]
        if marker == 0xDA:  # start of scan: the picture itself, as it is
            out += data[at:]
            return bytes(out)
        if 0xD0 <= marker <= 0xD9 or marker == 0x01:  # markers without a length
            out += data[at : at + 2]
            at += 2
            continue
        (length,) = struct.unpack_from(">H", data, at + 2)
        segment = data[at : at + 2 + length]
        if len(segment) < 2 + length:
            raise BadImage("JPEG ends inside a segment")
        body = segment[4:]
        if marker == 0xE1 and body.startswith(b"Exif\x00\x00"):
            segment = segment[:10] + _tiff(body[6:])
        elif marker == 0xE1 and (body.startswith(_XMP_JPEG) or body.startswith(_XMP_EXTENDED)):
            segment = b""  # XMP repeats the location
        out += segment
        at += 2 + length
    out += data[at:]
    return bytes(out)


# --- PNG --------------------------------------------------------------------------


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _png(data: bytes) -> bytes:
    out = bytearray(data[:8])
    at = 8
    while at + 12 <= len(data):
        (length,) = struct.unpack_from(">I", data, at)
        kind = data[at + 4 : at + 8]
        body = data[at + 8 : at + 8 + length]
        end = at + 12 + length
        if end > len(data):
            raise BadImage("PNG ends inside a chunk")
        if kind == b"eXIf":
            out += _png_chunk(kind, _tiff(body))
        elif kind in (b"iTXt", b"tEXt", b"zTXt") and body.startswith(_PNG_DROPPED):
            pass  # XMP, or EXIF the old way: either can hold the location
        else:
            out += data[at:end]
        at = end
        if kind == b"IEND":
            break
    out += data[at:]
    return bytes(out)


# --- WebP -------------------------------------------------------------------------


def _webp(data: bytes) -> bytes:
    chunks = []
    at = 12
    while at + 8 <= len(data):
        kind = data[at : at + 4]
        (length,) = struct.unpack_from("<I", data, at + 4)
        body = data[at + 8 : at + 8 + length]
        if len(body) < length:
            raise BadImage("WebP ends inside a chunk")
        if kind == b"EXIF":
            tiff = body[6:] if body.startswith(b"Exif\x00\x00") else body
            body = body[: len(body) - len(tiff)] + _tiff(tiff)
        if kind != b"XMP ":
            chunks.append((kind, body))
        at += 8 + length + (length & 1)
    out = bytearray()
    for kind, body in chunks:
        if kind == b"VP8X" and len(body) >= 1:
            body = bytes([body[0] & ~0x04]) + body[1:]  # no XMP any more
        out += kind + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) & 1 else b"")
    return b"RIFF" + struct.pack("<I", 4 + len(out)) + b"WEBP" + bytes(out)
