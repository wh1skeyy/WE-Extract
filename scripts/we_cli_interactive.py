"""Interactive prompt for humans; the subcommands stay the scriptable interface.

The prompt is a thin shell around the same command functions we_cli uses, so the
JSON/exit-code contract is untouched: nothing here is ever called with --json.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import we_cli


def _split(text: str) -> List[str]:
    """Split a command line into words, keeping Windows backslashes literal."""
    tokens: List[str] = []
    buffer: List[str] = []
    quote: Optional[str] = None
    for char in text:
        if quote:
            if char == quote:
                quote = None
            else:
                buffer.append(char)
        elif char in ("'", '"'):
            quote = char
        elif char.isspace():
            if buffer:
                tokens.append("".join(buffer))
                buffer = []
        else:
            buffer.append(char)
    if buffer:
        tokens.append("".join(buffer))
    return tokens

MODE_MENU = ("copy", "remux", "transcode", "packed")
MODE_HINTS = (
    ("copy", "fastest, no re-encode"),
    ("remux", "lossless container change (needs ffmpeg)"),
    ("transcode", "re-encode to H.264/MP4 (needs ffmpeg)"),
    ("packed", "convert the packed .pkg source"),
)

HELP_LINES = (
    "  doctor                              check Python, ffmpeg, browser and Steam status",
    "  scan                                scan the configured Steam libraries (refresh cache)",
    "  list [--type T] [search]          list wallpapers; the numbers feed extract/record",
    "  extract [numbers...] [options]      copy/remux/transcode/pack selected videos",
    "      --mode copy|remux|transcode|packed  -o DIR  --overwrite  --rename  --dedupe",
    "  record [numbers...] [options]       record web wallpapers to WebM",
    "      -o DIR  --duration S  --fps N  --bitrate M  --start-delay S",
    "  config [get [key] | set key value]  show or change the shared config file",
    "  serve [--port N] [--no-browser]     start the web GUI (Ctrl+C returns here)",
    "  help                                show this help",
    "  quit                                leave interactive mode",
)

DEFAULT_OUTPUT_DIRNAME = "we-extract-output"


def _ask(question: str, default: Optional[str] = None) -> str:
    """Ask one line; EOF (Ctrl+Z / Ctrl+D) is re-raised so the prompt can exit."""
    prompt = "{} [{}]: ".format(question, default) if default not in (None, "") else "{}: ".format(question)
    answer = input(prompt)
    answer = answer.strip()
    if answer:
        return answer
    return "" if default is None else str(default)


def _ask_yes_no(question: str, default: bool = False) -> bool:
    suffix = " [Y/n]: " if default else " [y/N]: "
    answer = input(question + suffix).strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes")


def _echo_enabled() -> bool:
    """Echo typed commands when stdin is a pipe, so transcripts read like a session."""
    try:
        return not sys.stdin.isatty()
    except Exception:
        return False


def _show_table(items: List[Dict[str, Any]]) -> None:
    print("")
    print("{:>4}  {:<14} {:<12} {}".format("#", "id", "type", "title"))
    for index, item in enumerate(items, 1):
        title = str(item.get("title", "")).strip()
        if len(title) > 64:
            title = title[:61] + "..."
        print("{:>4}  {:<14} {:<12} {}".format(index, item.get("id"), item.get("type"), title))
    print("")


def _sorted_items(items: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(items.values(), key=lambda item: (str(item.get("title", "")).lower(), str(item.get("id", ""))))


class Session:
    """One interactive session; commands borrow we_cli's validated implementations."""

    def __init__(self) -> None:
        self.shown: List[Dict[str, Any]] = []
        self.handlers = {
            "help": self.cmd_help,
            "?": self.cmd_help,
            "doctor": self.cmd_doctor,
            "scan": self.cmd_scan,
            "list": self.cmd_list,
            "extract": self.cmd_extract,
            "record": self.cmd_record,
            "config": self.cmd_config,
            "serve": self.cmd_serve,
        }

    # ---- shared helpers ---------------------------------------------------

    def default_output_dir(self) -> str:
        cfg = we_cli._load_config()
        value = str(cfg.get("outputDir") or "").strip()
        return value or str(Path.cwd() / DEFAULT_OUTPUT_DIRNAME)

    def record_settings(self) -> Dict[str, Any]:
        cfg = we_cli._load_config()
        return dict(cfg.get("record") or {})

    def select(self, tokens: List[str]) -> List[Dict[str, Any]]:
        if not self.shown:
            self.shown = _sorted_items(we_cli._cached_items())
        if not self.shown:
            print("No scan cache yet - run 'scan' first.")
            return []
        chosen: List[Dict[str, Any]] = []
        for token in tokens:
            token = token.strip()
            if not token:
                continue
            if token.lower() == "all":
                chosen.extend(self.shown)
                continue
            match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", token)
            if match:
                for number in range(int(match.group(1)), int(match.group(2)) + 1):
                    chosen.append(self._pick(number))
                continue
            if token.isdigit():
                chosen.append(self._pick(int(token)))
                continue
            items = we_cli._cached_items()
            if token in items:
                chosen.append(items[token])
                continue
            raise we_cli.UsageError(
                "unknown selection {!r} - use numbers from 'list', ranges like 2-5, ids, or 'all'".format(token)
            )
        result: List[Dict[str, Any]] = []
        seen = set()
        for item in chosen:
            wid = str(item.get("id"))
            if wid in seen:
                continue
            seen.add(wid)
            result.append(item)
        return result

    def _pick(self, number: int) -> Dict[str, Any]:
        if not 1 <= number <= len(self.shown):
            raise we_cli.UsageError("selection {} is out of range (1-{})".format(number, len(self.shown)))
        return self.shown[number - 1]

    def ask_mode(self) -> str:
        print("Mode:")
        for index, (mode, hint) in enumerate(MODE_HINTS, 1):
            print("  {}) {:<10} {}".format(index, mode, hint))
        while True:
            answer = _ask("Choose", "1").lower()
            if answer.isdigit() and 1 <= int(answer) <= len(MODE_MENU):
                return MODE_MENU[int(answer) - 1]
            if answer in MODE_MENU:
                return answer
            print("Please pick a number from 1 to {}.".format(len(MODE_MENU)))

    def report(self, code: int, what: str) -> None:
        if code == 0:
            print("Done.")
        else:
            print("{} finished with exit code {}.".format(what.capitalize(), code))

    # ---- commands ---------------------------------------------------------

    def cmd_help(self, rest: str) -> None:
        print("")
        for line in HELP_LINES:
            print(line)
        print("")
        print("Commands read like the CLI flags; empty values fall back to the shared config.")
        print("")

    def cmd_doctor(self, rest: str) -> None:
        self.report(we_cli._cmd_doctor(argparse.Namespace(json=False)), "doctor")

    def cmd_scan(self, rest: str) -> None:
        print("Scanning the configured Steam libraries...")
        self.report(we_cli._cmd_scan(argparse.Namespace(steam_path=None, json=False)), "scan")
        self.shown = []

    def cmd_list(self, rest: str) -> None:
        tokens = _split(rest)
        wanted = None
        search_parts: List[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in ("--type", "-t"):
                index += 1
                if index >= len(tokens):
                    raise we_cli.UsageError("--type needs a wallpaper type")
                if tokens[index].lower() not in we_cli.TYPE_ALIASES:
                    raise we_cli.UsageError("unknown wallpaper type: {}".format(tokens[index]))
                wanted = we_cli.TYPE_ALIASES[tokens[index].lower()]
            elif token in ("--search", "-s"):
                index += 1
                if index >= len(tokens):
                    raise we_cli.UsageError("--search needs some text")
                search_parts.append(tokens[index])
            elif token.startswith("-"):
                raise we_cli.UsageError("unknown list option: {}".format(token))
            elif wanted is None and token.lower() in we_cli.TYPE_ALIASES:
                wanted = we_cli.TYPE_ALIASES[token.lower()]
            else:
                search_parts.append(token)
            index += 1
        search = " ".join(search_parts).strip().lower()
        items = we_cli._cached_items()
        if not items:
            print("No scan cache yet - run 'scan' first.")
            return
        selected = list(items.values())
        if wanted:
            selected = [item for item in selected if str(item.get("type")) == wanted]
        if search:
            selected = [
                item for item in selected
                if search in " ".join(str(item.get(field, "")) for field in ("id", "title", "workshopId", "path")).lower()
            ]
        selected.sort(key=lambda item: (str(item.get("title", "")).lower(), str(item.get("id", ""))))
        if not selected:
            print("No wallpapers matched that filter.")
            self.shown = []
            return
        self.shown = selected
        _show_table(selected)
        print("Use these numbers with 'extract' or 'record' (e.g. extract 1 3-4).")

    def cmd_extract(self, rest: str) -> None:
        tokens = _split(rest)
        flags: Dict[str, Any] = {}
        selection: List[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in ("-o", "--output"):
                index += 1
                if index >= len(tokens):
                    raise we_cli.UsageError("--output needs a directory")
                flags["output"] = tokens[index]
            elif token in ("--mode", "-m"):
                index += 1
                if index >= len(tokens):
                    raise we_cli.UsageError("--mode needs a value")
                flags["mode"] = tokens[index]
            elif token in ("--overwrite", "-f"):
                flags["overwrite"] = True
            elif token == "--rename":
                flags["rename"] = True
            elif token == "--dedupe":
                flags["dedupe"] = True
            elif token in ("--all", "-a"):
                flags["all"] = True
            elif token.startswith("-"):
                raise we_cli.UsageError("unknown extract option: {}".format(token))
            else:
                selection.append(token)
            index += 1

        if not we_cli._cached_items():
            print("No scan cache yet - run 'scan' first.")
            return
        if not selection and flags.get("all"):
            selection = ["all"]
        if not selection:
            self.cmd_list("")
            answer = _ask("Select wallpapers (numbers, ranges, ids, or 'all')")
            if not answer.strip():
                print("Nothing selected.")
                return
            selection = _split(answer)

        selected = self.select(selection)
        if not selected:
            return

        mode = flags.get("mode") or self.ask_mode()
        if mode not in we_cli.EXTRACT_MODES:
            raise we_cli.UsageError("unknown mode {} (use copy, remux, transcode or packed)".format(mode))
        output = flags.get("output") or _ask("Output directory", self.default_output_dir())

        overwrite = bool(flags.get("overwrite"))
        rename = bool(flags.get("rename"))
        dedupe = bool(flags.get("dedupe"))
        if not (overwrite or rename or dedupe):
            overwrite = _ask_yes_no("Overwrite files with the same name? (no keeps a numbered copy)", False)

        print("Extracting {} wallpaper(s) into {} (mode: {})".format(len(selected), output, mode))
        namespace = argparse.Namespace(
            ids=[str(item.get("id")) for item in selected],
            all=False,
            mode=mode,
            output=str(output),
            overwrite=overwrite,
            rename=rename,
            dedupe=dedupe,
            json=False,
        )
        self.report(we_cli._cmd_extract(namespace), "extraction")

    def cmd_record(self, rest: str) -> None:
        tokens = _split(rest)
        flags: Dict[str, Any] = {}
        selection: List[str] = []
        value_flags = {
            "-o": "output",
            "--output": "output",
            "--duration": "duration",
            "--fps": "fps",
            "--bitrate": "bitrate",
            "--start-delay": "start_delay",
            "--chrome-path": "chrome_path",
        }
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in value_flags:
                index += 1
                if index >= len(tokens):
                    raise we_cli.UsageError("{} needs a value".format(token))
                flags[value_flags[token]] = tokens[index]
            elif token in ("--all", "-a"):
                flags["all"] = True
            elif token.startswith("-"):
                raise we_cli.UsageError("unknown record option: {}".format(token))
            else:
                selection.append(token)
            index += 1

        if not we_cli._cached_items():
            print("No scan cache yet - run 'scan' first.")
            return
        if not selection and flags.get("all"):
            selection = ["all"]
        if not selection:
            self.cmd_list("web")
            answer = _ask("Select web wallpapers (numbers, ranges, ids, or 'all')")
            if not answer.strip():
                print("Nothing selected.")
                return
            selection = _split(answer)

        selected = self.select(selection)
        if not selected:
            return
        recordable = [item for item in selected if item.get("recordCapable")]
        if not recordable:
            print("None of those wallpapers can be recorded (only web wallpapers with an HTML entry can).")
            return
        if len(recordable) != len(selected):
            print("Note: {} wallpaper(s) are not recordable and will be skipped.".format(len(selected) - len(recordable)))

        settings = self.record_settings()
        duration = flags.get("duration") or _ask(
            "Recording length in seconds", str(settings.get("durationSec") or "15")
        )
        output = flags.get("output") or _ask("Output directory", self.default_output_dir())
        fps = str(flags.get("fps") or settings.get("fps") or 30)
        bitrate = str(flags.get("bitrate") or settings.get("bitrateMbps") or 8)
        start_delay = str(flags.get("start_delay") or settings.get("startDelaySec") or 2)

        try:
            duration_value = float(duration)
            fps_value = int(float(fps))
            bitrate_value = float(bitrate)
            start_value = float(start_delay)
        except ValueError:
            raise we_cli.UsageError("duration, fps, bitrate and start delay must be numbers")

        print("Recording {} wallpaper(s) for {}s at {} fps ({} Mbps) at {}s after load".format(
            len(recordable), duration_value, fps_value, bitrate_value, start_value))
        namespace = argparse.Namespace(
            ids=[str(item.get("id")) for item in recordable],
            output=str(output),
            duration=duration_value,
            fps=fps_value,
            bitrate=bitrate_value,
            start_delay=start_value,
            chrome_path=flags.get("chrome_path"),
            json=False,
        )
        self.report(we_cli._cmd_record(namespace), "recording")

    def cmd_config(self, rest: str) -> None:
        tokens = _split(rest)
        if not tokens:
            namespace = argparse.Namespace(config_action="get", key=None)
        elif tokens[0] == "get":
            namespace = argparse.Namespace(config_action="get", key=(tokens[1] if len(tokens) > 1 else None))
        elif tokens[0] == "set":
            if len(tokens) < 3:
                raise we_cli.UsageError("usage: config set <key> <value>")
            namespace = argparse.Namespace(config_action="set", key=tokens[1], value=" ".join(tokens[2:]))
        else:
            raise we_cli.UsageError("usage: config [get [key]] | config set <key> <value>")
        self.report(we_cli._cmd_config(namespace), "config")

    def cmd_serve(self, rest: str) -> None:
        tokens = _split(rest)
        flags: Dict[str, Any] = {"port": we_cli.PORT, "no_browser": False, "scan": False}
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in ("--port", "-p"):
                index += 1
                if index >= len(tokens):
                    raise we_cli.UsageError("--port needs a number")
                try:
                    flags["port"] = int(tokens[index])
                except ValueError:
                    raise we_cli.UsageError("--port must be a number")
            elif token == "--no-browser":
                flags["no_browser"] = True
            elif token == "--scan":
                flags["scan"] = True
            else:
                raise we_cli.UsageError("unknown serve option: {}".format(token))
            index += 1
        print("Starting the web GUI on port {} - press Ctrl+C to come back to the menu.".format(flags["port"]))
        self.report(
            we_cli._cmd_serve(argparse.Namespace(port=flags["port"], no_browser=flags["no_browser"], scan=flags["scan"])),
            "serve",
        )


def run_interactive() -> int:
    """Read-eval loop over the same command implementations the CLI uses."""
    we_cli._print_banner(sys.stdout)
    print("WE-Extract {} - interactive mode".format(we_cli.VERSION))
    print("Type 'help' for commands, 'quit' to leave.")
    print("")
    session = Session()
    echo = _echo_enabled()
    while True:
        try:
            line = input("we-extract> ")
        except EOFError:
            print("")
            print("Goodbye.")
            return we_cli.EXIT_OK
        except KeyboardInterrupt:
            print("")
            continue
        if echo and line.strip():
            print(line)
        text = line.strip()
        if not text:
            continue
        head, _sep, rest = text.partition(" ")
        command = head.lower()
        if command in ("quit", "exit", "q"):
            print("Goodbye.")
            return we_cli.EXIT_OK
        handler = session.handlers.get(command)
        if handler is None:
            print("Unknown command {!r} - type 'help' for the list.".format(head))
            continue
        try:
            handler(rest)
        except we_cli.UsageError as exc:
            print("error: {}".format(exc))
        except KeyboardInterrupt:
            print("")
            print("Interrupted.")
        except Exception as exc:  # keep the prompt alive on unexpected failures
            print("error: {}".format(exc))
