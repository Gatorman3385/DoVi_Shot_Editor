"""The editor's local page.

    python -m dvshot.server                              (starts on the Open screen)
    python -m dvshot.server film.xml                     (shot list and graph)
    python -m dvshot.server film.xml --video film.mov    (plus the picture)
    python -m dvshot.server film.xml --port 8765 --no-browser

--video is the PQ ProRes the metadata belongs to. Without it everything works
except the picture.

Edits live in memory until "Save XML" writes them to a NEW file next to the
source (film.xml -> film.edited.xml). The source file is never written (a new
film from madVR cuts is the one file made beside a video: newfilm.py).

It listens on 127.0.0.1 only, so nothing outside this PC can reach it.
Standard library only.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from xml.etree import ElementTree as ET

from .dvxml import COLOURS, NS_402, TRIM_NAMES, DvXml, DvXmlError, Shot
from .analyse import (PIECE_FRAMES, TUNINGS, command as analyse_command, crop as crop_piece,
                      even_bars, letterbox,
                      crop_command, find_cm_analyze, run as run_analysis, video_colour_note, video_size)
from .convert import l2_from_l8
from .film import film_data, shot_data
from . import __version__, cache, cropped, diag, newfilm, plainpath, project, rpu, settings
from .newfilm import NEW_FILM_NOTE, NewFilmError
from .project import ProjectError
from .preview import NO_WINDOW, PreviewError, Previewer, hdr_png_options, usable_cores
from .settings import SettingsError

STATIC = Path(__file__).resolve().parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".ico": "image/x-icon"}


KEEP_UNDO = 100
NO_TRIM = {**{name: 0.0 for name in TRIM_NAMES}, "saturation": [0.0] * 6, "hue": [0.0] * 6}   # Shot.trims() of an untrimmed target


class BadRequest(Exception):
    """The page asked for something that cannot be done; the text is shown to the user."""


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise BadRequest(f"{name} must be a number")
    if not -1 <= value <= 1:
        raise BadRequest(f"{name} must be between -1 and 1 (got {value})")
    return float(value)


THUMB_KEY = "opened"


def thumb_signature(shot: Shot) -> str:
    """What a shot's thumbnail depends on besides its first frame and the
    target: nothing. Thumbnails are made from the XML as opened (ThumbMaker),
    so trims, Analyse and blanking never make them again; only a new first
    frame (a cut) does: they are there to find shots by. The cache folder is
    one per video."""
    return THUMB_KEY


class RunCount:
    """How many thumbnail runs go at once, found on this machine by measuring
    instead of from its hardware: start with one, add one while that makes
    thumbnails at least 10% faster, go back one and stay when it does not.
    Never more than MOST, nor more than half the CPU threads this process may
    use. Speed is measured over at least SECONDS of the whole-film fill and
    2 x (runs) finished runs, counting only runs started at this setting; a
    wait (a big picture, Analyse, nothing to do) restarts the measurement.
    Measured on a whole film (3148 shots): 1 run 9.5/s, 3 runs 25/s."""
    MOST, BETTER, SECONDS = 4, 1.10, 15.0

    def __init__(self, cores: int, note=lambda message: None):
        self.cap = max(1, min(self.MOST, cores // 2))
        self.now, self.rates, self.settled = 1, {}, self.cap == 1
        self.note = note
        self.guard = threading.RLock()
        self.restart()

    def restart(self) -> None:
        with self.guard:
            self.since, self.finished, self.thumbs = None, 0, 0

    def started(self) -> float:
        """A run of the whole-film fill starts; returns its start time."""
        with self.guard:
            now = time.perf_counter()
            if self.since is None:
                self.since = now
            return now

    def done(self, thumbs: int, started: float) -> None:
        """A run of the whole-film fill that started at `started` finished
        with this many thumbnails."""
        with self.guard:
            self._done(thumbs, started)

    def _done(self, thumbs: int, started: float) -> None:
        if self.settled or self.since is None or started < self.since:
            return                                   # started before this measurement
        self.finished += 1
        self.thumbs += thumbs
        seconds = time.perf_counter() - self.since
        if self.finished < 2 * self.now or seconds < self.SECONDS:
            return
        rate = self.thumbs / max(seconds, 1e-6)
        measured = self.now
        self.rates[self.now] = rate
        before = self.rates.get(self.now - 1)
        if before is not None and rate < before * self.BETTER:
            self.now, self.settled = self.now - 1, True
        elif self.now < self.cap:
            self.now += 1
        else:
            self.settled = True
        self.note(f"thumbnails: {rate:.1f}/s with {measured} run(s) at once; now {self.now}"
                  + (" (settled)" if self.settled else ""))
        self.restart()


class ThumbMaker(threading.Thread):
    """Makes the shot strip's thumbnails in the background, many per render
    run, and several runs at once (RunCount says how many; one while Analyse
    runs). Shots the page is asking for come first (with their neighbours);
    with fill_all the rest of the film follows, pausing while a big picture
    is being made."""
    ASKED, FILL = 16, 96          # thumbnails per run (each run first reads the whole XML: ~1 s for 3148 shots)

    def __init__(self, editor, fill_all: bool):
        super().__init__(daemon=True, name="thumbnails")
        self.editor, self.fill_all = editor, fill_all
        self.previewer = editor.previewer
        self.target = min(editor.doc.target_displays, key=lambda t: t["peak"])["id"]
        self.asked: list[int] = []            # shot indexes the page wants, newest last
        self.failed: dict[int, str] = {}
        self.making: set[int] = set()         # in the runs that are going on now
        self.running = 0                      # runs going on now
        self.count = RunCount(usable_cores(), settings.log)
        self.guard = threading.Lock()
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.position = 0                     # how far the whole-film fill has got
        self.filled = not fill_all

    def _mark(self, index: int, shots: list | None = None) -> tuple[int, str]:
        """(first frame, signature) of a shot; call with the editor's lock held.
        Pass `shots` (doc.shots, built once) when marking many: doc.shots
        builds the whole list each time."""
        shot = (shots if shots is not None else self.editor.doc.shots)[index]
        return shot.start, thumb_signature(shot)

    def get(self, index: int) -> bytes | None:
        """The thumbnail, or None after noting that the page wants it."""
        with self.editor.lock:
            frame, signature = self._mark(index)
        data = self.previewer.thumb_cached(signature, frame, self.target)
        if data is None:
            with self.guard:
                if index in self.failed:
                    raise PreviewError(self.failed.pop(index))
                if index not in self.making:      # already on its way otherwise
                    if index in self.asked:
                        self.asked.remove(index)
                    self.asked.append(index)
            self.wake.set()
        return data

    def progress(self) -> dict:
        with self.editor.lock:
            shots = self.editor.doc.shots
            marks = [self._mark(i, shots) for i in range(len(shots))]
        ready = sum(1 for frame, signature in marks if (signature, frame, self.target) in self.previewer._thumbs)
        return {"ready": ready, "total": len(marks), "filling": not self.filled or self.running > 0}

    def clear(self) -> dict:
        """Throw this video's thumbnails away and start making them again."""
        with self.guard:
            self.asked, self.failed = [], {}
        removed = self.previewer.clear_thumbs()
        self.restart()
        return {"removed": removed, **self.progress()}

    def reorder(self) -> None:
        """The shots changed (a cut, an undo): forget which were asked for by
        number and go through the film again. Thumbnails already made are kept."""
        with self.guard:
            self.asked, self.failed = [], {}
        self.restart()

    def restart(self) -> None:
        """Go through the whole film again (after a clear or a new cache folder)."""
        self.position, self.filled = 0, not self.fill_all
        self.wake.set()

    def _batch(self) -> tuple[list[int], str, list[tuple[int, str]]]:
        """The next shots to make: around the newest one asked for, else the
        next ones of the whole film."""
        with self.guard:
            centre = self.asked.pop() if self.asked else None
        with self.editor.lock:
            shots = self.editor.doc.shots
            count = len(shots)
            if centre is not None:
                # centre, then its neighbours right and left: what a strip shows
                order = [centre] + [i for step in range(1, 40) for i in (centre + step, centre - step) if 0 <= i < count]
                limit = self.ASKED
            else:
                order, limit = range(self.position, count), self.FILL
            picked, items = [], []
            for index in order:
                if centre is None:
                    self.position = index + 1
                frame, signature = self._mark(index, shots)
                if index in self.making:
                    continue                           # in a run that is going on
                if self.previewer.thumb_cached(signature, frame, self.target) is None:
                    picked.append(index)
                    items.append((frame, signature))
                    if len(picked) == limit:
                        break
                elif index == centre:
                    break                              # it was made meanwhile: nothing to do
            if centre is None and not picked:
                self.filled = True
            # the film as opened: an edit or Analyse never shows in a thumbnail
            text = self.editor._picture_text(self.editor._original_text) if picked else ""
        with self.guard:
            self.asked = [i for i in self.asked if i not in picked]
            self.making |= set(picked)
        return picked, text, items

    def allowed(self) -> int:
        return 1 if getattr(self.editor, "analysis", {}).get("running") else self.count.now

    def run(self) -> None:
        while not self.stopping.is_set():
            busy = self.running >= self.allowed()
            idle = not self.asked and (self.filled or self.previewer.stills_waiting)
            if busy or idle:
                if idle or self.allowed() < self.count.now:
                    self.count.restart()               # a wait is not the machine's speed
                self.wake.wait(0.1 if self.running or self.previewer.stills_waiting else 1.0)
                self.wake.clear()
                continue
            filling = not self.asked
            picked, text, items = self._batch()
            if not picked:
                continue
            with self.guard:
                self.running += 1
            started = self.count.started() if filling else None
            threading.Thread(target=self._make, args=(picked, text, items, started),
                             daemon=True, name="thumbnail run").start()

    def _make(self, picked: list[int], text: str, items: list[tuple[int, str]], started: float | None) -> None:
        try:
            made = self.previewer.render_thumbs(text, items, self.target)
            if started is not None:
                self.count.done(made, started)
        except (PreviewError, OSError) as error:
            with self.guard:
                self.failed.update({index: str(error) for index in picked})
            self.filled = True                         # do not keep hammering a broken tool
            time.sleep(1.0)
        finally:
            with self.guard:
                self.making -= set(picked)
                self.running -= 1
            self.wake.set()

    def close(self) -> None:
        self.stopping.set()
        self.wake.set()
        if self.is_alive():
            self.join(30)
        deadline = time.time() + 60
        while self.running and time.time() < deadline:   # runs going on finish first
            time.sleep(0.1)


