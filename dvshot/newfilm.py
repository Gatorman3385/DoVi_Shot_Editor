"""A new film from an HDR10 video that has no Dolby Vision metadata yet.

The cuts come from madVR's measuring tool, the way DoVi_Scripts (workflow 3-1)
finds them for a video with no shot list:

    madMeasureHDR.exe <video>        ->  <video>.measurements

madVR only reads a .mov as HDR when its name says so, so a .mov is measured
through a hard link named <name>_transfer=hdr_matrix=2020.mov beside it (DS
renames the file itself; the editor never renames or moves the user's video).
The link is removed afterwards; the .measurements file stays beside the video,
so opening the same video again does not measure it again.

DS turns the measurements into a cut list with dovi_tool (generate
--madvr-file, then export scenes). The list is also in the file itself: after
the header come three arrays of the scenes' first frames, end frames and peak
nits (checked 2026-12-09 on a test clip: the first frames are exactly
dovi_tool's list). So the editor reads them directly and needs no dovi_tool.

The 4.0.2 file is written by cm_analyze itself: run on the first shot only
with the cuts as its shot list, it writes the header for the chosen mastering
display (targets, colour encoding, Level 254) and that shot. Every other shot
is a copy of it with its own frames, a new ID and a stand-in Level 1 (min 0,
max = madVR's peak for that scene, average halfway in PQ, raised to the CM v4.0
floors metafier asks for: max 0.508078, average 0.3). The stand-ins are
only there so the picture can be shown; every shot waits for Analyse, and its
trims stay locked until then (like a converted CM v2.9 film). MaxCLL is
madVR's; MaxFALL is 0 (unknown).

The file is saved as <video name>.xml beside the video (only made when no XML
of that name is there), so opening the video later finds it. Its revision
history carries NEW_FILM_NOTE, which is how the editor knows, on opening, that
the analysis in it is still a stand-in. Save keeps that note only while some
shot has not been analysed.
"""
from __future__ import annotations

import copy
import os
import re
import struct
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from . import diag, plainpath, settings
from .preview import NO_WINDOW, PreviewError

NEW_FILM_NOTE = "dv_shot_editor: new film, cuts found by madVR; analysis to be redone"
MAGIC = b"mvr+"
# cm_analyze --show-mastering-displays (5.6.4)
MASTERING = {7: "4000-nit, P3, D65, ST.2084, Full", 8: "4000-nit, BT.2020, D65, ST.2084, Full",
             20: "1000-nit, P3, D65, ST.2084, Full", 21: "1000-nit, BT.2020, D65, ST.2084, Full",
             30: "2000-nit, P3, D65, ST.2084, Full", 31: "2000-nit, BT.2020, D65, ST.2084, Full"}
DEFAULT_MASTERING = 20
RATES = {"23.98": (24000, 1001), "23.976": (24000, 1001), "24": (24, 1), "25": (25, 1), "29.97": (30000, 1001),
         "30": (30, 1), "48": (48, 1), "50": (50, 1), "59.94": (60000, 1001), "60": (60, 1)}


class NewFilmError(Exception):
    pass


def read_scenes(path) -> dict:
    """The scenes in a madVR .measurements file: first frames, end frames
    (exclusive), peak nits, and the film's frame count and MaxCLL."""
    data = Path(path).read_bytes()
    if data[:4] != MAGIC or len(data) < 28:
        raise NewFilmError(f"{path} is not a madVR measurements file.")
    version, _header, count, frames, _flags, maxcll = struct.unpack_from("<6I", data, 4)
    offset = 28 + (8 if version >= 5 else 0) + (4 if version >= 6 else 0)
    if count == 0 or len(data) < offset + 12 * count:
        raise NewFilmError(f"{path} holds no scenes.")
    values = struct.unpack_from(f"<{3 * count}I", data, offset)
    starts, ends, peaks = list(values[:count]), list(values[count:2 * count]), list(values[2 * count:])
    if starts[0] != 0 or any(ends[i] != starts[i + 1] for i in range(count - 1)) or ends[-1] != frames:
        raise NewFilmError(f"{path}: the scenes do not cover the film from start to end (madVR file version {version}).")
    return {"starts": starts, "ends": ends, "peaks": peaks, "frames": frames, "maxcll": maxcll}


