"""Still preview: one frame of the user's ProRes, mapped by Dolby's
cm_offline with the CURRENT metadata, turned into a JPEG the browser can show.

How one still is made:
  1. the metadata is written to a temporary XML (so later edits are previewed
     without touching the user's file),
  2. cm_offline renders that single frame for the chosen target display to an
     8-bit TIFF,
  3. ffmpeg turns the TIFF into a JPEG, and the TIFF is deleted.

Results are kept in memory, keyed by (metadata, frame, target), so coming back
to a frame costs nothing. One big picture is rendered at a time.

Thumbnails for the shot strip are made many at a time: cm_offline takes a list
of frames in one run, which costs a fraction of one run per frame. A
thumbnail shows the whole frame: no shot's Level 5 is applied. A
thumbnail run maps a small picture, not the 4K frame: cm_offline's --resize,
with a copy of the metadata whose ImageAspectRatio is the canvas (cm_offline
only resizes to that ratio). That is about 3x faster and looks the same. The
TIFF is asked for at the same small size (--output-format "u8 480x270"); a
cm_offline that refuses that centres the small picture in a full-size TIFF,
and ffmpeg cuts it out. One ffmpeg turns all of a run's TIFFs into JPEGs.
Several runs may go at once (server.ThumbMaker decides how many). They are
also kept on disk (DVSHOT_CACHE, default %LOCALAPPDATA%\\dvshot\\thumbs), so a
film opened again shows its strip at once.

Tool locations: see settings.py (the user's choice in Settings, else the
DV_TOOLS / FFMPEG environment variables, else the PATH).
"""
from __future__ import annotations

import hashlib
import itertools
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

from . import diag, plainpath

KEEP_STILLS = 300          # about 45 MB of JPEGs at 1080p
KEEP_HDR_STILLS = 4        # 16-bit PNGs: about 7.5 MB each at 1080p, 29 MB at 2160
KEEP_THUMBS = 6000         # small pictures for the shot strip, a few KB each
THUMB_WIDTH = 192
THUMB_RENDER_WIDTH = 480   # what cm_offline maps for a thumbnail (--resize)
# How a thumbnail run asks for its pictures, best first: a small picture in a
# small TIFF, a small picture in a full-size TIFF, the whole frame.
THUMB_WAYS = ("small", "resize", "full")
WORK_PREFIX = "dvshot_preview_"
LOCK_NAME = "in_use.lock"
STALE_SECONDS = 3600
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class PreviewError(Exception):
    """A still could not be made; the message is safe to show on the page."""


def find_tools() -> tuple[Path, Path]:
    """Return (cm_offline, ffmpeg) or raise PreviewError naming what is missing."""
    from . import settings
    cm_offline, ffmpeg = settings.tool("cm_offline"), settings.ffmpeg()
    if cm_offline is None:
        raise PreviewError(settings.missing("cm_offline"))
    if ffmpeg is None:
        raise PreviewError(settings.missing("ffmpeg"))
    return cm_offline, ffmpeg


def cpu_only() -> bool:
    """Settings' "CPU only": cm_offline is told not to use CUDA."""
    from .settings import cpu_only as chosen
    return chosen()


def cache_name(video) -> str:
    """The cache folder of a video file: its path, size and date, so a changed
    file gets new thumbnails."""
    video = Path(video)
    info = video.stat()
    return hashlib.sha1(f"{video.resolve()}|{info.st_size}|{info.st_mtime_ns}".encode("utf-8")).hexdigest()[:16]


def _note_video(folder: Path, video: Path) -> None:
    """video.txt: which video a cache folder belongs to (cache.py uses it to
    find folders no film needs any more)."""
    try:
        (folder / "video.txt").write_text(str(video.resolve()), encoding="utf-8")
    except OSError:
        pass                                     # only a help for Clear cache, never a reason to fail


def cache_root() -> Path:
    """Where thumbnails are kept between runs (the user's setting, see settings.py)."""
    from .settings import cache_folder
    return cache_folder()


def usable_cores() -> int:
    """CPU threads this process may use (fewer than the machine has if it
    was started with an affinity)."""
    return getattr(os, "process_cpu_count", os.cpu_count)() or 1


_ASPECT = re.compile(r"<((?:\w+:)?(Canvas|Image)AspectRatio)>([^<]*)</\1>")
LEVEL5 = re.compile(r"\s*<((?:\w+:)?Level5)\b[^>]*>.*?</\1>", re.S)


