"""The diagnostic log (Settings, "Enable logging"; off unless ticked).

For a tester to send when something goes wrong. No personal data, and
nothing is gathered until it is turned on.

    diagnostic.log       beside the settings, at most about 1 MB
    diagnostic.old.log   the one before it

Nothing is written while the setting is off, and nothing is ever sent: the
page's "Save a report" hands the user a copy to read and pass on.

What is written is chosen, not copied: action names, numbers, times, exit
codes, the editor's own file names and line numbers. Free text (an error
message, a tool's last lines) goes through clean(), which takes out paths,
film and folder names, the user's and the PC's name, e-mail and IP addresses.
A tool's command line is never written. Logging never stops the editor: any
failure in here is swallowed.
"""
from __future__ import annotations

import ctypes
import itertools
import os
import platform
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import __version__, settings

LIMIT = 1_000_000             # bytes in diagnostic.log before it becomes the old one
TOOLS = {"cm_offline": "--version", "cm_analyze": "--version", "metafier": "--version",
         "dovi_tool": "--version", "dovi_meta": "--version", "ffmpeg": "-version"}
NAMED = {name.lower(): name for name in (*TOOLS, "madMeasureHDR")}
_FILES = r"mov|mxf|mp4|mkv|xml|bin|rpu|dvshot|json|measurements|tiff|jpg|txt|log|avs|exe|part"
_PATH = re.compile(r"(?:(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\|(?<![:\w/])//(?=\w))(?:.*\.(" + _FILES + r")(?!\w)|.*)", re.I)
_FILE = re.compile(r"[^\\/:*?\"<>|\r\n]+\.(" + _FILES + r")(?!\w)", re.I)
_TITLE = re.compile(r"^\s*(title|artist|album|comment|description|synopsis|show|episode_id|handler_name|encoded_by)\s*[:=]", re.I)

_lock = threading.Lock()
_numbers = itertools.count(1)
_known: dict[str, str] = {}   # names to take out -> what is written instead


def on() -> bool:
    return settings.diagnostic()


def file() -> Path:
    return settings.settings_file().with_name("diagnostic.log")


def old_file() -> Path:
    return file().with_name("diagnostic.old.log")


# ---- what must not be in it ---------------------------------------------------
def know(*paths) -> None:
    """The film's files: their names and folders are taken out of everything
    written from now on (kept in memory only)."""
    for path in paths:
        if not path:
            continue
        path = Path(str(path).strip().strip('"'))
        for part in path.parent.parts:
            if len(part) > 2 and not part.endswith(("\\", "/")):
                _known.setdefault(part.lower(), "<folder>")
        for name in (path.stem, settings._stem(path)):
            if len(name) > 1:
                _known[name.lower()] = "<film>"


def _names() -> dict[str, str]:
    own = {os.environ.get("USERNAME", ""): "<user>", Path.home().name: "<user>",
           os.environ.get("COMPUTERNAME", ""): "<pc>", socket.gethostname(): "<pc>"}
    return {**_known, **{name.lower(): mark for name, mark in own.items() if name}}


def _clean_line(line: str) -> str:
    line = _PATH.sub(lambda m: "<path>" + (f".{m.group(1).lower()}" if m.group(1) else ""), line)
    for name, mark in sorted(_names().items(), key=lambda item: -len(item[0])):
        word = re.escape(name)
        # a short name only as a whole word; a long one inside another too (Film_2160)
        line = re.sub(word if len(name) >= 6 else rf"(?<!\w){word}(?!\w)", mark, line, flags=re.I)
    line = _FILE.sub(lambda m: f"<file>.{m.group(1).lower()}", line)
    line = re.sub(r"\S*\\\S*", "<path>", line)
    line = re.sub(r"\S+@\S+", "<email>", line)
    return re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])", "<ip>", line)


def clean(text) -> str:
    """Free text with everything that names a film, a folder or a person taken out."""
    return "\n".join(_clean_line(line) for line in str(text).splitlines() if not _TITLE.match(line))


# ---- writing --------------------------------------------------------------------
def _write(lines: list[str]) -> None:
    now = time.time()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}"
    start = f"{stamp} [{threading.current_thread().name.split(' (')[0]}] "
    text = "".join(("" if line.startswith("  ") else start) + line + "\n" for line in lines)
    with _lock:
        if file().is_file() and file().stat().st_size + len(text) > LIMIT:
            os.replace(file(), old_file())
        with open(file(), "a", encoding="utf-8") as out:
            out.write(text)


def _safely(work):
    """Run only when the log is on, and never let a failure out."""
    def wrapped(*args, **facts):
        try:
            if on():
                return work(*args, **facts)
        except Exception:      # noqa: BLE001  the log must never stop the editor
            return None
    return wrapped


@_safely
def note(what: str, message: str = "", **facts) -> None:
    """One line. what and the names of the facts are written as they are: only
    words from this program. message and any text among the facts are cleaned."""
    shown = " ".join(f"{key}={clean(value) if isinstance(value, str) else value}" for key, value in facts.items())
    first, *rest = clean(message).splitlines() or [""]
    _write([" ".join(part for part in (what, shown, first) if part)] + ["    " + line for line in rest])


