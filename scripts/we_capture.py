#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Web-wallpaper screen recorder for WE-Extract.

Renders a Wallpaper Engine ``web`` wallpaper in Chrome, records the live WebGL
canvas through a hidden 2D canvas relay (MediaRecorder / VP9 WebM), and writes
the resulting WebM to disk. Standard library only; Chrome is located on the host.

Why the 2D relay? ``MediaRecorder.captureStream()`` on a WebGL canvas produces
empty files in Chromium (the compositor never hands frames to the encoder).
Drawing the WebGL canvas into a plain 2D canvas each animation frame and
recording *that* canvas yields a valid, playable WebM.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import signal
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
from urllib.parse import unquote, urlparse

try:
    from we_extract_app.shared import (
        VERSION,
        atomic_write_bytes,
        decode_range,
        is_within,
        log,
        safe_name,
        setup_logging,
    )
    from we_extract_app.config import detect_chrome
    from we_extract_app.capture_webm import patch_webm_duration as _patch_webm_duration_impl
except ImportError:  # pragma: no cover - direct execution from elsewhere
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from we_extract_app.shared import (  # type: ignore
        VERSION,
        atomic_write_bytes,
        decode_range,
        is_within,
        log,
        safe_name,
        setup_logging,
    )
    from we_extract_app.config import detect_chrome  # type: ignore
    from we_extract_app.capture_webm import patch_webm_duration as _patch_webm_duration_impl  # type: ignore

Progress = Callable[[float, str, str], None]

# Record limits (A10) - must agree with config normalization.
MIN_DURATION_SEC = 1.0
MAX_DURATION_SEC = 3600.0
MIN_FPS = 1
MAX_FPS = 120
MIN_BITRATE_MBPS = 0.1
MAX_BITRATE_MBPS = 200.0
MIN_START_DELAY_SEC = 0.0
MAX_START_DELAY_SEC = 60.0

STALE_PROFILE_MAX_AGE_SEC = 24 * 60 * 60
CHUNK_BINDING = "__weChunk"
EVENTS_MAX = 4000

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


class CaptureError(RuntimeError):
    pass


class CaptureCancelled(CaptureError):
    pass


def patch_webm_duration(path: Path, duration_seconds: float) -> bool:
    """Patch WebM duration/cues. Public API kept for callers/tests."""
    return bool(_patch_webm_duration_impl(Path(path), float(duration_seconds)))


def _progress(progress: Optional[Progress], frac: float, message: str, line: str = "") -> None:
    if progress is None:
        return
    try:
        progress(frac, message, line)
    except Exception as exc:
        # Any progress exception is treated as cancellation (spec).
        raise CaptureCancelled(str(exc) or "cancelled") from exc


def _clamp_limit(name: str, value: float, lo: float, hi: float, progress: Optional[Progress]) -> float:
    try:
        num = float(value)
    except Exception:
        num = lo
    clamped = max(lo, min(hi, num))
    if clamped != num:
        msg = f"  note: {name} clamped from {value!r} to {clamped:g}"
        log(msg.strip())
        _progress(progress, 0.0, "Adjusting record limits…", msg)
    return clamped


def _cleanup_stale_chrome_profiles(max_age_sec: int = STALE_PROFILE_MAX_AGE_SEC) -> None:
    """Best-effort cleanup of stale we-extract-chrome-* temp dirs."""
    try:
        tmp_root = Path(tempfile.gettempdir())
    except Exception:
        return
    now = time.time()
    try:
        candidates = list(tmp_root.glob("we-extract-chrome-*"))
    except Exception:
        return
    for p in candidates:
        try:
            if not p.is_dir():
                continue
            age = now - p.stat().st_mtime
            if age < max_age_sec:
                continue
            shutil.rmtree(p, ignore_errors=True)
        except Exception:
            # Best-effort, never fatal.
            continue


def _rmtree_with_retries(path: Path, retries: int = 5, delay_sec: float = 0.2) -> None:
    for attempt in range(retries):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except Exception:
            if attempt == retries - 1:
                # Final best-effort.
                shutil.rmtree(path, ignore_errors=True)
                return
            time.sleep(delay_sec * (attempt + 1))