def thumb_metadata(xml_text: str) -> tuple[str, tuple[int, int] | None]:
    """The metadata for a thumbnail run and the --resize size. A thumbnail
    shows the whole frame, no Level 5 applied: every shot's Level 5 is
    taken out (cm_offline moves
    and crops a shot whose Level 5 differs from the film's ratio), and the
    film's ImageAspectRatio is set to its canvas, which is also the only ratio
    cm_offline will --resize to. Size None when the ratios cannot be read:
    no resize then."""
    text = LEVEL5.sub("", xml_text)
    found = {m.group(2): m for m in _ASPECT.finditer(text)}
    try:
        canvas = float(found["Canvas"].group(3))
        image = found["Image"]
    except (KeyError, ValueError):
        return text, None
    if canvas <= 0:
        return text, None
    size = (THUMB_RENDER_WIDTH, round(THUMB_RENDER_WIDTH / canvas))
    return text[:image.start(3)] + found["Canvas"].group(3) + text[image.end(3):], size


def hdr_png_options(colour: dict | None) -> list[str] | None:
    """ffmpeg options that turn a target's 16-bit TIFF into a 16-bit PNG
    tagged as BT.2100 PQ (the PNG cICP chunk, which Chrome and Edge show as
    HDR). A PQ target is written as it is. The 100-nit BT.1886 target is put
    into PQ with the BT.1886 EOTF (its own black and peak), so it shows at
    its 100 nits beside the HDR master, as Resolve's tone mapping preview
    does in a PQ viewer. None for any other kind of target (it stays SDR)."""
    if not colour:
        return None
    primaries = {0.64: "bt709", 0.68: "smpte432", 0.708: "bt2020"}.get(round(colour["red_x"], 3))
    if primaries is None or abs(colour["white_x"] - 0.3127) > 0.001:
        return None
    if colour["eotf"] == "pq":
        lut = ""
    elif colour["eotf"] == "gamma_bt1886":
        peak, black = colour["peak"], max(colour["min"], 0.0)
        span = peak ** (1 / 2.4) - black ** (1 / 2.4)
        a, b = span ** 2.4, black ** (1 / 2.4) / span
        m1, m2, c1, c2, c3 = 2610 / 16384, 2523 / 4096 * 128, 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
        y = f"pow({a:.10g}*pow(max(val/maxval+{b:.10g}\\,0)\\,2.4)/10000\\,{m1:.10g})"
        expr = f"maxval*pow(({c1:.10g}+{c2:.10g}*{y})/(1+{c3:.10g}*{y})\\,{m2:.10g})"
        lut = f"lutrgb=r='{expr}':g='{expr}':b='{expr}',"
    else:
        return None
    # setparams, not -color_trc and friends: only frame properties reach the PNG's cICP chunk
    tags = f"setparams=color_primaries={primaries}:color_trc=smpte2084:colorspace=gbr:range=pc"
    return ["-vf", f"{lut}{tags},format=rgb48be", "-compression_level", "1"]


def cm_offline_command(cm_offline, xml, rate: tuple[int, int], target: int, frame, video, pattern,
                       cpu_only: bool = False, resize: tuple[int, int] | None = None, small: bool = False,
                       depth: str = "u8") -> list[str]:
    """The exact command. `frame` is one frame number or a list of them (one
    run then makes them all). With `small` the TIFF itself has the `resize`
    size too, not the video's. Kept separate so it can be read and tested."""
    frames = ",".join(str(int(f)) for f in frame) if isinstance(frame, (list, tuple)) else str(frame)
    return [
        str(cm_offline), "-m", str(xml), "-r", f"{rate[0]}/{rate[1]}",
        "--targ", str(target), "-f", frames,
        "--output-format", f"{depth} {resize[0]}x{resize[1]}" if small and resize else depth,   # 8 (or 16)-bit RGB TIFF
        *(["--cpu-only"] if cpu_only else []),
        *(["--resize", str(resize[0]), str(resize[1])] if resize else []),
        str(video), str(pattern),
    ]


