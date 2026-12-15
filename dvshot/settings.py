"""The user's own settings and the list of recently opened films.

Kept in one small JSON file, %LOCALAPPDATA%\\dvshot\\settings.json (the
DVSHOT_SETTINGS environment variable names another file; the tests use that).

    cache_folder   where shot-strip thumbnails are kept; empty = the default,
                   %LOCALAPPDATA%\\dvshot\\thumbs
    tools_folder   the folder with Dolby's cm_offline / cm_analyze / metafier
    ffmpeg         ffmpeg.exe, only to override the one found by itself
                   (in the tools folder, else on the PATH)
    autosave       save the project (not an export) before quitting by itself (default off)
    recent         the films opened last, newest first

Also here: pair(), which works out which Dolby Vision XML and which video
belong together when only one of them (or both, in any order) is given.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

KEEP_RECENT = 10
VIDEO_TYPES = (".mov", ".mxf", ".mp4", ".mkv")
READABLE_VIDEO = (".mov", ".mxf")                     # Dolby's tools know no other endings
UNREADABLE_CODECS = {"hevc": "HEVC", "h264": "H.264", "dnxhd": "DNxHD / DNxHR"}      # "Unsupported Media Codec" in a .mov
RPU_TYPES = (".bin", ".rpu")                  # opened through dovi_meta (rpu.from_rpu)


class SettingsError(Exception):
    """A setting was refused; the message is safe to show on the page."""


def _home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "dvshot"


def settings_file() -> Path:
    return Path(os.environ["DVSHOT_SETTINGS"]) if os.environ.get("DVSHOT_SETTINGS") else _home() / "settings.json"


# Windows does not replace a file that is open: the editor's threads take turns,
# and another program (a second start, a virus scanner) is waited for a moment.
_turn = threading.Lock()


def _patiently(work):
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4):
        try:
            return work()
        except PermissionError:
            time.sleep(wait)
    return work()


def load() -> dict:
    try:
        with _turn:
            text = _patiently(lambda: settings_file().read_text(encoding="utf-8"))
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    file = settings_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_suffix(".part")
    with _turn:
        part.write_text(json.dumps(data, indent=2), encoding="utf-8")
        _patiently(lambda: os.replace(part, file))


# ---- thumbnail cache folder ---------------------------------------------------
def default_cache_folder() -> Path:
    return _home() / "thumbs"


def cache_folder() -> Path:
    """Where thumbnails go: DVSHOT_CACHE if set (tests), else the user's
    choice, else the default."""
    if os.environ.get("DVSHOT_CACHE"):
        return Path(os.environ["DVSHOT_CACHE"])
    chosen = load().get("cache_folder")
    return Path(chosen) if chosen else default_cache_folder()


def is_network_path(path) -> bool:
    """On a share, also when it is written with a mapped drive letter."""
    text = str(path)
    return text.startswith(("\\\\", "//")) or str(Path(text).resolve()).startswith("\\\\")


def set_cache_folder(folder: str) -> Path:
    """Remember the user's cache folder ('' = back to the default) and make
    sure it can be written. Network shares are refused: this editor never
    writes to one."""
    data = load()
    folder = (folder or "").strip().strip('"')
    if not folder:
        data.pop("cache_folder", None)
        _save(data)
        return default_cache_folder()
    if is_network_path(folder):
        raise SettingsError("The cache folder cannot be on a network share. Choose a folder on this PC.")
    path = Path(folder)
    if not path.is_absolute():
        raise SettingsError("Give the full path of the cache folder, for example D:\\dvshot_cache.")
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".dvshot_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as error:
        raise SettingsError(f"That folder cannot be written to: {error}")
    data["cache_folder"] = str(path)
    _save(data)
    return path


# ---- where the tools are ----------------------------------------------------------
# Nothing is bundled: Dolby's tools and ffmpeg are used where the user has them.
# Looked for, in this order: the user's choice in Settings, the DV_TOOLS / FFMPEG
# environment variable, then the PATH. ffmpeg is also looked for in the tools
# folder, before the PATH, so it needs no setting of its own.
DOLBY_TOOLS = ("cm_offline", "cm_analyze", "metafier")


def _clean(text) -> str:
    return (text or "").strip().strip('"')


def tools_folder() -> Path | None:
    """The folder holding Dolby's tools, or None when it is not known."""
    chosen = load().get("tools_folder") or os.environ.get("DV_TOOLS")
    if chosen:
        return Path(chosen)
    on_path = shutil.which("cm_offline")
    return Path(on_path).parent if on_path else None


