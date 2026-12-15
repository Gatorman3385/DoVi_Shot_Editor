"""A video that was cropped before it was opened, e.g. a 3840x1600 ProRes of a
film whose frame is 3840x2160.

The page asks once what the export is for: the cropped picture (L5 0,0,0,0) or
the full frame, with L5 set to fit the uncropped source. The full frame is the
choice the prompt starts on.

Everything on the page stays in pixels of the video. `removed` is what the crop
took off the full frame, (left, right, top, bottom). An export for the full
frame adds it to each shot's bars; an export for the cropped picture does not.
Bars here are always (left, right, top, bottom).
"""
from __future__ import annotations

from .analyse import letterbox

FRAMES = ((1280, 720), (1920, 1080), (2048, 1080), (2560, 1440), (3840, 2160), (4096, 2160), (7680, 4320))
NEAR = 0.01        # shapes within 1 % are the same shape (analyse.letterbox: the file holds them rounded)


def full_frame(size) -> tuple[int, int] | None:
    """The standard frame this video was cut from, or None when it is one
    itself or looks like no crop of one: the smallest that holds it, with the
    width or the height (nearly) its own."""
    width, height = size
    for full in sorted(FRAMES, key=lambda f: f[0] * f[1]):
        if (width, height) == full:
            return None
        if width <= full[0] and height <= full[1]:
            return full if width >= 0.98 * full[0] or height >= 0.98 * full[1] else None
    return None


def removed_bars(size, full, bars=None) -> tuple[tuple[int, int, int, int], bool]:
    """What the crop took off, and whether it is known: the film's own bars
    (from an RPU) when they, or they rounded up to even, leave exactly this
    video; else the same on both sides, which the user can correct."""
    missing = (full[0] - size[0], full[1] - size[1])
    if bars is not None:
        exact = tuple(int(b) for b in bars)
        for left, right, top, bottom in (exact, tuple(b + b % 2 for b in exact)):
            if (left + right, top + bottom) == missing:
                return (left, right, top, bottom), True
    left, top = missing[0] // 2, missing[1] // 2
    return (left, missing[0] - left, top, missing[1] - top), False


def same_shape(size, aspect: float) -> bool:
    return abs(aspect - size[0] / size[1]) < NEAR * size[0] / size[1]


def outside(size, full, removed, aspect: float) -> bool:
    """Does a picture of this shape reach outside the video, so that the crop
    cut some of it away (an IMAX shot in a film cropped to 2.40)?"""
    if same_shape(size, aspect):
        return False
    bars = letterbox(*full, aspect)
    return any(gone - bar > NEAR * side for gone, bar, side in
               zip(removed, bars, (full[0], full[0], full[1], full[1])))


def video_bars(size, full, removed, aspect: float) -> tuple:
    """The bars a centred picture of this shape still has inside the video."""
    if same_shape(size, aspect):
        return (0, 0, 0, 0)
    return tuple(max(bar - gone, 0) for bar, gone in zip(letterbox(*full, aspect), removed))


def full_bars(size, full, removed, aspect: float) -> tuple:
    """The bars of a picture of this shape in the full frame. A shot whose
    picture the crop cut into keeps its own bars there."""
    if outside(size, full, removed, aspect):
        return letterbox(*full, aspect)
    return tuple(bar + gone for bar, gone in zip(video_bars(size, full, removed, aspect), removed))
