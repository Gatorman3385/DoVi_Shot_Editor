"""Paths Dolby's tools can read.

cm_offline, cm_analyze and metafier refuse any path (folder or file name) with
[ or ] in it, which they read as a range of numbered files ("Incorrect filename
range syntax"), or with a letter outside plain ASCII: "Film [2160p]", "Amélie",
a curly apostrophe (tried 2026-12-13, versions 5.6.2 / 5.6.4; ffmpeg, dovi_tool
and dovi_meta read them all). The film keeps its name: while a tool runs it is
given a stand-in, a second way to the same file. Nothing is copied.

    1. a hard link in the work folder        (the film is on the same drive)
    2. a junction there to the film's folder (another drive; the file's own
       name must be plain)
    3. a hard link beside the film for as long as the tool runs, reached
       through a junction if the folder's name is not plain either

A film on a network drive gets none: a junction cannot lead there, and nothing
is written to a share just because a film was opened. The user is told instead.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

LINK = "dvshot_link_"          # beside the film (3); left behind only if the editor is killed
JUNCTION = "film_folder"       # in the work folder (2, 3)


def plain(path) -> bool:
    text = str(path)
    return text.isascii() and "[" not in text and "]" not in text


def temp_root() -> str | None:
    """Where work folders go: None = Windows' own temporary folder, unless its
    path is not plain (it has the user's name in it); then ProgramData."""
    if plain(tempfile.gettempdir()):
        return None
    folder = Path(os.environ.get("PROGRAMDATA") or "C:\\ProgramData") / "dvshot_work"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return str(folder)


def remove_junction(work) -> None:
    """Take the junction away before its work folder is removed: only the
    junction goes, never what it leads to (rmdir refuses a folder with files)."""
    try:
        os.rmdir(Path(work) / JUNCTION)
    except OSError:
        pass


@contextmanager
def readable(file):
    """A small file (an XML) under a plain path: itself, or a copy while in use."""
    if plain(Path(file).absolute()):
        yield Path(file)
        return
    with tempfile.TemporaryDirectory(prefix="dvshot_plain_", dir=temp_root()) as work:
        yield Path(shutil.copy(file, Path(work) / ("file" + Path(file).suffix)))


class StandIn:
    """`with stand_in as path:` gives the video's own path when it is plain,
    else a stand-in. Several runs at once share one; it goes with the last."""

    def __init__(self, video, work, error=OSError):
        self.given = Path(video).absolute()          # as the user wrote it: Z:\film.mov stays that
        self.video, self.work, self.error = self.given.resolve(), Path(work), error
        self.own = plain(self.given)
        self._lock, self._users, self._path, self._link = threading.Lock(), 0, None, None

    def __enter__(self) -> Path:
        if self.own:
            return self.given
        with self._lock:
            if not self._users:
                self._path = self._make()
            self._users += 1
            return self._path

    def __exit__(self, *_) -> None:
        if self.own:
            return
        with self._lock:
            self._users -= 1
            if not self._users:
                self._remove()

    def _make(self) -> Path:
        if str(self.video).startswith("\\\\"):        # a mapped drive resolves to its \\server\share
            raise self.error("Dolby's tools cannot read a file or folder name with [ ], accented or other special letters, "
                             "and this video is on a network drive, where the editor cannot work around it. "
                             "Rename the file or its folder with plain letters, or copy it to a drive in this PC.")
        suffix = self.video.suffix if plain(self.video.suffix) else ".mov"
        self._link = self.work / f"film{suffix}"
        try:
            os.link(self.video, self._link)
            return self._link
        except OSError:                              # another drive, or one without hard links
            self._link = None
        try:
            name = self.video.name
            if not plain(name):
                for old in self.video.parent.glob(LINK + "*"):      # left by an editor that was killed
                    self._unlink(old)
                name = f"{LINK}{os.getpid()}{suffix}"
                self._link = self.video.with_name(name)
                os.link(self.video, self._link)
                if plain(self._link):
                    return self._link
            import _winapi
            remove_junction(self.work)
            _winapi.CreateJunction(str(self.video.parent), str(self.work / JUNCTION))
            return self.work / JUNCTION / name
        except OSError as error:
            self._remove()
            raise self.error("Dolby's tools cannot read a file or folder name with [ ], accented or other special letters, "
                             f"and a stand-in could not be made here ({error.strerror or type(error).__name__}). "
                             "Rename the file or its folder with plain letters.") from error

    def _unlink(self, link: Path) -> None:
        """Remove one of our names for the video: only if it is that same file
        and the file keeps another name, so the film itself can never go."""
        try:
            if link != self.video and link.samefile(self.video) and link.stat().st_nlink > 1:
                link.unlink()
        except OSError:
            pass

    def _remove(self) -> None:
        remove_junction(self.work)
        if self._link is not None:
            self._unlink(self._link)
        self._path = self._link = None
