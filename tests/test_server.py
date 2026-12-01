"""Integration tests for the local HTTP server (auth, host checks, previews)."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401

from we_extract_app import server as servermod
from we_extract_app.state import STATE_LOCK, WALLPAPERS


def _raw_request(port: int, method: str, path: str, host: str, token: str | None = None,
                 body: bytes | None = None, extra_headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", host)
        if token:
            conn.putheader("X-WE-Token", token)
        if body is not None:
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
        for key, value in (extra_headers or {}).items():
            conn.putheader(key, value)
        conn.endheaders(body)
        response = conn.getresponse()
        data = response.read()
        return response.status, response.getheaders(), data
    finally:
        conn.close()


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

        self.httpd = servermod.make_server(0)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown)

        with STATE_LOCK:
            WALLPAPERS.clear()

        self.video = self.root / "video.mp4"
        self.video.write_bytes(bytes(range(256)) * 8)
        self.item = {
            "id": "wp1",
            "title": "Test Wallpaper",
            "type": "video",
            "path": str(self.root),
            "files": [{"name": "video.mp4", "size": self.video.stat().st_size, "kind": "video"}],
            "previewIndex": 0,
            "videoIndex": 0,
        }
        with STATE_LOCK:
            WALLPAPERS[self.item["id"]] = self.item
        self.addCleanup(self._clear_wallpapers)

    def _shutdown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def _clear_wallpapers(self) -> None:
        with STATE_LOCK:
            WALLPAPERS.clear()

    def _host(self) -> str:
        return f"127.0.0.1:{self.port}"

    def _get(self, path: str, token: str | None = servermod.LAUNCH_TOKEN):
        return _raw_request(self.port, "GET", path, self._host(), token)

    def test_index_is_served_with_security_headers_and_token(self) -> None:
        status, headers, body = self._get("/", token=None)
        self.assertEqual(status, 200)
        header_map = {k.lower(): v for k, v in headers}
        self.assertIn("content-security-policy", header_map)
        self.assertEqual(header_map["x-frame-options"], "DENY")
        self.assertEqual(header_map["x-content-type-options"], "nosniff")
        self.assertIn(servermod.LAUNCH_TOKEN.encode(), body)

    def test_api_requires_token(self) -> None:
        status, _headers, _body = self._get("/api/config", token=None)
        self.assertEqual(status, 401)
        status, _headers, body = self._get("/api/config")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertIn("config", payload)
        self.assertIn("version", payload)

    def test_api_config_keeps_flat_backward_compatible_shape(self) -> None:
        # 1.0 web/app.js reads config.steamPaths/outputDir/record/ffmpeg at the top
        # level; the nested {"config": ...} wrapper is for newer callers.
        status, _headers, body = self._get("/api/config")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        for key in ("steamPaths", "outputDir", "record", "ffmpeg", "version"):
            self.assertIn(key, payload)
        self.assertEqual(payload["steamPaths"], payload["config"]["steamPaths"])
        self.assertEqual(payload["record"], payload["config"]["record"])
        self.assertEqual(payload["version"], servermod.VERSION)

    def test_wallpapers_payload_omits_full_files(self) -> None:
        status, _headers, body = self._get("/api/wallpapers")
        self.assertEqual(status, 200)
        items = json.loads(body)["items"]
        self.assertEqual(len(items), 1)
        self.assertNotIn("files", items[0])
        self.assertIn("fileCounts", items[0])
        self.assertEqual(items[0]["videoFile"]["name"], "video.mp4")

    def test_bad_host_is_rejected(self) -> None:
        status, _headers, _body = _raw_request(
            self.port, "GET", "/api/config", "evil.example.com", servermod.LAUNCH_TOKEN
        )
        self.assertEqual(status, 403)

    def test_post_requires_token(self) -> None:
        status, _headers, _body = _raw_request(
            self.port, "POST", "/api/config", self._host(), None, b"{}"
        )
        self.assertEqual(status, 401)

    def test_malformed_json_body_is_rejected(self) -> None:
        status, _headers, _body = _raw_request(
            self.port, "POST", "/api/config", self._host(), servermod.LAUNCH_TOKEN, b"not json"
        )
        self.assertEqual(status, 400)

    def test_scan_accepts_legacy_payload(self) -> None:
        body = json.dumps({
            "paths": [str(self.root)],
            "includeWorkshop": True,
            "includeMyProjects": False,
            "includePacked": False,
        }).encode()
        # Keep the persistent scan cache inside the temp dir, never the real home.
        with mock.patch.object(Path, "home", classmethod(lambda cls: self.root)):
            status, _headers, raw = _raw_request(
                self.port, "POST", "/api/scan", self._host(), servermod.LAUNCH_TOKEN, body
            )
            self.assertEqual(status, 200)
            job_id = json.loads(raw)["jobId"]
            self.assertTrue(job_id)
            # Wait for the background scan job to settle so later tests are not racing it.
            for _ in range(200):
                status, _headers, raw = self._get(f"/api/jobs/{job_id}")
                if status == 200 and json.loads(raw)["state"] in ("done", "error", "cancelled"):
                    break
                threading.Event().wait(0.02)
        self.assertTrue((self.root / ".we_extract_scan_cache.json").exists())

    def test_preview_token_query_and_ranges(self) -> None:
        url_path = f"/api/preview/{self.item['id']}/0?token={servermod.LAUNCH_TOKEN}"
        status, headers, body = self._get(url_path, token=None)
        self.assertEqual(status, 200)
        self.assertEqual(body, self.video.read_bytes())
        header_map = {k.lower(): v for k, v in headers}
        self.assertEqual(header_map["accept-ranges"], "bytes")

        status, headers, body = self._get(url_path, token=None)
        etag = {k.lower(): v for k, v in headers}["etag"]
        status, _headers, _body = _raw_request(
            self.port, "GET", url_path, self._host(), None,
            extra_headers={"If-None-Match": etag},
        )
        self.assertEqual(status, 304)

        status, headers, body = _raw_request(
            self.port, "GET", url_path, self._host(), None,
            extra_headers={"Range": "bytes=0-9"},
        )
        self.assertEqual(status, 206)
        self.assertEqual(body, self.video.read_bytes()[:10])
        header_map = {k.lower(): v for k, v in headers}
        self.assertTrue(header_map["content-range"].startswith("bytes 0-9/"))

        status, headers, _body = _raw_request(
            self.port, "GET", url_path, self._host(), None,
            extra_headers={"Range": "bytes=99999999-"},
        )
        self.assertEqual(status, 416)
        header_map = {k.lower(): v for k, v in headers}
        self.assertIn("content-range", header_map)

    def test_preview_requires_token_without_query(self) -> None:
        status, _headers, _body = self._get(f"/api/preview/{self.item['id']}/0", token=None)
        self.assertEqual(status, 401)

    def test_preview_outside_folder_is_not_served(self) -> None:
        outside = self.root.parent / "outside-secret.txt"
        outside.write_text("secret", encoding="utf-8")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        with STATE_LOCK:
            WALLPAPERS["wp2"] = {
                "id": "wp2",
                "title": "escape",
                "type": "video",
                "path": str(self.root),
                "files": [{"name": "../outside-secret.txt", "size": 6, "kind": "other"}],
                "previewIndex": 0,
            }
        status, _headers, _body = self._get("/api/preview/wp2/0")
        self.assertIn(status, (403, 404))

    def test_head_request_has_no_body(self) -> None:
        status, headers, body = _raw_request(
            self.port, "HEAD", "/api/wallpapers", self._host(), servermod.LAUNCH_TOKEN
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        header_map = {k.lower(): v for k, v in headers}
        self.assertGreater(int(header_map["content-length"]), 0)

    def test_static_asset_cache_headers(self) -> None:
        status, headers, body = self._get("/styles.css", token=None)
        self.assertEqual(status, 200)
        header_map = {k.lower(): v for k, v in headers}
        self.assertIn("private", header_map["cache-control"])
        self.assertIn("etag", header_map)

    def test_same_kind_conflict_and_cancel(self) -> None:
        started = threading.Event()

        def blocking_scan(progress, cancel_event, *args, **kwargs):
            started.set()
            while not cancel_event.is_set():
                progress(0.1, "scanning")
                threading.Event().wait(0.02)
            raise servermod.JobCancelled("cancelled")

        body = json.dumps({"paths": [str(self.root)]}).encode()
        with mock.patch.object(servermod, "run_scan_job", blocking_scan):
            status, _headers, raw = _raw_request(
                self.port, "POST", "/api/scan", self._host(), servermod.LAUNCH_TOKEN, body
            )
            self.assertEqual(status, 200)
            job_id = json.loads(raw)["jobId"]
            self.assertTrue(started.wait(5))

            # A second scan of the same kind is rejected with the active job id.
            status, _headers, raw = _raw_request(
                self.port, "POST", "/api/scan", self._host(), servermod.LAUNCH_TOKEN, body
            )
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(raw)["jobId"], job_id)

            status, _headers, _raw = _raw_request(
                self.port, "POST", f"/api/jobs/{job_id}/cancel",
                self._host(), servermod.LAUNCH_TOKEN, b"{}",
            )
            self.assertEqual(status, 200)
            for _ in range(250):
                status, _headers, raw = self._get(f"/api/jobs/{job_id}")
                if status == 200 and json.loads(raw)["state"] in ("cancelled", "done", "error"):
                    break
                threading.Event().wait(0.02)
            self.assertEqual(json.loads(raw)["state"], "cancelled")


class RunServerTests(unittest.TestCase):
    """Runtime wiring checks that do not need a real socket."""

    def test_run_server_opens_the_gui_browser(self) -> None:
        opened: list[str] = []

        class FakeServer:
            server_address = ("127.0.0.1", 9123)

            def serve_forever(self) -> None:
                pass

            def server_close(self) -> None:
                pass

        fake_cfg = {
            "steamPaths": [],
            "outputDir": None,
            "ffmpegPath": None,
            "ffmpeg": {"available": False, "path": None, "version": None},
            "record": {
                "durationSec": 15,
                "fps": 30,
                "bitrateMbps": 8,
                "startDelaySec": 2,
                "chromePath": None,
                "chrome": {"available": False, "path": None},
                "offlineMode": False,
            },
        }
        with mock.patch.object(servermod.cfgmod, "load_config", return_value=dict(fake_cfg)), \
                mock.patch.object(servermod, "make_server", return_value=FakeServer()), \
                mock.patch.object(servermod.webbrowser, "open", side_effect=lambda url: opened.append(url)):
            servermod.run_server(port=9123, no_browser=False)
        self.assertEqual(len(opened), 1)
        self.assertIn("127.0.0.1:9123", opened[0])

    def test_run_server_no_browser_opens_nothing(self) -> None:
        opened: list[str] = []

        class FakeServer:
            server_address = ("127.0.0.1", 9124)

            def serve_forever(self) -> None:
                pass

            def server_close(self) -> None:
                pass

        with mock.patch.object(servermod.cfgmod, "load_config", return_value={"record": {}}), \
                mock.patch.object(servermod, "make_server", return_value=FakeServer()), \
                mock.patch.object(servermod.webbrowser, "open", side_effect=lambda url: opened.append(url)):
            servermod.run_server(port=9124, no_browser=True)
        self.assertEqual(opened, [])


if __name__ == "__main__":
    unittest.main()