class Editor:
    """The film being edited: the live metadata, the untouched original to
    compare against and reset to, and the lock that keeps edits in order."""

    def __init__(self, xml_path, video=None, fill_thumbs: bool = False, project_data=None, project_file=None):
        """project_data / project_file: a saved project (project.read) and its
        path; the film then comes from it, not from the XML at xml_path (the
        source it was first opened from, kept for Export)."""
        self.xml_path = Path(xml_path)
        diag.know(xml_path, video, project_file)
        if project_data:
            bom = bool(project_data.get("bom"))
            self.doc = DvXml.from_text(project_data["current"], bom)
            self.original = DvXml.from_text(project_data["original"], bom)
            for doc in (self.doc, self.original):
                doc.converted_from = project_data.get("converted_from")
        else:
            self.doc = DvXml.load(self.xml_path)
            self.original = copy.deepcopy(self.doc)
        # Save Project writes here (<name>.dvshot beside the source)
        self.project_path = Path(project_file) if project_file else project.path_for(self.xml_path)
        self.project_saved = project_file is not None
        # Every film gets the 600 and 1000-nit targets beside its 100-nit one,
        # so Analyse writes L2 for all three. They count as
        # the film's own, not as an edit. MaxCLL / MaxFALL are set at Save from
        # the RPU's own L1, as DoVi_Scripts does (rpu.l1_light).
        added = self.doc.ensure_targets()
        self.original.ensure_targets()
        # The original never changes after this: its text is made once, not on
        # every state() (half of each reply's time on
        # a film of 3148 shots).
        self._original_text = self.original.to_text()
        self.previewer = Previewer(video, self.doc.edit_rate) if video else None
        self.target_ids = {target["id"] for target in self.doc.target_displays}
        self.lock = threading.RLock()
        self.saved_text = self.doc.to_text()      # what is on disk (source or last save)
        self.saved_to = None
        # What each shot is compared with and reset to: its element in the
        # source file, or (after a new cut / a new analysis) a later one.
        self.base = {shot.uid: shot.element for shot in self.original.shots}
        self.source_ids_ok = "" not in self.base and len(self.base) == len(self.original.shots)
        self.needs: set[str] = set()              # IDs of shots whose analysis is a stand-in
        # Shots whose numbers are still stand-ins from where the film came from
        # (a converted CM v2.9 film, or a new film whose cuts madVR found), before
        # Analyse: their trims are locked, as the picture under them is not yet
        # the v4.0 one. Analyse takes a shot off this list.
        self.stand_ins: set[str] = set()
        if self.doc.converted_from:               # every shot's analysis is a stand-in
            self.needs = {shot.uid for shot in self.doc.shots}
            self.stand_ins = set(self.needs)
        # Blanking set here, as Resolve does: shot ID -> bars [left, right, top,
        # bottom] in pixels of the video, uneven allowed. The XML can only hold
        # the picture's shape (Level 5), so the edges themselves live here and
        # are written beside the saved XML.
        self.edges: dict[str, list[float]] = {}
        self.saved_edges: dict[str, list[float]] = {}
        # The crop each shot's analysis was measured on, when it is not the one
        # its source shape gives (after Analyse with other blanking), and the
        # shots that wait for Analyse only because their blanking differs from
        # that: putting the blanking back takes them off the list again.
        self.measured: dict[str, tuple] = {}
        self.blank_only: set[str] = set()
        # The tuning each shot was last analysed with here (the XML does not say).
        self.tuned: dict[str, int] = {}
        self.history: list[tuple] = []            # earlier states, for Undo
        self.future: list[tuple] = []             # undone states, for Redo
        self.last_key = None
        self.analysis = {"running": False, "done": 0, "total": 0}
        self.open_note = ""                       # what Open read back from beside the XML
        # With no video the frame size is not known (the XML holds only shapes):
        # the user picks it in the Blanking window, or a Save kept it beside the
        # XML. [width, height] or None. A video, when there is one, decides.
        self.chosen_size = None
        # A video that was cropped before it was opened (cropped.py): {"full",
        # "removed", "choice", ...}, else None. What was last saved of it, too.
        self.cropped = self._find_crop(project_data)
        self._fit_canvas()
        self._original_text, self.saved_text = self.original.to_text(), self.doc.to_text()
        self.saved_crop = self._crop_kept()
        if project_data:
            self._from_project(project_data)
        else:
            self._read_back()
        notes = [note for note in (self.open_note, self.doc.load_note) if note]
        if added:
            peaks = " and ".join(f"{round(t['peak'])}" for t in self.doc.target_displays if t["id"] in added)
            missing = sum(1 for shot in self.doc.shots if shot.uid not in self.needs and not set(added) <= set(shot.targets))
            notes.append(f"The {peaks}-nit targets were added." + (
                f" {missing} shot{'s' if missing != 1 else ''} not waiting for Analyse have no L2 for them yet;"
                " Analyse writes it." if missing else ""))
        self.open_note = " ".join(notes)
        self.thumbs = ThumbMaker(self, fill_thumbs) if self.previewer else None
        if self.thumbs:
            self.thumbs.start()

    # -- a video cropped before it was opened ---------------------------------
    def _find_crop(self, project_data) -> dict | None:
        """Was this video cropped out of a standard frame? Then: the frame, the
        bars that were taken off, and whether an export is for that frame
        ("full") or for the cropped picture ("video"). The choice kept by Save
        Project or Export is used again; else the page asks for it, and until
        it is answered the full frame counts. An RPU with no bars at all
        describes the cropped picture itself, so there "video" comes first."""
        size = self._video_size() if self.previewer else None
        full = cropped.full_frame(size) if size else None
        if full is None:
            return None
        kept, side = project_data, {}
        if project_data is None:
            try:
                side = json.loads(rpu.sidecar(self.xml_path).read_text(encoding="utf-8"))
                if not isinstance(side, dict) or side.get("xml_sha1") != rpu.digest(self.xml_path):
                    side = {}
            except (OSError, ValueError):
                side = {}
            kept = side
        known = self._crop_in(kept)
        if known and kept.get("video_size") == list(size) and known["full"] == list(full):
            return {**known, "known": True, "ask": False}
        from_rpu = bool(side.get("from_rpu"))
        bars = side.get("bars")
        bars = bars if isinstance(bars, list) and len(bars) == 4 else letterbox(*full, self.doc.image_aspect)
        removed, exact = cropped.removed_bars(size, full, bars)
        choice = "video" if from_rpu and side.get("video_size") == list(size) else "full"
        # "own": the exact bars, in the full frame, of shots the crop cut into
        # (shot ID -> bars, from _read_back): the video cannot show them.
        return {"full": list(full), "removed": list(removed), "choice": choice, "known": exact, "ask": True, "own": {}}

    @staticmethod
    def _crop_in(data) -> dict | None:
        """The crop kept in a project or a .blanking.json, if it is sound."""
        kept = data.get("cropped") if isinstance(data, dict) else None
        size = data.get("video_size") if kept else None

        def whole(values, count):
            return (isinstance(values, list) and len(values) == count
                    and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values))
        if not isinstance(kept, dict) or kept.get("choice") not in ("full", "video") or not whole(size, 2) \
                or not whole(kept.get("full"), 2) or not whole(kept.get("removed"), 4):
            return None
        left, right, top, bottom = kept["removed"]
        if [size[0] + left + right, size[1] + top + bottom] != kept["full"]:
            return None
        own = kept.get("own") if isinstance(kept.get("own"), dict) else {}
        return {**{key: kept[key] for key in ("full", "removed", "choice")},
                "own": {uid: bars for uid, bars in own.items() if whole(bars, 4)}}

    def _crop_kept(self) -> dict | None:
        return {key: copy.deepcopy(self.cropped[key]) for key in ("full", "removed", "choice", "own")} if self.cropped else None

    def _fit_canvas(self) -> None:
        """The XML's frame shape follows the choice: the full frame's, or the
        cropped video's. Also in the untouched copy, so it is no edit."""
        if not self.cropped:
            return
        size = self._video_size()
        width, height = self.cropped["full"] if self.cropped["choice"] == "full" else size
        canvas = round(width / height, 6)
        for doc in (self.doc, self.original):
            if not cropped.same_shape((width, height), doc.canvas_aspect):
                doc.set_canvas_aspect(canvas)
            # An XML that gives the whole frame as the picture, on every shot,
            # was made without the bars: the picture is what the video shows.
            if (cropped.outside(size, self.cropped["full"], self.cropped["removed"], doc.image_aspect)
                    and not any(shot.aspect for shot in doc.shots)):
                doc.set_image_aspect(round(size[0] / size[1], 6))
        for element in self.base.values():
            shot = Shot(element, NS_402)
            if shot.aspect:
                shot.set_canvas(self.doc.canvas_aspect)

    def _outside(self, aspect: float) -> bool:
        return bool(self.cropped) and cropped.outside(self._video_size(), self.cropped["full"], self.cropped["removed"], aspect)

    def _crop_state(self) -> dict | None:
        """For the page: the crop, the choice and whether to ask."""
        if not self.cropped:
            return None
        cut = [n for n, shot in enumerate(self.doc.shots, 1)
               if shot.uid not in self.edges and self._outside(self.doc.shot_aspect(shot))]
        state = {key: value for key, value in self.cropped.items() if key != "own"}
        return {**state, "video": list(self._video_size()), "cut": len(cut), "first_cut": cut[0] if cut else None}

    def crop_choice(self, body: dict) -> dict:
        """{"choice": "full", "removed": [left, right, top, bottom]}: exports
        are for the full frame, with these bars put back. {"choice": "video"}:
        for the cropped picture as it is."""
        with self.lock:
            if not self.cropped:
                raise BadRequest("This video was not cropped out of a larger frame.")
            choice, removed = body.get("choice"), body.get("removed", self.cropped["removed"])
            if choice not in ("full", "video"):
                raise BadRequest('choice must be "full" or "video"')
            size, full = self._video_size(), self.cropped["full"]
            if not (isinstance(removed, list) and len(removed) == 4
                    and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in removed)):
                raise BadRequest("The bars must be whole numbers of pixels.")
            left, right, top, bottom = removed
            if left + right != full[0] - size[0] or top + bottom != full[1] - size[1]:
                raise BadRequest(f"Top and bottom must add up to {full[1] - size[1]}, left and right to {full[0] - size[0]}: "
                                 f"that is what is missing from {full[0]} x {full[1]}.")
            known = self.cropped["known"] or removed != self.cropped["removed"]
            self.cropped.update(choice=choice, removed=list(removed), known=known, ask=False)
            self._fit_canvas()
            self._original_text = self.original.to_text()
            return self.film()

    def _own_back(self, data: dict) -> None:
        """Kept with the cropped video, opened with the whole one: the shots
        the crop had cut into have their exact bars again."""
        then = self._crop_in(data)
        if then and not self.cropped and then["full"] == list(self._video_size() or []):
            for uid, bars in then["own"].items():
                self.edges.setdefault(uid, list(bars))

    def _moved(self, data: dict):
        """Bars kept with another frame size, as bars of this video: a function
        from bars to bars, or None when the two do not belong together. The
        full frame is common to a film and its cropped copy."""
        size, was = self._video_size(), data.get("video_size")
        if not size or not isinstance(was, list):
            return None
        if was == list(size):
            return lambda bars: list(bars)
        then, now = self._crop_in(data), self._crop_kept()
        if (then["full"] if then else was) != (now["full"] if now else list(size)):
            return None
        add, take = (then["removed"] if then else [0] * 4), (now["removed"] if now else [0] * 4)
        return lambda bars: [max(bar + a - b, 0) for bar, a, b in zip(bars, add, take)]

    def _picture_text(self, text: str | None = None) -> str:
        """The metadata for the pictures cm_offline makes: `text`, else the
        current film. For a cropped video
        its frame is the video itself, whatever the export is for: with the
        full frame's shape thumbnails came out stretched."""
        if text is None:
            text = self.doc.to_text()
        if not self.cropped:
            return text
        size = self._video_size()
        doc, canvas = DvXml.from_text(text), round(size[0] / size[1], 6)
        for shot in doc.shots:
            if shot.aspect and shot.uid not in self.edges and self._outside(shot.aspect):
                shot.set_aspect(canvas, canvas)
        doc.set_canvas_aspect(canvas)
        if self._outside(doc.image_aspect):
            doc.set_image_aspect(canvas)
        return doc.to_text()

    def _read_back(self) -> None:
        """Read <xml>.blanking.json, written by Save (or when an RPU was
        opened): each shot's exact blanking edges, and after a Save also which
        shots wait for Analyse, which still have stand-in numbers, the crop each
        was measured on and its tuning. Used only with the very XML it was
        written with, and only for shots with the same ID, start and length."""
        side = rpu.sidecar(self.xml_path)
        if not side.is_file():
            return
        try:
            data = json.loads(side.read_text(encoding="utf-8"))
            entries = [e for e in data["shots"] if isinstance(e, dict)]
        except (OSError, ValueError, KeyError, TypeError):
            self.open_note = f"{side.name} could not be read; its blanking was not used."
            return
        if data.get("xml_sha1") and data["xml_sha1"] != rpu.digest(self.xml_path):
            self.open_note = f"{side.name} was written with another version of this XML; it was not used."
            return
        if data.get("saved"):                     # written by Save: its Analyse lists are the whole truth
            self.needs, self.stand_ins = set(), set()
        kept = data.get("video_size")
        if (self.previewer is None and isinstance(kept, list) and len(kept) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in kept)):
            self.chosen_size = list(kept)         # saved with no video: the size the edges were set in
        size, moved = self._video_size(), self._moved(data)
        was = data.get("video_size")
        shots = {shot.uid: shot for shot in self.doc.shots}
        edges = unused = 0
        for entry in entries:
            shot = shots.get(entry.get("uid"))
            if shot is None or shot.start != entry.get("start") or shot.duration != entry.get("duration"):
                continue
            uid = shot.uid
            if all(isinstance(entry.get(k), (int, float)) for k in ("top", "bottom", "left", "right")):
                if moved is None:
                    unused += 1
                elif self._outside(self.doc.shot_aspect(shot)):     # the crop cut into it: kept for the export
                    if was == self.cropped["full"]:
                        self.cropped["own"][uid] = [entry["left"], was[0] - entry["right"], entry["top"], was[1] - entry["bottom"]]
                else:
                    self.edges[uid] = moved([entry["left"], was[0] - entry["right"], entry["top"], was[1] - entry["bottom"]])
                    edges += 1
            if size and isinstance(entry.get("measured"), list) and len(entry["measured"]) == 4:
                self.measured[uid] = tuple(moved(entry["measured"]) if moved else entry["measured"])
            for key, kept in (("waiting", self.needs), ("blank_only", self.blank_only), ("stand_in", self.stand_ins)):
                if entry.get(key) is True:
                    kept.add(uid)
            if entry.get("tuning") in range(len(TUNINGS)) and not isinstance(entry.get("tuning"), bool):
                self.tuned[uid] = entry["tuning"]
        self._own_back(data)
        self.saved_edges, self.saved_crop = {uid: list(bars) for uid, bars in self.edges.items()}, self._crop_kept()
        notes = [data["summary"]] if isinstance(data.get("summary"), str) else []
        if edges:
            notes.append(f"The blanking of {edges} shot{'s' if edges != 1 else ''} was read back from {side.name}.")
        if unused:
            notes.append(f"The blanking of {unused} shot{'s' if unused != 1 else ''} in {side.name} was not used: "
                         "it needs the video it was set on.")
        self.open_note = " ".join(notes)

    def _from_project(self, data: dict) -> None:
        """The film's state as Save Project kept it (save_project)."""
        def ids(key):
            return {uid for uid in data.get(key) or [] if isinstance(uid, str)}

        def numbers(value, count):
            return (isinstance(value, list) and len(value) == count
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))
        try:
            for uid, text in (data.get("base") or {}).items():
                element = ET.fromstring(text)
                element.tail = text[text.rindex(">") + 1:] or None    # the line break after it, as in the XML
                self.base[uid] = element
        except (ET.ParseError, TypeError, AttributeError, ValueError) as error:
            raise ProjectError(f"{self.project_path.name} is damaged: a shot could not be read ({error}).") from error
        self.edges = {uid: list(bars) for uid, bars in (data.get("edges") or {}).items() if numbers(bars, 4)}
        self.saved_edges = {uid: list(bars) for uid, bars in self.edges.items()}
        self.needs, self.stand_ins, self.blank_only = ids("needs"), ids("stand_ins"), ids("blank_only")
        self.measured = {uid: tuple(crop) for uid, crop in (data.get("measured") or {}).items() if numbers(crop, 4)}
        self.tuned = {uid: tuning for uid, tuning in (data.get("tuned") or {}).items()
                      if not isinstance(tuning, bool) and tuning in range(len(TUNINGS))}
        moved = self._moved(data) if data.get("video_size") else None
        if moved:                                          # opened with the film's other video (cropped / not)
            self.edges = {uid: moved(bars) for uid, bars in self.edges.items()}
            self._own_back(data)
            self.saved_edges = {uid: list(bars) for uid, bars in self.edges.items()}
            self.measured = {uid: tuple(moved(crop)) for uid, crop in self.measured.items()}
        size = data.get("chosen_size")
        if self.previewer is None and numbers(size, 2) and all(isinstance(v, int) and v > 0 for v in size):
            self.chosen_size = list(size)
        if isinstance(data.get("saved_to"), str):
            self.saved_to = Path(data["saved_to"])
        waiting = len(self.needs)
        self.open_note = f"Project {self.project_path.name} opened." + (
            f" {waiting} shot{'s' if waiting != 1 else ''} wait{'s' if waiting == 1 else ''} for Analyse." if waiting else "")

    def save_project(self) -> dict:
        """Save Project: the film as it is, in <name>.dvshot beside the source.
        No XML, no RPU, no checks (that is Export, save()). Undo history is not
        kept."""
        with self.lock:
            path = self.project_path
            if str(path.resolve()).startswith("\\\\"):
                raise BadRequest("The project would go on a network share. This editor does not write to network "
                                 "shares; copy the film to a local folder and open it from there.")
            first = {shot.uid: shot.element for shot in self.original.shots}
            base = {}
            for uid, element in self.base.items():         # only the shots whose compare-and-reset copy changed
                kept = first.get(uid)
                if kept is element:
                    continue
                text = ET.tostring(element, encoding="unicode")
                if kept is None or ET.tostring(kept, encoding="unicode") != text:
                    base[uid] = text
            current = self.doc.to_text()
            project.write(path, {
                "note": "Written by the DoVi Shot Editor's Save Project: the film as it is being edited. "
                        "Open it from the editor's Open screen; Export writes the XML and RPU.",
                "source": str(self.xml_path.resolve()),
                "video": str(self.previewer.video.resolve()) if self.previewer else None,
                "converted_from": self.doc.converted_from, "bom": bool(getattr(self.doc, "_bom", False)),
                "current": current, "original": self._original_text, "base": base,
                "edges": self.edges, "needs": sorted(self.needs), "stand_ins": sorted(self.stand_ins),
                "blank_only": sorted(self.blank_only), "measured": {uid: list(c) for uid, c in self.measured.items()},
                "tuned": self.tuned, "chosen_size": self.chosen_size,
                "video_size": self._video_size() if self.previewer else None, "cropped": self._crop_kept(),
                "saved_to": str(self.saved_to) if self.saved_to else None})
            self.saved_text = current
            self.saved_edges = {uid: list(bars) for uid, bars in self.edges.items()}
            self.project_saved, self.saved_crop = True, self._crop_kept()
            settings.add_recent(path, self.previewer.video if self.previewer else None)
            return {"path": str(path), **self.state()}

    def close(self) -> None:
        if self.thumbs:
            self.thumbs.close()
        if self.previewer:
            self.previewer.close()

    # -- reading ------------------------------------------------------------
    def film(self) -> dict:
        with self.lock:
            base = {uid: Shot(element, NS_402) for uid, element in self.base.items()}
            data = film_data(self.doc, self.xml_path.name, self.original, base, self.needs)
            data["video"] = self.previewer.video.name if self.previewer else None
            data["video_size"] = self._video_size()
            data["colour_note"] = self._colour_note()
            data["size_chosen"] = self.previewer is None and self.chosen_size is not None
            data["cropped"] = self._crop_state()
            for shot, info in zip(self.doc.shots, data["shots"]):
                self._add_bars(shot, info)
            data["tunings"] = TUNINGS
            data["lock_note"] = self._lock_note()
            data["open_note"] = self.open_note
            data.update(self.state())
            return data

    def state(self) -> dict:
        text = self.doc.to_text()
        return {"unsaved": text != self.saved_text or self.edges != self.saved_edges or self._crop_kept() != self.saved_crop,
                "edited": text != self._original_text or bool(self.edges),
                "saved_to": str(self.saved_to) if self.saved_to else None,
                "project": str(self.project_path) if self.project_saved else None,
                "undo": len(self.history), "redo": len(self.future), "needs_analysis": len(self.needs)}

    def _video_size(self):
        """(width, height) of the video, read once. Without a video: the frame
        size the user chose (frame_size), else None."""
        if getattr(self, "_size", None) is not None:
            return self._size
        if self.previewer is None:
            return self.chosen_size
        if getattr(self, "_size", None) is None:
            try:
                self._size = list(video_size(self.previewer.ffmpeg, self.previewer.video))
            except PreviewError:
                return None
        return self._size

    def _colour_note(self):
        """The warning when the video is not tagged BT.2020 PQ (read once), else None."""
        if self.previewer is None:
            return None
        if not hasattr(self, "_colour"):
            try:
                self._colour = video_colour_note(self.previewer.ffmpeg, self.previewer.video)
            except OSError:
                return None
        return self._colour

    def _first(self, shot) -> Shot:
        """What this shot is compared with and reset to."""
        return Shot(self.base[shot.uid], NS_402)

    def _source_range(self, shot):
        for first in self.original.shots:
            if first.uid == shot.uid:
                return (first.start, first.duration)
        return None

    # -- undo -----------------------------------------------------------------
    def _snapshot(self) -> tuple:
        return (self.doc.to_text(), frozenset(self.needs), dict(self.base),
                {uid: list(bars) for uid, bars in self.edges.items()}, dict(self.measured), frozenset(self.blank_only),
                frozenset(self.stand_ins), dict(self.tuned))

    def _remember(self, key=None) -> None:
        """Note the state before a change, so Undo can come back to it. Changes
        that follow each other with the same key (one slider being dragged)
        are one step."""
        if key is None or key != self.last_key or not self.history:
            self.history.append(self._snapshot())
            del self.history[:-KEEP_UNDO]
        self.future.clear()
        self.last_key = key

    def _restore(self, state: tuple) -> None:
        text, needs, base, edges, measured, blank_only, stand_ins, tuned = state
        converted = self.doc.converted_from
        self.doc = DvXml.from_text(text, getattr(self.doc, "_bom", False))
        self.doc.converted_from = converted
        self.needs, self.base, self.last_key = set(needs), dict(base), None
        self.edges = {uid: list(bars) for uid, bars in edges.items()}
        self.measured, self.blank_only, self.stand_ins = dict(measured), set(blank_only), set(stand_ins)
        self.tuned = dict(tuned)
        self._fit_canvas()                         # the crop choice is no step of the history
        if self.thumbs:
            self.thumbs.reorder()

    def undo(self, body: dict) -> dict:
        with self.lock:
            if not self.history:
                raise BadRequest("There is nothing to undo.")
            self.future.append(self._snapshot())
            self._restore(self.history.pop())
            return self.film()

    def redo(self, body: dict) -> dict:
        with self.lock:
            if not self.future:
                raise BadRequest("There is nothing to redo.")
            self.history.append(self._snapshot())
            self._restore(self.future.pop())
            return self.film()

    def _shot(self, number, count=None) -> int:
        """A shot number from the page as an index. count: the number of shots,
        when the caller has them already (doc.shots builds a new list each time)."""
        count = len(self.doc.shots) if count is None else count
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= count:
            raise BadRequest(f"shot must be a whole number from 1 to {count}")
        return number - 1

    def _target(self, target) -> int:
        if isinstance(target, bool) or not isinstance(target, int) or target not in self.target_ids:
            raise BadRequest(f"target must be one of {sorted(self.target_ids)}")
        return target

    def _lock_note(self) -> str:
        """Why a stand-in shot's trims are locked, for the film's origin."""
        if self.doc.converted_from == "madVR":
            return "Cuts found by madVR: check them, then Analyse this shot before trimming."
        return "Converted from CM v2.9: Analyse this shot before trimming."

    def _add_bars(self, shot, info: dict) -> None:
        """For the page: the shot's blanking (bars in pixels, and whether they
        are its own edges or come from a shape) and whether its trims are
        locked (CM v2.9 stand-in numbers, before Analyse)."""
        info["bars"] = [round(b, 3) for b in self._bars(shot)]
        info["trims_locked"] = shot.uid in self.stand_ins          # stand-in numbers: no trims yet
        info["own_edges"] = shot.uid in self.edges
        info["analysed_with"] = TUNINGS[self.tuned[shot.uid]] if shot.uid in self.tuned else None
        info["edited"] = info["edited"] or info["own_edges"]

    def _reply(self, index: int) -> dict:
        shot = self.doc.shots[index]
        info = shot_data(shot, index + 1, self.doc.fps, self._first(shot), self._source_range(shot), shot.uid in self.needs,
                         self.target_ids)
        self._add_bars(shot, info)
        return {"shot": info, **self.state()}

    # -- editing ------------------------------------------------------------
    def trim(self, body: dict) -> dict:
        """Set Level 8 trims and/or the mid tone offset of one shot.
        Nothing is changed unless every value in the request is acceptable."""
        with self.lock:
            index = self._shot(body.get("shot"))
            shot = self.doc.shots[index]
            if shot.uid in self.stand_ins:
                raise BadRequest(self._lock_note())
            first = self._first(shot)
            changes = {}
            trims = body.get("trims") or {}
            if not isinstance(trims, dict):
                raise BadRequest("trims must be a set of name: number")
            for name, value in trims.items():
                if name in TRIM_NAMES:
                    changes[name] = _number(value, name)
                elif name in ("saturation", "hue"):
                    if not isinstance(value, list) or len(value) != 6:
                        raise BadRequest(f"{name} needs six numbers ({', '.join(COLOURS)})")
                    changes[name] = [_number(v, f"{name} {colour}") for v, colour in zip(value, COLOURS)]
                else:
                    raise BadRequest(f"unknown trim '{name}'")
            offset = body.get("mid_tone_offset")
            new_l3 = None
            if offset is not None:
                low, mid, high = shot.l3
                new_mid = first.l3[1] + _number(offset, "mid tone offset")
                if not -1 <= new_mid <= 1:
                    raise BadRequest("mid tone offset takes this shot's stored offset outside -1 to 1")
                # An average below the shot's darkest or above its brightest
                # value describes no real picture, so it is not accepted.
                darkest, _, brightest = shot.l1_effective
                average = shot.l1[1] + new_mid
                if not darkest - 1e-9 <= average <= brightest + 1e-9:
                    raise BadRequest(f"that puts the average ({average:.3f}) outside the shot's min to max range "
                                     f"({darkest:.3f} to {brightest:.3f})")
                new_l3 = (low, new_mid, high)
            target = self._target(body.get("target")) if changes else None
            self._remember(("trim", shot.uid, target, tuple(sorted(changes)), offset is not None))
            if changes:
                shot.set_trims(target, **changes)
                # Back at the source's values on a shot that had no trim block:
                # take the block out again, so the file is as it was.
                if not first.has_l8(target) and shot.trims(target) == first.trims(target):
                    shot.remove_l8(target)
            if new_l3 is not None:
                if not shot.levels(3):
                    raise BadRequest("this shot has no Level 3 block to hold a mid tone offset")
                shot.l3 = new_l3
            return self._reply(index)

    def reset(self, body: dict) -> dict:
        """Put one shot back exactly as it is in the source file."""
        with self.lock:
            index = self._shot(body.get("shot"))
            shot = self.doc.shots[index]
            first = self._first(shot)
            self._remember()
            if first.levels(3):
                shot.l3 = first.l3
            if shot.aspect != first.aspect or shot.uid in self.edges:   # its blanking back too
                self.edges.pop(shot.uid, None)
                shot.set_aspect(self.doc.canvas_aspect, first.aspect)
                self._blank_need(shot)
            for target in self.target_ids:
                if first.has_l8(target):
                    shot.set_trims(target, **first.trims(target))
                else:
                    shot.remove_l8(target)
            return self._reply(index)

    def _bars(self, shot) -> list[float]:
        """The shot's blanking: bars [left, right, top, bottom] in pixels of the
        video. Its own edges, else centred from its Level 5 / the film's shape."""
        if shot.uid in self.edges:
            return list(self.edges[shot.uid])
        return self._shape_bars(self.doc.shot_aspect(shot))

    def _shape_bars(self, aspect: float) -> list[float]:
        """The bars in the video around a centred picture of this shape."""
        size = self._video_size()
        if not size:
            return [0, 0, 0, 0]
        if self.cropped:
            return list(cropped.video_bars(size, self.cropped["full"], self.cropped["removed"], aspect))
        return list(letterbox(*size, aspect))

    def _export_bars(self, shot) -> list[float]:
        """The shot's bars in the frame an export is for."""
        if not self.cropped or self.cropped["choice"] == "video":
            return self._bars(shot)
        full, removed = self.cropped["full"], self.cropped["removed"]
        if shot.uid in self.edges:
            return [bar + gone for bar, gone in zip(self.edges[shot.uid], removed)]
        if shot.uid in self.cropped["own"] and self._outside(self.doc.shot_aspect(shot)):
            return list(self.cropped["own"][shot.uid])
        return list(cropped.full_bars(self._video_size(), full, removed, self.doc.shot_aspect(shot)))

    def _export_size(self):
        """[width, height] of the frame an export is for."""
        return self.cropped["full"] if self.cropped and self.cropped["choice"] == "full" else self._video_size()

    def _crop(self, shot) -> tuple[int, int, int, int]:
        """What the analysis crops off: the bars rounded up to even pixels."""
        return even_bars(self._bars(shot))

    def _measured_crop(self, shot) -> tuple:
        """The crop the shot's present analysis was measured on."""
        if shot.uid in self.measured:
            return self.measured[shot.uid]
        return even_bars(self._shape_bars(self.doc.shot_aspect(Shot(self.base[shot.uid], NS_402))))

    def _blank_need(self, shot) -> bool:
        """After a blanking change: the shot waits for Analyse while its crop
        differs from the one it was measured on; back on that crop, it waits
        no more, unless its cuts changed too. True if it now waits for it."""
        if self._crop(shot) != self._measured_crop(shot):
            if shot.uid not in self.needs:
                self.needs.add(shot.uid)
                self.blank_only.add(shot.uid)
            return shot.uid in self.blank_only
        if shot.uid in self.blank_only:
            self.needs.discard(shot.uid)
            self.blank_only.discard(shot.uid)
        return False

    def blanking(self, body: dict) -> dict:
        """Set the blanking of shots by its edges, as Resolve does:
          {"shots": [3, 4], "edges": {"top": 276, "bottom": 1885, "left": 0, "right": 3840}}
          {"shots": "all", "edges": null}          back to the film's shape
        top / bottom / left / right are where the picture starts and ends, in
        pixels of the video (Resolve's Top 280, Bottom 1880 on a 2160 frame).
        The shot's Level 5 becomes the open area's shape. A shot whose crop
        changes waits for analysis. Edits to the same shots in a row are one
        Undo step."""
        with self.lock:
            numbers, edges = body.get("shots"), body.get("edges")
            shots = self.doc.shots                    # once: it is a new list each time
            if numbers == "all":
                indexes = list(range(len(shots)))
            elif isinstance(numbers, list) and numbers:
                indexes = sorted({self._shot(number, len(shots)) for number in numbers})
            else:
                raise BadRequest('shots must be a list of shot numbers, or "all"')
            bars = None
            if edges is not None:
                size = self._video_size()
                if not size:
                    raise BadRequest("Setting blanking needs the frame size: open the video, "
                                     "or choose the frame size in the Blanking window.")
                width, height = size
                if not isinstance(edges, dict) or any(isinstance(edges.get(k), bool) or not isinstance(edges.get(k), (int, float))
                                                      for k in ("top", "right", "bottom", "left")):
                    raise BadRequest("edges needs top, right, bottom and left, in pixels")
                top, right, bottom, left = (round(float(edges[k]), 3) for k in ("top", "right", "bottom", "left"))
                if not (0 <= left < right <= width and 0 <= top < bottom <= height):
                    raise BadRequest(f"The edges must lie inside the {width}x{height} picture, "
                                     "with left before right and top above bottom.")
                if right - left < 64 or bottom - top < 64:
                    raise BadRequest("That leaves less than 64 pixels of picture.")
                bars = [left, width - right, top, height - bottom]
            self._remember(("blanking", tuple(indexes), bars is None))    # going back to the film is its own step
            changed = 0
            for index in indexes:
                shot = shots[index]
                if bars is None:
                    self.edges.pop(shot.uid, None)
                    shot.set_aspect(self.doc.canvas_aspect, None)
                else:
                    self.edges[shot.uid] = list(bars)
                    open_w, open_h = width - bars[0] - bars[1], height - bars[2] - bars[3]
                    shot.set_aspect(self.doc.canvas_aspect, round(open_w / open_h, 6))
                changed += self._blank_need(shot)
            return {**self.film(), "select": indexes[0] + 1, "changed": changed}

    def frame_size(self, body: dict) -> dict:
        """With no video open: the frame size blanking is set in, {"size":
        [3840, 2160]}. The XML holds only each shot's shape, so without this
        (or the video) blanking and the RPU cannot be made. Kept beside the XML
        by Save; a video opened later uses its own size."""
        with self.lock:
            if self.previewer is not None:
                raise BadRequest("A video is open: its own size is used.")
            size = body.get("size")
            if not (isinstance(size, list) and len(size) == 2
                    and all(isinstance(v, int) and not isinstance(v, bool) for v in size)):
                raise BadRequest("size must be [width, height] in pixels")
            width, height = size
            if not (256 <= width <= 16384 and 256 <= height <= 16384) or width % 2 or height % 2:
                raise BadRequest("The frame size must be even numbers, 256 to 16384 pixels each way.")
            if self.edges and size != self.chosen_size:
                was = self.chosen_size or ["?", "?"]
                raise BadRequest(f"Blanking is already set in pixels of {was[0]} x {was[1]}. Put those shots "
                                 "back to the film's shape first, then choose another size.")
            self.chosen_size = list(size)
            return self.film()

    def save(self) -> dict:
        """Write the edited metadata to <name>.edited.xml beside the source and
        check it with metafier when that tool is present. The original is never
        written; an .edited.xml that was opened again is saved back to itself."""
        with self.lock:
            source = self.xml_path.resolve()
            if str(source).startswith("\\\\"):
                raise BadRequest("The source is on a network share. This editor does not write to network shares; "
                                 "copy the XML to a local folder and open it from there.")
            stem = source.stem[:-7] if source.stem.endswith(".edited") else source.stem
            out = source.with_name(stem + ".edited.xml")
            l2 = self._l2_from_trims()

            def write_xml() -> None:
                self.doc.save(out)
                if self.doc.converted_from == "madVR" and not self.stand_ins:
                    # every shot analysed: the copy no longer says its analysis is to be redone
                    out.write_bytes(out.read_bytes().replace(NEW_FILM_NOTE.encode(),
                                                             b"DoVi Shot Editor: new film, cuts found by madVR, analysed"))
            write_xml()
            made = self._save_rpu(out)
            # The RPU's L6 comes from its own L1 (rpu.l1_light, the DoVi_Scripts
            # way); the XML says the same.
            light = made.pop("light", None)
            if light and tuple(self.doc.max_cll_fall) != tuple(map(float, light)):
                self.doc.set_max_cll_fall(*light)
                write_xml()
            text = self.doc.to_text()
            # What the XML cannot hold goes beside it, and Open reads it back:
            # the exact edges (the XML keeps only each shot's shape) and the
            # shots still waiting for Analyse.
            sidecar = rpu.sidecar(out)
            shots = self._kept_beside()
            if shots or self.cropped:
                sidecar.write_text(json.dumps({"version": 2, "saved": True, "video_size": self._video_size() or [0, 0],
                                               **({"cropped": self._crop_kept()} if self.cropped else {}),
                                               "xml_sha1": rpu.digest(out),
                                               "note": "Written by the DoVi Shot Editor beside the XML, and read back "
                                               "when it is opened: blanking edges in pixels of the video (the XML "
                                               "holds only each shot's shape), the shots waiting for Analyse, the "
                                               "crop each was measured on.", "shots": shots}, indent=1),
                                    encoding="utf-8")
            elif sidecar.exists():
                sidecar.unlink()                                 # nothing to keep: an old list would mislead
            self.saved_text, self.saved_to, self.saved_crop = text, out, self._crop_kept()
            self.saved_edges = {uid: list(bars) for uid, bars in self.edges.items()}
            waiting = len(self.needs)
            note = (f"{waiting} shot{'s' if waiting != 1 else ''} whose cuts changed still "
                    f"{'have' if waiting != 1 else 'has'} a stand-in analysis: use Analyse before delivering this file."
                    if waiting else "")
            return {"path": str(out), "validation": validate(out), "rpu": made, "note": note, "l2": l2, **self.state()}

    def _trims_changed(self) -> list[int]:
        """Shots whose L2 no longer goes with their trims: their L8 changed here,
        or they have trims and their L2 or L3 changed here (Analyse writes L2 as if
        there were none). A shot whose trims and levels are as opened keeps its
        L2, so an untouched file is saved as it was."""
        opened = {shot.uid: shot for shot in self.original.shots}
        targets = sorted(self.target_ids)

        def levels(shot):
            return ({tid: shot.trims(tid) for tid in targets}, {tid: shot.l2(tid) for tid in shot.targets}, shot.l3)
        changed = []
        for index, shot in enumerate(self.doc.shots):
            l8, *l2_l3 = levels(shot)
            trimmed = any(any(value != 0 for value in (v if isinstance(v, list) else [v]))
                          for trims in l8.values() for v in trims.values())
            was = opened.get(shot.uid)
            if was is None:
                if trimmed:
                    changed.append(index)
                continue
            was_l8, *was_l2_l3 = levels(was)
            if l8 != was_l8 or (trimmed and l2_l3 != was_l2_l3):
                changed.append(index)
        return changed

    def _l2_from_trims(self) -> dict | None:
        """Before Export: the L2 (CM v2.9 trims) of the shots whose trims changed,
        made again from their L8 by metafier, as Resolve does when a trim is
        changed. metafier works out every shot's; only those shots take theirs.
        None when no shot needs it; else what the page reports."""
        changed = self._trims_changed()
        if not changed:
            return None
        metafier = settings.tool("metafier")
        if metafier is None:
            return {"ok": None, "message": "L2 not updated: " + settings.missing("metafier")}
        try:
            made = l2_from_l8(self.doc.to_text(), metafier)
        except (DvXmlError, OSError) as error:
            return {"ok": False, "message": f"L2 not updated: {error}"}
        shots = self.doc.shots
        if [start for start, _ in made] != [shot.start for shot in shots]:
            return {"ok": False, "message": "L2 not updated: metafier's shots are not the film's"}
        for index in changed:
            for tid, values in made[index][1].items():
                shots[index].put_l2(tid, values)
        count = len(changed)
        return {"ok": True, "message": f"L2 updated to match the trims on {count} shot{'s' if count != 1 else ''}"}

    def _kept_beside(self) -> list:
        """Per shot, what Save keeps in <xml>.blanking.json (only shots with something to keep)."""
        size = self._video_size()
        shots = []
        for number, shot in enumerate(self.doc.shots, 1):
            entry = {}
            bars = self.edges.get(shot.uid)
            if bars and size:
                entry.update(top=bars[2], bottom=size[1] - bars[3], left=bars[0], right=size[0] - bars[1])
            for key, kept in (("waiting", self.needs), ("blank_only", self.blank_only), ("stand_in", self.stand_ins)):
                if shot.uid in kept:
                    entry[key] = True
            if shot.uid in self.tuned:
                entry["tuning"] = self.tuned[shot.uid]
            if entry and size:
                entry["measured"] = list(self._measured_crop(shot))
            if entry:
                shots.append({"shot": number, "uid": shot.uid, "start": shot.start, "duration": shot.duration, **entry})
        return shots

    def _save_rpu(self, out: Path) -> dict:
        """Beside the saved XML: <name>.l5.json (dovi_tool's editor file with
        every shot's exact blanking) and <name>.bin (generated from the XML,
        that L5 applied, checked frame by frame, L6 from its L1). RPUs are .bin
        as DoVi_Scripts names them; the .rpu ones earlier
        versions wrote beside this XML are removed. An old RPU is removed when
        a new one cannot be made, so it never goes out of step with the XML.
        Returns the page's report; "light" is the L6 written (taken out by save)."""
        for old in (".rpu", ".p7.rpu"):
            out.with_name(out.stem + old).unlink(missing_ok=True)
        l5_file, rpu_file = out.with_name(out.stem + ".l5.json"), out.with_name(out.stem + ".bin")
        size = self._export_size()
        if not size:
            rpu_file.unlink(missing_ok=True)
            return {"ran": False, "ok": None,
                    "message": "no RPU: it needs the frame size (open the video, or choose the size in the Blanking window)"}
        base = self.doc.shots[0].start
        ranges = [(shot.start - base, shot.start - base + shot.duration - 1, self._export_bars(shot)) for shot in self.doc.shots]
        frames = ranges[-1][1] + 1
        l5_file.write_text(json.dumps(rpu.l5_config(ranges), indent=1), encoding="utf-8")
        tool = settings.dovi_tool()
        if tool is None:
            rpu_file.unlink(missing_ok=True)
            return {"ran": False, "ok": None, "message": "no RPU: " + settings.missing("dovi_tool")}
        disc_file = out.with_name(out.stem + ".p7.bin")
        original = rpu.original_rpu(out)
        try:
            made = {"ran": True, "ok": True, "path": str(rpu_file),
                    "message": rpu.make(tool, out, l5_file, rpu_file, size, frames, original),
                    "light": rpu.light_levels(tool, rpu_file)}
        except (rpu.RpuError, OSError) as error:
            rpu_file.unlink(missing_ok=True)
            disc_file.unlink(missing_ok=True)
            return {"ran": True, "ok": False, "message": f"no RPU: {error}"}
        # Opened from a profile 7 RPU (FEL or MEL): also that RPU with the new
        # levels in it, so the enhancement layer can stay.
        try:
            if original is None or rpu.summary(tool, original)["profile"] != 7:
                disc_file.unlink(missing_ok=True)
                return made
            made["p7_path"] = str(disc_file)
            made["message"] += "; " + rpu.into_disc(tool, rpu_file, original, disc_file)
        except (rpu.RpuError, OSError) as error:
            disc_file.unlink(missing_ok=True)
            made.update(ok=False, message=made["message"] + f"; no P7 RPU: {error}")
            made.pop("p7_path", None)
        return made

    # -- cuts ---------------------------------------------------------------
    def _frame(self, value) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise BadRequest("frame must be a whole number")
        return value

    def _merge(self, first: int, last: int) -> None:
        """Merge shots[first..last] and keep the editor's notes in step."""
        gone = [shot.uid for shot in self.doc.shots[first:last + 1]]
        stand_in = any(uid in self.stand_ins for uid in gone)   # part of it still v2.9: still locked
        kept = self.doc.merge(first, last)
        for uid in gone:
            if uid != kept.uid:
                self.needs.discard(uid)
                self.base.pop(uid, None)
                self.edges.pop(uid, None)
                self.measured.pop(uid, None)
                self.blank_only.discard(uid)
        self.needs.add(kept.uid)
        self.blank_only.discard(kept.uid)                    # it waits for its cuts now
        self.stand_ins.difference_update(gone)
        if stand_in:
            self.stand_ins.add(kept.uid)

    def cuts(self, body: dict) -> dict:
        """Change the cuts. One request is one Undo step.
          {"action": "merge", "shots": [3, 4, 7, 8, 9]}  each run of neighbours becomes one shot
          {"action": "remove", "shot": 5}                 remove the cut at the start of shot 5
          {"action": "add", "frame": 1234}                a new cut: a shot starts at frame 1234
          {"action": "move", "shot": 5, "frame": 1234}    the cut at the start of shot 5 moves there
          {"action": "join", "shot": 5}                   shots 4, 5 and 6 become one (a flash between two
                                                          halves of one shot); the first or last shot
                                                          joins its one neighbour"""
        with self.lock:
            if not self.source_ids_ok or len({shot.uid for shot in self.doc.shots}) != len(self.doc.shots):
                raise BadRequest("The shots of this file do not each have their own ID; its cuts cannot be edited here.")
            action = body.get("action")
            before = self._snapshot()
            merged = 0
            try:
                if action == "merge":
                    numbers = body.get("shots")
                    if not isinstance(numbers, list) or not numbers:
                        raise BadRequest("shots must be a list of shot numbers")
                    count = len(self.doc.shots)
                    picked = sorted({self._shot(number, count) for number in numbers})
                    runs, run = [], [picked[0]]
                    for index in picked[1:]:
                        if index == run[-1] + 1:
                            run.append(index)
                        else:
                            runs.append(run)
                            run = [index]
                    runs = [r for r in runs + [run] if len(r) > 1]
                    if not runs:
                        raise BadRequest("Select two or more shots that are next to each other.")
                    for run in reversed(runs):               # from the end, so the numbers before stay right
                        self._merge(run[0], run[-1])
                        merged += len(run) - 1
                    select = runs[0][0]
                elif action == "remove":
                    index = self._shot(body.get("shot"))
                    if index == 0:
                        raise BadRequest("The first shot has no cut before it.")
                    self._merge(index - 1, index)
                    merged, select = 1, index - 1
                elif action == "add":
                    frame = self._frame(body.get("frame"))
                    index = next((i for i, shot in enumerate(self.doc.shots) if shot.start <= frame < shot.end), None)
                    if index is None:
                        raise BadRequest(f"frame {frame} is outside the film")
                    shot = self.doc.shots[index]
                    if frame == shot.start:
                        raise BadRequest(f"There is already a cut at frame {frame}.")
                    new = self.doc.split(index, frame)
                    self.base[new.uid] = self.base[shot.uid]
                    if shot.uid in self.edges:                       # both parts keep the blanking
                        self.edges[new.uid] = list(self.edges[shot.uid])
                    if shot.uid in self.measured:
                        self.measured[new.uid] = self.measured[shot.uid]
                    if shot.uid in self.tuned:
                        self.tuned[new.uid] = self.tuned[shot.uid]
                    if shot.uid in self.stand_ins:
                        self.stand_ins.add(new.uid)
                    self.needs.update((shot.uid, new.uid))
                    self.blank_only.discard(shot.uid)
                    select = index + 1
                elif action == "move":
                    index = self._shot(body.get("shot"))
                    frame = self._frame(body.get("frame"))
                    self.doc.move_cut(index, frame)
                    self.needs.update(shot.uid for shot in self.doc.shots[index - 1:index + 1])
                    self.blank_only.difference_update(shot.uid for shot in self.doc.shots[index - 1:index + 1])
                    select = index
                elif action == "join":
                    index = self._shot(body.get("shot"))
                    first, last = max(index - 1, 0), min(index + 1, len(self.doc.shots) - 1)
                    if first == last:
                        raise BadRequest("This film has only one shot.")
                    self._merge(first, last)
                    merged, select = last - first, first
                else:
                    raise BadRequest("action must be one of merge, remove, add, move, join")
            except DvXmlError as error:
                self._restore(before)
                raise BadRequest(str(error))
            except BadRequest:
                self._restore(before)
                raise
            self.history.append(before)
            del self.history[:-KEEP_UNDO]
            self.future.clear()
            self.last_key = None
            if self.thumbs:
                self.thumbs.reorder()
            return {**self.film(), "select": select + 1, "merged": merged}

    # -- analysis -----------------------------------------------------------
    def analyse(self, body: dict) -> dict:
        """Measure again, with cm_analyze, the shots that wait for it, or with
        {"shots": [53, 54]} those shots (to analyse at another tuning). Their
        Level 1, Level 2 and Level 3 are replaced by the new analysis. Trims
        made here stay; trims the shot came with (as opened, or as last analysed
        here: the same as its base) go, as Resolve drops an imported XML's trims
        on Analyse: they were made on another analysis. One Undo step."""
        tuning, numbers = body.get("tuning", 1), body.get("shots")
        if isinstance(tuning, bool) or tuning not in TUNINGS:
            raise BadRequest("tuning must be one of " + ", ".join(str(t) for t in TUNINGS))
        if numbers is not None and (not isinstance(numbers, list) or not numbers):
            raise BadRequest("shots must be a list of shot numbers")
        if self.previewer is None:
            raise BadRequest("Analysing needs the video. Use Open to choose the ProRes this metadata belongs to.")
        with self.lock:
            if self.analysis["running"]:
                raise BadRequest("An analysis is already running.")
            shots = self.doc.shots
            chosen = ({shots[self._shot(number, len(shots))].uid for number in numbers} if numbers is not None
                      else set(self.needs))
            waiting = [(shot.start, shot.duration, self._crop(shot))
                       for shot in self.doc.shots if shot.uid in chosen]
            crops = {shot.uid: self._crop(shot) for shot in self.doc.shots if shot.uid in chosen}
            if not waiting:
                raise BadRequest("No shot needs analysing.")
            text, doc = self.doc.to_text(), self.doc
            self.analysis = {"running": True, "done": 0, "total": 0}
        work = Path(tempfile.mkdtemp(prefix="dvshot_analyse_", dir=plainpath.temp_root()))
        try:
            tool = find_cm_analyze()
            ffmpeg, video = self.previewer.ffmpeg, self.previewer.video
            width, height = video_size(ffmpeg, video)
            (work / "shots.xml").write_text(text, encoding="utf-8", newline="")
            # cm_analyze takes one frame range a run. One piece for each group of
            # shots that touch each other and have the same black bars; a
            # letterboxed piece is cropped first (at most PIECE_FRAMES frames, so
            # the temporary ProRes stays small) and measured on its own.
            pieces = []
            for start, duration, bars in waiting:
                last = pieces[-1] if pieces else None
                if (last and last[1] == start and last[2] == bars
                        and (not any(bars) or start + duration - last[0] <= PIECE_FRAMES)):
                    last[1] = start + duration
                else:
                    pieces.append([start, start + duration, bars])
            diag.note("analyse", shots=len(waiting), pieces=len(pieces), cropped=sum(any(b) for _, _, b in pieces),
                      frames=sum(end - start for start, end, _ in pieces), tuning=tuning)
            # progress counts each frame once to measure it, and once more to crop it
            self.analysis["total"] = sum((end - start) * (2 if any(bars) else 1) for start, end, bars in pieces)
            # The next letterboxed piece is cropped while this one is measured
            # (an earlier test overlapped the two:
            # 556 s -> 463 s). At most two pieces are on disk at a time.
            # Progress adds up every piece's crop and measure.
            measured, progress = {}, {}

            def tell(key):
                def told(done):
                    progress[key] = done
                    self.analysis["done"] = sum(progress.values())
                return told

            def cropped(number):
                start, end, bars = pieces[number]
                piece = work / f"piece{number}.mov"
                crop_piece(crop_command(ffmpeg, video, start, end - start, doc.edit_rate, (width, height), bars, piece),
                           end - start, tell((number, "crop")))
                return piece

            ahead, crops_asked = ThreadPoolExecutor(max_workers=1, thread_name_prefix="crop"), {}

            def crop_ahead(number):
                if number < len(pieces) and any(pieces[number][2]) and number not in crops_asked:
                    crops_asked[number] = ahead.submit(cropped, number)
            try:
                crop_ahead(0)
                for number, (start, end, bars) in enumerate(pieces):
                    out, count = work / f"out{number}.xml", end - start
                    if any(bars):
                        piece = crops_asked[number].result()
                        crop_ahead(number + 1)
                        run_analysis(analyse_command(
                            tool, work / "shots.xml", f"0-{count - 1}", doc.mastering_display["id"], doc.edit_rate,
                            None, None, tuning, piece, out, frame_offset=start, cpu_only=settings.cpu_only()),
                            tell((number, "measure")))
                        piece.unlink()
                        shift = start                         # the piece's shots are numbered from 0
                    else:
                        crop_ahead(number + 1)
                        with self.previewer.for_tools as readable:
                            run_analysis(analyse_command(
                                tool, work / "shots.xml", f"{start}-{end - 1}", doc.mastering_display["id"], doc.edit_rate,
                                None, None, tuning, readable, out, cpu_only=settings.cpu_only()),
                                tell((number, "measure")))
                        shift = 0
                    measured.update({(shot.start + shift, shot.duration): shot for shot in DvXml.load(out).shots})
            finally:
                ahead.shutdown(wait=True)                     # a crop still running ends before the folder goes
            with self.lock:
                before, applied, dropped = self._snapshot(), 0, 0
                for shot in self.doc.shots:
                    new = measured.get((shot.start, shot.duration))
                    if shot.uid not in chosen or new is None:
                        continue                              # its cuts changed again meanwhile
                    base = Shot(copy.deepcopy(self.base[shot.uid]), NS_402)
                    came_with = [tid for tid in sorted(self.target_ids)
                                 if shot.trims(tid) != NO_TRIM and shot.trims(tid) == base.trims(tid)]
                    frame_trims = shot.has_frame_trims()
                    for target in (shot, base):
                        for tid in came_with:
                            target.set_trims(tid, **NO_TRIM)
                        target.l1 = new.l1
                        if target.levels(3) and new.levels(3):
                            target.l3 = new.l3
                        for tid in sorted(self.target_ids):        # a target added on opening gets its L2 here
                            if tid in new.targets:
                                target.put_l2(tid, new.l2(tid))
                        target.drop_frame_analysis(new.targets, trims=True)
                    dropped += bool(came_with or frame_trims)
                    base.start, base.duration = shot.start, shot.duration
                    self.base[shot.uid] = base.element
                    self.needs.discard(shot.uid)
                    self.blank_only.discard(shot.uid)
                    self.stand_ins.discard(shot.uid)
                    self.measured[shot.uid] = crops.get(shot.uid, self._crop(shot))
                    self.tuned[shot.uid] = tuning
                    applied += 1
                if applied:
                    self.history.append(before)
                    del self.history[:-KEEP_UNDO]
                    self.future.clear()
                    self.last_key = None
                    if self.thumbs:
                        self.thumbs.reorder()
                return {**self.film(), "analysed": applied, "tuning": TUNINGS[tuning], "trims_dropped": dropped}
        finally:
            self.analysis = {"running": False, "done": 0, "total": 0}
            shutil.rmtree(work, ignore_errors=True)


