"""Binary parsers for Wallpaper Engine PKG/MPKG/TEX formats and LZ4."""

from __future__ import annotations

import mmap
import struct
from pathlib import Path
from typing import List, Tuple, Union

BufferLike = Union[bytes, bytearray, memoryview, mmap.mmap]


def u32(data: BufferLike, pos: int) -> int:
    if pos + 4 > len(data):
        raise ValueError("unexpected end of data")
    return struct.unpack_from("<I", data, pos)[0]


def i32(data: BufferLike, pos: int) -> int:
    if pos + 4 > len(data):
        raise ValueError("unexpected end of data")
    return struct.unpack_from("<i", data, pos)[0]


def read_i32_string(data: BufferLike, pos: int, max_len: int = 4096) -> Tuple[str, int]:
    slen = i32(data, pos)
    pos += 4
    if slen < 0 or slen > max_len or pos + slen > len(data):
        raise ValueError(f"invalid string length {slen} at {pos - 4}")
    return bytes(data[pos:pos + slen]).decode("utf-8", errors="replace"), pos + slen


def read_nstring(data: BufferLike, pos: int, max_len: int = 32) -> Tuple[str, int]:
    end = data.find(b"\x00", pos, pos + max_len)
    if end < 0:
        raise ValueError("unterminated string")
    return bytes(data[pos:end]).decode("ascii", errors="replace"), end + 1


def lz4_decompress_block(src: BufferLike, expected: int) -> bytes:
    """Minimal LZ4 block decoder for Wallpaper Engine's lightly compressed .tex mipmaps."""
    out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while i < n:
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        if i + lit_len > n:
            raise ValueError("invalid LZ4 literal length")
        out.extend(src[i:i + lit_len])
        i += lit_len
        if i >= n:
            break
        if i + 2 > n:
            raise ValueError("invalid LZ4 match offset")
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        match_len = token & 0x0F
        if match_len == 15:
            while i < n:
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        match_len += 4
        if offset <= 0 or offset > len(out):
            raise ValueError("invalid LZ4 match offset")
        start = len(out) - offset
        if offset >= match_len:
            out.extend(out[start:start + match_len])
        else:
            # Pattern repeat (offset < match_len): copy byte by byte.
            for _ in range(match_len):
                out.append(out[start])
                start += 1
        if expected > 0 and len(out) > expected * 2:
            break
    return bytes(out[:expected]) if expected > 0 else bytes(out)


def parse_pkg(data: BufferLike, container_name: str = "") -> List[Tuple[str, bytes]]:
    """Parse Wallpaper Engine PKGV*/PKGM* archives into (name, bytes) pairs."""
    if len(data) < 12:
        raise ValueError("file too small to be a package")
    pos = 0
    magic = ""
    # Scene packages (scene.pkg): length-prefixed "PKGV0005" etc.
    if u32(data, 0) <= 64:
        candidate, after = read_i32_string(data, 0, 64)
        if candidate.startswith("PKGV"):
            magic, pos = candidate, after
    # Mobile packages (*.mpkg): raw "PKGM0014" at offset 4, count at offset 12.
    if not magic and len(data) >= 16 and bytes(data[4:12]).startswith(b"PKGM") and u32(data, 12) < 100000:
        magic, pos = bytes(data[4:12]).decode("ascii", "replace"), 16
    if not magic.startswith(("PKGV", "PKGM")):
        raise ValueError(f"not a Wallpaper Engine package (magic {magic!r})")
    count = u32(data, pos)
    pos += 4
    if count > 100000:
        raise ValueError(f"unreasonable entry count {count}")
    entries: List[Tuple[str, int, int]] = []
    for _ in range(count):
        name, pos = read_i32_string(data, pos, 2048)
        offset = u32(data, pos)
        size = u32(data, pos + 4)
        pos += 8
        entries.append((name, offset, size))
    data_start = pos
    out: List[Tuple[str, bytes]] = []
    for name, offset, size in entries:
        start = data_start + offset
        if start < 0 or start + size > len(data):
            continue
        out.append((name, data[start:start + size]))
    return out


def parse_pkg_entries(data: BufferLike) -> List[Tuple[str, int, int, int]]:
    """Parse PKG/MPKG header and return (name, abs_offset, size, data_start)."""
    if len(data) < 12:
        raise ValueError("file too small to be a package")
    pos = 0
    magic = ""
    if u32(data, 0) <= 64:
        candidate, after = read_i32_string(data, 0, 64)
        if candidate.startswith("PKGV"):
            magic, pos = candidate, after
    if not magic and len(data) >= 16 and bytes(data[4:12]).startswith(b"PKGM") and u32(data, 12) < 100000:
        magic, pos = bytes(data[4:12]).decode("ascii", "replace"), 16
    if not magic.startswith(("PKGV", "PKGM")):
        raise ValueError(f"not a Wallpaper Engine package (magic {magic!r})")
    count = u32(data, pos)
    pos += 4
    if count > 100000:
        raise ValueError(f"unreasonable entry count {count}")
    entries: List[Tuple[str, int, int, int]] = []
    for _ in range(count):
        name, pos = read_i32_string(data, pos, 2048)
        offset = u32(data, pos)
        size = u32(data, pos + 4)
        pos += 8
        entries.append((name, offset, size, 0))
    data_start = pos
    return [(name, data_start + offset, size, data_start) for name, offset, size, _ in entries]