def pq(nits: float) -> float:
    """Nits to PQ (0-1), SMPTE ST 2084."""
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    y = max(0.0, min(nits, 10000.0)) / 10000.0
    return ((c1 + c2 * y ** m1) / (1 + c3 * y ** m1)) ** m2


def video_facts(ffmpeg, video) -> dict:
    """Frame rate, whether the video carries Dolby Vision, and the mastering
    display its HDR10 metadata names (None when it has none), read with ffmpeg."""
    result = subprocess.run([str(ffmpeg), "-hide_banner", "-i", str(video)], capture_output=True, text=True,
                            errors="replace", creationflags=NO_WINDOW)
    text = result.stderr
    stream = re.search(r"Stream #\S+.*?Video:.*", text)
    if not stream:
        raise NewFilmError(f"ffmpeg found no video in {video}.")
    fps = re.search(r"([\d.]+) fps", stream.group(0))
    rate = RATES.get(fps.group(1)) if fps else None
    mastering = None
    found = re.search(r"Mastering Display Metadata.*?r\(([\d.]+),.*?max_luminance=([\d.]+)", text, re.S)
    if found:
        wide = float(found.group(1)) > 0.69                   # red x: BT.2020 0.708, P3 0.680
        peak = float(found.group(2))
        nits = 4000 if peak > 2500 else 2000 if peak > 1500 else 1000
        mastering = {(4000, False): 7, (4000, True): 8, (1000, False): 20, (1000, True): 21,
                     (2000, False): 30, (2000, True): 31}[(nits, wide)]
    return {"rate": rate, "fps_text": fps.group(1) if fps else "?", "dolby_vision": "DOVI configuration" in text,
            "mastering": mastering}


def refuse_share(video) -> None:
    """The measurements, madVR's link and the XML all go beside the video."""
    if settings.is_network_path(video):
        raise NewFilmError("No XML was found for this video, and it is on a network share. Finding its shots writes files "
                           "beside the video, and this editor does not write to network shares; copy the video to a "
                           "folder on this PC, or choose its XML as well.")


def _measure_link(video: Path) -> Path:
    """What madVR is given: the video itself, or for a .mov a hard link beside it
    whose name tells madVR it is HDR (PQ, BT.2020)."""
    if video.suffix.lower() != ".mov" or "transfer=hdr" in video.stem.lower():
        return video
    link = video.with_name(video.stem + "_transfer=hdr_matrix=2020.mov")
    if link.exists():
        raise NewFilmError(f"{link.name} is already there; it is in the way of madVR's link. Remove it and try again.")
    try:
        os.link(video, link)
    except OSError as error:
        raise NewFilmError(f"Could not make a link to the video for madVR beside it ({error}).") from error
    return link


