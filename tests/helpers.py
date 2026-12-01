"""Shared helpers for the WE-Extract test suite (stdlib only).

Importing this module puts ``scripts/`` on ``sys.path`` so the tests can import
``we_extract_app`` and ``we_capture`` exactly like the launchers do.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path
from typing import Dict, Iterable, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


# ---------------------------------------------------------------------------
# Wallpaper Engine package builders
# ---------------------------------------------------------------------------

def _i32(value: int) -> bytes:
    return struct.pack("<i", value)


def _u32(value: int) -> bytes:
    return struct.pack("<I", value)


def _i32_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _i32(len(raw)) + raw


def build_pkg(entries: Dict[str, bytes], magic: str = "PKGV0005") -> bytes:
    """Build a PKGV* archive with a name/offset/size entry table."""
    header = _i32_string(magic) + _u32(len(entries))
    table = bytearray()
    payload = bytearray()
    for name, data in entries.items():
        table += _i32_string(name) + _u32(len(payload)) + _u32(len(data))
        payload += data
    return bytes(header + bytes(table) + bytes(payload))


def build_mpkg(entries: Dict[str, bytes]) -> bytes:
    """Build a PKGM* (mobile) archive.

    Layout: 4 pad bytes, "PKGM0014" at offset 4, an unknown u32 at 12, the entry
    count at 16, then the same name/offset/size table as PKGV packages.
    """
    header = b"\x00\x00\x00\x00" + b"PKGM0014" + _u32(0) + _u32(len(entries))
    table = bytearray()
    payload = bytearray()
    for name, data in entries.items():
        table += _i32_string(name) + _u32(len(payload)) + _u32(len(data))
        payload += data
    return bytes(header + bytes(table) + bytes(payload))


def fake_mp4(payload: bytes = b"\x00" * 32) -> bytes:
    """Minimal blob that passes the ``ftyp`` sniff and contains a ``moov`` box."""
    body = b"moov" + struct.pack(">I", 8) + payload
    # 4 size bytes + 4 "ftyp" + 4 brand, then the moov box.
    size = 12 + len(body)
    return struct.pack(">I", size) + b"ftypmp42" + body


def build_tex_video(mp4: bytes) -> bytes:
    """Build a TEXB0004 texture that embeds a single MP4 mipmap."""
    head = b"TEXV0005\x00" + b"TEXI0001\x00" + b"\x00" * 28 + b"TEXB0004\x00"
    head += _u32(1)                      # image_count
    head += _i32(-1) + _i32(1)           # image_format=-1, is_video_mp4=1 -> FIF_MP4
    head += _u32(1)                      # mip_count
    head += _i32(1)                      # level
    head += b"TEXM0001\x00"
    head += _u32(64) + _u32(64)          # width/height
    head += _i32(1)                      # byte count marker
    head += _u32(len(mp4))               # uncompressed size
    head += _i32(1)                      # element byte count marker
    head += _u32(len(mp4))               # compressed size
    return head + mp4


# ---------------------------------------------------------------------------
# Minimal WebM/Matroska builders (for the duration patcher tests)
# ---------------------------------------------------------------------------

def vint_size(value: int, length: int = 8) -> bytes:
    out = bytearray(length)
    rem = value
    for i in range(length - 1, -1, -1):
        out[i] = rem & 0xFF
        rem >>= 8
    out[0] |= 1 << (8 - length)
    return bytes(out)


def unknown_vint_size(length: int = 8) -> bytes:
    out = bytearray([0xFF] * length)
    out[0] = 0xFF
    # All value bits 1 => unknown; marker bit is the first zero bit from the left
    # which for length 8 makes the value byte pattern 0x01 followed by 0xFF * 7.
    out[0] = 0x01
    for i in range(1, length):
        out[i] = 0xFF
    return bytes(out)


def elem(element_id: bytes, payload: bytes) -> bytes:
    return element_id + vint_size(len(payload)) + payload


def uint_elem(element_id: bytes, value: int) -> bytes:
    if value == 0:
        raw = b"\x00"
    else:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return elem(element_id, raw)


ID_EBML = b"\x1a\x45\xdf\xa3"
ID_SEGMENT = b"\x18\x53\x80\x67"
ID_INFO = b"\x15\x49\xa9\x66"
ID_TIMECODE_SCALE = b"\x2a\xd7\xb1"
ID_DURATION = b"\x44\x89"
ID_CLUSTER = b"\x1f\x43\xb6\x75"
ID_CLUSTER_TIMESTAMP = b"\xe7"
ID_SIMPLE_BLOCK = b"\xa3"
ID_CUES = b"\x1c\x53\xbb\x6b"
ID_CUE_POINT = b"\xbb"
ID_CUE_TRACK_POSITIONS = b"\xb7"
ID_CUE_TRACK = b"\xf7"
ID_CUE_CLUSTER_POSITION = b"\xf1"


def _simple_block(rel_time: int, frame: bytes = b"\x00") -> bytes:
    payload = b"\x81" + struct.pack(">h", rel_time) + b"\x80" + frame
    return elem(ID_SIMPLE_BLOCK, payload)


def build_webm(
    *,
    with_duration: bool = True,
    duration_size: int = 8,
    unknown_segment: bool = False,
    cluster_timestamp: int = 1000,
    block_rel_time: int = 0,
    with_cues: bool = True,
) -> bytes:
    """Build a tiny WebM with Info/Cluster/Cues for patcher tests.

    The Cues entry points at the Cluster element start relative to the Segment
    data start, exactly like a real muxer writes it.
    """
    ebml_header = elem(ID_EBML, b"")  # content irrelevant to the patcher
    info_children = elem(ID_TIMECODE_SCALE, struct.pack(">I", 1_000_000))
    if with_duration:
        info_children += elem(ID_DURATION, b"\x00" * duration_size)
    info = elem(ID_INFO, info_children)
    cluster = elem(ID_CLUSTER, uint_elem(ID_CLUSTER_TIMESTAMP, cluster_timestamp) + _simple_block(block_rel_time))

    cluster_rel = len(info)
    cues = b""
    if with_cues:
        cue_track_positions = elem(
            ID_CUE_TRACK_POSITIONS,
            uint_elem(ID_CUE_TRACK, 1) + uint_elem(ID_CUE_CLUSTER_POSITION, cluster_rel),
        )
        cues = elem(ID_CUES, elem(ID_CUE_POINT, uint_elem(b"\xb3", cluster_timestamp) + cue_track_positions))

    payload = info + cluster + cues
    if unknown_segment:
        segment = ID_SEGMENT + unknown_vint_size(8) + payload
    else:
        segment = ID_SEGMENT + vint_size(len(payload), 8) + payload
    return ebml_header + segment


def read_patched_duration(data: bytes) -> Tuple[bool, float]:
    """Re-parse a patched WebM and return (has_duration, seconds)."""
    from we_extract_app import capture_webm as cw

    seg = cw._locate_segment(data)
    if seg is None:
        return False, 0.0
    children = cw._iter_elements(data, seg.data_start, seg.data_end)
    info = cw._find_child(children, cw.ID_INFO)
    if info is None:
        return False, 0.0
    info_children = cw._iter_elements(data, info.data_start, info.data_end)
    scale_el = cw._find_child(info_children, cw.ID_TIMECODE_SCALE)
    scale = cw._read_uint(data, scale_el) if scale_el is not None else 1_000_000
    dur_el = cw._find_child(info_children, cw.ID_DURATION)
    if dur_el is None or dur_el.unknown_size or dur_el.size not in (4, 8):
        return False, 0.0
    fmt = ">f" if dur_el.size == 4 else ">d"
    ticks = struct.unpack(fmt, data[dur_el.data_start:dur_el.data_end])[0]
    return True, float(ticks) * float(scale or 1) / 1_000_000_000.0


def cue_targets_are_clusters(data: bytes) -> bool:
    """Verify every CueClusterPosition points at a Cluster element ID."""
    from we_extract_app import capture_webm as cw

    seg = cw._locate_segment(data)
    if seg is None:
        return False
    children = cw._iter_elements(data, seg.data_start, seg.data_end)
    cues = cw._find_child(children, cw.ID_CUES)
    if cues is None:
        return True
    positions = cw._collect_cue_cluster_positions(data, cues)
    if not positions:
        return False
    for _start, _size, value in positions:
        abs_pos = seg.data_start + value
        if bytes(data[abs_pos:abs_pos + 4]) != cw.CLUSTER_ID_BYTES:
            return False
    return True


def write_wallpaper_video(root: Path, name: str, declared: Iterable[str] = ("video.mp4",),
                          title: str = "", extra_files: Dict[str, bytes] | None = None) -> Path:
    """Create a minimal video wallpaper project folder."""
    import json

    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    payload = {}
    if title:
        payload["title"] = title
    payload["type"] = "video"
    payload["file"] = list(declared)[0]
    payload["workshopid"] = name
    (folder / "project.json").write_text(json.dumps(payload), encoding="utf-8")
    (folder / "video.mp4").write_bytes(fake_mp4(b"\x11" * 64))
    for extra_name, extra_data in (extra_files or {}).items():
        target = folder / extra_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(extra_data)
    return folder
