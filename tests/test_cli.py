"""CLI contract tests: argument parsing, --json output, exit codes, config, path safety."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers

import we_cli

REPO = helpers.REPO_ROOT
CLI = helpers.SCRIPTS_DIR / "we_cli.py"

VIDEO_ID_DIR = "90000000000001"
WEB_ID_DIR = "90000000000002"


def _run(args, home, timeout=180, input_text=None):
    """Run the CLI as a subprocess with an isolated HOME so config/cache stay local."""
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("WE_CHROME_PATH", None)
    return subprocess.run(
        [sys.executable, str(CLI)] + list(args),
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        input=input_text,
    )


def _make_steam_root(root: Path) -> None:
    """Create a minimal Steam library with one video and one web wallpaper."""
    workshop = root / "steamapps" / "workshop" / "content" / "431960"

    video = workshop / VIDEO_ID_DIR
    video.mkdir(parents=True)
    (video / "project.json").write_text(
        json.dumps({"type": "video", "file": "clip.mp4", "title": "Fake Clip", "workshopid": "111"}),
        encoding="utf-8",
    )
    (video / "clip.mp4").write_bytes(b"\x00" * 4096)

    web = workshop / WEB_ID_DIR
    web.mkdir(parents=True)
    (web / "project.json").write_text(
        json.dumps({"type": "web", "file": "index.html", "title": "Fake Web", "workshopid": "222"}),
        encoding="utf-8",
    )
    (web / "index.html").write_text("<html><body>canvas</body></html>", encoding="utf-8")


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        self.steam = Path(self._tmp.name) / "Steam"
        _make_steam_root(self.steam)
        self.out = Path(self._tmp.name) / "out"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _scan(self):
        result = _run(["scan", "--steam-path", str(self.steam), "--json"], self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    # ---- argument parsing / usage ----

    def test_help_exits_zero(self):
        result = _run(["--help"], self.home)
        self.assertEqual(result.returncode, 0)
        self.assertIn("wh1skeyy.github.io", result.stdout)
        self.assertIn("\u28ff", result.stdout)  # Braille logo row
        self.assertIn("usage:", result.stdout)

    def test_bare_invocation_shows_banner_and_exits_two(self):
        result = _run([], self.home)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout.strip(), "")
        self.assertIn("wh1skeyy.github.io", result.stderr)
        self.assertIn("usage:", result.stderr)

    def test_banner_stays_out_of_json_output(self):
        result = _run(["doctor", "--json"], self.home)
        self.assertEqual(result.returncode, 0)
        json.loads(result.stdout)
        self.assertNotIn("wh1skeyy.github.io", result.stdout)

    def test_bad_usage_exits_two(self):
        result = _run(["extract", "--mode", "copy"], self.home)
        self.assertEqual(result.returncode, 2)
        result = _run(["extract", "abc", "--mode", "nope", "-o", str(self.out)], self.home)
        self.assertEqual(result.returncode, 2)
        result = _run(["list", "--type", "bogus"], self.home)
        self.assertEqual(result.returncode, 2)
        result = _run(["config", "set", "not.a.key", "1"], self.home)
        self.assertEqual(result.returncode, 2)

    def test_invalid_wallpaper_id_rejected(self):
        self._scan()
        result = _run(["extract", "../escape", "--mode", "copy", "-o", str(self.out)], self.home)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid wallpaper id", result.stderr)

    # ---- doctor ----

    def test_doctor_json_is_valid(self):
        result = _run(["doctor", "--json"], self.home)
        self.assertEqual(result.returncode, 0)
        report = json.loads(result.stdout)
        for key in ("python", "platform", "configPath", "outputDir", "ffmpeg", "chrome", "steamPaths"):
            self.assertIn(key, report)
        self.assertEqual(Path(report["configPath"]).resolve(), (self.home / ".we_extract_config.json").resolve())

    # ---- scan / list / extract ----

    def test_scan_and_list_json(self):
        data = self._scan()
        self.assertGreaterEqual(data["scanned"], 2)
        ids = {item["id"] for item in data["wallpapers"]}
        self.assertEqual(len(ids), data["scanned"])

        result = _run(["list", "--json"], self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = json.loads(result.stdout)["items"]
        self.assertTrue(any(item["type"] == "video" for item in listed))
        self.assertTrue(any(item["type"] == "web" for item in listed))

        result = _run(["list", "--type", "web", "--json"], self.home)
        self.assertEqual(result.returncode, 0)
        web_items = json.loads(result.stdout)["items"]
        self.assertTrue(web_items)
        self.assertTrue(all(item["type"] == "web" for item in web_items))

        result = _run(["list", "--search", "fake clip", "--json"], self.home)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(json.loads(result.stdout)["items"]), 1)

    def test_list_without_cache_exits_4(self):
        result = _run(["list", "--json"], self.home)
        self.assertEqual(result.returncode, 4)

    def test_scan_with_empty_root_exits_4(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        result = _run(["scan", "--steam-path", str(empty), "--json"], self.home)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(json.loads(result.stdout)["scanned"], 0)

    def test_extract_copy_and_json(self):
        data = self._scan()
        video_id = next(item["id"] for item in data["wallpapers"] if item["type"] == "video")
        result = _run(["extract", video_id, "--mode", "copy", "-o", str(self.out), "--json"], self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["copied"], 1)
        self.assertEqual(payload["missing"], [])
        self.assertEqual(len(payload["files"]), 1)
        written = Path(payload["files"][0])
        self.assertTrue(written.is_file())
        self.assertGreater(written.stat().st_size, 0)

    def test_extract_unknown_id_exits_4(self):
        self._scan()
        result = _run(["extract", "deadbeef000000", "--mode", "copy", "-o", str(self.out)], self.home)
        self.assertEqual(result.returncode, 4)

    def test_extract_requires_ids_or_all(self):
        self._scan()
        result = _run(["extract", "--mode", "copy", "-o", str(self.out)], self.home)
        self.assertEqual(result.returncode, 2)

    # ---- path safety ----

    def test_output_traversal_rejected(self):
        data = self._scan()
        video_id = next(item["id"] for item in data["wallpapers"] if item["type"] == "video")
        result = _run(
            ["extract", video_id, "--mode", "copy", "-o", str(Path(self._tmp.name) / "out" / ".." / "evil")],
            self.home,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("..", result.stderr)

    def test_output_inside_wallpaper_rejected(self):
        data = self._scan()
        video_id = next(item["id"] for item in data["wallpapers"] if item["type"] == "video")
        inside = self.steam / "steamapps" / "workshop" / "content" / "431960" / VIDEO_ID_DIR
        result = _run(["extract", video_id, "--mode", "copy", "-o", str(inside)], self.home)
        self.assertEqual(result.returncode, 2)
        self.assertIn("inside a wallpaper folder", result.stderr)

    # ---- config ----

    def test_config_set_and_get(self):
        result = _run(["config", "set", "record.fps", "24"], self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), 24)

        result = _run(["config", "get", "record.fps"], self.home)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), 24)

        stored = json.loads((self.home / ".we_extract_config.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["record"]["fps"], 24)

    def test_config_get_whole_file_is_json(self):
        result = _run(["config", "get"], self.home)
        self.assertEqual(result.returncode, 0)
        self.assertIn("outputDir", json.loads(result.stdout))

    def test_config_set_bad_key_and_value(self):
        self.assertEqual(_run(["config", "set", "record.nope", "1"], self.home).returncode, 2)
        self.assertEqual(_run(["config", "set", "record.fps", "abc"], self.home).returncode, 2)
        self.assertEqual(_run(["config", "get", "record.nope"], self.home).returncode, 2)

    # ---- missing dependencies (mocked in-process so the host cannot mask them) ----

    def test_extract_remux_without_ffmpeg_exits_3(self):
        data = self._scan()
        video_id = next(item["id"] for item in data["wallpapers"] if item["type"] == "video")
        unavailable = {"available": False, "path": None, "version": None}
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}), \
                mock.patch.object(we_cli.cfgmod, "detect_ffmpeg", return_value=unavailable), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = we_cli.main(["extract", video_id, "--mode", "remux", "-o", str(self.out)])
        self.assertEqual(code, 3)

    def test_record_without_chrome_exits_3(self):
        data = self._scan()
        web_id = next(item["id"] for item in data["wallpapers"] if item["type"] == "web")
        unavailable = {"available": False, "path": None, "error": "not found"}
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}), \
                mock.patch.object(we_cli.cfgmod, "detect_chrome", return_value=unavailable), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = we_cli.main(["record", web_id, "-o", str(self.out)])
        self.assertEqual(code, 3)

    # ---- record result mapping (job_record failure text distinguishes 1 from 4) ----

    def _run_record_with_job_error(self, message: str) -> int:
        data = self._scan()
        web_id = next(item["id"] for item in data["wallpapers"] if item["type"] == "web")
        chrome = {"available": True, "path": "chrome.exe", "error": None}
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}), \
                mock.patch.object(we_cli.cfgmod, "detect_chrome", return_value=chrome), \
                mock.patch.object(we_cli.extractmod, "job_record", side_effect=ValueError(message)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return we_cli.main(["record", web_id, "-o", str(self.out)])

    def test_record_nothing_recordable_exits_4(self):
        code = self._run_record_with_job_error(
            "None of the selected wallpapers can be recorded (they need a web wallpaper with an HTML entry)."
        )
        self.assertEqual(code, 4)

    def test_record_all_failed_exits_1(self):
        code = self._run_record_with_job_error("Recording failed for every selected wallpaper: blank canvas")
        self.assertEqual(code, 1)

    # ---- interactive prompt (humans) ----

    def test_interactive_help_and_quit(self):
        result = _run(["interactive"], self.home, input_text="help\nquit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("interactive mode", result.stdout)
        self.assertIn("\u28ff", result.stdout)  # banner is part of the session
        self.assertIn("we-extract> help", result.stdout)  # piped input is echoed
        self.assertIn("extract [numbers...]", result.stdout)
        self.assertIn("Goodbye.", result.stdout)

    def test_interactive_alias_runs(self):
        result = _run(["repl"], self.home, input_text="quit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("interactive mode", result.stdout)

    def test_interactive_list_and_extract_by_number(self):
        self._scan()
        script = "list video\nextract 1 --mode copy -o {}\nquit\n".format(self.out)
        result = _run(["interactive"], self.home, input_text=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Fake Clip", result.stdout)
        self.assertIn("Extracting 1 wallpaper(s)", result.stdout)
        self.assertIn("Done.", result.stdout)
        files = [path for path in self.out.rglob("*") if path.is_file()]
        self.assertEqual(len(files), 1, result.stdout)
        self.assertGreater(files[0].stat().st_size, 0)

    def test_interactive_reports_bad_selection(self):
        self._scan()
        script = "extract 99 --mode copy -o {}\nquit\n".format(self.out)
        result = _run(["interactive"], self.home, input_text=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("out of range", result.stdout)
        self.assertIn("Goodbye.", result.stdout)

    def test_interactive_unknown_command_and_empty_cache(self):
        result = _run(["interactive"], self.home, input_text="list\nnope\nextract\nquit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No scan cache yet", result.stdout)
        self.assertIn("Unknown command", result.stdout)


if __name__ == "__main__":
    unittest.main()
