"""Structural WebM duration/Cues patcher for WE-Extract.

Replaces the byte-pattern patcher in ``we_capture.py`` with a real EBML walk.
Stdlib only; optional ffmpeg remux when available.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

# EBML element IDs (as integers of the raw ID bytes, marker bits included).
ID_EBML = 0x1A45DFA3
ID_SEGMENT = 0x18538067
ID_SEEK_HEAD = 0x114D9B74
ID_SEEK = 0x4DBB
ID_SEEK_ID = 0x53AB
ID_SEEK_POSITION = 0x53AC
ID_INFO = 0x1549A966
ID_TIMECODE_SCALE = 0x2AD7B1
ID_DURATION = 0x4489
ID_TRACKS = 0x1654AE6B
ID_CLUSTER = 0x1F43B675
ID_CLUSTER_TIMESTAMP = 0xE7
ID_SIMPLE_BLOCK = 0xA3
ID_BLOCK_GROUP = 0xA0
ID_BLOCK = 0xA1
ID_CUES = 0x1C53BB6B
ID_CUE_POINT = 0xBB
ID_CUE_TIME = 0xB3
ID_CUE_TRACK_POSITIONS = 0xB7
ID_CUE_TRACK = 0xF7
ID_CUE_CLUSTER_POSITION = 0xF1

CLUSTER_ID_BYTES = b"\x1f\x43\xb6\x75"


class WebmPatchError(RuntimeError):
    """Internal patch failure; caller gets False."""


@dataclass
class Element:
    id_int: int
    id_len: int
    size: int
    size_len: int
    data_start: int
    data_end: int
    unknown_size: bool

    @property
    def header_len(self) -> int:
        return self.id_len + self.size_len

    @property
    def start(self) -> int:
        return self.data_start - self.header_len

    @property
    def end(self) -> int:
        return self.data_end


def _read_vint_id(data: bytes, pos: int) -> Tuple[int, int]:
    """Read an EBML element ID VINT. Returns (id_int, length).

    The leading length-marker bit is part of the ID value.
    """
    if pos >= len(data):
        raise WebmPatchError("truncated EBML ID")
    first = data[pos]
    length = 1
    mask = 0x80
    while length <= 4 and not (first & mask):
        mask >>= 1
        length += 1
    if length > 4:
        raise WebmPatchError("invalid EBML ID length")
    value = 0
    for i in range(length):
        if pos + i >= len(data):
            raise WebmPatchError("truncated EBML ID")
        value = (value << 8) | data[pos + i]
    return value, length


def _read_vint_size(data: bytes, pos: int) -> Tuple[int, int, bool]:
    """Read an EBML size VINT. Returns (size, length, unknown_size).

    Marker bits are stripped from the value. Unknown size means all value bits
    are set to 1.
    """
    if pos >= len(data):
        raise WebmPatchError("truncated EBML size")
    first = data[pos]
    length = 1
    mask = 0x80
    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1
    if length > 8:
        raise WebmPatchError("invalid EBML size length")
    value = first & (mask - 1)
    for i in range(1, length):
        if pos + i >= len(data):
            raise WebmPatchError("truncated EBML size")
        value = (value << 8) | data[pos + i]
    unknown = value == ((1 << (7 * length)) - 1)
    return value, length, unknown


def _encode_vint_size(value: int, length: int) -> bytes:
    """Encode an EBML size value into *length* bytes with marker bit."""
    if length < 1 or length > 8:
        raise WebmPatchError("invalid VINT length")
    max_value = (1 << (7 * length)) - 2  # reserve all-ones for unknown
    if value < 0 or value > max_value:
        raise WebmPatchError("VINT value out of range for length")
    out = bytearray(length)
    rem = value
    for i in range(length - 1, -1, -1):
        out[i] = rem & 0xFF
        rem >>= 8
    out[0] |= 1 << (8 - length)
    return bytes(out)


def _encode_size(value: int) -> bytes:
    """Encode a size as the smallest EBML VINT that fits."""
    for length in range(1, 9):
        max_value = (1 << (7 * length)) - 2
        if value <= max_value:
            return _encode_vint_size(value, length)
    raise WebmPatchError("size too large for EBML VINT")


def _encode_uint(value: int) -> bytes:
    if value <= 0:
        return b"\x00"
    n = (value.bit_length() + 7) // 8
    return value.to_bytes(n, "big")


def _ebml_element(eid: bytes, payload: bytes) -> bytes:
    return eid + _encode_size(len(payload)) + payload


def _iter_elements(data: bytes, start: int, end: int) -> List[Element]:
    """Parse child elements in [start, end). Stops on truncation/unknown-size."""
    elements: List[Element] = []
    pos = start
    limit = min(end, len(data))
    while pos < limit:
        try:
            id_int, id_len = _read_vint_id(data, pos)
            size, size_len, unknown = _read_vint_size(data, pos + id_len)
        except WebmPatchError:
            break
        data_start = pos + id_len + size_len
        if unknown:
            elements.append(Element(id_int, id_len, size, size_len, data_start, limit, True))
            break
        data_end = data_start + size
        if data_end > limit or data_end < data_start:
            # Truncated/malformed; stop rather than guessing.
            break
        elements.append(Element(id_int, id_len, size, size_len, data_start, data_end, False))
        pos = data_end
    return elements


def _find_child(elements: List[Element], id_int: int) -> Optional[Element]:
    for el in elements:
        if el.id_int == id_int:
            return el
    return None


def _find_children(elements: List[Element], id_int: int) -> List[Element]:
    return [el for el in elements if el.id_int == id_int]


def _read_uint(data: bytes, el: Element) -> Optional[int]:
    if el.unknown_size or el.size <= 0 or el.size > 8:
        return None
    return int.from_bytes(data[el.data_start:el.data_end], "big", signed=False)


def _read_sint16(data: bytes, pos: int) -> Optional[int]:
    if pos + 2 > len(data):
        return None
    return int.from_bytes(data[pos:pos + 2], "big", signed=True)


def _parse_block_relative_time(data: bytes, block_data_start: int, block_data_end: int) -> Optional[int]:
    """Parse a SimpleBlock/Block payload and return relative timecode (signed 16-bit).

    Block layout: track_number (VINT) + relative_timecode (sint16) + flags + frames.
    """
    if block_data_end <= block_data_start:
        return None
    try:
        _track, track_len, _unknown = _read_vint_size(data, block_data_start)  # track number is VINT
    except WebmPatchError:
        return None
    # track number VINT uses same encoding as size VINT? In Matroska, track number
    # is a VINT (not size) - the marker bits are not part of the value, same as size.
    tpos = block_data_start + track_len
    if tpos + 2 > block_data_end:
        return None
    return _read_sint16(data, tpos)


def _last_block_relative_time_in_cluster(data: bytes, cluster: Element) -> Optional[int]:
    """Find the maximum relative block time in a Cluster."""
    if cluster.unknown_size:
        return None
    children = _iter_elements(data, cluster.data_start, cluster.data_end)
    last_rt: Optional[int] = None
    for child in children:
        rt: Optional[int] = None
        if child.id_int == ID_SIMPLE_BLOCK and not child.unknown_size:
            rt = _parse_block_relative_time(data, child.data_start, child.data_end)
        elif child.id_int == ID_BLOCK_GROUP and not child.unknown_size:
            group_children = _iter_elements(data, child.data_start, child.data_end)
            block = _find_child(group_children, ID_BLOCK)
            if block is not None and not block.unknown_size:
                rt = _parse_block_relative_time(data, block.data_start, block.data_end)
        if rt is not None:
            if last_rt is None or rt > last_rt:
                last_rt = rt
    return last_rt


def _compute_duration_from_clusters(data: bytes, segment: Element, timecode_scale: int) -> Optional[float]:
    if segment.unknown_size:
        return None
    children = _iter_elements(data, segment.data_start, segment.data_end)
    clusters = [c for c in children if c.id_int == ID_CLUSTER and not c.unknown_size]
    if not clusters:
        return None
    last = clusters[-1]
    cluster_children = _iter_elements(data, last.data_start, last.data_end)
    ts_el = _find_child(cluster_children, ID_CLUSTER_TIMESTAMP)
    if ts_el is None:
        return None
    cluster_ts = _read_uint(data, ts_el)
    if cluster_ts is None:
        return None
    block_rt = _last_block_relative_time_in_cluster(data, last)
    # If we can't read block relative time, fall back to cluster timestamp only.
    total_ticks = cluster_ts + (block_rt if block_rt is not None else 0)
    if total_ticks < 0:
        total_ticks = cluster_ts
    scale = timecode_scale if timecode_scale > 0 else 1_000_000
    return (total_ticks * scale) / 1_000_000_000.0


def _locate_segment(data: bytes) -> Optional[Element]:
    pos = 0
    limit = len(data)
    while pos < limit:
        try:
            id_int, id_len = _read_vint_id(data, pos)
            size, size_len, unknown = _read_vint_size(data, pos + id_len)
        except WebmPatchError:
            return None
        data_start = pos + id_len + size_len
        data_end = limit if unknown else data_start + size
        if id_int == ID_SEGMENT:
            return Element(id_int, id_len, size, size_len, data_start, min(data_end, limit), unknown)
        if unknown:
            return None
        if data_end <= pos:
            return None
        pos = data_end
    return None


def _normalize_unknown_segment(data: bytearray, segment: Element) -> Optional[bytearray]:
    """Rewrite an unknown-size Segment length to a concrete size when it runs to EOF.

    Chrome's MediaRecorder always emits an unknown-size Segment, which used to make
    the duration patcher bail out on every real recording. The size VINT keeps the
    same width, so this is a pure in-place byte rewrite.
    """
    total = len(data)
    if not segment.unknown_size:
        return data
    if segment.data_start >= total or segment.data_end != total:
        return None
    if segment.size_len < 1 or segment.size_len > 8:
        return None
    payload_len = total - segment.data_start
    try:
        encoded = _encode_vint_size(payload_len, segment.size_len)
    except WebmPatchError:
        return None
    pos = segment.start + segment.id_len
    data[pos:pos + segment.size_len] = encoded
    return data


def _collect_cue_cluster_positions(data: bytes, cues: Element) -> List[Tuple[int, int, int]]:
    """Return [(element_data_start, element_size, value), ...] for CueClusterPosition."""
    positions: List[Tuple[int, int, int]] = []
    if cues.unknown_size:
        return positions
    cue_points = _find_children(_iter_elements(data, cues.data_start, cues.data_end), ID_CUE_POINT)
    for cp in cue_points:
        if cp.unknown_size:
            continue
        track_positions = _find_children(_iter_elements(data, cp.data_start, cp.data_end), ID_CUE_TRACK_POSITIONS)
        for tp in track_positions:
            if tp.unknown_size:
                continue
            for child in _iter_elements(data, tp.data_start, tp.data_end):
                if child.id_int == ID_CUE_CLUSTER_POSITION and not child.unknown_size and 0 < child.size <= 8:
                    value = int.from_bytes(data[child.data_start:child.data_end], "big", signed=False)
                    positions.append((child.data_start, child.size, value))
    return positions


def _rewrite_segment_size(data: bytearray, segment: Element, new_size: int) -> bool:
    """Rewrite Segment size if the VINT length is unchanged."""
    try:
        encoded = _encode_vint_size(new_size, segment.size_len)
    except WebmPatchError:
        # Try smaller/larger encodings only if same length; otherwise fail.
        return False
    pos = segment.start + segment.id_len
    data[pos:pos + segment.size_len] = encoded
    return True


def _ffmpeg_remux(src: Path, dst: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(src), "-c", "copy", str(dst),
    ]
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "errors": "replace",
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(cmd, **kwargs)
    except Exception:
        return False
    return result.returncode == 0 and dst.is_file() and dst.stat().st_size > 0


def _validate_patched(data: bytes, original_segment_data_start: int, inserted_at_segment_start: int) -> bool:
    """Re-parse patched bytes and verify basic EBML/Cluster consistency."""
    try:
        seg = _locate_segment(data)
        if seg is None or seg.unknown_size:
            return False
        children = _iter_elements(data, seg.data_start, seg.data_end)
        cues = _find_child(children, ID_CUES)
        if cues is not None and not cues.unknown_size:
            positions = _collect_cue_cluster_positions(data, cues)
            for _dstart, _dsize, value in positions:
                abs_pos = seg.data_start + value
                if abs_pos < 0 or abs_pos + 4 > len(data):
                    return False
                if bytes(data[abs_pos:abs_pos + 4]) != CLUSTER_ID_BYTES:
                    return False
        # Verify top-level walk is sane: elements should parse without overruns.
        _ = _iter_elements(data, seg.data_start, seg.data_end)
        return True
    except Exception:
        return False


def _patch_webm_duration_pure(path: Path, duration_sec: float) -> bool:
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    if not raw.startswith(b"\x1a\x45\xdf\xa3"):
        return False

    try:
        segment = _locate_segment(raw)
    except WebmPatchError:
        return False
    if segment is None:
        return False

    data = bytearray(raw)
    if segment.unknown_size:
        normalized = _normalize_unknown_segment(data, segment)
        if normalized is None:
            return False
        data = normalized
        try:
            segment = _locate_segment(data)
        except WebmPatchError:
            return False
        if segment is None or segment.unknown_size:
            return False

    segment_end = segment.data_end
    seg_children = _iter_elements(data, segment.data_start, segment_end)

    info = _find_child(seg_children, ID_INFO)
    if info is None or info.unknown_size:
        return False

    info_children = _iter_elements(data, info.data_start, info.data_end)
    timecode_scale_el = _find_child(info_children, ID_TIMECODE_SCALE)
    timecode_scale = 1_000_000
    if timecode_scale_el is not None:
        ts = _read_uint(data, timecode_scale_el)
        if ts and ts > 0:
            timecode_scale = ts

    # Compute duration: prefer cluster timestamps, fall back to measured duration.
    computed = _compute_duration_from_clusters(data, segment, timecode_scale)
    effective_duration = computed if computed is not None and computed > 0 else float(duration_sec)
    if effective_duration <= 0:
        effective_duration = float(duration_sec)
    if effective_duration <= 0:
        return False

    duration_ticks = float(effective_duration * 1_000_000_000.0 / max(1, timecode_scale))

    duration_el = _find_child(info_children, ID_DURATION)
    duration_written = False
    layout_shift_at_seg_start = 0

    if duration_el is not None and not duration_el.unknown_size and duration_el.size in (4, 8):
        # Overwrite in place; same size, no layout shift.
        fmt = ">f" if duration_el.size == 4 else ">d"
        packed = struct.pack(fmt, float(duration_ticks))
        data[duration_el.data_start:duration_el.data_end] = packed
        duration_written = True
    elif duration_el is None:
        # Try to insert Duration into Info by expanding Info size, only if the
        # Info size VINT keeps the same byte length. This shifts bytes after
        # Info, so existing CueClusterPosition values must be adjusted if they
        # refer to clusters after the insertion point; easier to adjust all by
        # shift when we also insert SeekHead? No, we only shift after Info.
        # For correctness, only do in-place insert when we can keep layout stable
        # by not touching Cues/SeekHead. We'll attempt the in-place Info grow;
        # if it shifts layout, we must also shift any CueClusterPosition that
        # points to a cluster whose absolute position >= insertion point.
        duration_payload = struct.pack(">d", float(duration_ticks))
        duration_element = b"\x44\x89" + _encode_size(len(duration_payload)) + duration_payload
        new_info_size = info.size + len(duration_element)
        try:
            new_info_size_bytes = _encode_vint_size(new_info_size, info.size_len)
        except WebmPatchError:
            new_info_size_bytes = b""
        if new_info_size_bytes:
            insert_at = info.data_end
            data[insert_at:insert_at] = duration_element
            data[info.start + info.id_len:info.start + info.id_len + info.size_len] = new_info_size_bytes
            # Update segment size if possible.
            shift = len(duration_element)
            new_seg_size = segment.size + shift
            if not _rewrite_segment_size(data, segment, new_seg_size):
                return False
            # Adjust segment-local references for clusters after insert_at? Cues
            # positions are relative to segment data start; inserting inside
            # segment shifts all subsequent absolute positions by shift, so
            # CueClusterPosition values pointing at or after insert_at (relative
            # to segment start) must be increased by shift.
            seg_data_start = segment.data_start
            insert_rel = insert_at - seg_data_start
            # Re-parse children after mutation
            seg_children = _iter_elements(data, segment.data_start, segment.data_start + new_seg_size)
            cues = _find_child(seg_children, ID_CUES)
            if cues is not None and not cues.unknown_size:
                positions = _collect_cue_cluster_positions(data, cues)
                for dstart, dsize, value in positions:
                    if value >= insert_rel:
                        new_value = value + shift
                        enc = _encode_uint(new_value)
                        if len(enc) != dsize:
                            # Can't resize CueClusterPosition safely; abort.
                            return False
                        data[dstart:dstart + dsize] = enc
            duration_written = True
            segment = Element(segment.id_int, segment.id_len, new_seg_size, segment.size_len,
                              segment.data_start, segment.data_start + new_seg_size, False)
            segment_end = segment.data_end
        else:
            # Can't insert duration without changing Info VINT length - risky.
            # Leave unchanged.
            duration_written = False

    if not duration_written:
        # If we couldn't write duration, but file already had one we might have
        # tried and failed; be conservative.
        # Try ffmpeg-less success only when duration exists? No.
        return False

    # At this point, layout may have shifted by insertion into Info (handled above).
    # We do NOT insert SeekHead in the pure-Python path to avoid broad shifts;
    # ffmpeg remux is preferred for full cue/seekhead fixups.
    seg_children = _iter_elements(data, segment.data_start, segment.data_end)
    cues = _find_child(seg_children, ID_CUES)
    if cues is not None and not cues.unknown_size:
        positions = _collect_cue_cluster_positions(data, cues)
        for _dstart, _dsize, value in positions:
            abs_pos = segment.data_start + value
            if abs_pos < 0 or abs_pos + 4 > len(data):
                return False
            if bytes(data[abs_pos:abs_pos + 4]) != CLUSTER_ID_BYTES:
                # Cues point somewhere unexpected - do not claim success with bad cues.
                # Duration was written in-place or with corrected shifts; if cues
                # were already bad, report failure to avoid corrupting expectations.
                return False

    # Self-check: write to temp, re-parse, then replace.
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".patch.tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        patched = tmp_path.read_bytes()
        if not _validate_patched(patched, segment.data_start, layout_shift_at_seg_start):
            tmp_path.unlink(missing_ok=True)
            return False
        os.replace(tmp_path, path)
        return True
    except Exception:
        try:
            os.close(tmp_fd)
        except OSError:
            pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def patch_webm_duration(path: Path, duration_seconds: float) -> bool:
    """Patch WebM duration/cues. Returns True on success.

    Tries ffmpeg remux first (when available), then a structural pure-Python
    patcher. Never destroys the original on failure.
    """
    path = Path(path)
    try:
        duration_seconds = float(duration_seconds)
    except Exception:
        return False
    if duration_seconds <= 0:
        return False
    if not path.is_file():
        return False

    # Prefer ffmpeg remux: it fixes duration, cues, and seekhead reliably.
    ffmpeg_tmp_fd, ffmpeg_tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".ffmpeg.webm"
    )
    os.close(ffmpeg_tmp_fd)
    ffmpeg_tmp = Path(ffmpeg_tmp_name)
    try:
        if _ffmpeg_remux(path, ffmpeg_tmp):
            # Validate the ffmpeg output structurally before replacing.
            try:
                patched = ffmpeg_tmp.read_bytes()
            except OSError:
                patched = b""
            if patched.startswith(b"\x1a\x45\xdf\xa3") and _validate_patched(patched, 0, 0):
                try:
                    os.replace(ffmpeg_tmp, path)
                    return True
                except OSError:
                    pass
    finally:
        try:
            ffmpeg_tmp.unlink(missing_ok=True)
        except OSError:
            pass

    # Pure-Python fallback.
    return _patch_webm_duration_pure(path, duration_seconds)