def _etag_for_stat(st: os.stat_result) -> str:
    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    return f'"{mtime_ns:x}-{st.st_size:x}"'


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except Exception:
        try:
            if path.exists():
                path.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# A8: Static HTTP server with Range support
# ---------------------------------------------------------------------------


def make_static_handler(root: Path):
    root_resolved = root.resolve()

    class StaticHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return  # capture server stays quiet; progress goes through logging

        def _resolve_target(self) -> Optional[Tuple[Path, os.stat_result]]:
            raw_path = unquote(urlparse(self.path).path)
            rel = raw_path.lstrip("/") or "index.html"
            target = (root / rel.replace("/", os.sep)).resolve()
            if not is_within(target, root_resolved):
                self.send_error(403)
                return None
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                self.send_error(404)
                return None
            try:
                st = target.stat()
            except OSError:
                self.send_error(404)
                return None
            return target, st

        def _send_common_headers(self, ctype: str, etag: str) -> None:
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=60")
            self.send_header("ETag", etag)

        def do_GET(self) -> None:  # noqa: N802
            try:
                resolved = self._resolve_target()
                if resolved is None:
                    return
                target, st = resolved
                size = int(st.st_size)
                ctype = MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                etag = _etag_for_stat(st)

                inm = self.headers.get("If-None-Match")
                if inm and inm.strip() == etag:
                    self.send_response(304)
                    self._send_common_headers(ctype, etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                range_header = self.headers.get("Range")
                if range_header:
                    rng = decode_range(range_header, size)
                    if rng is None:
                        self.send_response(416)
                        self._send_common_headers(ctype, etag)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    start, end = rng
                    length = end - start + 1
                    self.send_response(206)
                    self._send_common_headers(ctype, etag)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    if self.command == "HEAD":
                        return
                    with target.open("rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(64 * 1024, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                    return

                self.send_response(200)
                self._send_common_headers(ctype, etag)
                self.send_header("Content-Length", str(size))
                self.end_headers()
                if self.command == "HEAD":
                    return
                with target.open("rb") as fh:
                    while True:
                        chunk = fh.read(64 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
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
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Chrome aborts speculative/prefetch connections constantly; those
        # ConnectionResetErrors are harmless noise, not capture failures.
        exc = sys.exc_info()[1]
        if not isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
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
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
            name="we-capture-http",
        )
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.server is not None:
            try:
                self.server.shutdown()
            except Exception:
                pass
            try:
                self.server.server_close()
            except Exception:
                pass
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
            if len(response) > 65536:
                raise CaptureError("Chrome WebSocket handshake response too large")
        header_bytes, rest = response.split(b"\r\n\r\n", 1)
        if b"101" not in header_bytes.split(b"\r\n", 1)[0]:
            raise CaptureError(f"WebSocket handshake failed: {header_bytes[:160]!r}")
        self._buf = bytearray(rest)
        self._next_id = 1
        self._events: List[Dict[str, Any]] = []
        self._binding_chunks: List[bytes] = []
        self._binding_lock = threading.Lock()

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise CaptureError("Chrome closed the WebSocket")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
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

    def _send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def _send_pong(self, payload: bytes) -> None:
        self._send_frame(0xA, payload)

    def _recv_message(self) -> str:
        """Receive one complete WebSocket message, handling fragmentation/control frames."""
        fragments: List[bytes] = []
        frag_opcode: Optional[int] = None
        while True:
            first2 = self._recv_exact(2)
            fin = bool(first2[0] & 0x80)
            opcode = first2[0] & 0x0F
            masked = bool(first2[1] & 0x80)
            length = first2[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # close
                raise CaptureError("Chrome closed the WebSocket connection")
            if opcode == 0x9:  # ping
                self._send_pong(payload)
                continue
            if opcode == 0xA:  # pong
                continue

            if opcode == 0x0:  # continuation
                if frag_opcode is None:
                    # Unexpected continuation; ignore to be robust.
                    continue
                fragments.append(payload)
                if fin:
                    full = b"".join(fragments)
                    op = frag_opcode
                    fragments = []
                    frag_opcode = None
                    if op == 0x1:
                        return full.decode("utf-8", errors="replace")
                    # Ignore binary/non-text assembled messages.
                    continue
                continue

            if opcode in (0x1, 0x2):  # text/binary
                if fin:
                    if opcode == 0x1:
                        return payload.decode("utf-8", errors="replace")
                    # Binary message; ignore.
                    continue
                frag_opcode = opcode
                fragments = [payload]
                continue

            # Unknown opcode: ignore.

    def _append_event(self, message: Dict[str, Any]) -> None:
        self._events.append(message)
        if len(self._events) > EVENTS_MAX:
            # Drop oldest to keep memory bounded during long recordings.
            drop = len(self._events) - EVENTS_MAX
            del self._events[:drop]
        if message.get("method") == "Runtime.bindingCalled":
            params = message.get("params") or {}
            if params.get("name") == CHUNK_BINDING:
                payload = str(params.get("payload") or "")
                if payload:
                    # Payload is base64 for a single chunk, or a small JSON control.
                    try:
                        if payload.startswith("{"):
                            obj = json.loads(payload)
                            if obj.get("type") == "chunk" and obj.get("data"):
                                data = base64.b64decode(str(obj["data"]))
                            elif obj.get("type") == "end":
                                data = b""
                            else:
                                data = b""
                        else:
                            data = base64.b64decode(payload)
                    except Exception:
                        data = b""
                    if data:
                        with self._binding_lock:
                            self._binding_chunks.append(data)

    def pop_binding_chunks(self) -> List[bytes]:
        with self._binding_lock:
            if not self._binding_chunks:
                return []
            chunks = self._binding_chunks
            self._binding_chunks = []
            return chunks

    def call(self, method: str, params: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> Dict[str, Any]:
        msg_id = self._next_id
        self._next_id += 1
        if timeout is not None:
            self.sock.settimeout(timeout)
        self._send_text(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + (timeout or 180.0)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureError(f"CDP {method} timed out")
            self.sock.settimeout(min(remaining, 30.0))
            try:
                raw = self._recv_message()
            except socket.timeout:
                # Keep waiting until overall deadline.
                continue
            try:
                message = json.loads(raw)
            except Exception:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") == msg_id:
                if "error" in message:
                    err = message["error"] or {}
                    raise CaptureError(f"CDP {method} failed: {err.get('message', err)}")
                return message.get("result") or {}
            if "method" in message:
                self._append_event(message)

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def evaluate(client: CDPClient, expression: str, await_promise: bool = False,
             timeout: Optional[float] = None) -> Any:
    result = client.call(
        "Runtime.evaluate",
        {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
        },
        timeout=timeout,
    )
    if "exceptionDetails" in result:
        details = result["exceptionDetails"]
        exc = details.get("exception") or {}
        text = exc.get("description") or details.get("text") or "evaluation failed"
        raise CaptureError(text)
    return (result.get("result") or {}).get("value")


def wait_for_page(client: CDPClient, url: str, timeout: float = 90.0) -> Dict[str, Any]:
    nav = client.call("Page.navigate", {"url": url}, timeout=timeout)
    error_text = str(nav.get("errorText") or "").strip()
    if error_text:
        raise CaptureError(f"page navigation failed: {error_text}")
    deadline = time.monotonic() + timeout
    last_state = ""
    while time.monotonic() < deadline:
        remaining = max(1.0, deadline - time.monotonic())
        try:
            state = evaluate(client, "document.readyState", timeout=min(remaining, 15.0))
            last_state = str(state or "")
            if last_state in ("interactive", "complete"):
                return {"readyState": last_state}
        except CaptureError:
            pass
        time.sleep(0.25)
    raise CaptureError(f"page did not become ready (last readyState={last_state!r})")


def find_chrome(explicit: Optional[str] = None) -> str:
    """Resolve Chrome/Chromium/Edge/Brave via shared config discovery (A9)."""
    info = detect_chrome(explicit)
    if info.get("available") and info.get("path"):
        return str(info["path"])
    tried = info.get("tried") or []
    detail = str(info.get("error") or "Chrome/Chromium/Edge/Brave not found")
    if tried:
        detail += f" Tried: {', '.join(str(t) for t in tried[:8])}"
    raise CaptureError(detail)

def build_capture_expression(duration_ms: int, fps: int, bitrate: int) -> str:
    """Build the page-side recorder expression.

    D7: chunks are streamed to Python via Runtime.addBinding (__weChunk) as they
    arrive. Runtime.evaluate returns only small JSON metadata. No giant base64.
    """
    payload = json.dumps(
        {
            "durationMs": int(duration_ms),
            "fps": int(fps),
            "bitrate": int(bitrate),
            "binding": CHUNK_BINDING,
        },
        ensure_ascii=False,
    )
    return r"""(async () => {
  const CFG = __PAYLOAD__;
  const BINDING = CFG.binding;
  const send = (obj) => {
    try {
      const fn = window[BINDING];
      if (typeof fn !== 'function') return false;
      fn(JSON.stringify(obj));
      return true;
    } catch (e) {
      return false;
    }
  };
  const b64FromBytes = (u8) => {
    let s = '';
    const step = 0x8000;
    for (let i = 0; i < u8.length; i += step) {
      const sub = u8.subarray(i, i + step);
      s += String.fromCharCode.apply(null, sub);
    }
    return btoa(s);
  };

  const pickCanvas = () => {
    const canvases = Array.from(document.querySelectorAll('canvas'));
    if (!canvases.length) return null;
    let best = null;
    let bestScore = -1;
    for (const c of canvases) {
      const w = c.width || c.clientWidth || 0;
      const h = c.height || c.clientHeight || 0;
      const area = w * h;
      let score = area;
      let gl = null;
      try { gl = c.getContext('webgl2') || c.getContext('webgl'); } catch (e) {}
      if (gl) score += 1_000_000_000;
      const r = c.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) score += 10_000_000;
      if (score > bestScore) { bestScore = score; best = c; }
    }
    return best;
  };

  const src = pickCanvas();
  if (!src) {
    return { ok: false, error: 'No canvas element found. Wallpaper may not have loaded or may not use canvas/WebGL.' };
  }

  const width = src.width || src.clientWidth || 1920;
  const height = src.height || src.clientHeight || 1080;
  const out = document.createElement('canvas');
  out.width = width;
  out.height = height;
  const ctx = out.getContext('2d', { alpha: false, desynchronized: true });
  if (!ctx) {
    return { ok: false, error: 'Failed to create 2D relay canvas.' };
  }

  let drawnFrames = 0;
  let running = true;
  let lastDraw = 0;
  const frameInterval = 1000 / Math.max(1, CFG.fps);
  const draw = (ts) => {
    if (!running) return;
    if (!lastDraw || (ts - lastDraw) >= frameInterval - 1) {
      try {
        ctx.drawImage(src, 0, 0, width, height);
        drawnFrames += 1;
        lastDraw = ts;
      } catch (e) {}
    }
    requestAnimationFrame(draw);
  };
  requestAnimationFrame(draw);

  const stream = out.captureStream(Math.max(1, CFG.fps));
  let mime = '';
  const mimeCandidates = [
    'video/webm;codecs=vp9',
    'video/webm;codecs=vp8',
    'video/webm'
  ];
  for (const c of mimeCandidates) {
    if (window.MediaRecorder && MediaRecorder.isTypeSupported(c)) { mime = c; break; }
  }
  if (!mime) {
    running = false;
    return { ok: false, error: 'MediaRecorder WebM is not supported in this browser.' };
  }

  let recorder;
  try {
    recorder = new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: Math.max(100000, CFG.bitrate|0) });
  } catch (e) {
    running = false;
    return { ok: false, error: 'Failed to create MediaRecorder: ' + (e && e.message ? e.message : String(e)) };
  }

  const startedAt = performance.now();
  let bytesSent = 0;
  let chunkCount = 0;
  let recorderError = null;

  recorder.onerror = (ev) => {
    recorderError = (ev && ev.error && ev.error.message) ? ev.error.message : 'MediaRecorder error';
  };

  recorder.ondataavailable = async (ev) => {
    if (!ev.data || !ev.data.size) return;
    try {
      const buf = await ev.data.arrayBuffer();
      const u8 = new Uint8Array(buf);
      const b64 = b64FromBytes(u8);
      send({ type: 'chunk', data: b64 });
      bytesSent += u8.length;
      chunkCount += 1;
    } catch (e) {
      recorderError = 'Failed to serialize recorder chunk: ' + (e && e.message ? e.message : String(e));
    }
  };

  const stopped = new Promise((resolve) => {
    recorder.onstop = () => resolve();
  });

  recorder.start(250);
  await new Promise(r => setTimeout(r, Math.max(1, CFG.durationMs|0)));
  running = false;

  try {
    if (recorder.state !== 'inactive') recorder.stop();
  } catch (e) {}
  await stopped;

  const elapsedMs = Math.round(performance.now() - startedAt);
  send({ type: 'end', chunks: chunkCount, bytes: bytesSent, drawnFrames, width, height, elapsedMs, error: recorderError });
  return {
    ok: !recorderError,
    error: recorderError,
    width, height,
    elapsedMs,
    drawnFrames,
    bytesSent,
    chunkCount,
    mime
  };
})()""".replace("__PAYLOAD__", payload)


def _kill_chrome_process(proc: Optional[subprocess.Popen[Any]]) -> None:
    if proc is None:
        return
    pid = proc.pid
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=5)
            except Exception:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.poll()
    except Exception:
        pass


def _launch_chrome(args: List[str]) -> subprocess.Popen[Any]:
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(args, **kwargs)


def _wait_for_cdp(port: int, proc: subprocess.Popen[Any], timeout_sec: float = 30.0) -> List[Dict[str, Any]]:
    deadline = time.monotonic() + timeout_sec
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise CaptureError(f"Chrome exited early with code {proc.returncode}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                targets = json.loads(response.read().decode("utf-8"))
            if isinstance(targets, list) and targets:
                return targets
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
            last_err = exc
        time.sleep(0.3)
    if last_err:
        raise CaptureError(f"Chrome's debugging endpoint did not start: {last_err}")
    raise CaptureError("Chrome's debugging endpoint did not start")


def _build_chrome_args(chrome: str, profile_dir: Path, debug_port: int, offline_mode: bool,
                       disable_gpu_sandbox: bool, disable_gpu: bool = False) -> List[str]:
    args = [
        chrome,
        f"--remote-debugging-port={debug_port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-breakpad",
        "--disable-component-update",
        "--disable-renderer-backgrounding",
        "--autoplay-policy=no-user-gesture-required",
        "--mute-audio",
        "--hide-scrollbars",
        "--window-size=1920,1080",
    ]
    if offline_mode:
        args.append("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1")
    if disable_gpu_sandbox:
        args.append("--disable-gpu-sandbox")
    if disable_gpu:
        # Some Windows/headless GPU stacks never deliver canvas capture frames;
        # software compositing makes MediaRecorder produce data.
        args.append("--disable-gpu")
    args.append("--headless=new")
    args.append("about:blank")
    return args


def _write_part_file(part_path: Path, client: CDPClient, stop_event: threading.Event) -> None:
    part_path.parent.mkdir(parents=True, exist_ok=True)
    with part_path.open("ab") as fh:
        while not stop_event.is_set():
            chunks = client.pop_binding_chunks()
            if chunks:
                for chunk in chunks:
                    fh.write(chunk)
                fh.flush()
            else:
                time.sleep(0.05)
        for chunk in client.pop_binding_chunks():
            fh.write(chunk)
        fh.flush()

def _record_once(
    folder: Path,
    output_path: Path,
    progress: Progress,
    *,
    duration_sec: float = 15,
    fps: int = 30,
    bitrate_mbps: float = 8,
    start_delay_sec: float = 2,
    properties: Optional[Dict[str, Any]] = None,
    chrome_path: Optional[str] = None,
    entry_file: Optional[str] = None,
    offline_mode: bool = False,
    disable_gpu: bool = False,
) -> Dict[str, Any]:
    """Single capture attempt; ``record_wallpaper`` wraps this with a GPU fallback."""
    folder = Path(folder).resolve()
    output_path = Path(output_path)
    if not folder.is_dir():
        raise CaptureError(f"wallpaper folder not found: {folder}")

    # A10: validate/clamp limits with explicit notes.
    duration_sec = _clamp_limit("durationSec", duration_sec, MIN_DURATION_SEC, MAX_DURATION_SEC, progress)
    fps_i = int(_clamp_limit("fps", fps, MIN_FPS, MAX_FPS, progress))
    bitrate_mbps_f = float(_clamp_limit("bitrateMbps", bitrate_mbps, MIN_BITRATE_MBPS, MAX_BITRATE_MBPS, progress))
    start_delay_sec = float(_clamp_limit("startDelaySec", start_delay_sec, MIN_START_DELAY_SEC, MAX_START_DELAY_SEC, progress))

    if entry_file:
        entry = (folder / entry_file).resolve()
        if not is_within(entry, folder) or not entry.is_file():
            raise CaptureError(f"entry file not found in wallpaper folder: {entry_file}")
        rel_entry = entry.relative_to(folder).as_posix()
    else:
        index = folder / "index.html"
        if not index.is_file():
            # Try common alternatives.
            candidates = [p for p in folder.iterdir() if p.suffix.lower() in (".html", ".htm") and p.is_file()]
            if not candidates:
                raise CaptureError(f"no index.html found in {folder}")
            index = sorted(candidates, key=lambda p: p.name.lower())[0]
        rel_entry = index.relative_to(folder).as_posix()

    chrome = find_chrome(chrome_path)
    _cleanup_stale_chrome_profiles()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = output_path.with_name(output_path.name + ".part")
    _safe_unlink(part_path)

    profile_dir = Path(tempfile.mkdtemp(prefix="we-extract-chrome-"))
    chrome_proc: Optional[subprocess.Popen[Any]] = None
    client: Optional[CDPClient] = None
    writer_stop = threading.Event()
    writer_thread: Optional[threading.Thread] = None
    success = False

    def cleanup() -> None:
        nonlocal client, chrome_proc, writer_thread
        writer_stop.set()
        if writer_thread is not None:
            try:
                writer_thread.join(timeout=10)
            except Exception:
                pass
            writer_thread = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
            client = None
        if chrome_proc is not None:
            _kill_chrome_process(chrome_proc)
            chrome_proc = None
        _rmtree_with_retries(profile_dir)
        if not success:
            _safe_unlink(part_path)

    try:
        _progress(progress, 0.02, "Locating Chrome…", f"  chrome: {chrome}")
        log(f"capture: chrome={chrome}")

        # C6: no --disable-gpu-sandbox by default; retry once with it on launch failure.
        debug_port = 0
        launch_attempts = [False, True]
        last_launch_err: Optional[Exception] = None
        for disable_gpu_sandbox in launch_attempts:
            # Pick a free port.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                debug_port = int(s.getsockname()[1])
            args = _build_chrome_args(chrome, profile_dir, debug_port, offline_mode, disable_gpu_sandbox, disable_gpu)
            log(f"capture: launching chrome (gpu_sandbox_disabled={disable_gpu_sandbox}) port={debug_port}")
            chrome_proc = _launch_chrome(args)
            try:
                _wait_for_cdp(debug_port, chrome_proc, timeout_sec=30.0)
                last_launch_err = None
                break
            except Exception as exc:
                last_launch_err = exc
                log(f"capture: chrome launch/CDP wait failed: {exc}")
                _kill_chrome_process(chrome_proc)
                chrome_proc = None
                if not disable_gpu_sandbox:
                    _progress(progress, 0.05, "Retrying Chrome launch…", "  note: retrying with --disable-gpu-sandbox")
                    continue
                raise CaptureError(f"Chrome launch failed: {exc}") from exc
        if last_launch_err is not None:
            raise CaptureError(f"Chrome launch failed: {last_launch_err}")

        assert chrome_proc is not None
        targets = _wait_for_cdp(debug_port, chrome_proc, timeout_sec=30.0)
        page_target = None
        for t in targets:
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                page_target = t
                break
        if page_target is None:
            # Create a page target via CDP HTTP endpoint.
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{debug_port}/json/new?about:blank", method="PUT")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    page_target = json.loads(resp.read().decode("utf-8"))
            except Exception:
                page_target = targets[0]
        ws_url = str(page_target.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            raise CaptureError("Chrome page target missing webSocketDebuggerUrl")

        client = CDPClient(ws_url, timeout=max(180.0, duration_sec + 120.0))
        client.call("Runtime.enable")
        client.call("Page.enable")
        client.call("Network.enable")
        try:
            client.call("Runtime.addBinding", {"name": CHUNK_BINDING})
        except Exception as exc:
            raise CaptureError(f"failed to register CDP binding: {exc}") from exc

        # Inject preserveDrawingBuffer hook.
        client.call("Page.addScriptToEvaluateOnNewDocument", {"source": PRESERVE_HOOK})

        with StaticServer(folder) as srv:
            page_url = f"http://127.0.0.1:{srv.port}/{rel_entry}"
            _progress(progress, 0.1, "Loading wallpaper…", f"  url: {page_url}")
            log(f"capture: navigate {page_url}")
            wait_for_page(client, page_url, timeout=90.0)

            if start_delay_sec > 0:
                _progress(progress, 0.15, "Waiting for wallpaper to settle…", f"  delay: {start_delay_sec:g}s")
                # Sleep in small increments to honor cancellation via progress callback? 
                # progress may be called periodically by caller; we also call it ourselves.
                waited = 0.0
                step = 0.25
                while waited < start_delay_sec:
                    time.sleep(min(step, start_delay_sec - waited))
                    waited += step
                    _progress(progress, 0.15 + 0.1 * min(1.0, waited / max(start_delay_sec, 0.001)), "Waiting for wallpaper to settle…")

            # D8: blank-canvas probe before recording.
            probe_deadline = time.monotonic() + min(20.0, max(5.0, start_delay_sec + 5.0))
            probe_ok = False
            while time.monotonic() < probe_deadline:
                try:
                    probe = evaluate(client, r"""(() => {
                        const canvases = Array.from(document.querySelectorAll('canvas'));
                        for (const c of canvases) {
                          const w = c.width||c.clientWidth||0, h=c.height||c.clientHeight||0;
                          if (w < 2 || h < 2) continue;
                          try {
                            const gl = c.getContext('webgl2') || c.getContext('webgl');
                            if (gl) {
                              const px = new Uint8Array(4);
                              gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
                              if (px[3] !== 0 || px[0] !== 0 || px[1] !== 0 || px[2] !== 0) return {ok:true, kind:'webgl'};
                            }
                          } catch (e) {}
                          try {
                            const ctx = c.getContext('2d');
                            if (ctx) {
                              const d = ctx.getImageData(0, 0, 1, 1).data;
                              if (d[3] !== 0 || d[0] !== 0 || d[1] !== 0 || d[2] !== 0) return {ok:true, kind:'2d'};
                            }
                          } catch (e) {}
                        }
                        return {ok:false};
                    })()""", timeout=10.0)
                    if isinstance(probe, dict) and probe.get("ok"):
                        probe_ok = True
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            if not probe_ok:
                raise CaptureError(
                    "Canvas stayed blank until probe deadline. The wallpaper may require WebGL, "
                    "may not have loaded, or may be incompatible with headless capture."
                )

            _progress(progress, 0.3, "Recording…", f"  {duration_sec:g}s @ {fps_i}fps")
            writer_stop.clear()
            writer_thread = threading.Thread(target=_write_part_file, args=(part_path, client, writer_stop), daemon=True, name="we-capture-writer")
            writer_thread.start()

            expr = build_capture_expression(int(duration_sec * 1000), fps_i, int(bitrate_mbps_f * 1_000_000))
            eval_timeout = max(120.0, duration_sec + 120.0)
            result = evaluate(client, expr, await_promise=True, timeout=eval_timeout)

            writer_stop.set()
            writer_thread.join(timeout=30)
            writer_thread = None

            if not isinstance(result, dict):
                raise CaptureError("Recorder returned invalid result")
            if not result.get("ok"):
                err = str(result.get("error") or "recording failed")
                raise CaptureError(err)

            drawn_frames = int(result.get("drawnFrames") or 0)
            width = int(result.get("width") or 0)
            height = int(result.get("height") or 0)
            min_frames = max(1, int(fps_i * float(duration_sec) * 0.2))
            if drawn_frames < min_frames:
                raise CaptureError(
                    f"Recording produced too few frames ({drawn_frames} < {min_frames}). "
                    "The wallpaper may require WebGL, may not have loaded, or may be incompatible with headless capture."
                )

            if not part_path.is_file() or part_path.stat().st_size <= 0:
                raise CaptureError("Recording produced no output data")

            # Move .part to final output atomically.
            _progress(progress, 0.9, "Finalizing video…")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part_path, output_path)

            duration_patched = False
            try:
                duration_patched = bool(patch_webm_duration(output_path, float(duration_sec)))
            except Exception as exc:
                log(f"capture: duration patch failed: {exc}")
                duration_patched = False

            size_bytes = output_path.stat().st_size if output_path.exists() else 0
            result_obj: Dict[str, Any] = {
                "durationSec": float(duration_sec),
                "durationPatched": bool(duration_patched),
                "drawnFrames": drawn_frames,
                "fps": fps_i,
                "output": str(output_path),
                "entryFile": rel_entry,
                "width": width,
                "height": height,
                "bytes": int(size_bytes),
            }
            success = True
            _progress(progress, 1.0, "Recording complete", f"  output: {output_path}")
            log(f"capture: complete output={output_path} bytes={size_bytes} frames={drawn_frames} patched={duration_patched}")
            return result_obj

    except CaptureCancelled:
        log("capture: cancelled")
        cleanup()
        raise
    except Exception as exc:
        log(f"capture: failed: {exc}")
        cleanup()
        raise
    finally:
        # Ensure cleanup if not already done via success path? cleanup handles idempotence mostly.
        if not success:
            try:
                cleanup()
            except Exception:
                pass
        else:
            # On success, still clean chrome/profile; but don't delete output.
            try:
                writer_stop.set()
                if writer_thread is not None:
                    writer_thread.join(timeout=10)
            except Exception:
                pass
            try:
                if client is not None:
                    client.close()
            except Exception:
                pass
            try:
                if chrome_proc is not None:
                    _kill_chrome_process(chrome_proc)
            except Exception:
                pass
            try:
                _rmtree_with_retries(profile_dir)
            except Exception:
                pass


def record_wallpaper(
    folder: Path,
    output_path: Path,
    progress: Progress,
    *,
    duration_sec: float = 15,
    fps: int = 30,
    bitrate_mbps: float = 8,
    start_delay_sec: float = 2,
    properties: Optional[Dict[str, Any]] = None,
    chrome_path: Optional[str] = None,
    entry_file: Optional[str] = None,
    offline_mode: bool = False,
) -> Dict[str, Any]:
    """Record a web wallpaper folder to a WebM file.

    Public API preserved for extract.py/server.py callers. Some Windows/headless
    GPU configurations deliver canvas-capture frames to MediaRecorder as empty
    data, so a single retry runs with ``--disable-gpu`` when the first attempt
    produced no bytes at all.
    """
    common = dict(
        duration_sec=duration_sec,
        fps=fps,
        bitrate_mbps=bitrate_mbps,
        start_delay_sec=start_delay_sec,
        properties=properties,
        chrome_path=chrome_path,
        entry_file=entry_file,
        offline_mode=offline_mode,
    )
    try:
        return _record_once(folder, output_path, progress, **common)
    except CaptureError as exc:
        if "no output data" not in str(exc):
            raise
        log("capture: empty MediaRecorder data with GPU enabled; retrying with --disable-gpu")
        _progress(progress, 0.3, "Retrying capture without GPU\u2026",
                  "  note: software compositing (--disable-gpu)")
        return _record_once(folder, output_path, progress, disable_gpu=True, **common)
