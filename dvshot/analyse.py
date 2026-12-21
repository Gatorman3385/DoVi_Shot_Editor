"""Analyse shots again with Dolby's cm_analyze, after their cuts changed.

A shot's Level 1 (how dark, how bright, the average) describes the frames of
that shot. When cuts are removed, added or moved the stored numbers no longer
describe the shot, so the editor asks cm_analyze to measure just those shots.

Each shot is measured on its picture only, without its black bars, the way
DaVinci Resolve's output blanking does it (tested 2026-12-08: Resolve 20,
tuning 1, 59 shots, every shot within 0.0003 PQ of a physically cropped
picture; cm_analyze's own --letterbox read the maximum high). So the frames of
a letterboxed shot are first cut out of the video and cropped, with ffmpeg,
into a ProRes piece:

    ffmpeg -ss <first frame's time> -i <video> -frames:v <n> -vf crop=...
           -c:v prores_ks -profile:v 3 -qscale:v 1 ...   (q1: a second ProRes
           generation; q4 read L1 max 0.8 nits low on average, q1 0.2)

and that piece is analysed with the edited XML as the shot list:

    cm_analyze -s <the edited XML> --frame-offset <first frame> -f 0-<n-1>
               -m <mastering display> -r <frame rate> --analysis-tuning <n>
               --source-format "pq bt2020" <piece> <out.xml>

The shots come back numbered from 0 inside the piece. A shot with no bars is
analysed straight from the video (-f <first>-<last>). A shot's picture shape is
its own Level 5, else the film's ImageAspectRatio.

The video is taken to be PQ in BT.2020 (what the ProRes of this workflow is).
"""
from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path

from . import diag, settings
from .preview import NO_WINDOW, PreviewError

TUNINGS = {0: "Legacy CM4 L1", 1: "Most Highlight Detail / Most Mapping", 2: "More Highlight Detail / More Mapping",
           3: "Balanced", 4: "Less Highlight Detail / Less Mapping", 5: "Least Highlight Detail / Least Mapping"}
SOURCE_FORMAT = "pq bt2020"
_DONE = re.compile(r"Frame (\d+) complete")
_FFMPEG_FRAME = re.compile(rb"frame=(\d+)")
PIECE_FRAMES = 2000          # at most this many frames in one cropped piece, unless one shot is longer


def find_cm_analyze() -> Path:
    tool = settings.tool("cm_analyze")
    if tool is None:
        raise PreviewError(settings.missing("cm_analyze"))
    return tool


def _probe(ffmpeg, video) -> str:
    """What `ffmpeg -i` says about the video (its stderr)."""
    return subprocess.run([str(ffmpeg), "-hide_banner", "-i", str(video)], capture_output=True, text=True,
                          errors="replace", creationflags=NO_WINDOW).stderr


def video_size(ffmpeg, video) -> tuple[int, int]:
    """(width, height) of the video, read with ffmpeg."""
    found = re.search(r"Video:.*?\b(\d{3,5})x(\d{3,5})\b", _probe(ffmpeg, video))
    if not found:
        raise PreviewError(f"could not read the picture size of {Path(video).name}")
    return int(found.group(1)), int(found.group(2))


# Colour tags (found 2026-12-21): cm_analyze reads the video's own tags and
# ignores --source-format where they differ. The same 60 frames gave L1 max
# 0.650 tagged BT.2020, 0.646 tagged P3 and 0.508 with no tags at all (read as
# BT.709). The pieces the editor crops are tagged BT.2020 (crop_command), so a
# wrongly tagged video is also measured two ways. Warn only; the video is the
# user's and is never changed.
EXPECTED_TAGS = ("bt2020nc", "bt2020", "smpte2084")             # matrix / primaries / transfer, as ffmpeg names them
_COLOUR_NAMES = {"bt709", "bt470bg", "smpte170m", "smpte240m", "bt2020nc", "bt2020c", "bt2020", "unknown",
                 "fcc", "ycgco", "gbr", "ictcp", "smpte2085", "chroma-derived-nc", "chroma-derived-c"}
