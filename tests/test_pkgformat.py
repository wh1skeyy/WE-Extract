"""Tests for the PKG/TEX/LZ4 parsers."""

from __future__ import annotations

import struct
import unittest

from tests import helpers

from we_extract_app import pkgformat


class PkgParseTests(unittest.TestCase):
    def test_parse_pkg_round_trip(self) -> None:
        entries = {
            "scene.json": b'{"a": 1}',
            "video.mp4": helpers.fake_mp4(b"\xaa" * 40),
            "preview.jpg": b"\xff\xd8\xff\xe0",
        }
        data = helpers.build_pkg(entries)
        parsed = dict(pkgformat.parse_pkg(data))
        self.assertEqual(set(parsed), set(entries))
        for name, content in entries.items():
            self.assertEqual(parsed[name], content)

    def test_parse_pkg_entries_offsets_are_absolute(self) -> None:
        entries = {"a.bin": b"0123456789", "b.bin": b"xyz"}
        data = helpers.build_pkg(entries)
        parsed = pkgformat.parse_pkg_entries(data)
        self.assertEqual(len(parsed), 2)
        for name, start, size, _data_start in parsed:
            self.assertEqual(data[start:start + size], entries[name])

    def test_mpkg_is_supported(self) -> None:
        entries = {"video.mp4": helpers.fake_mp4()}
        data = helpers.build_mpkg(entries)
        parsed = dict(pkgformat.parse_pkg(data))
        self.assertEqual(parsed["video.mp4"], entries["video.mp4"])

    def test_non_package_raises(self) -> None:
        with self.assertRaises(ValueError):
            pkgformat.parse_pkg(b"not a package at all, really not")

    def test_truncated_entry_table_does_not_crash(self) -> None:
        data = helpers.build_pkg({"a.bin": b"x" * 10})[:-4]
        try:
            result = pkgformat.parse_pkg(data)
        except ValueError:
            return  # acceptable: malformed input reported
        self.assertEqual(result, [])


class Lz4Tests(unittest.TestCase):
    def test_literals_only_block(self) -> None:
        # token high nibble = literal length 4, low nibble = 0 (end of block)
        block = bytes([0x40]) + b"abcd"
        self.assertEqual(pkgformat.lz4_decompress_block(block, 4), b"abcd")

    def test_overlapping_match_pattern_repeat(self) -> None:
        # Literal "a", then match offset=1 length=5 -> "aaaaa" (pattern repeat)
        block = bytes([0x11]) + b"a" + bytes([0x01, 0x00])
        out = pkgformat.lz4_decompress_block(block, 6)
        self.assertEqual(out, b"aaaaaa")

    def test_match_after_literals(self) -> None:
        # "abc" + match offset 3 length 3 -> "abcabc"
        block = bytes([0x30]) + b"abc" + bytes([0x03, 0x00]) + bytes([0x00])
        self.assertEqual(pkgformat.lz4_decompress_block(block, 6), b"abcabc")

    def test_invalid_offset_raises(self) -> None:
        block = bytes([0x10]) + b"a" + bytes([0x09, 0x00]) + bytes([0x00])
        with self.assertRaises(ValueError):
            pkgformat.lz4_decompress_block(block, 6)


class TexTests(unittest.TestCase):
    def test_embedded_video_in_texb0004(self) -> None:
        mp4 = helpers.fake_mp4(b"\xbb" * 16)
        data = helpers.build_tex_video(mp4)
        videos = pkgformat.parse_tex_videos(data, "x.tex")
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0], mp4)

    def test_non_tex_raises(self) -> None:
        with self.assertRaises(ValueError):
            pkgformat.parse_tex_videos(b"not a texture")


class EmbeddedMp4Tests(unittest.TestCase):
    def test_finds_ftyp_blob(self) -> None:
        mp4 = helpers.fake_mp4(b"\xcc" * 64)
        blob = b"garbage" * 10 + mp4 + b"tail"
        found = pkgformat.find_embedded_mp4(blob)
        self.assertTrue(found)
        self.assertTrue(found[0].startswith(struct.pack(">I", len(mp4))[:4]))

    def test_returns_empty_when_absent(self) -> None:
        self.assertEqual(pkgformat.find_embedded_mp4(b"no video here"), [])


if __name__ == "__main__":
    unittest.main()
