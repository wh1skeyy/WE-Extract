#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web-wallpaper screen recorder for WE-Extract.

Renders a Wallpaper Engine ``web`` wallpaper in Chrome, records the live WebGL
canvas through a hidden 2D canvas relay (MediaRecorder / VP9 WebM), and returns
the resulting WebM bytes. Standard library only; Chrome is located on the host.

Why the 2D relay? MediaRecorder.captureStream() on a WebGL canvas produces
empty files in Chromium (the compositor never hands frames to the encoder).
Drawing the WebGL canvas into a plain 2D canvas each animation frame and
recording *that* canvas yields a valid, playable WebM.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

Progress = Callable[[float, str, str], None]

# Chrome paths, in priority order.
CHROME_CANDIDATES: Tuple[str, ...] = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Users\{user}\AppData\Local\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)

MIME_TYPES = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf",
    ".otf": "font/otf", ".ogg": "audio/ogg", ".wav": "audio/wav",
    ".mp3": "audio/mpeg", ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json", ".ktx2": "image/ktx2",
    ".mp4": "video/mp4", ".webm": "video/webm", ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}

# Injected before the page loads: force WebGL canvases to keep their drawing
# buffer so the 2D relay can read them back after the frame is presented.
PRESERVE_HOOK = """(() => {
  const orig = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (type, attrs) {
    if (type === 'webgl2' || type === 'webgl' || type === 'experimental-webgl') {
      attrs = Object.assign({}, attrs, { preserveDrawingBuffer: true });
    }
    return orig.call(this, type, attrs);
  };
})();"""

# Host-API shim: gives web wallpapers the callbacks Wallpaper Engine normally
# provides so they render their desktop configuration instead of a preview.
HOST_SHIM = """(() => {
  if (window.wallpaperPropertyListener) return;
  const props = window.__WE_CAPTURE_PROPERTIES__ || {};
  const general = props.general || {};
  const normalize = (v) => {
    if (typeof v === 'boolean') return v ? 1 : 0;
    return v;
  };
  const flattened = {};
  Object.keys(general).forEach((k) => { flattened[k] = normalize(general[k]); });
  Object.keys(props).forEach((k) => {
    if (k !== 'general') flattened[k] = props[k];
  });
  window.wallpaperPropertyListener = {
    applyUserProperties: function (changes) {
      Object.assign(flattened, changes || {});
      if (typeof window.__wePropertiesChanged === 'function') {
        try { window.__wePropertiesChanged(flattened); } catch (e) {}
      }
    },
    applyGeneralProperties: function () {},
    setPaused: function () {},
  };
  window.wallpaperRegisterAudioListener = function () {};
  window.wallpaperRegisterMediaStatusListener = function () {};
  window.wallpaperRegisterMediaPropertiesListener = function () {};
  window.wallpaperRegisterMediaThumbnailListener = function () {};
  window.wallpaperRegisterMediaPlaybackListener = function () {};
  window.wallpaperRegisterMediaTimelineListener = function () {};
  window.__weCaptureProps = flattened;
})();"""


class CaptureError(RuntimeError):
    pass


def _read_vint(data: bytes, pos: int) -> Tuple[int, int]:
    """Decode an EBML variable-length integer. Returns (value, byte_length)."""
    if pos >= len(data):
        raise CaptureError("Truncated WebM header")
    first = data[pos]
    length = 1
    mask = 0x80
    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1
    if length > 8:
        raise CaptureError("Invalid EBML variable-length integer")
    value = first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | data[pos + i]
    return value, length


def _encode_vint(value: int, length: int) -> bytes:
    out = bytearray(length)
    for i in range(length - 1, -1, -1):
        out[i] = value & 0xFF
        value >>= 8
    # Mark bit: the leading 1 of the length-prefix; the remaining bits hold data.
    out[0] |= 1 << (8 - length)
    return bytes(out)