_PLAIN = {"bt709": "BT.709", "bt2020": "BT.2020", "smpte432": "P3 (D65)", "smpte431": "P3 (DCI)",
          "smpte2084": "PQ", "arib-std-b67": "HLG", "bt470bg": "BT.601", "smpte170m": "BT.601"}


def colour_tags(probe: str) -> tuple[str, str, str] | None:
    """(matrix, primaries, transfer) from `ffmpeg -i`'s video line, e.g.
    "yuv422p10le(tv, bt2020nc/bt2020/smpte2084, progressive)"; ffmpeg writes one
    name when all three are the same. None: the video has no colour tags."""
    found = re.search(r"Video:.*?, ([a-z0-9]+)\(([^)]*)\)", probe)
    if not found:
        return None
    for part in (p.strip() for p in found.group(2).split(",")):
        if part.count("/") == 2:
            matrix, primaries, transfer = part.split("/")
            return matrix, primaries, transfer
        if part in _COLOUR_NAMES and part != "unknown":
            return part, part, part
    return None


def colour_note(tags: tuple[str, str, str] | None) -> str | None:
    """The warning for a video not tagged BT.2020 PQ, or None."""
    if tags is None:
        return ("This video has no colour tags. cm_analyze then reads it as BT.709, so Analyse measures it "
                "wrongly. Make the ProRes tagged BT.2020 (PQ).")
    if tuple(tags) == EXPECTED_TAGS:
        return None
    matrix, primaries, transfer = tags
    said = [_PLAIN.get(primaries, primaries) if primaries != "unknown" else "no primaries",
            _PLAIN.get(transfer, transfer) if transfer != "unknown" else "no transfer"]
    if matrix != "bt2020nc":
        said.append(f"{matrix} matrix")
    return (f"This video is tagged {', '.join(said)}, not BT.2020 PQ. cm_analyze reads the tag, so Analyse may "
            f"measure it wrongly. Make the ProRes tagged BT.2020 (PQ).")


def video_colour_note(ffmpeg, video) -> str | None:
    """colour_note for the video, read with ffmpeg."""
    return colour_note(colour_tags(_probe(ffmpeg, video)))


def letterbox(width: int, height: int, image_aspect: float) -> tuple[int, int, int, int]:
    """Black bars (left, right, top, bottom) in pixels around a picture of
    `image_aspect` centred in the frame; the analysis leaves them out."""
    # The file holds the ratios rounded (16:9 is written 1.78): within 1 % of
    # the frame's own shape there are no bars.
    if image_aspect <= 0 or abs(image_aspect - width / height) < 0.01 * width / height:
        return (0, 0, 0, 0)
    if image_aspect > width / height:                     # wider than the frame: bars above and below
        bar = max(round((height - width / image_aspect) / 2), 0)
        return (0, 0, bar, bar)
    bar = max(round((width - height * image_aspect) / 2), 0)
    return (bar, bar, 0, 0)


def even_bars(bars) -> tuple[int, int, int, int]:
    """Bars (left, right, top, bottom) in whole pixels, over-cropped only as
    far as mod 2 needs. The crop takes a little more picture, never leaves a bar line in.
    Left and right: each odd one goes up by 1 (4:2:2 keeps colour for every
    other column, so the crop must start on an even column). Top and bottom:
    4:2:2 keeps colour on every row, so only an odd picture HEIGHT needs a row
    more, taken from the odd side: 276 / 275 -> 276 / 276, 141 / 141 stays.
    (DoVi_Scripts rounds every odd offset up instead.)"""
    left, right, top, bottom = (math.ceil(b - 1e-6) for b in bars)
    left, right = left + left % 2, right + right % 2
    if (top + bottom) % 2:
        if bottom % 2:
            bottom += 1
        else:
            top += 1
    return (left, right, top, bottom)


