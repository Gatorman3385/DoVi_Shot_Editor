"""Start the editor without typing anything.

"Editor.bat" runs this with the files that were dropped on
it (a ProRes, a Dolby Vision XML, or both, in any order; none at all opens
the editor on its Open screen):

    pythonw -m dvshot.launch [files...]

If the editor is already running, the files are handed to it and its page is
brought up (when the open film has unsaved changes, a Yes/No box asks first);
otherwise the editor is started here, with no console window. It runs until
the page's Quit button is pressed, or, when the .bat sets DVSHOT_QUIT_MINUTES,
until no tab has been open that long (unsaved edits keep it running unless
Settings' auto-save is on).

It listens on DVSHOT_PORT (the .bat sets it; 8765 if not). When another
program has that port it tries the next 19, then any free one, and writes the
port it got to settings.port_file(), where the next start looks first.

Problems are shown in a message box, because there is no console to print to,
and written to %LOCALAPPDATA%/dvshot/launch.log when the .bat's
DVSHOT_STARTUP_LOG is 1 (0, off, unless the user changes it).
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from . import diag, settings

PORT = int(os.environ.get("DVSHOT_PORT") or 8765)         # the .bat sets it; a taken port moves on
TRIES = 20                                                  # PORT, PORT + 1, ... then any free one
BROWSER = not os.environ.get("DVSHOT_NO_BROWSER")          # the tests set this


def quit_minutes() -> float:
    """DVSHOT_QUIT_MINUTES from the .bat: quit by itself after this many
    minutes with no tab open (0 or unset = never)."""
    try:
        return max(float(os.environ.get("DVSHOT_QUIT_MINUTES") or 0), 0.0)
    except ValueError:
        return 0.0


def running_port() -> int | None:
    """The port our editor answers on: the one it wrote when it started (it
    may have had to move off PORT), else PORT. None if none is running."""
    try:
        saved = int(settings.port_file().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        saved = None
    for port in dict.fromkeys(p for p in (saved, PORT) if p):
        if running(port):
            return port
    return None


def running(port: int) -> bool:
    """Is our editor already answering on this port?"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/app", timeout=2) as reply:
            return json.loads(reply.read()).get("app") == "dvshot"
    except (OSError, ValueError):
        return False


def hand_over(port: int, xml, video) -> None:
    """Ask the running editor to open these files. Raises ValueError with its
    answer when it refuses (for example a file it cannot read)."""
    body = json.dumps({"xml": str(xml) if xml else "", "video": str(video) if video else ""}).encode("utf-8")
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/open", data=body, headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=120).close()
    except urllib.error.HTTPError as error:
        with error:
            raise ValueError(json.loads(error.read()).get("error", "the editor refused the file"))


def unsaved(port: int) -> bool:
    """Has the film open in the running editor got unsaved changes?"""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/app", timeout=10) as reply:
        return bool(json.loads(reply.read()).get("unsaved"))


def ask(question: str) -> bool:
    """A Yes/No box. With no browser (the tests) there is no one to ask: No."""
    if not BROWSER:
        settings.log(question + " (no one to ask: kept)")
        return False
    return ctypes.windll.user32.MessageBoxW(None, question, "DoVi Shot Editor", 0x4 | 0x30) == 6   # Yes/No, warning; 6 = Yes


def tell(message: str) -> None:
    settings.log(message)
    if BROWSER:
        ctypes.windll.user32.MessageBoxW(None, message, "DoVi Shot Editor", 0x10)


def main(files: list[str]) -> int:
    xml, video = settings.pair(files)
    try:
        if files and xml is None:
            raise ValueError("No Dolby Vision XML was found for that video. Drop its XML as well; "
                             "analysing a video from scratch is not built yet.")
        for file in (xml, video):
            if file is not None and not file.is_file():
                raise ValueError(f"File not found: {file}")
        problem = settings.video_problem(video) if video else None
        if problem:
            raise ValueError(problem)
        port = running_port()
        if port:
            if xml and (not unsaved(port) or ask("The open film has unsaved changes. "
                                                     "Open the new film and lose them?")):
                hand_over(port, xml, video)
            if BROWSER:
                settings.open_page(f"http://127.0.0.1:{port}/")     # Settings' browser, else the default
            return 0
        from .server import serve              # imported late: starting is quicker when only handing over
        try:
            serve(xml, video, [PORT + k for k in range(TRIES)] + [0], BROWSER, quit_minutes())
        except OSError as error:
            raise ValueError(f"The editor could not start: {error}") from error
        return 0
    except Exception as error:                 # anything at all must reach the user: there is no console
        diag.trouble(error, "while starting")
        tell(str(error) if isinstance(error, ValueError) else "".join(traceback.format_exception_only(error)).strip())
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