def tool(name: str) -> Path | None:
    """One of Dolby's tools (cm_offline, cm_analyze, metafier), or None if it is not there."""
    folder = tools_folder()
    path = folder / f"{name}.exe" if folder else None
    return path if path and path.is_file() else None


def ffmpeg() -> Path | None:
    """ffmpeg.exe: the one chosen in Settings (or FFMPEG), else the one in the
    tools folder, else the PATH's. A chosen file that has gone is reported
    missing, not quietly replaced."""
    chosen = load().get("ffmpeg") or os.environ.get("FFMPEG")
    if chosen:
        return Path(chosen) if Path(chosen).is_file() else None
    folder = tools_folder()
    if folder and (folder / "ffmpeg.exe").is_file():
        return folder / "ffmpeg.exe"
    on_path = shutil.which("ffmpeg")
    return Path(on_path) if on_path else None


def madvr() -> Path | None:
    """madVR's madMeasureHDR.exe (finds the shots of a video with no XML): the one
    chosen in Settings, else <tools folder>\\madvr\\madMeasureHDR.exe (where
    DoVi_Scripts keeps it), else one in the tools folder itself."""
    chosen = load().get("madvr") or os.environ.get("MADVR_MEASURE")
    if chosen:
        return Path(chosen) if Path(chosen).is_file() else None
    folder = tools_folder()
    for path in ((folder / "madvr" / "madMeasureHDR.exe", folder / "madMeasureHDR.exe") if folder else ()):
        if path.is_file():
            return path
    return None


def dovi_tool() -> Path | None:
    """dovi_tool.exe (makes the RPU on Save): DOVI_TOOL if set, else the one in
    the tools folder, else the PATH's."""
    chosen = os.environ.get("DOVI_TOOL")
    if chosen:
        return Path(chosen) if Path(chosen).is_file() else None
    folder = tools_folder()
    if folder and (folder / "dovi_tool.exe").is_file():
        return folder / "dovi_tool.exe"
    on_path = shutil.which("dovi_tool")
    return Path(on_path) if on_path else None


def dovi_meta() -> Path | None:
    """dovi_meta.exe (opens an RPU): DOVI_META if set, else the one in the
    tools folder, else the PATH's."""
    chosen = os.environ.get("DOVI_META")
    if chosen:
        return Path(chosen) if Path(chosen).is_file() else None
    folder = tools_folder()
    if folder and (folder / "dovi_meta.exe").is_file():
        return folder / "dovi_meta.exe"
    on_path = shutil.which("dovi_meta")
    return Path(on_path) if on_path else None


def missing(name: str) -> str:
    """What to tell the user when a tool is not there."""
    if name == "dovi_meta":
        return "dovi_meta.exe was not found. Put it in the Dolby tools folder or on the PATH."
    if name == "dovi_tool":
        return "dovi_tool.exe was not found. Put it in the Dolby tools folder or on the PATH."
    if name == "madvr":
        return ("madVR's madMeasureHDR.exe was not found. It finds the shots of a video that has no XML; "
                "choose it in Settings (madVR must also be installed, with its install.bat).")
    if name == "ffmpeg":
        return "ffmpeg.exe was not found. Put it in the Dolby tools folder, or choose it in Settings."
    folder = tools_folder()
    where = f" in {folder}" if folder else ""
    return f"{name}.exe was not found{where}. Choose the folder with Dolby's tools in Settings."