def _encode_uint(value: int) -> bytes:
    """EBML unsigned integer: smallest big-endian byte string."""
    if value <= 0:
        return b"\x00"
    n = (value.bit_length() + 7) // 8
    return value.to_bytes(n, "big")


def _encode_size(length: int) -> bytes:
    """EBML element data size as a minimal VINT."""
    for n in (1, 2, 3, 4, 5, 6, 7, 8):
        if length < (1 << (7 * n)):
            return _encode_vint(length, n)
    raise CaptureError("EBML size too large")


def _ebml_element(eid: bytes, payload: bytes) -> bytes:
    return eid + _encode_size(len(payload)) + payload


def patch_webm_duration(path: Path, duration_sec: float) -> bool:
    """Add Duration and Cues to Chrome's live-stream WebM so players can seek.

    MediaRecorder omits both, so Chrome reports ``duration: Infinity`` and
    ``seekable.length == 0``. We rewrite the EBML header in place: add a
    Float64 Duration inside Info, index every SimpleBlock with a Cues entry,
    and prepend a SeekHead pointing at Cues. No re-mux, no ffmpeg.
    """
    try:
        data = bytearray(path.read_bytes())
        info_id = b"\x15\x49\xa9\x66"
        idx = data.find(info_id)
        if idx < 0:
            return False
        info_size, info_size_len = _read_vint(data, idx + 4)
        info_body_start = idx + 4 + info_size_len
        info_body_end = info_body_start + info_size
        info_body = bytes(data[info_body_start:info_body_end])

        # TimecodeScale (Info / 0x2AD7B1), default 1 ms.
        scale = 1_000_000
        tc_idx = info_body.find(b"\x2a\xd7\xb1")
        if tc_idx >= 0:
            tc_size, tc_len = _read_vint(info_body, tc_idx + 3)
            raw = info_body[tc_idx + 3 + tc_len: tc_idx + 3 + tc_len + tc_size]
            if raw:
                scale = int.from_bytes(raw, "big")

        ticks = int(duration_sec * 1_000_000_000 / max(1, scale))
        duration_element = b"\x44\x89\x88" + struct.pack(">d", float(ticks))

        shift = 0
        if info_body.find(b"\x44\x89") < 0:
            new_size = info_size + len(duration_element)
            new_bytes = _encode_vint(new_size, info_size_len)
            if len(new_bytes) != info_size_len:
                return False
            data[idx + 4: idx + 4 + info_size_len] = new_bytes
            data[info_body_end:info_body_end] = duration_element
            shift = len(duration_element)

        # Build a Cues element indexing every Cluster's first SimpleBlock.
        cues = []
        segment_idx = data.find(b"\x18\x53\x80\x67")
        search_start = info_body_end + shift if segment_idx < 0 else segment_idx
        seg_size, seg_len = _read_vint(data, segment_idx + 4) if segment_idx >= 0 else (0, 0)
        seg_start = segment_idx + 4 + seg_len if segment_idx >= 0 else search_start
        seg_end = min(seg_start + seg_size, len(data)) if segment_idx >= 0 else len(data)
        search = bytes(data[seg_start:seg_end])

        pos = 0
        while True:
            cpos = search.find(b"\x1f\x43\xb6\x75", pos)
            if cpos < 0:
                break
            pos = cpos + 4
            cluster_abs = seg_start + cpos
            cluster_size, cluster_size_len = _read_vint(data, cluster_abs + 4)
            cb_start = cluster_abs + 4 + cluster_size_len
            cb_end = min(cb_start + cluster_size, len(data))
            p = cb_start
            first_block = first_time = None
            # ClusterTimestamp (0xE7) is the cluster's base time; SimpleBlock
            # timecodes are relative to it.
            cluster_ts_idx = search.find(b"\xe7", cpos)
            if cluster_ts_idx >= 0:
                abs_ts = seg_start + cluster_ts_idx
                ts_size, ts_len = _read_vint(data, abs_ts + 1)
                if 0 < ts_size <= 8:
                    first_time = int.from_bytes(bytes(data[abs_ts + 1 + ts_len:abs_ts + 1 + ts_len + ts_size]), "big", signed=False)
            while p < cb_end - 4:
                first = data[p]
                if first >= 0x80:
                    eid_len = 1
                elif first >= 0x40:
                    eid_len = 2
                elif first >= 0x20:
                    eid_len = 3
                else:
                    break
                eid = bytes(data[p:p + eid_len])
                size, sz_len = _read_vint(data, p + eid_len)
                b_start = p + eid_len + sz_len
                b_end = b_start + size
                if b_end > len(data):
                    break
                if eid in (b"\xa3", b"\x3f\xb3"):
                    first_block = b_start
                    if first_time is None and b_end > b_start + 3:
                        first_time = int.from_bytes(bytes(data[b_start + 1:b_start + 3]), "big", signed=True)
                    break
                p = b_end
            if first_block is None or first_time is None:
                continue
            # CueClusterPosition is relative to the Segment data start.
            cluster_pos_in_segment = cluster_abs - seg_start
            cue_point = (
                _ebml_element(b"\xb7", _encode_uint(first_time)) +
                _ebml_element(b"\xf7", b"\x01") +  # CueTrack = 1
                _ebml_element(b"\xf1", _encode_uint(cluster_pos_in_segment))
            )
            cues.append(_ebml_element(b"\xbb", cue_point))

        if not cues:
            return bool(shift)

        cues_blob = _ebml_element(b"\x1c\x53\xbb\x6b", b"".join(cues))
        # SeekHead goes at the very start of Segment data (Chrome only reads it
        # there), Cues goes at the end. All positions are relative to Segment.
        head_at = seg_start if segment_idx >= 0 else 0
        base_cues_at = len(data) - head_at          # before SeekHead insertion
        seek_id = b"\x1c\x53\xbb\x6b"              # Cues ID is itself a 4-byte VINT
        seekhead = None
        for _ in range(5):
            cues_at = base_cues_at + (len(seekhead) if seekhead else 0)
            seek_entry = (_ebml_element(b"\x4b", seek_id) +
                          _ebml_element(b"\x4f", _encode_uint(cues_at)))
            new_seekhead = _ebml_element(b"\x11\x4d\x9b\x74", seek_entry)
            if seekhead is not None and len(new_seekhead) == len(seekhead):
                seekhead = new_seekhead
                break
            seekhead = new_seekhead

        data.extend(cues_blob)
        data[head_at:head_at] = seekhead
        if segment_idx >= 0:
            new_seg_size = seg_size + len(cues_blob) + len(seekhead)
            new_seg_bytes = _encode_vint(new_seg_size, seg_len)
            if len(new_seg_bytes) == seg_len:
                data[segment_idx + 4: segment_idx + 4 + seg_len] = new_seg_bytes
        path.write_bytes(bytes(data))
        return True
    except Exception:
        return False