def measure(video, progress=None) -> Path:
    """Run madMeasureHDR on the video (unless it was measured before) and return
    the .measurements file beside it. progress(percent) is called as it goes."""
    video = Path(video)
    kept = video.with_name(video.name + ".measurements")
    if kept.is_file():
        return kept
    tool = settings.madvr()
    if tool is None:
        raise PreviewError(settings.missing("madvr"))
    source = _measure_link(video)
    run = diag.Run(tool)
    try:
        tail = b""
        with subprocess.Popen([str(tool), str(source)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              creationflags=NO_WINDOW, cwd=str(video.parent)) as process:
            while True:
                chunk = process.stdout.read(64)
                if not chunk:
                    break
                tail = (tail + chunk)[-4000:]
                done = re.findall(rb"(\d{1,3})%", tail)
                if done and progress:
                    progress(int(done[-1]))
        run.end(process.returncode, tail)
        made = source.with_name(source.name + ".measurements")
        if process.returncode != 0 or not made.is_file():
            lines = [line for line in tail.decode("utf-8", "replace").splitlines() if line.strip()]
            raise NewFilmError("madVR could not measure this video" + (f": {lines[-1][-300:]}" if lines else
                               f" (exit code {process.returncode})") + ". madVR needs to be installed (its install.bat) "
                               "and LAV Filters must be able to play the video.")
        if made != kept:
            made.replace(kept)
        return kept
    finally:
        if source != video:
            source.unlink(missing_ok=True)


def build(template: str, scenes: dict, name: str) -> str:
    """The new film's 4.0.2 text: cm_analyze's file for the first shot (header
    and one shot), with a shot for every scene and the new-film note."""
    from .dvxml import NS_402
    ET.register_namespace("", NS_402)
    root = ET.fromstring(template)
    q = lambda path: "/".join(f"{{{NS_402}}}{part}" for part in path.split("/"))
    track = root.find(q("Outputs/Output/Video/Track"))
    shots = track.findall(q("Shot"))
    if track is None or not shots:
        raise NewFilmError("cm_analyze wrote no shot.")
    first = shots[0]
    for shot in shots:
        track.remove(shot)
    for start, end, peak in zip(scenes["starts"], scenes["ends"], scenes["peaks"]):
        shot = copy.deepcopy(first)
        shot.find(q("UniqueID")).text = str(uuid.uuid4())
        shot.find(q("Record/In")).text = str(start)
        shot.find(q("Record/Duration")).text = str(end - start)
        # CM v4.0 floors (metafier's --update-cm29-metadata, seen 2026-12-09):
        # max at least 0.508078 (100 nits), average at least 0.3
        top = max(round(pq(peak), 6), 0.508078)
        shot.find(q("PluginNode/DVDynamicData/Level1/ImageCharacter")).text = f"0 {max(round(top / 2, 6), 0.3)} {top}"
        track.append(shot)
    level6 = track.find(q("Level6"))
    if level6 is not None:
        level6.find(q("MaxCLL")).text = str(scenes["maxcll"])
        level6.find(q("MaxFALL")).text = "0"
    output = root.find(q("Outputs/Output"))
    if output.find(q("CompositionName")) is not None:
        output.find(q("CompositionName")).text = name
    comment = root.find(q("RevisionHistory/Revision/Comment"))
    if comment is not None:
        comment.text = NEW_FILM_NOTE
    body = ET.tostring(root, encoding="unicode", short_empty_elements=True).replace(" />", "/>")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


def make(video, mastering: int, progress=None) -> Path:
    """Measure the video with madVR, write the new film's XML beside it and
    return its path. progress(stage, done, total) is called as it goes."""
    from .analyse import find_cm_analyze, run as run_analysis
    video = Path(video)
    refuse_share(video)
    xml = video.with_suffix(".xml")
    if xml.exists():
        raise NewFilmError(f"{xml.name} is already beside the video; open it instead.")
    if mastering not in MASTERING:
        raise NewFilmError("mastering must be one of " + ", ".join(str(m) for m in MASTERING))
    ffmpeg = settings.ffmpeg()
    if ffmpeg is None:
        raise PreviewError(settings.missing("ffmpeg"))
    facts = video_facts(ffmpeg, video)
    if facts["dolby_vision"]:
        raise NewFilmError("This video already carries Dolby Vision. Make an XML from its RPU first "
                           "(dovi_tool extract-rpu, then dovi_meta convert) and open that.")
    if facts["rate"] is None:
        raise NewFilmError(f"Frame rate {facts['fps_text']} fps is not one this editor knows.")
    tool = find_cm_analyze()
    tell = progress or (lambda stage, done, total: None)
    scenes = read_scenes(measure(video, lambda percent: tell("madVR is finding the shots", percent, 100)))
    work = Path(tempfile.mkdtemp(prefix="dvshot_newfilm_", dir=plainpath.temp_root()))
    try:
        (work / "cuts.txt").write_text("\n".join(map(str, scenes["starts"])) + "\n", encoding="utf-8")
        out, last = work / "first.xml", scenes["ends"][0] - 1
        rate = facts["rate"]
        with plainpath.StandIn(video, work, PreviewError) as readable:
            run_analysis([str(tool), "-s", str(work / "cuts.txt"), "-f", f"0-{last}", "-m", str(mastering),
                          "-r", f"{rate[0]}/{rate[1]}", "--source-format", "pq bt2020",
                          "--comp-name", video.stem if plainpath.plain(video.stem) else "film",      # build() puts the name in
                          *(["--cpu-only"] if settings.cpu_only() else []), str(readable), str(out)],
                         lambda done: tell("cm_analyze is writing the file", done, last + 1))
        text = build(out.read_text(encoding="utf-8"), scenes, video.stem)
    finally:
        for leftover in work.iterdir():
            leftover.unlink()
        work.rmdir()
    xml.write_text(text, encoding="utf-8", newline="\n")
    return xml