def tools_state() -> dict:
    """What Settings shows: the folder and file in use and which tools are there."""
    folder, found = tools_folder(), ffmpeg()
    return {"tools_folder": str(folder) if folder else "", "ffmpeg": str(found) if found else "",
            "ffmpeg_choice": load().get("ffmpeg", ""),                     # the override, if any
            "madvr": str(madvr() or ""), "madvr_choice": load().get("madvr", ""), "cpu_only": cpu_only(),
            "tools": {**{name: tool(name) is not None for name in DOLBY_TOOLS}, "ffmpeg": found is not None,
                      "dovi_tool": dovi_tool() is not None, "dovi_meta": dovi_meta() is not None}}


def set_tools_folder(folder: str) -> None:
    """Remember where Dolby's tools are ('' = forget the choice)."""
    data = load()
    folder = _clean(folder)
    if not folder:
        data.pop("tools_folder", None)
        return _save(data)
    path = Path(folder)
    if not path.is_dir():
        raise SettingsError(f"That folder does not exist: {path}")
    if not any((path / f"{name}.exe").is_file() for name in DOLBY_TOOLS):
        raise SettingsError("None of Dolby's tools (cm_offline.exe, cm_analyze.exe, metafier.exe) are in that folder.")
    data["tools_folder"] = str(path)
    _save(data)


def set_ffmpeg(file: str) -> None:
    """Remember where ffmpeg.exe is ('' = forget the choice). Its folder will do."""
    data = load()
    file = _clean(file)
    if not file:
        data.pop("ffmpeg", None)
        return _save(data)
    path = Path(file)
    if path.is_dir():
        path = path / "ffmpeg.exe"
    if not path.is_file():
        raise SettingsError(f"That file does not exist: {path}")
    data["ffmpeg"] = str(path)
    _save(data)


def cpu_only() -> bool:
    """True when Dolby's tools are told not to use CUDA (Settings, "CPU only").
    Without an NVIDIA card they use the CPU by themselves; this is for a PC
    whose card is busy or should be left alone."""
    return bool(load().get("cpu_only"))


def set_cpu_only(on: bool) -> None:
    data = load()
    if on:
        data["cpu_only"] = True
    else:
        data.pop("cpu_only", None)
    _save(data)


def autosave() -> bool:
    """True when the editor saves unsaved edits before it quits by itself
    (Settings; it quits by itself only when the .bat's DVSHOT_QUIT_MINUTES is
    set and no tab has been open that long). Off unless chosen: Save writes
    files beside the film."""
    return bool(load().get("autosave"))


def tooltips() -> bool:
    """Show the page's tooltips when the mouse rests on something (Settings;
    on unless turned off)."""
    return load().get("tooltips", True) is not False


def set_tooltips(on: bool) -> None:
    data = load()
    if on:
        data.pop("tooltips", None)
    else:
        data["tooltips"] = False
    _save(data)


def set_autosave(on: bool) -> None:
    data = load()
    if on:
        data["autosave"] = True
    else:
        data.pop("autosave", None)
    _save(data)


def diagnostic() -> bool:
    """Enable logging (Settings; diag.py)? Off unless chosen: nothing
    is gathered then."""
    return load().get("diagnostic") is True


def set_diagnostic(on: bool) -> None:
    data = load()
    if on:
        data["diagnostic"] = True
    else:
        data.pop("diagnostic", None)
    _save(data)


def port_file() -> Path:
    """Holds the port the running editor listens on, so a second start (a file
    dropped on the .bat) finds it even when it had to move off the usual one."""
    return settings_file().with_name("port")


def log_on() -> bool:
    """Is launch.log written? Only when the .bat's DVSHOT_STARTUP_LOG is 1
    (off by default)."""
    return os.environ.get("DVSHOT_STARTUP_LOG", "").strip() == "1"


def log(message: str) -> None:
    """One line in launch.log beside the settings (there is no console), if
    log_on(); and in the diagnostic log, cleaned, if that is on."""
    from . import diag
    diag.note("launch", message)
    if not log_on():
        return
    file = settings_file().with_name("launch.log")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "a", encoding="utf-8") as out:
            out.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")
    except OSError:
        pass


def set_madvr(file: str) -> None:
    """Remember where madMeasureHDR.exe is ('' = forget the choice). Its folder will do."""
    data = load()
    file = _clean(file)
    if not file:
        data.pop("madvr", None)
        return _save(data)
    path = Path(file)
    if path.is_dir():
        path = path / "madMeasureHDR.exe"
    if not path.is_file():
        raise SettingsError(f"That file does not exist: {path}")
    data["madvr"] = str(path)
    _save(data)


