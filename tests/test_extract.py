"""Tests for the ffmpeg conversion path (temp file naming and cleanup)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401

from we_extract_app import extract


class PartPathTests(unittest.TestCase):
    def test_keeps_container_extension(self):
        # ffmpeg infers the muxer from the file name; the suffix must survive.
        self.assertEqual(extract._part_path(Path("/x/Clip.mp4")), Path("/x/Clip.part.mp4"))
        self.assertEqual(extract._part_path(Path("/x/Clip.webm")).suffix, ".webm")
        self.assertEqual(extract._part_path(Path("/x/noext")), Path("/x/noext.part"))


class FfmpegConvertTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"\x00" * 64)
        self.target = self.root / "out.mp4"

    def tearDown(self):
        self._tmp.cleanup()

    def test_convert_writes_temp_with_known_extension_then_renames(self):
        seen = {}

        def fake_run(cmd, **_kwargs):
            out = Path(cmd[-1])
            seen["part"] = out
            out.write_bytes(b"converted")
            return 0, ""

        with mock.patch.object(extract, "_ffmpeg_run", side_effect=fake_run):
            extract.ffmpeg_convert(self.source, self.target, "remux", "ffmpeg")

        self.assertEqual(seen["part"].suffix, ".mp4")
        self.assertTrue(seen["part"].name.endswith(".part.mp4"))
        self.assertTrue(self.target.is_file())
        self.assertEqual(self.target.read_bytes(), b"converted")
        self.assertFalse(seen["part"].exists())

    def test_failed_convert_leaves_no_temp_file(self):
        def fake_run(cmd, **_kwargs):
            Path(cmd[-1]).write_bytes(b"partial")
            return 1, "boom"

        with mock.patch.object(extract, "_ffmpeg_run", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                extract.ffmpeg_convert(self.source, self.target, "remux", "ffmpeg")

        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.root.glob("*part*")), [])


if __name__ == "__main__":
    unittest.main()
