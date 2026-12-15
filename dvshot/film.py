"""Turn a DvXml into plain data the page can draw: one dict per shot.

Kept apart from the server so it can be tested without a network socket.
"""
from __future__ import annotations

from .dvxml import DvXml

# SMPTE ST 2084 (PQ) constants.
_M1 = 2610 / 16384
_M2 = 2523 / 4096 * 128
_C1 = 3424 / 4096
_C2 = 2413 / 4096 * 32
_C3 = 2392 / 4096 * 32


def pq_to_nits(pq: float) -> float:
    """PQ code value 0..1 -> brightness in nits (cd/m2)."""
    pq = min(max(pq, 0.0), 1.0)
    power = pq ** (1 / _M2)
    return 10000 * (max(power - _C1, 0) / (_C2 - _C3 * power)) ** (1 / _M1)


def timecode(frame: int, fps: float) -> str:
    """Frame number -> HH:MM:SS:FF, counted at the rounded frame rate
    (24 for 23.976), the way an editing timeline shows it."""
    base = max(round(fps), 1)
    seconds, ff = divmod(int(frame), base)
    minutes, ss = divmod(seconds, 60)
    hh, mm = divmod(minutes, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def shot_data(shot, number: int, fps: float, first=None, source_range=None, needs_analysis: bool = False,
              target_ids=()) -> dict:
    """One shot as plain data. `first` is what the shot is compared with and
    reset to (the same shot in the untouched source file, or its last
    analysis); with it the mid tone offset and the "edited" flag are filled.
    `source_range` is (start, duration) of the shot in the source file, None
    for a shot a new cut made. `target_ids` are the film's target displays:
    trims are given for each of them, all zeros where the shot has no trim
    (a shot with no L2 for a target, like a film's black first shot from a
    CM v2.9 RPU, could not be selected when its trims were left out)."""
    effective = shot.l1_effective
    targets = shot.targets
    trim_ids = sorted(set(targets) | set(target_ids))
    trims = {str(tid): shot.trims(tid) for tid in trim_ids}
    data = {
        "n": number,
        "start": shot.start,
        "duration": shot.duration,
        "timecode": timecode(shot.start, fps),
        "seconds": round(shot.duration / fps, 2),
        "l1": list(shot.l1),
        "l3": list(shot.l3),
        "pq": [round(v, 6) for v in effective],
        "nits": [round(pq_to_nits(v), 3) for v in effective],
        "l2": {str(tid): list(shot.l2(tid)) for tid in targets},
        "l8_targets": [int(level.findtext("{*}TID")) for level in shot.levels(8)],
        "trims": trims,
        "source_trims": trims,
        "own_frames": {str(tid): shot.frames_with_trims(tid) for tid in trim_ids},    # frames its trims do not reach
        "mid_tone_offset": 0.0,
        "edited": False,
        "cut_changed": False,                   # its first or last frame is not as in the source file
        "needs_analysis": needs_analysis,       # its analysis is a stand-in since its cuts changed
        "own_aspect": shot.aspect,              # its own Level 5 picture shape; None = the film's
    }
    if first is not None:
        data["source_trims"] = {str(tid): first.trims(tid) for tid in trim_ids}
        data["mid_tone_offset"] = round(shot.l3[1] - first.l3[1], 6)
        data["cut_changed"] = source_range != (shot.start, shot.duration)
        data["edited"] = (data["cut_changed"] or shot.l3 != first.l3 or shot.aspect != first.aspect or
                          any(shot.trims(tid) != first.trims(tid) for tid in trim_ids))
    return data


def film_data(doc: DvXml, source_name: str = "", original: DvXml | None = None, base: dict | None = None,
              needs=()) -> dict:
    """`original` is the untouched source file. `base` (shot ID -> Shot) says
    what each shot is compared with when that is no longer the source's shot
    (after a new cut or a new analysis); `needs` holds the IDs of the shots
    whose analysis is a stand-in."""
    fps = doc.fps
    cll, fall = doc.max_cll_fall
    ranges = {shot.uid: (shot.start, shot.duration) for shot in original.shots} if original is not None else {}
    if base is None:
        base = {shot.uid: shot for shot in original.shots} if original is not None else {}
    target_ids = [target["id"] for target in doc.target_displays]
    shots = [shot_data(shot, index + 1, fps, base.get(shot.uid), ranges.get(shot.uid), shot.uid in needs, target_ids)
             for index, shot in enumerate(doc.shots)]
    return {
        "source": source_name,
        "version": doc.version + (" (new film, cuts from madVR)" if doc.converted_from == "madVR" else
                                  f" (from CM v2.9, {doc.converted_from})" if doc.converted_from else ""),
        "converted_from": doc.converted_from,
        "fps": round(fps, 3),
        "frames": doc.frame_count,
        "duration": timecode(doc.frame_count, fps),
        "canvas_aspect": doc.canvas_aspect,
        "image_aspect": doc.image_aspect,
        "mastering": doc.mastering_display,
        "targets": doc.target_displays,
        "max_cll": cll,
        "max_fall": fall,
        "problems": doc.problems(),
        "shots": shots,
    }