class Previewer:
    def __init__(self, video, rate: tuple[int, int]):
        self.video = Path(video)
        if not self.video.is_file():
            raise PreviewError(f"video not found: {self.video}")
        self.rate = rate
        self._remove_stale_folders()
        self._work = Path(tempfile.mkdtemp(prefix=WORK_PREFIX, dir=plainpath.temp_root()))
        self.for_tools = plainpath.StandIn(self.video, self._work, PreviewError)      # the video as Dolby's tools can read it
        # Held open for as long as this editor runs: Windows will not delete an
        # open file, which is how another start can tell this folder is in use.
        self._in_use = open(self._work / LOCK_NAME, "w")
        self._lock = threading.Lock()
        self._stills: OrderedDict[tuple, bytes] = OrderedDict()
        self._hdr_stills: OrderedDict[tuple, bytes] = OrderedDict()   # the same keys, 16-bit PQ PNGs
        self._thumbs: OrderedDict[tuple, bytes] = OrderedDict()
        self._thumb_lock = threading.Lock()      # the folder: clearing or moving it
        self._thumb_generation = 0               # a clear makes older runs' pictures stale
        self._thumb_ids = itertools.count()
        self.thumb_way = THUMB_WAYS[0]           # moves on if this cm_offline cannot do it for this film
        self._thumb_memory = threading.Lock()
        self.renders = 0               # how many times cm_offline ran for a big picture
        self.thumb_runs = 0            # how many times it ran for thumbnails
        self.stills_waiting = 0        # big pictures asked for and not yet made
        # Thumbnails on disk, one folder per video file (path, size and date).
        self._cache_name = cache_name(self.video)
        self.thumb_folder = cache_root() / self._cache_name
        self.thumb_folder.mkdir(parents=True, exist_ok=True)
        _note_video(self.thumb_folder, self.video)

    @staticmethod
    def _remove_stale_folders() -> None:
        """A run that was killed (not stopped with Ctrl+C) cannot tidy up, so
        each start removes the preview folders no running editor is using."""
        for folder in Path(plainpath.temp_root() or tempfile.gettempdir()).glob(WORK_PREFIX + "*"):
            try:
                if not folder.is_dir():
                    continue
                lock = folder / LOCK_NAME
                if lock.exists():
                    lock.unlink()          # fails while its editor is running
                elif time.time() - folder.stat().st_mtime <= STALE_SECONDS:
                    continue               # no marker and recent: leave it alone
                plainpath.remove_junction(folder)
                shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                pass

    # The tools are looked up when they are used, not once at the start: a film
    # opens without them, and a change in Settings counts at once.
    @property
    def cm_offline(self) -> Path:
        return find_tools()[0]

    @property
    def ffmpeg(self) -> Path:
        return find_tools()[1]

    def close(self) -> None:
        self._in_use.close()
        plainpath.remove_junction(self._work)
        shutil.rmtree(self._work, ignore_errors=True)

    def _run(self, command: list[str], what: str) -> None:
        run = diag.Run(command[0])
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        run.end(result.returncode, result.stdout + result.stderr)
        if result.returncode != 0:
            lines = [line for line in (result.stdout + result.stderr).splitlines() if "ERROR" in line.upper()]
            detail = lines[-1].split("ERROR", 1)[-1].strip(" :") if lines else f"exit code {result.returncode}"
            raise PreviewError(f"{what} failed: {detail}")

    def raw_frame(self, frame: int, gamma: float, hdr: bool = False) -> bytes:
        """Check blanking: JPEG bytes of one frame straight
        from the video, full size, no mapping. gamma above 1 lifts the dark
        parts the way DoVi_Scripts' manual L5 check does (AvsPmod with
        Levels(0, 2.5, 255, 0, 255)), so a dark picture edge stands out from
        the black bars; black itself stays black. Only the brightness channel
        is lifted (ffmpeg lutyuv gammaval)."""
        seconds = frame * self.rate[1] / self.rate[0]
        lift = f"lutyuv=y='gammaval({1 / gamma:.6f})'," if gamma != 1 else ""
        if hdr:
            # The Picture window with tone mapping off, as a 16-bit PQ PNG
            # (BT.2020, like the ProRes), tagged so the browser shows it as HDR.
            out = ["-vf", lift + "scale=in_color_matrix=bt2020:out_range=pc,setparams=color_primaries=bt2020:"
                   "color_trc=smpte2084:colorspace=gbr:range=pc,format=rgb48be", "-compression_level", "1",
                   "-f", "image2pipe", "-c:v", "png", "pipe:1"]
        else:
            out = ["-vf", lift + "format=yuvj444p", "-q:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
        run = diag.Run(self.ffmpeg)
        result = subprocess.run(
            [str(self.ffmpeg), "-nostdin", "-hide_banner", "-v", "error", "-ss", f"{seconds:.6f}", "-i", str(self.video),
             "-frames:v", "1", "-map", "0:v:0", *out],
            capture_output=True, creationflags=NO_WINDOW)
        run.end(result.returncode, result.stderr)
        if result.returncode != 0 or not result.stdout:
            detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
            raise PreviewError("ffmpeg failed: " + (detail[-1] if detail else f"exit code {result.returncode}"))
        return result.stdout

    def still(self, xml_text: str, frame: int, target: int, hdr: list[str] | None = None) -> tuple[bytes, float]:
        """JPEG bytes of one mapped frame, and the seconds it took (0 if cached).
        With hdr (hdr_png_options of the target) a 16-bit PQ PNG instead; the
        same run keeps the JPEG too, so the SDR picture and the scopes then
        come from memory."""
        digest = hashlib.sha1(xml_text.encode("utf-8")).hexdigest()[:16]
        key = (digest, int(frame), int(target))
        self.stills_waiting += 1
        try:
            with self._lock:
                store = self._hdr_stills if hdr else self._stills
                if key in store:
                    store.move_to_end(key)
                    return store[key], 0.0

                started = time.perf_counter()
                data, png = self._render(xml_text, digest, frame, target, hdr=hdr)
                self._stills[key] = data
                self._stills.move_to_end(key)
                while len(self._stills) > KEEP_STILLS:
                    self._stills.popitem(last=False)
                if png is not None:
                    self._hdr_stills[key] = png
                    while len(self._hdr_stills) > KEEP_HDR_STILLS:
                        self._hdr_stills.popitem(last=False)
                return (png if hdr else data), time.perf_counter() - started
        finally:
            self.stills_waiting -= 1

    # -- thumbnails ---------------------------------------------------------
    # `signature` stands for the metadata of that frame's shot alone, so an
    # edit to one shot does not throw away the thumbnails of all the others.
    def _thumb_file(self, signature: str, frame: int, target: int) -> Path:
        return self.thumb_folder / f"{int(frame):07d}_{int(target)}_{signature[:24]}.jpg"

    def thumb_cached(self, signature: str, frame: int, target: int) -> bytes | None:
        """The thumbnail if it was made before (this run or an earlier one)."""
        key = (signature, int(frame), int(target))
        with self._thumb_memory:
            if key in self._thumbs:
                self._thumbs.move_to_end(key)
                return self._thumbs[key]
        try:
            data = self._thumb_file(signature, frame, target).read_bytes()
        except OSError:
            return None
        self._remember(key, data)
        return data

    def _remember(self, key: tuple, data: bytes) -> None:
        with self._thumb_memory:
            self._thumbs[key] = data
            while len(self._thumbs) > KEEP_THUMBS:
                self._thumbs.popitem(last=False)

    def render_thumbs(self, xml_text: str, items: list[tuple[int, str]], target: int) -> int:
        """Make the thumbnails of several frames in ONE cm_offline run. Several
        of these may run at once. items: (frame, signature of its shot).
        Returns how many were made."""
        todo = {int(frame): signature for frame, signature in items
                if self.thumb_cached(signature, frame, target) is None}
        if not todo:
            return 0
        generation = self._thumb_generation
        stem = f"thumbs_{next(self._thumb_ids)}_{int(target)}"
        xml = self._work / f"{stem}.xml"
        tiffs = {frame: self._work / f"{stem}_{frame:07d}.tiff" for frame in todo}
        try:
            text, size = thumb_metadata(xml_text)
            xml.write_text(text, encoding="utf-8", newline="")
            ways = THUMB_WAYS[THUMB_WAYS.index(self.thumb_way):] if size else THUMB_WAYS[-1:]
            for way in ways:
                try:
                    self._map_thumbs(xml, target, todo, size, way)
                    break
                except PreviewError:
                    if way == ways[-1]:
                        raise
            if size:
                self.thumb_way = way             # this one worked where the ones before it did not
            self.thumb_runs += 1
            shape = (f"crop='min(iw,{size[0]})':'min(ih,{size[1]})'," if way == "resize" else "") + f"scale={THUMB_WIDTH}:-2"

            # One ffmpeg for the whole run: the TIFFs, in frame order, numbered from 0.
            frames = sorted(todo)
            for number, frame in enumerate(frames):
                if not tiffs[frame].is_file():
                    raise PreviewError(f"cm_offline wrote no picture for frame {frame}")
                os.replace(tiffs[frame], self._work / f"{stem}_n{number:05d}.tiff")
            self._run([str(self.ffmpeg), "-nostdin", "-v", "error", "-y", "-f", "image2", "-start_number", "0",
                       "-i", str(self._work / f"{stem}_n%05d.tiff"), "-vf", shape, "-q:v", "2",
                       "-start_number", "0", str(self._work / f"{stem}_n%05d.jpg")], "ffmpeg")
            made = [(self._work / f"{stem}_n{number:05d}.jpg").read_bytes() for number in range(len(frames))]
            with self._thumb_lock:
                if generation == self._thumb_generation:   # else cleared meanwhile: made before the clear
                    for number, frame in enumerate(frames):
                        out = self._thumb_file(todo[frame], frame, target)
                        os.replace(self._work / f"{stem}_n{number:05d}.jpg", out)      # written whole, then named
                        self._remember((todo[frame], frame, int(target)), made[number])
        finally:
            xml.unlink(missing_ok=True)
            for left in self._work.glob(f"{stem}_*"):
                left.unlink(missing_ok=True)
        return len(todo)

    def _map_thumbs(self, xml: Path, target: int, todo: dict, size, way: str) -> None:
        with self.for_tools as video:
            self._run(cm_offline_command(self.cm_offline, xml, self.rate, target, sorted(todo), video,
                                         xml.with_name(xml.stem + "_#######.tiff"), cpu_only(),
                                         size if way != "full" else None, way == "small"), "cm_offline")

    def use_cache(self, root) -> None:
        """Keep this video's thumbnails under another cache folder from now on.
        What is in the old folder stays there."""
        with self._thumb_lock:
            self._thumb_generation += 1
            folder = Path(root) / self._cache_name
            folder.mkdir(parents=True, exist_ok=True)
            _note_video(folder, self.video)
            with self._thumb_memory:
                self._thumbs.clear()
            self.thumb_folder = folder

    def clear_thumbs(self) -> int:
        """Forget this video's thumbnails, in memory and on disk. A run that is
        going on keeps none of its pictures. Returns how many files were removed."""
        with self._thumb_lock:
            self._thumb_generation += 1
            with self._thumb_memory:
                self._thumbs.clear()
            removed = 0
            for file in self.thumb_folder.glob("*.jpg"):
                file.unlink(missing_ok=True)
                removed += 1
            return removed

    def thumb(self, xml_text: str, frame: int, target: int, signature: str) -> bytes:
        """One thumbnail, made now if it is not there yet."""
        self.render_thumbs(xml_text, [(frame, signature)], target)
        return self.thumb_cached(signature, frame, target)

    def _render(self, xml_text: str, digest: str, frame: int, target: int, width: int | None = None,
                hdr: list[str] | None = None):
        """Run cm_offline for one frame; call with the lock held. Returns
        (JPEG, None), or with hdr (JPEG, 16-bit PQ PNG) from one 16-bit run."""
        xml = self._work / f"{digest}.xml"
        if not xml.exists():
            for old in self._work.glob("*.xml"):      # metadata changed: old copies are no use
                if not old.name.startswith("thumbs_"):   # a thumbnail run's own copy is in use
                    old.unlink(missing_ok=True)
            xml.write_text(xml_text, encoding="utf-8", newline="")
        stem = f"{digest}_{target}"
        tiff = self._work / f"{stem}_{int(frame):07d}.tiff"
        jpeg = self._work / f"{stem}_{int(frame):07d}.jpg"
        png = self._work / f"{stem}_{int(frame):07d}.png"
        size = ["-vf", f"scale={width}:-2"] if width else []
        try:
            with self.for_tools as video:
                self._run(cm_offline_command(self.cm_offline, xml, self.rate, target, frame, video,
                                             self._work / f"{stem}_#######.tiff", cpu_only(),
                                             depth="u16" if hdr else "u8"), "cm_offline")
            if not tiff.is_file():
                raise PreviewError(f"cm_offline wrote no picture for frame {frame} (is it past the end of the video?)")
            self._run([str(self.ffmpeg), "-v", "error", "-y", "-i", str(tiff), *size, "-q:v", "2", str(jpeg),
                       *([*hdr, str(png)] if hdr else [])], "ffmpeg")
            data = jpeg.read_bytes()
            made = png.read_bytes() if hdr else None
        finally:
            tiff.unlink(missing_ok=True)
            jpeg.unlink(missing_ok=True)
            png.unlink(missing_ok=True)
        self.renders += 1
        return data, made
