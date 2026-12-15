"""Save Project: the film as it is being edited, in one file beside its source.

It can be saved at any time, also before Analyse, without writing an XML or
RPU (that is Export). Ctrl+S saves the project; Quit does not save it by
itself; Undo history is not kept; the file is <name>.dvshot beside the source.

The file is JSON. It holds the live metadata and the untouched original as
text, the shots whose compare-and-reset copy changed (after Analyse or a new
cut), the blanking edges in pixels, the shots waiting for Analyse, the
stand-ins, the crop each shot was measured on and its tuning, the frame size
chosen with no video, and the paths of the source and the video. It writes no
XML and no RPU and runs no checks: that is Export.
"""

import json
import os
from pathlib import Path

SUFFIX = ".dvshot"
VERSION = 1
KIND = "dv_shot_editor project"


class ProjectError(Exception):
    """A project file could not be read; the message is safe to show on the page."""


def path_for(source) -> Path:
    """Where a film's project goes: beside its source, named after the film.
    Film.xml, Film.edited.xml and Film.from_rpu.xml (an opened RPU) all give
    Film.dvshot."""
    source = Path(source)
    stem = source.stem
    for tail in (".edited", ".from_rpu"):
        if stem.endswith(tail):
            stem = stem[: -len(tail)]
    return source.with_name(stem + SUFFIX)


def write(path, data: dict) -> None:
    """Write the project in one go: a half-written file never replaces a good one."""
    path = Path(path)
    temporary = path.with_name(path.name + ".part")
    temporary.write_text(json.dumps({"kind": KIND, "version": VERSION, **data}, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def read(path) -> dict:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ProjectError(f"{path.name} could not be read: {error.strerror or error}") from error
    except ValueError as error:
        raise ProjectError(f"{path.name} is not a project file (not JSON).") from error
    if not isinstance(data, dict) or data.get("kind") != KIND:
        raise ProjectError(f"{path.name} is not a DoVi Shot Editor project.")
    if data.get("version") != VERSION:
        raise ProjectError(f"{path.name} was written by another version of the editor (project version "
                           f"{data.get('version')}); this one reads version {VERSION}.")
    for key, kind in (("source", str), ("current", str), ("original", str)):
        if not isinstance(data.get(key), kind):
            raise ProjectError(f"{path.name} is damaged: '{key}' is missing.")
    return data