def parse_tex_videos(data: BufferLike, name: str = "") -> List[bytes]:
    """Extract embedded MP4 mipmaps from a Wallpaper Engine TEXV0005 texture."""
    magic1, pos = read_nstring(data, 0, 16)
    if magic1 != "TEXV0005":
        raise ValueError(f"not a TEXV0005 texture ({magic1!r})")
    magic2, pos = read_nstring(data, pos, 16)
    if magic2 != "TEXI0001":
        raise ValueError(f"unexpected texture header ({magic2!r})")
    pos += 7 * 4  # format, flags, texture w/h, image w/h, unknown
    cmagic, pos = read_nstring(data, pos, 16)
    if not cmagic.startswith("TEXB"):
        raise ValueError(f"unexpected image container ({cmagic!r})")
    version = int(cmagic[4:]) if cmagic[4:].isdigit() else 1
    image_count = u32(data, pos)
    pos += 4
    if image_count > 100:
        raise ValueError(f"unreasonable image count {image_count}")
    image_format = -1
    if version == 3:
        image_format = i32(data, pos)
        pos += 4
    elif version == 4:
        image_format = i32(data, pos)
        is_video_mp4 = i32(data, pos + 4)
        pos += 8
        if image_format == -1 and is_video_mp4 == 1:
            image_format = 35  # FIF_MP4
        if image_format != 35:
            version = 3
    is_video = image_format == 35
    videos: List[bytes] = []
    for _ in range(image_count):
        mip_count = u32(data, pos)
        pos += 4
        if mip_count > 32:
            raise ValueError(f"unreasonable mipmap count {mip_count}")
        for _mip in range(mip_count):
            if version == 4:
                if i32(data, pos) != 1:
                    raise ValueError("unexpected mipmap level")
                pos += 4
                if read_nstring(data, pos, 16)[0] != "TEXM0001":
                    pos += len("TEXM0001") + 1
                else:
                    _, pos = read_nstring(data, pos, 16)
                pos += 8  # width, height
            if version in (3, 4):
                if i32(data, pos) != 1:
                    raise ValueError("unexpected mipmap byte count")
                pos += 4
            uncompressed = u32(data, pos)
            pos += 4
            if i32(data, pos) != 1:
                raise ValueError("unexpected element byte count")
            pos += 4
            compressed = u32(data, pos)
            pos += 4
            blob = bytes(data[pos:pos + compressed])
            pos += compressed
            if version in (2, 3) and is_video and len(blob) > 8 and b"ftyp" in blob[:16]:
                videos.append(blob)
            elif version == 4 and is_video and len(blob) > 8 and b"ftyp" in blob[:16]:
                # TEXB0004 mips are often LZ4-compressed; try both.
                raw = blob
                if compressed != uncompressed:
                    try:
                        raw = lz4_decompress_block(blob, uncompressed)
                    except Exception:
                        raw = blob
                if b"ftyp" in raw[:16]:
                    videos.append(raw)
    if not videos and is_video:
        # Fallback: scan for embedded MP4 atom.
        videos.extend(find_embedded_mp4(data))
    return videos


def find_embedded_mp4(data: BufferLike) -> List[bytes]:
    """Heuristic: locate MP4 blobs by the ``ftyp`` box inside a larger file."""
    found: List[bytes] = []
    idx = 0
    while True:
        hit = data.find(b"ftyp", idx)
        if hit < 0:
            break
        # ftyp is normally at offset 4 of an MP4 box (size at 0).
        start = hit - 4 if hit >= 4 else hit
        if start < 0 or start >= len(data):
            idx = hit + 4
            continue
        # Accept if the 4-byte size looks plausible.
        box_size = struct.unpack_from(">I", data, start)[0] if start + 4 <= len(data) else 0
        if box_size < 8 or start + box_size > len(data) + 8:
            # Fallback: take from start to the next ftyp or end of data.
            next_hit = data.find(b"ftyp", hit + 4)
            blob = bytes(data[start: next_hit - 4 if next_hit > start + 8 else len(data)])
        else:
            # Read top-level boxes until mdat/moov appear exhausted.
            blob = bytes(data[start:])
        if b"ftyp" in blob[:16] and b"moov" in blob[: min(len(blob), 4 * 1024 * 1024)]:
            # Trim to plausible MP4 end (last moov/mdat extent is hard; keep whole tail).
            found.append(blob)
            break
        idx = hit + 4
    return found
