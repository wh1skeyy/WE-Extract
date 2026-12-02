"""Configuration, platform paths, and tool detection for WE-Extract."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .shared import APP_ID, BIN_DIR, VERSION, atomic_write_text, log

DEFAULT_CONFIG_FILE = Path.home() / ".we_extract_config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "steamPaths": [],
    "outputDir": str(Path.home() / "Desktop" / "Wallpaper Engine Videos"),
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
    "version": VERSION,
}


def _default_output_dir() -> Path:
    """Resolve a real Desktop path, including OneDrive-redirected desktops."""
    home = Path.home()
    candidates = [home / "Desktop"]
    if sys.platform == "win32":
        # Common OneDrive redirects
        onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
        if onedrive:
            candidates.insert(0, Path(onedrive) / "Desktop")
        onedrive_commercial = os.environ.get("OneDriveCommercial")
        if onedrive_commercial:
            candidates.insert(0, Path(onedrive_commercial) / "Desktop")
        # Registry User Shell Folders
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "Desktop")
                expanded = os.path.expandvars(str(val))
                if expanded:
                    candidates.insert(0, Path(expanded))
        except Exception:
            pass
    for c in candidates:
        try:
            if c.is_dir():
                return c / "Wallpaper Engine Videos"
        except OSError:
            continue
    return home / "Desktop" / "Wallpaper Engine Videos"


def _normalize_record_settings(record: Any) -> Dict[str, Any]:
    raw = record if isinstance(record, dict) else {}
    out = dict(DEFAULT_CONFIG["record"])
    out.update({k: v for k, v in raw.items() if k in out})

    def _num(key: str, cast, lo, hi, default):
        try:
            out[key] = max(lo, min(hi, cast(out.get(key, default))))
        except Exception:
            out[key] = default

    _num("durationSec", float, 1, 3600, 15)
    _num("fps", int, 1, 120, 30)
    _num("bitrateMbps", float, 0.1, 200, 8)
    _num("startDelaySec", float, 0, 60, 2)
    out["chromePath"] = str(out["chromePath"]) if out.get("chromePath") else None
    out["offlineMode"] = bool(out.get("offlineMode", False))
    chrome = raw.get("chrome") if isinstance(raw.get("chrome"), dict) else {}
    out["chrome"] = {
        "available": bool(chrome.get("available", False)),
        "path": chrome.get("path"),
    }
    if chrome.get("version"):
        out["chrome"]["version"] = chrome["version"]
    if chrome.get("error"):
        out["chrome"]["error"] = chrome["error"]
    return out


def load_config(config_file: Path = DEFAULT_CONFIG_FILE) -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    cfg["outputDir"] = str(_default_output_dir())
    cfg["steamPaths"] = detect_steam_roots()
    try:
        if config_file.is_file():
            saved = json.loads(config_file.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for key in ("outputDir", "ffmpegPath"):
                    if key in saved and saved[key]:
                        cfg[key] = str(saved[key])
                if "steamPaths" in saved and isinstance(saved["steamPaths"], list):
                    extra = [str(p) for p in saved["steamPaths"] if p]
                    cfg["steamPaths"] = list(dict.fromkeys(extra + cfg["steamPaths"]))
                if "record" in saved and isinstance(saved["record"], dict):
                    cfg["record"].update(saved["record"])
    except Exception as exc:
        log("Could not read config %s: %s; keeping defaults", config_file, exc)
        # Preserve corrupt config as .bad for diagnosis, do not overwrite.
        try:
            bad = config_file.with_suffix(config_file.suffix + ".bad")
            if config_file.exists():
                import shutil as _shutil

                _shutil.copy2(config_file, bad)
        except Exception:
            pass
    cfg["record"] = _normalize_record_settings(cfg.get("record"))
    cfg["ffmpeg"] = detect_ffmpeg(cfg.get("ffmpegPath"))
    cfg["record"]["chrome"] = detect_chrome(cfg["record"].get("chromePath"))
    cfg["version"] = VERSION
    return cfg


def save_config(cfg: Dict[str, Any], config_file: Path = DEFAULT_CONFIG_FILE) -> None:
    payload = {
        "steamPaths": cfg.get("steamPaths", []),
        "outputDir": cfg.get("outputDir"),
        "ffmpegPath": cfg.get("ffmpegPath"),
        "record": {
            "durationSec": cfg.get("record", {}).get("durationSec", 15),
            "fps": cfg.get("record", {}).get("fps", 30),
            "bitrateMbps": cfg.get("record", {}).get("bitrateMbps", 8),
            "startDelaySec": cfg.get("record", {}).get("startDelaySec", 2),
            "chromePath": cfg.get("record", {}).get("chromePath"),
            "offlineMode": bool(cfg.get("record", {}).get("offlineMode", False)),
        },
    }
    try:
        config_file.parent.mkdir(parents=True, exist_ok=True)
        # Keep last good config as .bak before replacing.
        if config_file.is_file():
            try:
                import shutil as _shutil

                _shutil.copy2(config_file, config_file.with_suffix(config_file.suffix + ".bak"))
            except Exception as exc:
                log("Could not back up config: %s", exc)
        atomic_write_text(config_file, json.dumps(payload, indent=2))
    except Exception as exc:
        log("Could not save config %s: %s", config_file, exc)


# ---- Steam detection ----


def _is_probe_safe_path(path: Path) -> bool:
    """Avoid probing paths on offline/network drives that can stall."""
    try:
        resolved = str(path)
        # UNC/network paths: skip unless explicitly present as a mounted local root.
        if resolved.startswith("\\\\") or resolved.startswith("//"):
            return False
        if sys.platform == "win32":
            drive = os.path.splitdrive(resolved)[0]
            if drive:
                letter = drive.rstrip(":\\/")
                if len(letter) == 1 and letter.isalpha():
                    try:
                        import ctypes

                        dtype = ctypes.windll.kernel32.GetDriveTypeW(f"{letter.upper()}:\\")
                        # 2=removable,3=fixed,4=remote,5=cdrom,6=ramdisk
                        # Only probe fixed and ready removable/ramdisk; skip remote/cdrom/unknown.
                        if dtype in (0, 1, 4, 5):
                            return False
                    except Exception:
                        # If drive type is unknown, allow normal exists() check.
                        pass
        return True
    except Exception:
        return False


def read_vdf_paths(vdf: Path) -> List[str]:
    found: List[str] = []
    try:
        text = vdf.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return found
    for match in re.finditer(r'"path"\s*"([^"]+)"', text):
        p = match.group(1).replace("\\\\", "\\").strip()
        if p:
            pp = Path(p)
            if _is_probe_safe_path(pp):
                try:
                    if pp.is_dir() and p not in found:
                        found.append(p)
                except OSError:
                    pass
    return found


def detect_steam_roots() -> List[str]:
    candidates: List[str] = []

    if sys.platform == "win32":
        try:
            import winreg  # type: ignore

            for hive, flags in (
                (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                (winreg.HKEY_CURRENT_USER, 0),
            ):
                for sub in (r"SOFTWARE\Valve\Steam", r"SOFTWARE\WOW6432Node\Valve\Steam"):
                    try:
                        key = winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | flags)
                        for value in ("InstallPath", "SteamPath"):
                            try:
                                v, _ = winreg.QueryValueEx(key, value)
                                if v:
                                    pv = Path(str(v))
                                    if _is_probe_safe_path(pv) and pv.is_dir():
                                        candidates.append(str(pv.resolve()))
                            except OSError:
                                pass
                        winreg.CloseKey(key)
                    except OSError:
                        pass
        except Exception:
            pass

    common: List[Path] = []
    home = Path.home()
    if sys.platform == "win32":
        for env in ("ProgramFiles(x86)", "ProgramFiles", "C:"):
            base = Path(os.environ.get(env, env))
            common.extend([base / "Steam", base / "SteamLibrary"])
        # Probe fixed/local drives only.
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZAB":
            root = Path(f"{letter}:\\")
            if not _is_probe_safe_path(root):
                continue
            common.extend([root / "SteamLibrary", root / "Steam"])
    elif sys.platform == "darwin":
        common.extend([
            home / "Library/Application Support/Steam",
            home / "Library/Application Support/Steam/steamapps",
        ])
    else:
        common.extend([
            home / ".steam/steam",
            home / ".local/share/Steam",
            home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
            Path("/mnt/c/Program Files (x86)/Steam"),
        ])

    for c in common:
        try:
            if _is_probe_safe_path(c) and c.is_dir():
                candidates.append(str(c.resolve()))
        except OSError:
            pass

    roots: List[str] = []
    seen = set()
    for c in candidates:
        for vdf in (Path(c) / "steamapps" / "libraryfolders.vdf",
                    Path(c) / "config" / "libraryfolders.vdf",
                    Path(c) / "libraryfolders.vdf"):
            if vdf.is_file():
                for p in read_vdf_paths(vdf):
                    if p not in seen:
                        seen.add(p)
                        roots.append(p)
        if c not in seen and Path(c).is_dir():
            seen.add(c)
            roots.append(c)

    valid: List[str] = []
    for r in roots:
        p = Path(r)
        we = p / "steamapps" / "common" / "wallpaper_engine"
        ws = p / "steamapps" / "workshop" / "content" / APP_ID
        try:
            if (_is_probe_safe_path(we) and we.is_dir()) or (_is_probe_safe_path(ws) and ws.is_dir()):
                valid.append(r)
        except OSError:
            pass
    return valid or roots[:1]


# ---- Tool detection ----


def probe_ffmpeg(path: str) -> Optional[str]:
    try:
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 5,
            "errors": "replace",
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run([path, "-version"], **kwargs)
        if out.returncode == 0 and out.stdout:
            return out.stdout.splitlines()[0].strip()
    except Exception:
        pass
    return None


def _ffmpeg_candidate_paths(custom_path: Optional[str] = None) -> List[str]:
    paths: List[str] = []
    if custom_path:
        paths.append(custom_path)
    found = shutil.which("ffmpeg")
    if found:
        paths.append(found)
    paths.extend([str(BIN_DIR / "ffmpeg.exe"), str(BIN_DIR / "ffmpeg"), str(BIN_DIR.parent / "scripts" / "ffmpeg.exe")])
    if sys.platform == "win32":
        for base in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
                     Path(os.environ.get("ProgramFiles", "")),
                     Path(os.environ.get("ProgramFiles(x86)", ""))):
            paths.append(str(base / "ffmpeg" / "bin" / "ffmpeg.exe"))
    seen: set[str] = set()
    uniq: List[str] = []
    for p in paths:
        if not p:
            continue
        k = str(p).lower()
        if k in seen:
            continue
        seen.add(k)
        uniq.append(p)
    return uniq


def detect_ffmpeg(custom_path: Optional[str] = None) -> Dict[str, Any]:
    for p in _ffmpeg_candidate_paths(custom_path):
        version = probe_ffmpeg(p)
        if version:
            return {"available": True, "path": p, "version": version}
    return {"available": False, "path": None, "version": None}


def update_ffmpeg_config(ffmpeg_path: str, version: str) -> None:
    """Update in-memory CONFIG and persist."""
    from .state import CONFIG, STATE_LOCK

    with STATE_LOCK:
        CONFIG["ffmpegPath"] = ffmpeg_path
        CONFIG["ffmpeg"] = {"available": True, "path": ffmpeg_path, "version": version}
        save_config(CONFIG)


# Executable basenames accepted for the tool-path config keys.
TOOL_PATH_NAMES: Dict[str, set] = {
    "ffmpegPath": {"ffmpeg", "ffmpeg.exe"},
    "chromePath": {
        "chrome", "chrome.exe", "chromium", "chromium.exe", "chromium-browser",
        "msedge", "msedge.exe", "microsoft-edge", "microsoft-edge-stable",
        "brave", "brave.exe", "brave-browser", "brave-browser.exe",
        "google-chrome", "google-chrome-stable",
    },
}


def validate_tool_path(key: str, value: str) -> str:
    """Resolve and validate an ffmpegPath/chromePath value (shared by HTTP and CLI)."""
    p = Path(value).expanduser()
    try:
        rp = p.resolve()
    except OSError:
        raise ValueError(f"{key} path is invalid")
    if not rp.is_file():
        raise ValueError(f"{key} does not exist: {rp}")
    name = rp.name.lower()
    allowed = TOOL_PATH_NAMES.get(key)
    if allowed is not None and name not in allowed:
        raise ValueError(f"{key} must point to a known executable name ({', '.join(sorted(allowed))})")
    return str(rp)


def _chrome_registry_paths() -> List[str]:
    if sys.platform != "win32":
        return []
    paths: List[str] = []
    try:
        import winreg  # type: ignore

        app_names = [
            "chrome.exe",
            "msedge.exe",
            "brave.exe",
            "chromium.exe",
        ]
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for app in app_names:
                for sub in (
                    rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{app}",
                    rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{app}",
                ):
                    try:
                        with winreg.OpenKey(hive, sub) as key:
                            val, _ = winreg.QueryValueEx(key, None)
                            if val:
                                paths.append(str(val).strip('"'))
                    except OSError:
                        pass
    except Exception:
        pass
    return paths


def chrome_candidates() -> List[Path]:
    home = Path.home()
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local"))
        return [
            Path(pf) / "Google/Chrome/Application/chrome.exe",
            Path(pf86) / "Google/Chrome/Application/chrome.exe",
            Path(local) / "Google/Chrome/Application/chrome.exe",
            Path(pf) / "Microsoft/Edge/Application/msedge.exe",
            Path(pf86) / "Microsoft/Edge/Application/msedge.exe",
            Path(local) / "Microsoft/Edge/Application/msedge.exe",
            Path(pf) / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(pf86) / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(local) / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(local) / "Chromium/Application/chrome.exe",
        ]
    if sys.platform == "darwin":
        return [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            home / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            home / "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    return [
        Path("/usr/bin/google-chrome-stable"),
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/chromium-browser"),
        Path("/usr/bin/chromium"),
        Path("/usr/bin/microsoft-edge-stable"),
        Path("/usr/bin/microsoft-edge"),
        Path("/usr/bin/brave-browser"),
        Path("/usr/bin/brave"),
        Path("/snap/bin/chromium"),
        Path("/snap/bin/brave"),
        Path("/var/lib/flatpak/exports/bin/com.google.Chrome"),
        Path("/var/lib/flatpak/exports/bin/org.chromium.Chromium"),
        Path("/var/lib/flatpak/exports/bin/com.brave.Browser"),
    ]


def detect_chrome(custom_path: Optional[str] = None) -> Dict[str, Any]:
    # A9: explicit UI/config path takes priority over WE_CHROME_PATH env.
    tried: List[str] = []
    ordered: List[str] = []
    if custom_path:
        ordered.append(str(custom_path))
    env = os.environ.get("WE_CHROME_PATH")
    if env:
        ordered.append(env)
    ordered.extend(str(p) for p in chrome_candidates())
    ordered.extend(_chrome_registry_paths())
    for name in ("google-chrome-stable", "google-chrome", "chromium-browser", "chromium",
                 "microsoft-edge-stable", "microsoft-edge", "msedge", "brave-browser", "brave"):
        found = shutil.which(name)
        if found:
            ordered.append(found)
    seen: set[str] = set()
    for raw in ordered:
        if not raw:
            continue
        key = raw.lower()
        if key in seen:
            continue
        seen.add(key)
        tried.append(raw)
        p = Path(raw).expanduser()
        try:
            if p.is_file():
                return {"available": True, "path": str(p)}
        except OSError:
            pass
    return {
        "available": False,
        "path": None,
        "error": "Chrome/Chromium/Edge/Brave not found. Install one or set WE_CHROME_PATH / chromePath.",
        "tried": tried[:12],
    }