def crop_bars(width: int, height: int, aspect: float) -> tuple[int, int, int, int]:
    """The bars of a centred picture of `aspect`, rounded up to even."""
    return even_bars(letterbox(width, height, aspect))


def command(tool, xml, frames: str, mastering_id: int, rate: tuple[int, int], bars, aspects, tuning: int,
            video, out, frame_offset: int = 0, cpu_only: bool = False) -> list[str]:
    """The exact command, kept separate so it can be read and tested. `bars`
    and `aspects` may be None (a cropped piece has no bars to leave out)."""
    return [
        str(tool), "-s", str(xml), *(["--frame-offset", str(frame_offset)] if frame_offset else []),
        "-f", frames, "-m", str(mastering_id), "-r", f"{rate[0]}/{rate[1]}",
        *(["--letterbox", *(str(b) for b in bars)] if bars else []),
        *(["--aspect-ratios", f"{aspects[0]:g}", f"{aspects[1]:g}"] if aspects else []),
        "--analysis-tuning", str(tuning), "--source-format", SOURCE_FORMAT,
        *(["--cpu-only"] if cpu_only else []),
        str(video), str(out),
    ]


def crop_command(ffmpeg, video, first: int, count: int, rate: tuple[int, int], size: tuple[int, int], bars,
                 out) -> list[str]:
    """ffmpeg cutting frames first .. first+count-1 out of the video, cropped by
    `bars` (left, right, top, bottom), as ProRes 422 HQ q1."""
    (width, height), (left, right, top, bottom) = size, bars
    return [
        str(ffmpeg), "-nostdin", "-hide_banner", "-v", "error", "-progress", "pipe:1", "-nostats",
        "-ss", f"{first * rate[1] / rate[0]:.6f}", "-i", str(video), "-frames:v", str(count), "-map", "0:v:0",
        "-vf", f"crop={width - left - right}:{height - top - bottom}:{left}:{top}",
        "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0", "-qscale:v", "1",
        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
        "-pix_fmt", "yuv422p10le", "-an", "-y", str(out),
    ]


def crop(cmd: list[str], count: int, progress=None) -> None:
    """Run the crop. `progress(frames_written)` is called as it goes; every
    frame asked for must have been written."""
    tool = diag.Run(cmd[0])
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    written = 0
    for line in process.stdout:
        found = _FFMPEG_FRAME.match(line.strip())
        if found:
            written = int(found.group(1))
            if progress:
                progress(written)
    error = process.stderr.read().decode("utf-8", "replace").strip()
    process.stdout.close()
    process.stderr.close()
    tool.end(process.wait(), error)
    if process.wait() != 0 or written != count or not Path(cmd[-1]).is_file():
        raise PreviewError(f"cropping the video failed: {written} of {count} frames written"
                           + (f" ({error.splitlines()[-1][-200:]})" if error else ""))


def run(cmd: list[str], progress=None) -> None:
    """Run cm_analyze. `progress(frames_done)` is called as it goes. The tool
    prints its progress with carriage returns, so the output is read in pieces."""
    tool = diag.Run(cmd[0])
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    tail, done = b"", 0
    while True:
        piece = process.stdout.read(4096)
        if not piece:
            break
        tail = (tail + piece)[-4000:]
        found = len(_DONE.findall(piece.decode("ascii", "replace")))
        if found and progress:
            done += found
            progress(done)
    process.stdout.close()
    tool.end(process.wait(), tail)
    if process.wait() != 0 or not Path(cmd[-1]).is_file():
        lines = [line.strip() for line in re.split(r"[\r\n]+", tail.decode("utf-8", "replace")) if "ERROR" in line]
        raise PreviewError("cm_analyze failed: " + (lines[-1][-300:] if lines else f"exit code {process.returncode}"))
