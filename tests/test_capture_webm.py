"""Tests for the structural WebM duration patcher (pure-Python path)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests import helpers

from we_extract_app import capture_webm as cw


class DurationPatchTests(unittest.TestCase):
    def _write(self, data: bytes) -> Path:
        tmp = tempfile.NamedTemporaryFile(suffix=".webm", delete=False)
        tmp.write(data)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def test_in_place_duration_is_updated(self) -> None:
        path = self._write(helpers.build_webm(with_duration=True, duration_size=8))
        self.assertTrue(cw._patch_webm_duration_pure(path, 5.0))
        has_duration, seconds = helpers.read_patched_duration(path.read_bytes())
        self.assertTrue(has_duration)
        # Cluster timestamp 1000 ticks * 1ms => 1.0s computed from the stream.
        self.assertAlmostEqual(seconds, 1.0, places=3)
        self.assertTrue(helpers.cue_targets_are_clusters(path.read_bytes()))

    def test_duration_inserted_when_missing_keeps_cues_valid(self) -> None:
        path = self._write(helpers.build_webm(with_duration=False))
        self.assertTrue(cw._patch_webm_duration_pure(path, 3.0))
        data = path.read_bytes()
        has_duration, seconds = helpers.read_patched_duration(data)
        self.assertTrue(has_duration)
        self.assertAlmostEqual(seconds, 1.0, places=3)
        self.assertTrue(helpers.cue_targets_are_clusters(data))

    def test_unknown_size_segment_is_normalized_and_patched(self) -> None:
        # Chrome's MediaRecorder emits an unknown-size Segment; the patcher must
        # rewrite the size VINT in place and then add duration + fix cues.
        path = self._write(helpers.build_webm(unknown_segment=True))
        self.assertTrue(cw._patch_webm_duration_pure(path, 4.0))
        data = path.read_bytes()
        segment = cw._locate_segment(data)
        self.assertIsNotNone(segment)
        self.assertFalse(segment.unknown_size)
        has_duration, seconds = helpers.read_patched_duration(data)
        self.assertTrue(has_duration)
        self.assertAlmostEqual(seconds, 1.0, places=3)

    def test_non_webm_is_not_modified(self) -> None:
        original = b"definitely not a webm file"
        path = self._write(original)
        self.assertFalse(cw.patch_webm_duration(path, 2.0))
        self.assertEqual(path.read_bytes(), original)

    def test_missing_or_invalid_duration(self) -> None:
        path = self._write(helpers.build_webm())
        self.assertFalse(cw.patch_webm_duration(path, 0))
        self.assertFalse(cw.patch_webm_duration(path.parent / "nope.webm", 4.0))

    def test_patch_webm_duration_never_corrupts_on_failure(self) -> None:
        original = helpers.build_webm(unknown_segment=True, with_duration=False)
        path = self._write(original)
        cw.patch_webm_duration(path, 2.5)  # best-effort; may fall back to ffmpeg
        data = path.read_bytes()
        self.assertTrue(data.startswith(b"\x1a\x45\xdf\xa3"))
        self.assertIsNotNone(cw._locate_segment(data))


class VintTests(unittest.TestCase):
    def test_unknown_size_round_trip(self) -> None:
        raw = helpers.unknown_vint_size(8)
        value, length, unknown = cw._read_vint_size(raw, 0)
        self.assertTrue(unknown)
        self.assertEqual(length, 8)

    def test_small_size_round_trip(self) -> None:
        for size in (0, 1, 100, 2 ** 20):
            raw = helpers.vint_size(size, 8)
            value, length, unknown = cw._read_vint_size(raw, 0)
            self.assertFalse(unknown)
            self.assertEqual(length, 8)
            self.assertEqual(value, size)


if __name__ == "__main__":
    unittest.main()