def validate(path) -> dict:
    """Run Dolby's metafier on a file. {'ran': False} when the tool is missing."""
    metafier = settings.tool("metafier")
    if metafier is None:
        return {"ran": False, "ok": None, "message": "not checked: " + settings.missing("metafier")}
    run = diag.Run(metafier)
    with plainpath.readable(path) as file:
        result = subprocess.run([str(metafier), "--validate", str(file)], capture_output=True, text=True,
                                errors="replace", creationflags=NO_WINDOW)
    output = result.stdout + result.stderr
    run.end(result.returncode, output)
    ok = result.returncode == 0 and "No issues found in the Metadata" in output and "FAIL" not in output
    problems = [line.split("ERROR:", 1)[1].strip() for line in output.splitlines() if "ERROR:" in line]
    problems += [line.strip() for line in output.splitlines() if line.strip().endswith("FAIL")]
    return {"ran": True, "ok": ok, "message": "metafier: no issues found" if ok else "metafier: " + "; ".join(problems[:5] or ["failed"])}


ON_A_SHARE = ("The {} is on a network share. This editor saves beside it and does not write to network shares; "
              "copy it to a folder on this PC and open it from there. The video can stay where it is.")


def metadata_file(path, video) -> Path:
    """The XML to open: the file itself, or for an RPU (.bin / .rpu) the XML
    made from it with dovi_meta (rpu.from_rpu). An RPU needs its video: it does
    not say the picture size or frame rate. One on a network share is refused
    now, not at Save after the work is done; its video may be on a share."""
    path = Path(path)
    if settings.is_network_path(path):
        raise rpu.RpuError(ON_A_SHARE.format("RPU" if path.suffix.lower() in settings.RPU_TYPES else "XML"))
    if path.suffix.lower() not in settings.RPU_TYPES:
        return path
    if video is None:
        raise rpu.RpuError("An RPU is opened with its video: choose the ProRes as well "
                           "(the RPU does not say the picture size or frame rate).")
    if not path.is_file():
        raise rpu.RpuError(f"File not found: {path}")
    tools = {"dovi_meta": settings.dovi_meta(), "dovi_tool": settings.dovi_tool(),
             "metafier": settings.tool("metafier"), "ffmpeg": settings.ffmpeg()}
    for name, found in tools.items():
        if found is None:
            raise rpu.RpuError(settings.missing(name))
    rate = newfilm.video_facts(tools["ffmpeg"], video)["rate"]
    if rate is None:
        raise rpu.RpuError(f"The frame rate of {Path(video).name} is not one this editor knows.")
    size = video_size(tools["ffmpeg"], video)
    # A video cropped beforehand: an RPU with bars describes the full frame,
    # one with none describes the cropped picture (cropped.py).
    full = cropped.full_frame(size)
    if full and any(rpu.common_bars(tools["dovi_tool"], path)):
        size = full
    return rpu.from_rpu(path, size, rate, tools["dovi_meta"], tools["dovi_tool"], tools["metafier"], full is not None)


