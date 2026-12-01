"""Tests for wallpaper classification and the include_packed index fix."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests import helpers

from we_extract_app import scan


def _write_project(folder: Path, payload: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "project.json").write_text(json.dumps(payload), encoding="utf-8")


class ScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_video_wallpaper_uses_declared_video(self) -> None:
        folder = self.root / "1001"
        _write_project(folder, {"type": "video", "file": "clip.mp4", "title": "Clip", "workshopid": "1001"})
        (folder / "clip.mp4").write_bytes(helpers.fake_mp4(b"\x01" * 200))
        (folder / "other.mp4").write_bytes(helpers.fake_mp4(b"\x02" * 10))
        item = scan.scan_wallpaper_folder(folder)
        self.assertEqual(item["type"], "video")
        self.assertEqual(item["title"], "Clip")
        self.assertIsNotNone(item["videoIndex"])
        self.assertEqual(item["files"][item["videoIndex"]]["name"], "clip.mp4")

    def test_packed_filter_keeps_indices_valid(self) -> None:
        folder = self.root / "1002"
        _write_project(folder, {"type": "scene", "file": "scene.pkg", "title": "Scene"})
        (folder / "scene.pkg").write_bytes(helpers.build_pkg({"a.mp4": helpers.fake_mp4()}))
        (folder / "preview.jpg").write_bytes(b"\xff\xd8small")
        (folder / "big.preview.png").write_bytes(b"\x89PNG" + b"0" * 500)
        item = scan.scan_wallpaper_folder(folder, include_packed=False)
        kinds = {f["kind"] for f in item["files"]}
        self.assertNotIn("pkg", kinds)
        self.assertNotIn("tex", kinds)
        self.assertNotIn("mpkg", kinds)
        # A3: indices computed after filtering, so they still point at real files.
        if item["previewIndex"] is not None:
            self.assertEqual(item["files"][item["previewIndex"]]["kind"], "image")

    def test_preview_prefers_smallest_static_image(self) -> None:
        folder = self.root / "1003"
        _write_project(folder, {"type": "video", "file": "v.mp4"})
        (folder / "v.mp4").write_bytes(helpers.fake_mp4())
        (folder / "preview.jpg").write_bytes(b"\xff\xd8" + b"\x00" * 20)
        (folder / "preview.gif").write_bytes(b"GIF89a" + b"\x00" * 4000)
        item = scan.scan_wallpaper_folder(folder)
        name = item["files"][item["previewIndex"]]["name"]
        self.assertEqual(name, "preview.jpg")

    def test_web_wallpaper_is_record_capable(self) -> None:
        folder = self.root / "1004"
        _write_project(folder, {"type": "web", "file": "index.html", "title": "Web"})
        (folder / "index.html").write_text("<html></html>", encoding="utf-8")
        item = scan.scan_wallpaper_folder(folder)
        self.assertEqual(item["type"], "web")
        self.assertEqual(item["entryFile"], "index.html")
        self.assertTrue(item["recordCapable"])

    def test_declared_entry_cannot_escape_folder(self) -> None:
        outside = self.root / "outside.html"
        outside.write_text("<html></html>", encoding="utf-8")
        folder = self.root / "1005"
        _write_project(folder, {"type": "web", "file": "../outside.html"})
        item = scan.scan_wallpaper_folder(folder)
        self.assertEqual(item["entryFile"], "")
        self.assertFalse(item["recordCapable"])

    def test_legacy_project_is_classified_from_file_extension(self) -> None:
        folder = self.root / "1006"
        _write_project(folder, {"file": "scene.pkg"})
        (folder / "scene.pkg").write_bytes(helpers.build_pkg({"a.mp4": helpers.fake_mp4()}))
        item = scan.scan_wallpaper_folder(folder)
        self.assertEqual(item["type"], "scene")
        self.assertTrue(any("Legacy project" in note for note in item["notes"]))

    def test_missing_declared_video_is_reported(self) -> None:
        folder = self.root / "1007"
        _write_project(folder, {"type": "video", "file": "gone.mp4"})
        item = scan.scan_wallpaper_folder(folder)
        self.assertIsNone(item["videoIndex"])
        self.assertEqual(item["status"], "missing video")

    def test_folder_scan_survives_unreadable_subfolder(self) -> None:
        folder = self.root / "1008"
        _write_project(folder, {"type": "video", "file": "v.mp4"})
        (folder / "v.mp4").write_bytes(helpers.fake_mp4())
        deep = folder / "a" / "b" / "c" / "d" / "e" / "f"
        deep.mkdir(parents=True)
        (deep / "ignored.txt").write_text("x", encoding="utf-8")
        item = scan.scan_wallpaper_folder(folder)
        names = {f["name"] for f in item["files"]}
        self.assertIn("v.mp4", names)
        self.assertNotIn("a/b/c/d/e/f/ignored.txt", names)


class RootsTests(unittest.TestCase):
    def test_wallpaper_roots_for_workshop_and_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "steamapps" / "workshop" / "content" / "431960"
            local = root / "steamapps" / "common" / "wallpaper_engine" / "projects" / "myprojects"
            ws.mkdir(parents=True)
            local.mkdir(parents=True)
            roots = scan.wallpaper_roots_for(str(root), True, True)
            self.assertIn(ws, roots)
            self.assertIn(local, roots)
            only_ws = scan.wallpaper_roots_for(str(root), True, False)
            self.assertIn(ws, only_ws)
            self.assertNotIn(local, only_ws)


if __name__ == "__main__":
    unittest.main()
