"""Tests for shared helpers: ranges, safe names, atomic writes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401  (sets sys.path)

from we_extract_app import shared


class DecodeRangeTests(unittest.TestCase):
    def test_full_and_open_ended(self) -> None:
        self.assertEqual(shared.decode_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(shared.decode_range("bytes=90-", 100), (90, 99))
        self.assertEqual(shared.decode_range("bytes=-10", 100), (90, 99))

    def test_clamped_and_suffix_larger_than_file(self) -> None:
        self.assertEqual(shared.decode_range("bytes=0-1000", 100), (0, 99))
        self.assertEqual(shared.decode_range("bytes=-1000", 100), (0, 99))

    def test_invalid_and_unsatisfiable(self) -> None:
        for header in ("", "items=0-1", "bytes=", "bytes=-", "bytes=abc-def",
                       "bytes=100-", "bytes=50-40", "bytes=-0"):
            self.assertIsNone(shared.decode_range(header, 100), header)
        self.assertIsNone(shared.decode_range("bytes=0-1", 0))

    def test_whitespace_and_case(self) -> None:
        self.assertEqual(shared.decode_range("BYTES = 5-6 ", 10), (5, 6))


class SafeNameTests(unittest.TestCase):
    def test_invalid_characters_are_replaced(self) -> None:
        cleaned = shared.safe_name('a/b\\c:d*e?f"g<h>i|j')
        for ch in '/\\:*?"<>|':
            self.assertNotIn(ch, cleaned)

    def test_reserved_device_names_are_prefixed(self) -> None:
        for reserved in ("CON", "con", "PRN", "AUX", "NUL", "COM1", "LPT9"):
            cleaned = shared.safe_name(reserved)
            self.assertTrue(cleaned.startswith("_"), cleaned)

    def test_empty_and_dots_become_fallback(self) -> None:
        self.assertEqual(shared.safe_name(""), "video")
        self.assertEqual(shared.safe_name("   "), "video")
        self.assertEqual(shared.safe_name("..."), "video")

    def test_length_is_capped(self) -> None:
        self.assertLessEqual(len(shared.safe_name("x" * 500)), 100)


class IsWithinTests(unittest.TestCase):
    def test_inside_and_outside(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inside = root / "sub" / "file.txt"
            inside.parent.mkdir()
            inside.write_text("x", encoding="utf-8")
            self.assertTrue(shared.is_within(inside, root))
            self.assertFalse(shared.is_within(root.parent / "other.txt", root))


class AtomicWriteTests(unittest.TestCase):
    def test_write_bytes_replaces_without_leftover_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.bin"
            shared.atomic_write_bytes(target, b"hello")
            self.assertEqual(target.read_bytes(), b"hello")
            shared.atomic_write_bytes(target, b"bye")
            self.assertEqual(target.read_bytes(), b"bye")
            leftovers = [p.name for p in target.parent.iterdir() if p.name != "out.bin"]
            self.assertEqual(leftovers, [])

    def test_write_text_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.json"
            shared.atomic_write_text(target, '{"ok": true}')
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}')

    def test_copy2_preserves_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.bin"
            src.write_bytes(b"\x00\x01\x02" * 1000)
            target = root / "dst" / "copy.bin"
            shared.atomic_copy2(src, target)
            self.assertEqual(target.read_bytes(), src.read_bytes())

    def test_unique_path_avoids_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "video.mp4"
            self.assertEqual(shared.unique_path(target), target)
            target.write_bytes(b"x")
            second = shared.unique_path(target)
            self.assertNotEqual(second, target)
            self.assertIn("(2)", second.name)


if __name__ == "__main__":
    unittest.main()