# ---- recent films ---------------------------------------------------------------
def add_recent(xml, video=None) -> None:
    entry = {"xml": str(Path(xml).resolve()), "video": str(Path(video).resolve()) if video else None}
    data = load()
    kept = [item for item in data.get("recent", []) if isinstance(item, dict) and item.get("xml") != entry["xml"]]
    data["recent"] = [entry] + kept[:KEEP_RECENT - 1]
    _save(data)


def remove_recent(xml=None) -> None:
    """Take one film off the Recent list (xml), or all of them (None). Only the
    list changes: no file is touched."""
    data = load()
    if xml is None:
        data.pop("recent", None)
    else:
        gone = str(Path(xml).resolve())
        data["recent"] = [item for item in data.get("recent", [])
                          if not (isinstance(item, dict) and item.get("xml") in (gone, str(xml)))]
    _save(data)


def recent() -> list[dict]:
    """Recently opened films whose XML still exists, newest first. A video
    that has gone is dropped from its entry rather than the whole entry."""
    films = []
    for item in load().get("recent", []):
        if not isinstance(item, dict) or not item.get("xml") or not Path(item["xml"]).is_file():
            continue
        video = item.get("video")
        films.append({"xml": item["xml"], "video": video if video and Path(video).is_file() else None})
    return films


def video_problem(video) -> str | None:
    """Why Dolby's tools cannot read this video, for the page; None when nothing
    says they cannot. Without this the film opens and every picture fails."""
    video = Path(video)
    what = None
    if video.suffix.lower() not in READABLE_VIDEO:
        what = f"a {video.suffix.lower()} video" if video.suffix else "this video"
    elif video.suffix.lower() == ".mov" and ffmpeg() is not None:
        told = subprocess.run([str(ffmpeg()), "-hide_banner", "-i", str(video)], capture_output=True, text=True,
                              errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stderr
        found = re.search(r"Stream #\S+.*?Video: (\w+)", told)
        if found and found.group(1) in UNREADABLE_CODECS:
            what = f"{UNREADABLE_CODECS[found.group(1)]} video"
    return what and (f"{video.name} cannot be opened: Dolby's tools do not read {what}. Make a ProRes .mov of it first "
                     "(DoVi_Scripts can), or open the XML without a video.")


# ---- which XML goes with which video ---------------------------------------------
def _stem(path: Path) -> str:
    """File name without its type and without our own '.edited' / '.from_rpu' marks."""
    stem = path.stem
    for mark in (".edited", ".from_rpu", ".edited"):
        stem = stem[:-len(mark)] if stem.lower().endswith(mark) else stem
    return stem


def pair(paths) -> tuple[Path | None, Path | None]:
    """(xml, video) from the files the user gave, in any order. When only one
    is given, the other is looked for: first a file of the same name beside
    it, then the film it was last opened with."""
    files = [Path(str(p).strip().strip('"')) for p in paths if str(p).strip()]
    xml = next((f for f in files if f.suffix.lower() in (".xml",) + RPU_TYPES), None)   # the metadata: XML or RPU
    video = next((f for f in files if f.suffix.lower() in VIDEO_TYPES), None)
    if xml and not video:
        for kind in READABLE_VIDEO:              # an .mkv of the same name must not stop the XML from opening
            candidate = xml.with_name(_stem(xml) + kind)
            if candidate.is_file():
                video = candidate
                break
        else:
            known = next((r for r in recent() if Path(r["xml"]) == xml.resolve()), None)
            if known and known["video"] and Path(known["video"]).suffix.lower() in READABLE_VIDEO:
                video = Path(known["video"])
    elif video and not xml:
        # the original XML is opened, never our own .edited copy of it
        candidate = video.with_suffix(".xml")
        if candidate.is_file():
            xml = candidate
        else:
            known = next((r for r in recent() if r["video"] and Path(r["video"]) == video.resolve()), None)
            if known:
                xml = Path(known["xml"])
    return xml, video