def find_chrome(explicit: Optional[str] = None) -> str:
    candidates = list(CHROME_CANDIDATES)
    if explicit:
        candidates.insert(0, explicit)
    env = os.environ.get("WE_CHROME_PATH")
    if env:
        candidates.insert(0, env)
    if sys.platform == "win32":
        user = os.environ.get("USERNAME", "")
        candidates = [c.format(user=user) if "{user}" in c else c for c in candidates]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    which = shutil.which("google-chrome") or shutil.which("chrome") or shutil.which("chromium")
    if which:
        return which
    raise CaptureError(
        "Google Chrome was not found. Set WE_CHROME_PATH or configure the Chrome executable."
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_static_handler(root: Path):
    class StaticHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass  # capture server stays quiet; progress goes through the job log

        def do_GET(self) -> None:  # noqa: N802
            try:
                from urllib.parse import unquote, urlparse
                raw_path = unquote(urlparse(self.path).path)
                rel = raw_path.lstrip("/") or "index.html"
                target = (root / rel.replace("/", os.sep)).resolve()
                if not target.is_relative_to(root.resolve()):
                    self.send_error(403)
                    return
                if target.is_dir():
                    target = target / "index.html"
                if not target.is_file():
                    self.send_error(404)
                    return
                size = target.stat().st_size
                ctype = MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                if self.command == "HEAD":
                    return
                with target.open("rb") as fh:
                    while True:
                        chunk = fh.read(64 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                try:
                    self.send_error(500)
                except Exception:
                    pass

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

    return StaticHandler


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        # Chrome aborts speculative/prefetch connections constantly; those
        # ConnectionResetErrors are harmless noise, not capture failures.
        import sys as _sys
        exc = _sys.exc_info()[1]
        if not isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            super().handle_error(request, client_address)


class StaticServer:
    def __init__(self, root: Path):
        self.root = root
        self.server: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None
        self.port = 0

    def __enter__(self) -> "StaticServer":
        handler = make_static_handler(self.root)
        self.server = QuietThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True,
                                       name="we-capture-http")
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None


# ---------------------------------------------------------------------------
# Minimal CDP WebSocket client (stdlib only)
# ---------------------------------------------------------------------------


class CDPClient:
    """Tiny Chrome DevTools Protocol client over a single WebSocket connection."""

    def __init__(self, ws_url: str, timeout: float = 180.0):
        from urllib.parse import urlparse
        parsed = urlparse(ws_url)
        if parsed.scheme not in ("ws", "wss"):
            raise CaptureError(f"unsupported CDP URL: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path + (("?" + parsed.query) if parsed.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        if parsed.scheme == "wss":
            import ssl
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CaptureError("Chrome closed the WebSocket during handshake")
            response += chunk
        if b"101" not in response.split(b"\r\n", 1)[0]:
            raise CaptureError(f"WebSocket handshake failed: {response[:160]!r}")
        self._buf = response.split(b"\r\n\r\n", 1)[1]
        self._next_id = 1
        self._events: List[Dict[str, Any]] = []

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise CaptureError("Chrome closed the WebSocket")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self) -> str:
        first = self._recv_exact(2)
        opcode = first[0] & 0x0F
        length = first[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._recv_exact(8))[0]
        masked = bool(first[1] & 0x80)
        mask = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(length)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x8:
            raise CaptureError("Chrome closed the WebSocket connection")
        if opcode == 0x9:  # ping -> pong
            self._send_raw(0xA, payload)
            return self._recv_frame()
        return payload.decode("utf-8", errors="replace")

    def _send_raw(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header.extend(struct.pack(">H", n))
        else:
            header.append(127)
            header.extend(struct.pack(">Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        self.sock.sendall(bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def call(self, method: str, params: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> Dict[str, Any]:
        msg_id = self._next_id
        self._next_id += 1
        if timeout is not None:
            self.sock.settimeout(timeout)
        self._send_frame(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + (timeout or 180.0)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureError(f"CDP {method} timed out")
            self.sock.settimeout(remaining)
            message = json.loads(self._recv_frame())
            if message.get("id") == msg_id:
                if "error" in message:
                    err = message["error"]
                    raise CaptureError(f"CDP {method} failed: {err.get('message', err)}")
                return message.get("result") or {}
            if "method" in message:
                self._events.append(message)

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Browser control
# ---------------------------------------------------------------------------


def wait_for_page(cdp: CDPClient, url: str, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    cdp.call("Page.enable")
    cdp.call("Page.navigate", {"url": url})
    while time.monotonic() < deadline:
        cdp.call("Runtime.evaluate", {"expression": "document.readyState"}, timeout=5)
        # Drain events from the evaluate round-trip.
        for event in cdp._events[:]:
            if event.get("method") == "Page.loadEventFired":
                cdp._events.remove(event)
                return
        time.sleep(0.3)
    raise CaptureError("the wallpaper page did not finish loading in time")


def evaluate(cdp: CDPClient, expression: str, await_promise: bool = False,
             timeout: Optional[float] = None) -> Any:
    result = cdp.call("Runtime.evaluate", {
        "expression": expression,
        "awaitPromise": await_promise,
        "returnByValue": True,
    }, timeout=timeout)
    if "exceptionDetails" in result:
        detail = result["exceptionDetails"]
        text = detail.get("text", "")
        exc = detail.get("exception", {}).get("description", "")
        raise CaptureError(f"page script error: {text} {exc}".strip())
    return result.get("result", {}).get("value")


def build_capture_expression(props: Dict[str, Any], duration_ms: int, fps: int,
                            bitrate: int) -> str:
    """Build an async IIFE that records the wallpaper and returns base64 WebM."""
    config_js = json.dumps({
        "properties": props,
        "durationMs": duration_ms,
        "fps": fps,
        "bitrate": bitrate,
    }, ensure_ascii=False)

    return """
(async () => {
  const cfg = __CAPTURE_CONFIG__;
  const before = [];
  const all = () => Array.from(document.querySelectorAll('canvas'));
  all().forEach((c) => before.push(c));

  // Wait until a canvas exists (some apps build it asynchronously).
  const deadline = performance.now() + 25000;
  while (all().length === 0 && performance.now() < deadline) {
    await new Promise((r) => setTimeout(r, 100));
  }
  const canvases = all();
  if (!canvases.length) throw new Error('No canvas found in the web wallpaper');

  // Pick the largest canvas: that is the rendered wallpaper stage.
  const src = canvases.slice().sort((a, b) => (b.width * b.height) - (a.width * a.height))[0];
  if (!src.width || !src.height) throw new Error('The wallpaper canvas has zero size');

  // Apply property preset through the host shim, if provided.
  if (cfg.properties && Object.keys(cfg.properties).length) {
    try {
      if (window.wallpaperPropertyListener) {
        window.wallpaperPropertyListener.applyUserProperties(cfg.properties);
      }
      window.__WE_CAPTURE_PROPERTIES__ = cfg.properties;
    } catch (e) {}
  }

  // Many web wallpapers start with an intro / "enter" overlay and do not
  // initialise the 3D scene until it is dismissed. Engage it automatically.
  const engageSelectors = [
    '#skip', '.skip', '#enter', '.enter', '.start-button', '#start',
    'button[id*="skip" i]', 'button[class*="skip" i]',
    'button[id*="enter" i]', 'button[class*="enter" i]',
  ];
  for (const sel of engageSelectors) {
    const btn = document.querySelector(sel);
    if (!btn) continue;
    try {
      const visible = btn.getBoundingClientRect();
      if (visible.width && visible.height) {
        btn.click();
        await new Promise((r) => setTimeout(r, 600));
        break;
      }
    } catch (e) {}
  }

  // Wait (up to 20s) for the canvas to show real pixels instead of black.
  const probe = document.createElement('canvas');
  probe.width = 16; probe.height = 16;
  const pctx = probe.getContext('2d', { willReadFrequently: true });
  const hasContent = () => {
    try {
      pctx.clearRect(0, 0, 16, 16);
      pctx.drawImage(src, 0, 0, 16, 16);
      const px = pctx.getImageData(0, 0, 16, 16).data;
      let sum = 0;
      for (let i = 0; i < px.length; i += 4) sum += px[i] + px[i + 1] + px[i + 2];
      return sum > 16 * 16 * 12;
    } catch (e) { return false; }
  };
  const contentDeadline = performance.now() + 20000;
  while (!hasContent() && performance.now() < contentDeadline) {
    await new Promise((r) => setTimeout(r, 250));
  }

  // Let the scene settle after property changes / first load.
  await new Promise((r) => setTimeout(r, 1200));

  const relay = document.createElement('canvas');
  relay.width = src.width;
  relay.height = src.height;
  relay.style.cssText = 'position:fixed;left:-99999px;top:0;pointer-events:none';
  document.body.appendChild(relay);
  const ctx = relay.getContext('2d', { alpha: false });
  if (!ctx) throw new Error('Could not create the 2D relay canvas');

  let drawing = true;
  let drawn = 0;
  const drawLoop = () => {
    if (!drawing) return;
    try { ctx.drawImage(src, 0, 0, relay.width, relay.height); drawn++; }
    catch (e) {}
    requestAnimationFrame(drawLoop);
  };
  requestAnimationFrame(drawLoop);

  const stream = relay.captureStream(cfg.fps);
  const mimeCandidates = [
    'video/webm;codecs=vp9',
    'video/webm;codecs=vp8',
    'video/webm',
  ];
  const mime = mimeCandidates.find((m) =>
    window.MediaRecorder && MediaRecorder.isTypeSupported(m)) || '';
  if (!mime) throw new Error('MediaRecorder WebM encoding is not supported by this Chrome');

  const recorder = new MediaRecorder(stream, {
    mimeType: mime,
    videoBitsPerSecond: cfg.bitrate,
  });
  const chunks = [];
  recorder.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
  const stopped = new Promise((resolve) => { recorder.onstop = resolve; });
  recorder.start(500);

  const started = performance.now();
  await new Promise((r) => setTimeout(r, cfg.durationMs));
  if (recorder.state !== 'inactive') recorder.stop();
  await stopped;
  drawing = false;
  stream.getTracks().forEach((t) => t.stop());
  relay.remove();

  const blob = new Blob(chunks, { type: 'video/webm' });
  if (!blob.size) throw new Error('Chrome produced an empty WebM recording');
  const buf = await blob.arrayBuffer();
  let binary = '';
  const bytes = new Uint8Array(buf);
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
  }
  return {
    base64: btoa(binary),
    bytes: blob.size,
    width: src.width,
    height: src.height,
    drawnFrames: drawn,
    elapsedMs: Math.round(performance.now() - started),
    mime: mime,
  };
})()
""".replace("__CAPTURE_CONFIG__", config_js)


def record_wallpaper(folder: Path, output_path: Path, progress: Progress,
                     *, duration_sec: float = 12.0, fps: int = 30,
                     bitrate_mbps: float = 8.0, start_delay_sec: float = 2.0,
                     properties: Optional[Dict[str, Any]] = None,
                     chrome_path: Optional[str] = None,
                     entry_file: Optional[str] = None) -> Dict[str, Any]:
    """Render and record a web wallpaper to a WebM file.

    Returns a small result dict describing the recorded stream.
    """
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise CaptureError(f"wallpaper folder not found: {folder}")

    entry = str(entry_file or "index.html").replace("\\", "/").lstrip("/")
    if not (folder / entry).is_file():
        matches = [p.name for p in folder.glob("*.html")]
        if matches:
            entry = matches[0]
        else:
            raise CaptureError(f"no HTML entry file found in {folder}")
    if not (folder / entry).is_file():
        raise CaptureError(f"entry file not found: {entry}")

    duration_sec = max(1.0, min(600.0, float(duration_sec)))
    fps = max(1, min(60, int(fps)))
    bitrate = max(500_000, min(80_000_000, int(float(bitrate_mbps) * 1_000_000)))
    start_delay_ms = max(0, min(120_000, int(float(start_delay_sec) * 1000)))

    chrome = find_chrome(chrome_path)
    progress(0.05, "Starting local wallpaper server…", f"  serving {folder.name}")

    profile_dir = Path(tempfile.mkdtemp(prefix="we-extract-chrome-"))
    chrome_proc: Optional[subprocess.Popen] = None
    client: Optional[CDPClient] = None
    try:
        with StaticServer(folder) as static:
            debug_port = _free_port()
            url = f"http://127.0.0.1:{static.port}/{entry}"

            args = [
                chrome,
                f"--remote-debugging-port={debug_port}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run", "--no-default-browser-check",
                "--disable-sync", "--disable-extensions",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--enable-webgl", "--ignore-gpu-blocklist",
                "--window-position=-2400,-2400",
                "--window-size=1280,720",
                "about:blank",
            ]
            if sys.platform == "win32":
                args.append("--disable-gpu-sandbox")
            progress(0.1, "Launching Chrome…", f"  {Path(chrome).name}")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            chrome_proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )

            # Wait for the debugger endpoint.
            deadline = time.monotonic() + 30
            targets: List[Dict[str, Any]] = []
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{debug_port}/json/list", timeout=2
                    ) as response:
                        targets = json.loads(response.read().decode("utf-8"))
                    if targets:
                        break
                except (urllib.error.URLError, OSError, ValueError):
                    pass
                time.sleep(0.3)
            if not targets:
                raise CaptureError("Chrome's debugging endpoint did not start")
            page = next((t for t in targets if t.get("type") == "page"), targets[0])
            ws_url = page.get("webSocketDebuggerUrl")
            if not ws_url:
                raise CaptureError("Chrome did not provide a page WebSocket URL")

            client = CDPClient(ws_url, timeout=max(180.0, duration_sec * 4 + 60))
            client.call("Page.enable")
            client.call("Runtime.enable")
            client.call("Page.addScriptToEvaluateOnNewDocument", {"source": PRESERVE_HOOK})
            # Wallpaper Engine web wallpapers install their own host-API shim
            # when served outside the real host; do not inject ours over it.
            evaluate(client, "window.__WE_CAPTURE_PROPERTIES__ = " +
                     json.dumps(properties or {}, ensure_ascii=False) + ";")

            progress(0.2, "Loading wallpaper…", f"  {entry}")
            wait_for_page(client, url, timeout=90)

            if start_delay_ms:
                progress(0.28, "Letting the scene initialize…",
                         f"  waiting {start_delay_ms / 1000:.1f}s")
                time.sleep(start_delay_ms / 1000.0)

            progress(0.38, "Recording WebM…",
                     f"  {duration_sec:.1f}s @ {fps}fps, ~{bitrate_mbps:g} Mbps")
            expression = build_capture_expression(
                properties or {}, int(duration_sec * 1000), fps, bitrate
            )
            result = evaluate(client, expression, await_promise=True,
                             timeout=max(180.0, duration_sec * 4 + 60))
            if not isinstance(result, dict) or not result.get("base64"):
                raise CaptureError("the recorder returned no video data")

            progress(0.9, "Saving recording…", "  encoding complete")
            output_path = Path(output_path).expanduser()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            blob = base64.b64decode(result["base64"])
            if not blob.startswith(b"\x1a\x45\xdf\xa3"):
                raise CaptureError("the recorded data is not a valid WebM file")
            output_path.write_bytes(blob)
            elapsed = round(float(result.get("elapsedMs") or 0) / 1000.0, 2)
            # MediaRecorder streams WebM without a Duration, which makes players
            # report an infinite length and refuse to seek. Patch it in place.
            duration_patched = patch_webm_duration(output_path, elapsed)

            meta = {
                "bytes": len(blob),
                "width": int(result.get("width") or 0),
                "height": int(result.get("height") or 0),
                "durationSec": elapsed,
                "durationPatched": duration_patched,
                "drawnFrames": int(result.get("drawnFrames") or 0),
                "fps": fps,
                "output": str(output_path),
                "entryFile": entry,
            }
            progress(1.0, "Recording complete", f"  saved {output_path.name}")
            return meta
    finally:
        if client is not None:
            client.close()
        if chrome_proc is not None:
            try:
                chrome_proc.terminate()
                try:
                    chrome_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    chrome_proc.kill()
                    chrome_proc.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(profile_dir, ignore_errors=True)