@_safely
def trouble(error: BaseException, where: str = "") -> None:
    """An unexpected error: its type, its message (cleaned) and where in the
    editor it happened (file name, line, function; never a path)."""
    lines, seen = [], 0
    while error is not None and seen < 4:
        lines.append(f"{'ERROR ' + where if not seen else '  caused by'} {type(error).__name__}: {' / '.join(clean(error).splitlines())}".strip())
        for frame in traceback.extract_tb(error.__traceback__)[-12:]:
            lines.append(f"    {Path(frame.filename).name}:{frame.lineno} {frame.name}")
        error, seen = error.__cause__ or (None if error.__suppress_context__ else error.__context__), seen + 1
    _write(lines)


def facts(asked: dict, inside: bool = False) -> dict:
    """What a request asked for, as numbers and the program's own words. Any
    other text (a path, a name) is only said to be there."""
    said = []
    for key, value in asked.items():
        if not re.fullmatch(r"[a-z_0-9]{1,20}", str(key)):
            continue
        if isinstance(value, dict):
            value = "{" + facts(value, True).get("asked", "") + "}" if not inside else "{...}"
        elif isinstance(value, (list, tuple)):
            value = f"list({len(value)})"
        elif isinstance(value, str) and not (re.fullmatch(r"-?[\d.]{1,12}", value)
                                             or (key in ("action", "clear", "choice", "kind") and re.fullmatch(r"[a-z_]{1,16}", value))):
            value = "text" if value else "empty"
        said.append(f"{key}:{value}")
    return {"asked": ",".join(said)} if said else {}


class Run:
    """One run of a tool: a line when it starts, one when it ends. Two lines,
    so a tool that never came back shows too."""

    def __init__(self, program):
        self.name = NAMED.get(Path(str(program)).stem.lower(), "tool")
        self.number, self.started = next(_numbers), time.perf_counter()
        note(f"start {self.name} #{self.number}")

    def end(self, code, output="") -> None:
        took = round(time.perf_counter() - self.started, 2)
        if code == 0:
            return note(f"end {self.name} #{self.number}", took=took)
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        tail = [line for line in re.split(r"[\r\n]+", output or "") if line.strip()][-6:]
        note(f"FAILED {self.name} #{self.number}", "\n".join(["", *tail]), took=took, exit=code)


@_safely
def film(editor) -> None:
    """What kind of film is open: numbers only."""
    doc, previewer = editor.doc, editor.previewer
    video = previewer.video if previewer else None
    size = editor._video_size() if previewer else None
    kind = {2: "removable", 3: "fixed", 4: "network"}.get(
        ctypes.windll.kernel32.GetDriveTypeW(str(video.resolve().anchor))) if video else None
    note("film", shots=len(doc.shots), frames=doc.frame_count, rate="/".join(str(n) for n in doc.edit_rate),
         xml=doc.version, targets=",".join(str(t["peak"]) for t in doc.target_displays),
         video=video.suffix.lower().lstrip(".") if video else "none", size="x".join(str(n) for n in size) if size else "?",
         drive=kind or "?", opened_as=editor.xml_path.suffix.lower().lstrip("."))


@_safely
def begin(why: str) -> None:
    """The first lines: which versions of everything. The tools are asked in
    the background, so starting is not slower."""
    file().parent.mkdir(parents=True, exist_ok=True)
    note(f"---- DoVi Shot Editor {__version__}, {why}", windows=platform.platform(), python=platform.python_version(),
         cores=os.cpu_count(), cpu_only=settings.cpu_only())
    threading.Thread(target=_versions, daemon=True, name="versions").start()


@_safely
def _versions() -> None:
    for name, ask in TOOLS.items():
        found = {"ffmpeg": settings.ffmpeg, "dovi_tool": settings.dovi_tool, "dovi_meta": settings.dovi_meta}.get(
            name, lambda name=name: settings.tool(name))()
        if found is None:
            note(f"tool {name}: not found")
            continue
        try:
            reply = subprocess.run([str(found), ask], capture_output=True, text=True, errors="replace", timeout=30,
                                   stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            lines = [line.strip() for line in (reply.stdout + reply.stderr).splitlines()
                     if line.strip() and not line.startswith("Copyright")]
            version = lines[-1] if name == "metafier" else lines[0]
            note(f"tool {name}:", version.split(" Copyright")[0][:80])
        except (OSError, subprocess.SubprocessError, IndexError) as error:
            note(f"tool {name}: no version ({type(error).__name__})")


def watch_threads() -> None:
    """An unexpected error in background work (thumbnails, Analyse's crop) has
    nowhere else to go: the editor runs without a console."""
    before = threading.excepthook

    def hook(args):
        if args.exc_value is not None:
            trouble(args.exc_value, "in background work")
        if sys.stderr is not None:
            before(args)
    threading.excepthook = hook


# ---- the report ---------------------------------------------------------------------
def report() -> str:
    """Both files in one text, oldest first ('' when there is none)."""
    text = ""
    with _lock:
        for part in (old_file(), file()):
            try:
                text += part.read_text(encoding="utf-8")
            except OSError:
                pass
    return text


def size() -> int:
    return sum(part.stat().st_size for part in (old_file(), file()) if part.is_file())


def delete() -> None:
    with _lock:
        for part in (old_file(), file()):
            part.unlink(missing_ok=True)
