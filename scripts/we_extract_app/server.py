"""HTTP server, API handlers, static serving, and runtime wiring."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

from . import config as cfgmod
from . import extract as extractmod
from . import scan as scanmod
from .jobs import JobCancelled
from .shared import PORT, VERSION, WEB_DIR, decode_range, is_within, log
from .state import CONFIG, JOBS, STATE_LOCK, WALLPAPERS

try:
    import we_capture  # type: ignore
except Exception:
    we_capture = None  # type: ignore


# Per-launch token (C2)
LAUNCH_TOKEN = secrets.token_urlsafe(24)

# Maximum accepted JSON request body (API payloads are small).
MAX_REQUEST_BODY = 2 * 1024 * 1024

# C1: Host validation
_ALLOWED_HOSTS_RE = re.compile(r"^(?:127\.0\.0\.1|localhost)(?::\d+)?$", re.I)


def _is_allowed_host(host_header: str, server_port: int) -> bool:
    if not host_header:
        return False
    h = host_header.strip()
    if not _ALLOWED_HOSTS_RE.match(h):
        return False
    # Must match localhost/127.0.0.1 with any port or the bound port; spec says only 127.0.0.1:<port> and localhost:<port>
    try:
        name, port_s = h.rsplit(":", 1)
        port = int(port_s)
    except Exception:
        return False
    return name.lower() in ("127.0.0.1", "localhost") and 1 <= port <= 65535


def _is_allowed_origin(origin: str, server_port: int) -> bool:
    if not origin:
        return True
    o = origin.strip().lower().rstrip("/")
    return o in {f"http://127.0.0.1:{server_port}", f"http://localhost:{server_port}"}


# style-src includes 'unsafe-inline' because the job progress bar width is updated
# via element.style.width from JS (CSSOM inline style). This is a local single-user
# 127.0.0.1 tool; script-src remains 'self' and no remote styles are loaded.
CSP_HEADER = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; media-src 'self'; font-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def _security_headers() -> Dict[str, str]:
    return {
        "Content-Security-Policy": CSP_HEADER,
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
    }


def _json_bytes(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def _read_json_body(handler: BaseHTTPRequestHandler) -> Dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length", "0") or "0")
    except ValueError:
        raise ValueError("invalid Content-Length header")
    if length < 0:
        raise ValueError("invalid Content-Length header")
    if length > MAX_REQUEST_BODY:
        # Drain a bounded amount so the client sees a clean 400 instead of a reset.
        remaining = min(length, MAX_REQUEST_BODY * 4)
        try:
            while remaining > 0:
                chunk = handler.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except Exception:
            pass
        raise ValueError("request body too large")
    raw = handler.rfile.read(length) if length > 0 else b"{}"
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"invalid JSON body: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


def _etag_for_stat(st: os.stat_result) -> str:
    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    return f'"{mtime_ns:x}-{st.st_size:x}"'


def _public_wallpaper(item: Dict[str, Any]) -> Dict[str, Any]:
    # D3: stop sending full files; send kind counts and indices/UI-needed info.
    files = item.get("files", [])
    preview_idx = item.get("previewIndex")
    video_idx = item.get("videoIndex")
    preview_file = files[preview_idx] if isinstance(preview_idx, int) and 0 <= preview_idx < len(files) else None
    video_file = files[video_idx] if isinstance(video_idx, int) and 0 <= video_idx < len(files) else None
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "type": item.get("type"),
        "workshopId": item.get("workshopId"),
        "path": item.get("path"),
        "sizeBytes": item.get("sizeBytes", 0),
        "fileCounts": item.get("fileCounts") or {},
        "previewIndex": preview_idx,
        "videoIndex": video_idx,
        "previewFile": preview_file,
        "videoFile": video_file,
        "entryFile": item.get("entryFile", ""),
        "recordCapable": bool(item.get("recordCapable")),
        "status": item.get("status", ""),
        "notes": item.get("notes", []),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "WEExtractor/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet default HTTP logging; our logger handles important events.
        return

    def _send(self, status: int, body: bytes, content_type: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for k, v in _security_headers().items():
                self.send_header(k, v)
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return

    def _send_json(self, status: int, payload: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
        headers = {"Cache-Control": "no-store"}
        if extra_headers:
            headers.update(extra_headers)
        self._send(status, _json_bytes(payload), "application/json; charset=utf-8", headers)

    def _reject(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _require_host(self) -> bool:
        host = self.headers.get("Host", "")
        port = self.server.server_port  # type: ignore[attr-defined]
        if not _is_allowed_host(host, port):
            self._reject(403, "invalid host")
            return False
        origin = self.headers.get("Origin")
        if origin and not _is_allowed_origin(origin, port):
            self._reject(403, "invalid origin")
            return False
        return True

    def _require_token(self) -> bool:
        # C2: require X-WE-Token for every POST and every /api/* request.
        # Allow ?token= only for GET/HEAD preview requests because <img>/<video> cannot set headers.
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        is_preview = self.command in ("GET", "HEAD") and path.startswith("/api/preview/")
        token = self.headers.get("X-WE-Token", "")
        if not token and is_preview:
            try:
                for part in (parsed.query or "").split("&"):
                    if part.startswith("token="):
                        token = unquote(part.split("=", 1)[1])
                        break
            except Exception:
                token = ""
        if not token or not secrets.compare_digest(token, LAUNCH_TOKEN):
            self._reject(401, "missing or invalid token")
            return False
        return True

    def _serve_index(self) -> None:
        index_path = WEB_DIR / "index.html"
        try:
            html = index_path.read_text(encoding="utf-8")
        except OSError:
            self._reject(404, "index.html not found")
            return
        # C2: embed per-launch token in meta tag
        if '<meta name="we-token"' not in html:
            html = html.replace(
                "<head>",
                f'<head>\n  <meta name="we-token" content="{LAUNCH_TOKEN}">',
                1,
            )
        else:
            html = re.sub(r'<meta name="we-token" content="[^"]*">', f'<meta name="we-token" content="{LAUNCH_TOKEN}">', html)
        body = html.encode("utf-8")
        self._send(200, body, "text/html; charset=utf-8", {"Cache-Control": "no-store"})

    def _serve_static(self, rel: str) -> None:
        # Serve only files under WEB_DIR
        safe_rel = rel.lstrip("/")
        target = (WEB_DIR / safe_rel).resolve()
        if not is_within(target, WEB_DIR) or not target.is_file():
            self._reject(404, "not found")
            return
        try:
            st = target.stat()
        except OSError:
            self._reject(404, "not found")
            return
        etag = _etag_for_stat(st)
        inm = self.headers.get("If-None-Match")
        headers = {
            "Cache-Control": "private, max-age=3600",
            "ETag": etag,
        }
        if inm and inm.strip() == etag:
            self._send(304, b"", mimetypes.guess_type(str(target))[0] or "application/octet-stream", headers)
            return
        try:
            body = target.read_bytes()
        except OSError:
            self._reject(404, "not found")
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self._send(200, body, ctype, headers)

    def do_GET(self) -> None:
        if not self._require_host():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        # Static index and assets - no token required? C2 says "require X-WE-Token for every POST and every /api/* request"
        # So static files are allowed without token (browser loads them), but API requires token.
        if path == "/" or path == "/index.html":
            return self._serve_index()
        if path.startswith("/api/"):
            if not self._require_token():
                return
            return self._handle_api_get(path)
        # static web assets
        if path.startswith("/"):
            rel = path[1:]
            # allow only known web files/subdirs
            if rel == "" or rel == "index.html":
                return self._serve_index()
            return self._serve_static(rel)
        self._reject(404, "not found")

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_OPTIONS(self) -> None:
        if not self._require_host():
            return
        self._send(204, b"", "text/plain", {
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-WE-Token",
            "Cache-Control": "no-store",
        })

    def _drain_body(self) -> None:
        """Consume an unread request body so the TCP close is clean (no RST)."""
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if 0 < length <= MAX_REQUEST_BODY:
            try:
                self.rfile.read(length)
            except Exception:
                pass

    def do_POST(self) -> None:
        if not self._require_host():
            self._drain_body()
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not path.startswith("/api/"):
            self._drain_body()
            self._reject(404, "not found")
            return
        try:
            body = _read_json_body(self)
        except ValueError as exc:
            self._reject(400, str(exc))
            return
        # Token check happens after the body is consumed (requests are bounded by
        # MAX_REQUEST_BODY) so rejected requests still close cleanly.
        if not self._require_token():
            return
        try:
            self._handle_api_post(path, body)
        except ValueError as exc:
            self._reject(400, str(exc))
        except Exception as exc:
            log("POST %s failed: %s", path, exc)
            self._reject(500, "Internal server error")

    # ---- API GET ----

    def _handle_api_get(self, path: str) -> None:
        if path == "/api/config":
            with STATE_LOCK:
                safe_cfg = json.loads(json.dumps(CONFIG))
            # Backward compatibility: 1.0 /api/config returned the config fields at the
            # top level (version/platform alongside). Keep that flat shape for web/app.js
            # and also expose the nested {"config": ...} wrapper used by newer callers.
            payload = dict(safe_cfg)
            payload.update({"config": safe_cfg, "version": VERSION, "platform": sys.platform})
            self._send_json(200, payload)
            return

        if path == "/api/wallpapers":
            with STATE_LOCK:
                items = [_public_wallpaper(it) for it in WALLPAPERS.values()]
            self._send_json(200, {"items": items})
            return

        if path == "/api/jobs":
            with STATE_LOCK:
                active = JOBS.list_active()
            self._send_json(200, {"jobs": active})
            return

        m = re.match(r"^/api/jobs/([A-Za-z0-9_-]+)$", path)
        if m:
            job_id = m.group(1)
            since = 0
            try:
                qs = urlparse(self.path).query
                for part in qs.split("&"):
                    if part.startswith("since="):
                        since = int(part.split("=", 1)[1] or "0")
            except Exception:
                since = 0
            with STATE_LOCK:
                snap = JOBS.get(job_id, since=since)
            if not snap:
                self._reject(404, "job not found")
                return
            self._send_json(200, snap)
            return

        m = re.match(r"^/api/preview/([A-Za-z0-9_-]+)/(\d+)$", path)
        if m:
            wid, file_idx = m.group(1), int(m.group(2))
            self._serve_preview(wid, file_idx)
            return

        m = re.match(r"^/api/preview/([A-Za-z0-9_-]+)/(video|image)$", path)
        if m:
            wid, kind = m.group(1), m.group(2)
            self._serve_preview_legacy(wid, kind)
            return

        self._reject(404, "not found")

    def _serve_preview_legacy(self, wid: str, kind: str) -> None:
        with STATE_LOCK:
            item = WALLPAPERS.get(wid)
            if not item:
                self._reject(404, "wallpaper not found")
                return
            idx = item.get("videoIndex") if kind == "video" else item.get("previewIndex")
        if not isinstance(idx, int):
            self._reject(404, "preview not found")
            return
        self._serve_preview(wid, idx)

    def _serve_preview(self, wid: str, file_idx: int) -> None:
        with STATE_LOCK:
            item = WALLPAPERS.get(wid)
            if not item:
                self._reject(404, "wallpaper not found")
                return
            folder = Path(item["path"])
            files = item.get("files", [])
            if not isinstance(file_idx, int) or file_idx < 0 or file_idx >= len(files):
                self._reject(404, "preview not found")
                return
            rel_name = str(files[file_idx].get("name", ""))
        target = (folder / rel_name).resolve()
        # C5/path safety
        if not is_within(target, folder.resolve()) or not target.is_file():
            self._reject(404, "file not found")
            return
        try:
            st = target.stat()
        except OSError:
            self._reject(404, "file not found")
            return
        size = st.st_size
        etag = _etag_for_stat(st)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        base_headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=3600",
            "ETag": etag,
        }
        inm = self.headers.get("If-None-Match")
        if inm and inm.strip() == etag:
            self._send(304, b"", ctype, base_headers)
            return

        range_header = self.headers.get("Range")
        if range_header:
            rng = decode_range(range_header, size)
            if rng is None:
                self._send(416, b"", ctype, {**base_headers, "Content-Range": f"bytes */{size}"})
                return
            start, end = rng
            length = end - start + 1
            try:
                with target.open("rb") as fh:
                    fh.seek(start)
                    body = fh.read(length)
            except OSError:
                self._reject(404, "file not found")
                return
            headers = {**base_headers, "Content-Range": f"bytes {start}-{end}/{size}"}
            self._send(206, body, ctype, headers)
            return

        # A1: no 2MB cap for no-Range requests; serve full file streamed in chunks.
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        for k, v in {**_security_headers(), **base_headers}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with target.open("rb") as fh:
                while True:
                    chunk = fh.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            return

    # ---- API POST ----

    def _handle_api_post(self, path: str, body: Dict[str, Any]) -> None:
        if path == "/api/scan":
            if JOBS.has_active_kind("scan"):
                self._send_json(409, {"error": "A scan job is already running", "jobId": (JOBS.active_job_for_kind("scan") or {}).get("id")})
                return
            # Accept both the 1.0 payload (paths/includeMyProjects) and the 1.1
            # payload (roots/includeLocal) so web/app.js and older clients keep working.
            roots = body.get("roots")
            if roots is None:
                roots = body.get("paths")
            include_workshop = bool(body.get("includeWorkshop", True))
            if "includeLocal" in body:
                include_local = bool(body.get("includeLocal"))
            else:
                include_local = bool(body.get("includeMyProjects", True))
            include_packed = bool(body.get("includePacked", True))
            with STATE_LOCK:
                cfg_roots = list(CONFIG.get("steamPaths", []))
            scan_roots = [str(r) for r in roots] if isinstance(roots, list) and roots else cfg_roots
            job_id = JOBS.new_job("scan", self._job_scan, (scan_roots, include_workshop, include_local, include_packed))
            self._send_json(200, {"jobId": job_id})
            return

        if path == "/api/extract":
            if JOBS.has_active_kind("extract"):
                self._send_json(409, {"error": "An extract job is already running", "jobId": (JOBS.active_job_for_kind("extract") or {}).get("id")})
                return
            ids = [str(i) for i in body.get("ids", []) if i]
            if not ids:
                raise ValueError("ids is required")
            output_dir = str(body.get("outputDir") or CONFIG.get("outputDir") or (Path.home() / "Desktop" / "Wallpaper Engine Videos"))
            mode = str(body.get("mode") or "copy")
            if mode not in ("copy", "convert", "packed"):
                raise ValueError("invalid mode")
            convert = str(body.get("convert") or "none")
            overwrite = bool(body.get("overwrite", False))
            rename = bool(body.get("rename", False))
            dedupe = bool(body.get("dedupe", False))
            with STATE_LOCK:
                snap = {k: json.loads(json.dumps(v)) for k, v in WALLPAPERS.items()}
            job_id = JOBS.new_job("extract", extractmod.job_extract, (ids, output_dir, mode, convert, overwrite, rename, dedupe, snap))
            self._send_json(200, {"jobId": job_id})
            return

        if path == "/api/record":
            if JOBS.has_active_kind("record"):
                self._send_json(409, {"error": "A record job is already running", "jobId": (JOBS.active_job_for_kind("record") or {}).get("id")})
                return
            ids = [str(i) for i in body.get("ids", []) if i]
            if not ids:
                raise ValueError("ids is required")
            output_dir = str(body.get("outputDir") or CONFIG.get("outputDir") or (Path.home() / "Desktop" / "Wallpaper Engine Videos"))
            options = {
                "durationSec": body.get("durationSec"),
                "fps": body.get("fps"),
                "bitrateMbps": body.get("bitrateMbps"),
                "startDelaySec": body.get("startDelaySec"),
                "properties": body.get("properties") if isinstance(body.get("properties"), dict) else None,
                "overwrite": bool(body.get("overwrite", False)),
                "rename": bool(body.get("rename", True)),
                "chromePath": body.get("chromePath"),
                "offlineMode": bool(body.get("offlineMode", False)),
            }
            with STATE_LOCK:
                snap = {k: json.loads(json.dumps(v)) for k, v in WALLPAPERS.items()}
            job_id = JOBS.new_job("record", extractmod.job_record, (ids, output_dir, options, snap, we_capture))
            self._send_json(200, {"jobId": job_id})
            return

        if path == "/api/ffmpeg/install":
            if JOBS.has_active_kind("ffmpeg"):
                self._send_json(409, {"error": "An ffmpeg install job is already running", "jobId": (JOBS.active_job_for_kind("ffmpeg") or {}).get("id")})
                return
            job_id = JOBS.new_job("ffmpeg", self._job_install_ffmpeg)
            self._send_json(200, {"jobId": job_id})
            return

        m = re.match(r"^/api/jobs/([A-Za-z0-9_-]+)/cancel$", path)
        if m:
            job_id = m.group(1)
            ok = JOBS.request_cancel(job_id)
            if not ok:
                self._send_json(404, {"error": "job not found or not running"})
                return
            self._send_json(200, {"ok": True})
            return

        if path == "/api/config":
            self._post_config(body)
            return

        if path == "/api/browse":
            self._post_browse(body)
            return

        if path == "/api/open":
            self._post_open(body)
            return

        self._reject(404, "not found")

    # ---- job workers ----

    def _job_scan(self, progress, cancel_event, roots: List[str], include_workshop: bool,
                   include_local: bool, include_packed: bool):
        return run_scan_job(progress, cancel_event, roots, include_workshop, include_local, include_packed)

    def _job_install_ffmpeg(self, progress, cancel_event):
        return extractmod.job_install_ffmpeg(progress, cancel_event)

    # ---- config/browse/open ----

    def _validate_tool_path(self, key: str, value: str) -> str:
        p = Path(value).expanduser()
        try:
            rp = p.resolve()
        except OSError:
            raise ValueError(f"{key} path is invalid")
        if not rp.is_file():
            raise ValueError(f"{key} does not exist: {rp}")
        name = rp.name.lower()
        allowed = {
            "ffmpegPath": {"ffmpeg", "ffmpeg.exe"},
            "chromePath": {
                "chrome", "chrome.exe", "chromium", "chromium.exe", "chromium-browser",
                "msedge", "msedge.exe", "microsoft-edge", "microsoft-edge-stable",
                "brave", "brave.exe", "brave-browser", "brave-browser.exe",
                "google-chrome", "google-chrome-stable",
            },
        }
        if key in allowed and name not in allowed[key]:
            raise ValueError(f"{key} must point to a known executable name ({', '.join(sorted(allowed[key]))})")
        return str(rp)

    def _post_config(self, body: Dict[str, Any]) -> None:
        with STATE_LOCK:
            if "outputDir" in body and body["outputDir"] is not None:
                CONFIG["outputDir"] = str(body["outputDir"])
            if "steamPaths" in body and isinstance(body["steamPaths"], list):
                CONFIG["steamPaths"] = [str(p) for p in body["steamPaths"] if str(p).strip()]
            ffmpeg_path = CONFIG.get("ffmpegPath")
            chrome_path = CONFIG.get("record", {}).get("chromePath")
            if "ffmpegPath" in body:
                raw = body.get("ffmpegPath")
                ffmpeg_path = self._validate_tool_path("ffmpegPath", str(raw)) if raw else None
                CONFIG["ffmpegPath"] = ffmpeg_path
            rec = body.get("record") if isinstance(body.get("record"), dict) else None
            if rec:
                for k in ("durationSec", "fps", "bitrateMbps", "startDelaySec", "offlineMode"):
                    if k in rec:
                        CONFIG.setdefault("record", {})[k] = rec[k]
                if "chromePath" in rec:
                    raw = rec.get("chromePath")
                    chrome_path = self._validate_tool_path("chromePath", str(raw)) if raw else None
                    CONFIG.setdefault("record", {})["chromePath"] = chrome_path
                CONFIG["record"] = cfgmod._normalize_record_settings(CONFIG.get("record"))

        # E1: do not hold STATE_LOCK while probing subprocesses
        ffmpeg_info = cfgmod.detect_ffmpeg(ffmpeg_path)
        chrome_info = cfgmod.detect_chrome(chrome_path)
        with STATE_LOCK:
            CONFIG["ffmpeg"] = ffmpeg_info
            CONFIG.setdefault("record", {})["chrome"] = chrome_info
            cfgmod.save_config(CONFIG)
            safe_cfg = json.loads(json.dumps(CONFIG))
        self._send_json(200, {"ok": True, "config": safe_cfg})

    def _post_browse(self, body: Dict[str, Any]) -> None:
        # A7: run dialog in subprocess; no tkinter on HTTP handler thread.
        initial = str(body.get("initialDir") or body.get("path") or "").strip()
        if initial and not Path(initial).is_dir():
            initial = str(Path.home())
        if not initial:
            initial = str(Path.home())
        try:
            selected = _pick_folder_subprocess(initial)
        except Exception as exc:
            log("Folder picker failed: %s", exc)
            self._send_json(500, {"ok": False, "error": f"folder picker unavailable: {exc}"})
            return
        if selected:
            self._send_json(200, {"ok": True, "path": selected, "cancelled": False})
        else:
            self._send_json(200, {"ok": True, "path": None, "cancelled": True})

    def _post_open(self, body: Dict[str, Any]) -> None:
        target = Path(str(body.get("path", ""))).expanduser()
        try:
            target = target.resolve()
        except OSError:
            self._send_json(400, {"ok": False, "error": "invalid path"})
            return
        if not target.exists():
            self._send_json(404, {"ok": False, "error": "path does not exist"})
            return
        allowed_roots: List[Path] = []
        with STATE_LOCK:
            for p in CONFIG.get("steamPaths", []):
                try:
                    allowed_roots.append(Path(p).resolve())
                except OSError:
                    pass
            try:
                allowed_roots.append(Path(CONFIG.get("outputDir", "")).resolve())
            except OSError:
                pass
            for item in WALLPAPERS.values():
                try:
                    allowed_roots.append(Path(item.get("path", "")).resolve())
                except OSError:
                    pass
        if not any(is_within(target, root) or is_within(target.parent, root) for root in allowed_roots):
            self._send_json(403, {"ok": False, "error": "path is outside allowed roots"})
            return
        open_target = target if target.is_dir() else target.parent
        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", str(open_target)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(open_target)])
            else:
                subprocess.Popen(["xdg-open", str(open_target)])
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})
            return
        self._send_json(200, {"ok": True})


def _pick_folder_subprocess(initial: str) -> Optional[str]:
    # Runs dialog in separate process to avoid tkinter/thread issues (A7).
    if sys.platform == "win32":
        # Prefer PowerShell with FolderBrowserDialog for reliability.
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            f"$d.SelectedPath='{initial.replace(chr(39), chr(39)+chr(39))}';"
            "$d.ShowNewFolderButton=$true;"
            "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){$d.SelectedPath}"
        )
        try:
            cp = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True, timeout=120)
            out = (cp.stdout or "").strip()
            if cp.returncode == 0 and out:
                return out
            if cp.returncode == 0:
                return None
        except Exception:
            pass
        # Fallback tkinter subprocess
        code = (
            "import tkinter as tk; from tkinter import filedialog;"
            "root=tk.Tk(); root.withdraw(); root.attributes('-topmost',True);"
            f"p=filedialog.askdirectory(initialdir={initial!r}); print(p or '')"
        )
        cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        out = (cp.stdout or "").strip()
        return out or None
    if sys.platform == "darwin":
        script = f'POSIX path of (choose folder with prompt "Select folder" default location POSIX file "{initial}")'
        cp = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
        out = (cp.stdout or "").strip()
        return out or None
    # Linux
    for cmd in (["zenity", "--file-selection", "--directory", f"--filename={initial.rstrip('/')}/"],
                ["kdialog", "--getexistingdirectory", initial]):
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if cp.returncode == 0:
                out = (cp.stdout or "").strip()
                return out or None
            if cp.returncode in (1, 255):
                return None
        except FileNotFoundError:
            continue
        except Exception:
            continue
    return None



def run_scan_job(progress, cancel_event, roots: List[str], include_workshop: bool = True,
                  include_local: bool = True, include_packed: bool = True):
    """Scan selected Steam roots into WALLPAPERS (shared by the API and --scan)."""
    # D2: persistent scan cache keyed by folder path+mtime+size
    cache_path = Path.home() / ".we_extract_scan_cache.json"
    cache: Dict[str, Any] = {}
    try:
        if cache_path.is_file():
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(cache, dict):
                cache = {}
    except Exception:
        cache = {}

    containers: List[Path] = []
    for r in roots:
        try:
            containers.extend(scanmod.wallpaper_roots_for(str(r), include_workshop, include_local))
        except Exception:
            continue
    # unique
    uniq: List[Path] = []
    seen_c = set()
    for c in containers:
        k = str(c.resolve()).lower()
        if k in seen_c:
            continue
        seen_c.add(k)
        uniq.append(c)
    containers = uniq

    grouped: List[List[Path]] = []
    for container in containers:
        if cancel_event.is_set():
            raise JobCancelled("cancelled")
        progress(0.02, f"Enumerating {container}…")
        try:
            children = [p for p in sorted(container.iterdir(), key=lambda x: x.name.lower()) if p.is_dir()]
        except Exception as exc:
            log("Could not read container %s: %s", container, exc)
            children = []
        grouped.append(children)

    total = sum(len(g) for g in grouped)
    done = 0
    found: Dict[str, Dict[str, Any]] = {}
    for ci, (container, children) in enumerate(zip(containers, grouped)):
        for folder in children:
            if cancel_event.is_set():
                raise JobCancelled("cancelled")
            done += 1
            key = str(folder.resolve()).lower()
            try:
                st = folder.stat()
                sig = f"{int(getattr(st, 'st_mtime_ns', int(st.st_mtime * 1e9)))}:{st.st_size}:{include_packed}"
            except OSError:
                sig = ""
            cached = cache.get(key)
            item = None
            if isinstance(cached, dict) and cached.get("_sig") == sig and isinstance(cached.get("item"), dict):
                item = cached["item"]
            if item is None:
                try:
                    item = scanmod.scan_wallpaper_folder(folder, include_packed=include_packed)
                except Exception as exc:
                    item = {
                        "id": scanmod.path_id(folder),
                        "title": folder.name,
                        "type": "unknown",
                        "workshopId": folder.name,
                        "path": str(folder),
                        "sizeBytes": 0,
                        "files": [],
                        "fileCounts": {},
                        "previewIndex": None,
                        "videoIndex": None,
                        "entryFile": "",
                        "recordCapable": False,
                        "status": "scan error",
                        "notes": [str(exc)],
                    }
                cache[key] = {"_sig": sig, "item": item}
            if item.get("recordCapable"):
                item["status"] = "recordable"
            found[item["id"]] = item
            if done % 5 == 0 or done == total:
                progress(0.05 + 0.9 * done / max(1, total), f"Scanning {done}/{total} folders…", f"{folder.name}: {item.get('type')}")
        progress(0.05 + 0.9 * (ci + 1) / max(1, len(containers)), f"Scanned {container.name}")

    with STATE_LOCK:
        WALLPAPERS.clear()
        WALLPAPERS.update(found)
    try:
        from .shared import atomic_write_text
        atomic_write_text(cache_path, json.dumps(cache))
    except Exception as exc:
        log("Could not write scan cache: %s", exc)

    counts: Dict[str, int] = {}
    for item in found.values():
        t = str(item.get("type", "unknown"))
        counts[t] = counts.get(t, 0) + 1
    summary = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "none"
    log("Scan complete: %s wallpapers (%s)", len(found), summary)
    return {"scanned": len(found), "counts": counts, "log": [f"Scanned {len(found)} wallpapers", f"Types: {summary}"]}



class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(port: int) -> Server:
    return Server(("127.0.0.1", port), Handler)


def run_server(port: int = PORT, no_browser: bool = False, scan_on_startup: bool = False) -> None:
    global we_capture
    if we_capture is None:
        try:
            import we_capture as _wc  # type: ignore

            we_capture = _wc
        except Exception:
            pass

    # Load config into a fresh dict, then copy it into the shared state dict. The
    # entrypoint may already have aliased cfgmod.CONFIG to state.CONFIG, so never
    # clear() a dict we are about to read from again (that wiped CONFIG on 1.1.0-rc).
    loaded = cfgmod.load_config()
    cfgmod.CONFIG = loaded
    with STATE_LOCK:
        CONFIG.clear()
        CONFIG.update(loaded)
        cfgmod.CONFIG = CONFIG  # keep the module alias pointing at shared state

    if scan_on_startup:
        with STATE_LOCK:
            startup_roots = [str(p) for p in CONFIG.get("steamPaths", [])]
        if startup_roots:
            JOBS.new_job("scan", run_scan_job, (startup_roots, True, True, True))
            log("Startup scan requested for %d source(s)", len(startup_roots))
        else:
            log("Startup scan skipped: no Steam sources configured")

    last_err = None
    server = None
    for candidate in range(port, port + 20):
        try:
            server = make_server(candidate)
            break
        except OSError as exc:
            last_err = exc
            continue
    if server is None:
        raise last_err or OSError(f"Could not bind any port starting at {port}")

    bound = server.server_address[1]
    log("Serving WE-Extract %s on http://127.0.0.1:%s", VERSION, bound)
    if not no_browser:
        try:
            webbrowser.open(f"http://127.0.0.1:{bound}/")
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.server_close()
        except Exception:
            pass
