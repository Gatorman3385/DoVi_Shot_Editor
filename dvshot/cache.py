"""The thumbnail cache, as a whole.

It is not in %TEMP%: it is the Settings folder (default
%LOCALAPPDATA%\\dvshot\\thumbs), one folder per video file, so Windows never
clears it and it only grows.

Only folders this editor made are counted or removed: a name of 16 hex digits
(preview.cache_name) holding nothing but files. Anything else in the cache
folder is left alone. Each folder made from 2026-12-11 on holds video.txt, the
path of its video: a folder is "unused" when that video is gone or has changed
since (its cache name would differ), or when it has no video.txt (made before
then). The open film's folder is never removed here; Clear thumbnails does that.
"""

import re
import shutil
from pathlib import Path

NAME = re.compile(r"[0-9a-f]{16}")
VIDEO_NOTE = "video.txt"


def _folders(root: Path):
    if not root.is_dir():
        return
    for folder in root.iterdir():
        if folder.is_dir() and not folder.is_symlink() and NAME.fullmatch(folder.name):
            files = list(folder.iterdir())
            if all(f.is_file() and not f.is_symlink() for f in files):
                yield folder, files


def _in_use(folder: Path) -> bool:
    from .preview import cache_name
    note = folder / VIDEO_NOTE
    try:
        video = Path(note.read_text(encoding="utf-8").strip())
    except OSError:
        return False
    try:
        return video.is_file() and cache_name(video) == folder.name
    except OSError:
        return False


def report(root, keep=None) -> dict:
    """How big the cache is: folders, files and bytes, all and unused. keep:
    the open film's folder (counted, never unused)."""
    root, keep = Path(root), Path(keep) if keep else None
    found = {"folders": 0, "bytes": 0, "unused_folders": 0, "unused_bytes": 0}
    for folder, files in _folders(root):
        size = sum(f.stat().st_size for f in files)
        found["folders"] += 1
        found["bytes"] += size
        if folder != keep and not _in_use(folder):
            found["unused_folders"] += 1
            found["unused_bytes"] += size
    return found


def clear(root, unused_only: bool, keep=None) -> dict:
    """Remove the cache folders (only the unused ones when unused_only), never
    keep (the open film's). Returns how many folders and bytes went."""
    root, keep = Path(root), Path(keep) if keep else None
    gone = {"folders": 0, "bytes": 0}
    for folder, files in list(_folders(root)):
        if folder == keep or (unused_only and _in_use(folder)):
            continue
        size = sum(f.stat().st_size for f in files)
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            gone["folders"] += 1
            gone["bytes"] += size
    return gone