def make_server(xml_path=None, port=0, video=None, fill_thumbs: bool = False) -> ThreadingHTTPServer:
    """Load the XML and return a server ready for serve_forever().
    Without an XML the page starts on its Open screen; server.open_film()
    (the page's Open button) loads one later.
    port 0 = let Windows pick a free one (used by the tests). port may also be
    a list: each is tried in turn and the first that can be listened on is
    used (the launcher's 8765, 8766, ..., then 0); the film is read only once.
    fill_thumbs: make the thumbnails of the whole film in the background,
    not only the ones the page asks for.
    The returned server has .editor; call .editor.close() when done to remove
    the preview's temporary files (.previewer is kept as a shortcut to it)."""
    diag.know(xml_path, video)
    problem = settings.video_problem(video) if video else None
    if problem:
        raise PreviewError(problem)
    editor = Editor(metadata_file(xml_path, video), video, fill_thumbs) if xml_path else None

    class Handler(BaseHTTPRequestHandler):
        answered, said = 0, ""            # for the diagnostic log: the status sent, and the error text

        def send_response(self, code, message=None):
            self.answered = code
            super().send_response(code, message)

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict) -> None:
            self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self.said = message
            self._json(status, {"error": message})

        def _still(self, query: dict) -> None:
            editor = self.server.editor
            doc, previewer = editor.doc, editor.previewer
            if previewer is None:
                return self._error(409, "No video was given. Use Open to choose the ProRes this metadata belongs to.")
            try:
                frame, target = int(query["frame"][0]), int(query["target"][0])
            except (KeyError, ValueError):
                return self._error(400, "frame and target must be whole numbers")
            if not 0 <= frame < doc.frame_count:
                return self._error(400, f"frame {frame} is outside the film (0-{doc.frame_count - 1})")
            if target not in editor.target_ids:
                return self._error(400, f"target {target} is not one of this file's targets {sorted(editor.target_ids)}")
            with editor.lock:
                text = editor._picture_text()
                # hdr=1: a 16-bit PQ PNG for an HDR screen, if the target can be
                # put into PQ (X-Picture says which one came)
                hdr = hdr_png_options(doc.target_colour(target)) if query.get("hdr", ["0"])[0] == "1" else None
            try:
                data, seconds = previewer.still(text, frame, target, hdr)
            except PreviewError as error:
                return self._error(500, str(error))
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if hdr else "image/jpeg")
            self.send_header("X-Picture", "hdr" if hdr else "sdr")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Render-Seconds", f"{seconds:.3f}")
            self.end_headers()
            self.wfile.write(data)

        def _raw_frame(self, query: dict) -> None:
            """Check blanking: one frame straight from the video, lifted
            (Previewer.raw_frame). frame: a film frame; gamma: 1 to 5."""
            editor = self.server.editor
            if editor.previewer is None:
                return self._error(409, "No video was given. Use Open to choose the ProRes this metadata belongs to.")
            try:
                frame, gamma = int(query["frame"][0]), float(query.get("gamma", ["2.5"])[0])
            except (KeyError, ValueError):
                return self._error(400, "frame must be a whole number and gamma a number")
            if not 0 <= frame < editor.doc.frame_count:
                return self._error(400, f"frame {frame} is outside the film (0-{editor.doc.frame_count - 1})")
            if not 1 <= gamma <= 5:
                return self._error(400, "gamma must be from 1 to 5")
            hdr = query.get("hdr", ["0"])[0] == "1"      # a 16-bit PQ PNG (the Picture window, tone mapping off)
            try:
                data = editor.previewer.raw_frame(frame, gamma, hdr)
            except PreviewError as error:
                return self._error(500, str(error))
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if hdr else "image/jpeg")
            self.send_header("X-Picture", "hdr" if hdr else "sdr")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _thumb(self, query: dict) -> None:
            """Small picture of a shot's first frame, for the shot strip,
            mapped for the dimmest target (the one a normal screen can show).
            202 = not made yet, ask again shortly (it is now being made)."""
            editor = self.server.editor
            doc, previewer = editor.doc, editor.previewer
            if previewer is None:
                return self._error(409, "No video was given.")
            try:
                number = int(query["shot"][0])
            except (KeyError, ValueError):
                return self._error(400, "shot must be a whole number")
            if not 1 <= number <= len(doc.shots):
                return self._error(400, f"shot {number} is outside the film (1-{len(doc.shots)})")
            try:
                data = editor.thumbs.get(number - 1)
            except PreviewError as error:
                return self._error(500, str(error))
            if data is None:
                return self._json(202, {"wait": True})
            self._send(200, data, "image/jpeg")

        def do_GET(self):  # noqa: N802 (name fixed by http.server)
            started = time.perf_counter()
            self._get()
            path, _, query = self.path.partition("?")
            # the page asks for much by itself (thumbnails, progress): only these, and what went wrong
            if path in ("/api/film", "/api/still", "/api/raw_frame") or (self.answered >= 400 and path.startswith("/api/")):
                self._note("GET", path, started, {k: v[0] for k, v in parse_qs(query).items()})

        def do_POST(self):  # noqa: N802
            started, self.body = time.perf_counter(), {}
            self._post()
            self._note("POST", self.path, started, self.body)

        def _note(self, how: str, path: str, started: float, asked: dict) -> None:
            path = path if self.answered != 404 and re.fullmatch(r"/api/[a-z_/]{1,30}", path) else "/api/?"
            said = diag.clean(self.said) if self.said and settings.diagnostic() else ""
            for typed in asked.values():             # an error that repeats what was typed, not a full path (those are out)
                typed = typed.strip().strip('"') if isinstance(typed, str) else ""
                if len(typed) > 1:
                    said = said.replace(typed, "<typed>")
            diag.note(f"{how} {path}", said, **diag.facts(asked), status=self.answered,
                      took=round(time.perf_counter() - started, 3))

        def _get(self):
            path, _, query = self.path.partition("?")
            editor = self.server.editor
            self.server.last_seen = time.monotonic()        # a page is still there (auto-quit)
            if path == "/api/alive":                        # the page's heartbeat, every 30 seconds
                return self._json(200, {"app": "dvshot"})
            if path == "/api/app":
                return self._json(200, self.server.app_state())
            if path == "/api/new_film":
                return self._json(200, self.server.new_film_progress)
            if path == "/api/report":                       # Settings, "Save a report"
                text = diag.report()
                return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8") if text else self._error(404, "There is no log yet.")
            if path.startswith("/api/"):
                if editor is None:
                    return self._error(409, "No film is open.")
                if path == "/api/film":
                    return self._json(200, editor.film())
                if path == "/api/still":
                    return self._still(parse_qs(query))
                if path == "/api/thumb":
                    return self._thumb(parse_qs(query))
                if path == "/api/raw_frame":
                    return self._raw_frame(parse_qs(query))
                if path == "/api/analysis":
                    return self._json(200, editor.analysis)
                if path == "/api/thumbs":
                    return self._json(200, editor.thumbs.progress() if editor.thumbs else {"ready": 0, "total": 0, "filling": False})
            name = "index.html" if path == "/" else path.lstrip("/")
            if name == "index.html":
                self.server.page_loads += 1                  # a tab opened or reloaded the page
            target = (STATIC / name).resolve()
            # Only plain files directly inside the static folder are served.
            if target.parent != STATIC or target.suffix not in TYPES or not target.is_file():
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            self._send(200, target.read_bytes(), TYPES[target.suffix])

        def _post(self):
            server, editor = self.server, self.server.editor
            server.last_seen = time.monotonic()
            actions = {"/api/open": server.open_from_page, "/api/new_film": server.new_film,
                       "/api/browse": browse, "/api/settings": server.change_settings,
                       "/api/quit": server.quit, "/api/recent": server.change_recent,
                       "/api/open_browser": server.open_browser,
                       "/api/cache": server.thumb_cache, "/api/diagnostic": server.change_log}
            if editor:
                actions.update({"/api/trim": editor.trim, "/api/reset": editor.reset, "/api/save": lambda body: editor.save(),
                                "/api/save_project": lambda body: editor.save_project(),
                                "/api/cuts": editor.cuts, "/api/blanking": editor.blanking, "/api/undo": editor.undo, "/api/redo": editor.redo,
                                "/api/analyse": editor.analyse, "/api/frame_size": editor.frame_size, "/api/cropped": editor.crop_choice})
                if editor.thumbs:
                    actions["/api/thumbs/clear"] = lambda body: editor.thumbs.clear()
            action = actions.get(self.path)
            if action is None:
                return self._error(404, "not found")
            # Changes are only accepted from this editor's own page: another web
            # page open in the browser must not be able to edit the film.
            own = {f"http://127.0.0.1:{self.server.server_address[1]}", f"http://localhost:{self.server.server_address[1]}"}
            origin = self.headers.get("Origin")
            if origin is not None and origin not in own:
                return self._error(403, "changes are only accepted from the editor's own page")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self._error(415, "send JSON")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 1_000_000:
                    return self._error(413, "request too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
                self.body = body
            except ValueError:
                return self._error(400, "the request is not valid JSON")
            try:
                self._json(200, action(body))
                if action == server.quit:                     # the answer is on its way: now stop
                    self.wfile.flush()
                    threading.Thread(target=server.shutdown, daemon=True).start()
            except (BadRequest, DvXmlError, NewFilmError, PreviewError, ProjectError, SettingsError, rpu.RpuError) as error:
                self._error(400, str(error))
            except OSError as error:
                diag.trouble(error, "while answering")
                self._error(500, f"could not write the file: {error}")

        def log_message(self, *args):  # keep the console quiet
            pass

    ports = [port] if isinstance(port, int) else list(port)
    server = None
    for index, number in enumerate(ports):
        try:
            server = EditorServer(("127.0.0.1", number), Handler)
            break
        except OSError:
            # taken by another program, or a port Windows keeps for itself
            # (both say WinError 10013 / 10048): try the next one
            if index == len(ports) - 1:
                if editor:
                    editor.close()
                raise
    server.port_asked = ports[0]
    server.last_seen = time.monotonic()
    server.fill_thumbs = fill_thumbs
    server.editor = editor
    return server


class EditorServer(ThreadingHTTPServer):
    """The page's server plus the film that is open in it (editor; None on
    the Open screen)."""
    editor = None
    fill_thumbs = False
    port_asked = 0            # the port it was asked for; server_address has the one it got
    quit_minutes = 0.0        # quit by itself after this long with no page (0 = never; the .bat sets it)
    last_seen = 0.0           # time.monotonic() of the last request from a page
    page_loads = 0            # times the page itself was loaded: "Open in Edge now" waits for the next one
    opens_browsers = False    # serve() with a browser; never in the tests
    _decided = None           # last_seen when idle_check last kept it running: said once, not every check

    @property
    def previewer(self):
        return self.editor.previewer if self.editor else None

    def handle_error(self, request, client_address):
        """A page that went away while its answer was being sent (a reload, a
        closed tab) is not an error worth printing."""
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        diag.trouble(sys.exc_info()[1], "unexpected, in a request")
        super().handle_error(request, client_address)

    def app_state(self) -> dict:
        editor = self.editor
        return {
            "app": "dvshot", "version": __version__, "open": editor is not None,
            "xml": str(editor.xml_path.resolve()) if editor else None,
            "video": str(editor.previewer.video.resolve()) if editor and editor.previewer else None,
            "unsaved": editor.state()["unsaved"] if editor else False,
            "recent": settings.recent(),
            "cache_folder": str(settings.cache_folder()), "default_cache_folder": str(settings.default_cache_folder()),
            "port": self.server_address[1], "port_asked": self.port_asked, "quit_minutes": self.quit_minutes,
            "autosave": settings.autosave(), "tooltips": settings.tooltips(),
            "diagnostic": settings.diagnostic(), "diagnostic_size": diag.size(),
            "browser": settings.browser(), "browsers": settings.browser_programs(), "page_loads": self.page_loads,
            **settings.tools_state(),
        }

    def idle_check(self, now=None) -> str:
        """Called every few seconds when quit_minutes is set. With no request
        from a page for that long (every open tab asks every 30 seconds):
          "quit"  nothing unsaved, or Settings' auto-save saved the project first
                  (Save project, not an export)
          "keep"  unsaved edits and auto-save off, or the save failed: keep
                  running, so opening the page again brings the edits back
          "wait"  a page is still there, or Analyse / finding shots is running
        A kept editor is not asked again until a page has come and gone."""
        if not self.quit_minutes:
            return "wait"
        now = time.monotonic() if now is None else now
        editor = self.editor
        if (now - self.last_seen < self.quit_minutes * 60 or self.new_film_progress["running"]
                or (editor and editor.analysis["running"])):
            return "wait"
        if self._decided == self.last_seen:
            return "keep"
        if editor and editor.state()["unsaved"]:
            self._decided = self.last_seen
            if not settings.autosave():
                settings.log(f"no tab open for {self.quit_minutes:g} min: kept running, "
                             f"{editor.xml_path.name} has unsaved edits (auto-save is off in Settings)")
                return "keep"
            try:
                saved = editor.save_project()
            except Exception as error:            # noqa: BLE001  any failure: keep the edits, keep running
                settings.log(f"no tab open for {self.quit_minutes:g} min: auto-save failed, kept running: {error}")
                return "keep"
            settings.log(f"no tab open for {self.quit_minutes:g} min: saved the project {saved['path']}, then quit")
            return "quit"
        settings.log(f"no tab open for {self.quit_minutes:g} min: quit")
        return "quit"

    def open_film(self, xml, video=None) -> None:
        """Open another film. The one that was open is closed only after the
        new one has loaded, so a bad file leaves everything as it was."""
        if Path(xml).suffix.lower() == project.SUFFIX:       # a saved project (Save Project)
            if settings.is_network_path(xml):
                raise BadRequest(ON_A_SHARE.format("project"))
            try:
                data = project.read(xml)
            except ProjectError as error:
                raise BadRequest(str(error)) from error
            if video is None and data.get("video"):
                video = Path(data["video"])
                if not video.is_file():
                    raise BadRequest(f"The project's video was not found: {video}. Choose the video with the project.")
            self._refuse_video(video)
            source = Path(data["source"])
            if settings.is_network_path(source):             # copied here from a share: Export goes beside the project
                source = Path(xml).with_name(source.name)
            try:
                fresh = Editor(source, video, self.fill_thumbs, project_data=data, project_file=Path(xml))
            except (ProjectError, DvXmlError) as error:
                raise BadRequest(str(error)) from error
        else:
            self._refuse_video(video)
            try:
                metadata = metadata_file(xml, video)
            except (rpu.RpuError, NewFilmError, PreviewError) as error:
                raise BadRequest(str(error)) from error
            fresh = Editor(metadata, video, self.fill_thumbs)
        old, self.editor = self.editor, fresh
        diag.film(fresh)
        settings.add_recent(xml, video)
        if old:
            old.close()

    @staticmethod
    def _refuse_video(video) -> None:
        problem = settings.video_problem(video) if video else None
        if problem:
            raise BadRequest(problem)

    new_film_progress = {"running": False, "stage": "", "done": 0, "total": 0}

    def new_film_offer(self, video: Path) -> dict:
        """A video with no XML: what the page needs to offer finding its shots."""
        self._refuse_video(video)
        newfilm.refuse_share(video)
        ffmpeg = settings.ffmpeg()
        if ffmpeg is None:
            raise BadRequest(settings.missing("ffmpeg"))
        facts = newfilm.video_facts(ffmpeg, video)
        if facts["dolby_vision"]:
            raise BadRequest("This video carries Dolby Vision but no XML was found for it. Extract its RPU "
                             "(dovi_tool extract-rpu) and open the RPU with the video.")
        return {**self.app_state(), "new_film": {
            "video": str(video.resolve()), "mastering": facts["mastering"] or newfilm.DEFAULT_MASTERING,
            "mastering_from_video": facts["mastering"] is not None,
            "masterings": [{"id": key, "name": name} for key, name in newfilm.MASTERING.items()]}}

    def new_film(self, body: dict) -> dict:
        """Find the shots of a video with no XML with madVR, write the new film's
        XML beside it (newfilm.make) and open it."""
        video, mastering = body.get("video"), body.get("mastering")
        if not isinstance(video, str) or not Path(video).is_file():
            raise BadRequest(f"File not found: {video}")
        diag.know(video)
        if isinstance(mastering, bool) or mastering not in newfilm.MASTERING:
            raise BadRequest("mastering must be one of " + ", ".join(str(m) for m in newfilm.MASTERING))
        if self.new_film_progress["running"]:
            raise BadRequest("Shots are already being found for a video.")
        self.new_film_progress = {"running": True, "stage": "starting", "done": 0, "total": 0}
        tell = lambda stage, done, total: self.new_film_progress.update(stage=stage, done=done, total=total)
        try:
            xml = newfilm.make(Path(video), mastering, tell)
        except NewFilmError as error:
            raise BadRequest(str(error)) from error
        finally:
            self.new_film_progress = {**self.new_film_progress, "running": False}
        self.open_film(xml, Path(video))
        return self.app_state()

    def open_from_page(self, body: dict) -> dict:
        """The page's Open button: an XML, a video, or both. One alone is
        paired with its partner when that can be found."""
        given = [body.get(key) for key in ("xml", "video") if isinstance(body.get(key), str) and body.get(key).strip()]
        if not given:
            raise BadRequest("Choose a Dolby Vision XML (and the ProRes it belongs to).")
        diag.know(*given)
        saved = next((Path(p.strip().strip('"')) for p in given if p.strip().strip('"').lower().endswith(project.SUFFIX)), None)
        if saved is not None:                              # a project knows its own video
            if not saved.is_file():
                raise BadRequest(f"File not found: {saved}")
            other = next((Path(p.strip().strip('"')) for p in given if Path(p.strip().strip('"')) != saved), None)
            self.open_film(saved, other)
            return self.app_state()
        xml, video = settings.pair(given)
        if xml is None:
            if video is not None and video.is_file():
                return self.new_film_offer(video)           # no XML: offer to find the shots with madVR
            raise BadRequest("No Dolby Vision XML was found for that video. Choose its XML as well.")
        if not xml.is_file():
            raise BadRequest(f"File not found: {xml}")
        if video is not None and not video.is_file():
            raise BadRequest(f"File not found: {video}")
        self.open_film(xml, video)
        return self.app_state()

    def change_recent(self, body: dict) -> dict:
        """The Open screen's Recent list: {"remove": path} takes one film off
        it, {"clear": true} empties it. Only the list changes, never a file."""
        if body.get("clear") is True:
            settings.remove_recent(None)
        elif isinstance(body.get("remove"), str) and body["remove"].strip():
            settings.remove_recent(body["remove"])
        else:
            raise BadRequest('give {"remove": path} or {"clear": true}')
        return self.app_state()

    def thumb_cache(self, body: dict) -> dict:
        """Settings' thumbnail cache: {} reports its size, {"clear": "unused"}
        or {"clear": "all"} removes cache folders (cache.py). The open film's
        folder is kept: Clear thumbnails does that one."""
        root = settings.cache_folder()
        keep = self.editor.previewer.thumb_folder if self.editor and self.editor.previewer else None
        how = body.get("clear")
        if how not in (None, "unused", "all"):
            raise BadRequest('clear must be "unused" or "all"')
        gone = cache.clear(root, how == "unused", keep) if how else None
        return {"folder": str(root), **cache.report(root, keep), "removed": gone}

    def change_settings(self, body: dict) -> dict:
        if "cache_folder" in body:
            if not isinstance(body["cache_folder"], str):
                raise BadRequest("cache_folder must be text")
            settings.set_cache_folder(body["cache_folder"])
            editor = self.editor
            if editor and editor.thumbs:              # the open film moves to the new folder at once
                editor.previewer.use_cache(settings.cache_folder())
                editor.thumbs.restart()
        moved = False
        if "cpu_only" in body:                    # same pictures and numbers, only where they are worked out
            if not isinstance(body["cpu_only"], bool):
                raise BadRequest("cpu_only must be true or false")
            settings.set_cpu_only(body["cpu_only"])
        if "tooltips" in body:                    # the page's own hover texts
            if not isinstance(body["tooltips"], bool):
                raise BadRequest("tooltips must be true or false")
            settings.set_tooltips(body["tooltips"])
        if "diagnostic" in body:                  # keep a diagnostic log (diag.py)
            if not isinstance(body["diagnostic"], bool):
                raise BadRequest("diagnostic must be true or false")
            if body["diagnostic"] != settings.diagnostic():
                diag.note("the log was turned off")          # written only if it was on
                settings.set_diagnostic(body["diagnostic"])
                diag.begin("the log was turned on")
                if self.editor:
                    diag.film(self.editor)
        if "autosave" in body:                    # save before quitting by itself
            if not isinstance(body["autosave"], bool):
                raise BadRequest("autosave must be true or false")
            settings.set_autosave(body["autosave"])
        if "browser" in body:                     # where the page opens next time ("Open in ... now" is its own request)
            if not isinstance(body["browser"], str):
                raise BadRequest("browser must be text")
            settings.set_browser(body["browser"])
        if "madvr" in body:                       # only used to find shots: nothing to restart
            if not isinstance(body["madvr"], str):
                raise BadRequest("madvr must be text")
            settings.set_madvr(body["madvr"])
        for key, change in (("tools_folder", settings.set_tools_folder), ("ffmpeg", settings.set_ffmpeg)):
            if key in body:
                if not isinstance(body[key], str):
                    raise BadRequest(f"{key} must be text")
                before = settings.tools_state()[key]
                change(body[key])
                moved = moved or settings.tools_state()[key] != before
        if moved and self.editor and self.editor.thumbs:      # thumbnails that failed for want of a tool are tried again
            self.editor.thumbs.restart()
        return self.app_state()

    def open_browser(self, body: dict) -> dict:
        """Settings' "Open in Edge now": the same page in the chosen browser.
        Answers the page-load count before it, so the old tab can wait for the
        new page to arrive before it steps aside. The tests never open one."""
        loads = self.page_loads
        if self.opens_browsers:
            settings.open_page(f"http://127.0.0.1:{self.server_address[1]}/")
        return {"loads": loads, "name": settings.browser_name()}

    def change_log(self, body: dict) -> dict:
        """Settings' diagnostic log: {"delete": true} removes it."""
        if body.get("delete") is not True:
            raise BadRequest('give {"delete": true}')
        diag.delete()
        diag.begin("the log was emptied")            # only if it is on
        return self.app_state()

    def quit(self, body: dict) -> dict:
        """Stop the editor (the page's Quit button). The request handler sends
        this answer first and only then starts the stop (see do_POST): started
        from here, the program could end before the answer had left."""
        return {"stopping": True}


def browse(body: dict) -> dict:
    """Show the normal Windows file picker and return what was chosen ('' if
    cancelled). It runs as its own small program so the window system never
    has to share a thread with the page's server."""
    kind = body.get("kind")
    if kind not in PICKERS:
        raise BadRequest("kind must be one of " + ", ".join(PICKERS))
    start = body.get("start") if isinstance(body.get("start"), str) else ""
    result = subprocess.run(browse_command(kind, start), capture_output=True, text=True, encoding="utf-8",
                            errors="replace", creationflags=NO_WINDOW, timeout=600)
    return {"path": result.stdout.strip()}


PICKERS = {
    "xml": 'askopenfilename(title="Dolby Vision XML or RPU", filetypes=[("Dolby Vision XML, RPU or project", "*.xml *.bin *.rpu *.dvshot"), ("All files", "*.*")], initialdir=start)',
    "video": 'askopenfilename(title="ProRes video", filetypes=[("Video", "*.mov *.mxf"), ("All files", "*.*")], initialdir=start)',
    "folder": 'askdirectory(title="Thumbnail cache folder", initialdir=start)',
    "tools": 'askdirectory(title="Folder with the Dolby tools (cm_offline.exe)", initialdir=start)',
    "ffmpeg": 'askopenfilename(title="ffmpeg.exe", filetypes=[("ffmpeg", "ffmpeg.exe"), ("Programs", "*.exe")], initialdir=start)',
    "madvr": 'askopenfilename(title="madVR madMeasureHDR.exe", filetypes=[("madMeasureHDR", "madMeasureHDR.exe"), ("Programs", "*.exe")], initialdir=start)',
    "browser": 'askopenfilename(title="Browser to open the editor in", filetypes=[("Programs", "*.exe")], initialdir=start)',
}


def browse_command(kind: str, start: str = "") -> list[str]:
    folder = start if start and Path(start).is_dir() else (str(Path(start).parent) if start and Path(start).parent.is_dir() else "")
    code = ("import sys, tkinter\n"
            "from tkinter.filedialog import askopenfilename, askdirectory\n"
            "start = sys.argv[1] or None\n"
            "root = tkinter.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
            f"path = {PICKERS[kind]}\n"
            "sys.stdout.reconfigure(encoding='utf-8'); print(path or '')\n")
    return [sys.executable.replace("pythonw.exe", "python.exe"), "-c", code, folder]


def serve(xml=None, video=None, port=8765, browser: bool = True, quit_minutes: float = 0) -> None:
    """Run the editor until it is stopped (Ctrl+C, the page's Quit button, or
    quit_minutes with no tab open: EditorServer.idle_check). port: one port,
    or a list to try in turn (make_server). The port it got is written to
    settings.port_file() while it runs."""
    diag.begin("started")
    diag.watch_threads()
    server = make_server(xml, port, video, fill_thumbs=True)
    if server.editor:
        diag.film(server.editor)
    server.quit_minutes = quit_minutes
    if xml:
        settings.add_recent(xml, video)
    got = server.server_address[1]
    address = f"http://127.0.0.1:{got}/"
    print(f"DoVi Shot Editor: {address}   (Ctrl+C or the page's Quit button to stop)", flush=True)
    if got != server.port_asked:
        settings.log(f"port {server.port_asked} is in use: the editor is at {address}")
    port_file = settings.port_file()
    try:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        port_file.write_text(str(got), encoding="utf-8")
    except OSError:
        pass
    stopping = threading.Event()

    def watch():
        while not stopping.wait(10):
            if server.idle_check() == "quit":
                server.shutdown()
                return

    if quit_minutes:
        threading.Thread(target=watch, daemon=True).start()
    server.opens_browsers = browser
    if browser:
        settings.open_page(address)       # Settings' browser, else the one Windows has as the default
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.server_close()
        if server.editor:
            server.editor.close()
        try:
            if port_file.read_text(encoding="utf-8").strip() == str(got):   # another editor may have taken it over
                port_file.unlink()
        except OSError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="DoVi Shot Editor (local page)")
    parser.add_argument("xml", nargs="?", help="Dolby Vision XML (4.0.2, or 2.0.5 converted) or RPU (.bin / .rpu, with --video) (left out: the page starts on its Open screen)")
    parser.add_argument("--video", help="the PQ ProRes this metadata belongs to (for the picture)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="do not open the page")
    args = parser.parse_args()
    try:
        serve(args.xml, args.video, args.port, not args.no_browser)
    except (DvXmlError, PreviewError, rpu.RpuError, NewFilmError) as error:
        raise SystemExit(f"error: {error}")
    except OSError as error:
        raise SystemExit(f"error: port {args.port} is in use by another program, or kept by Windows ({error}). "
                         "Try --port with another number.")


if __name__ == "__main__":
    main()
