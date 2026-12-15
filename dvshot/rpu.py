"""The RPU from a saved XML, with each shot's exact blanking as its Level 5.

The XML holds a shot's blanking only as a shape (an aspect ratio), so uneven
bars come out centred from it, and dovi_meta / dovi_tool lose top and bottom
when the sides have bars too (checked 2026-12-09). So the RPU is made in two
steps with dovi_tool:

  generate -x <xml> --canvas-width W --canvas-height H -p 8.1 -o <rpu>
  editor   -i <rpu> -j <name>.l5.json -o <rpu>      exact L5 offsets per shot
  editor   -i <rpu> -j level6.json -o <rpu>         L6 from L1, as DoVi_Scripts,
                                                    and the original RPU's L11

Every RPU the editor writes is a .bin, as DoVi_Scripts names them.
Opening still takes .bin and .rpu.

The XML given to generate is a copy with the 300-nit target and a blank Level 8
for it (DvXml.for_rpu), so the RPU has L8 for 100 and 300 nits and the 300-nit
Level 10.

and then checked: its Level 5 is exported and compared with the edges, frame
by frame. The .l5.json is dovi_tool's own editor format (active_area presets
and frame ranges), so it can be applied by hand to another RPU as well.

The other way, from_rpu() opens an RPU: dovi_meta convert makes the XML
(5.1.0 for CM v4.0, or 4.0.2 without L11; convert.cm40_to_402 makes both plain 4.0.2), and the exact bars come
from dovi_tool export, since the XML would have them centred. Each shot's
first frame gives its bars; shots whose bars are not the centred ones get
them as their own edges, in <xml>.blanking.json, which Open reads back.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from . import diag, plainpath

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PROFILE = "8.1"


class RpuError(ValueError):
    """A message safe to show on the page (a ValueError, so the launcher shows it as it is)."""


def l5_config(ranges) -> dict:
    """dovi_tool's editor config from [(first frame, last frame, (left, right,
    top, bottom)), ...]: one preset per distinct set of bars, neighbouring
    shots with the same bars joined into one range."""
    presets, edits, last = {}, [], None
    for first, end, bars in ranges:
        bars = tuple(int(round(b)) for b in bars)
        preset = presets.setdefault(bars, len(presets))
        if last and last[2] == preset and last[1] + 1 == first:
            last[1] = end
        else:
            last = [first, end, preset]
            edits.append(last)
    return {"active_area": {"crop": False,
                            "presets": [{"id": i, "left": b[0], "right": b[1], "top": b[2], "bottom": b[3]}
                                        for b, i in presets.items()],
                            "edits": {f"{a}-{b}": p for a, b, p in edits}}}


def _run(args) -> None:
    _out(args)


def per_frame(config: dict, frames: int) -> list:
    """Each frame's (left, right, top, bottom) from an active_area config."""
    area = config["active_area"]
    presets = {p["id"]: (p["left"], p["right"], p["top"], p["bottom"]) for p in area["presets"]}
    out = [None] * frames
    for span, preset in area["edits"].items():
        if span == "all":
            first, end = 0, frames - 1
        else:
            first, end = (int(x) for x in span.split("-"))
        for frame in range(first, min(end, frames - 1) + 1):
            out[frame] = presets[preset]
    return out


def make(dovi_tool, xml, l5_json, rpu, size, frames: int, original=None) -> str:
    """Generate the RPU from the XML, put the exact L5 from l5_json in it, and
    check it. original: the RPU the film was opened from, whose Level 11 is
    kept (the XML cannot hold it). Returns a one-line summary; raises RpuError if any step fails
    (no RPU is left behind then)."""
    width, height = size
    rpu = Path(rpu)
    want = per_frame(json.loads(Path(l5_json).read_text(encoding="utf-8")), frames)
    with tempfile.TemporaryDirectory(prefix="dvshot_rpu_") as work:
        work = Path(work)
        from .dvxml import DvXml
        generated, edited, check = work / "generated.bin", work / "edited.bin", work / "l5.json"
        source = work / "for_rpu.xml"
        DvXml.load(xml).for_rpu().save(source)
        _run([dovi_tool, "generate", "-x", source, "--canvas-width", width, "--canvas-height", height,
              "-p", PROFILE, "-o", generated])
        _run([dovi_tool, "editor", "-i", generated, "-j", l5_json, "-o", edited])
        _run([dovi_tool, "export", "-i", edited, "-d", f"level5={check}"])
        got = per_frame(json.loads(check.read_text(encoding="utf-8")), frames)
        wrong = [i for i, (a, b) in enumerate(zip(want, got)) if a != b]
        if len(got) != len(want) or wrong:
            where = f"frame {wrong[0]}: {got[wrong[0]]} instead of {want[wrong[0]]}" if wrong else "frame count"
            raise RpuError(f"the RPU's Level 5 does not match the blanking ({where})")
        final = work / "final.bin"
        light = l6_from_l1(dovi_tool, edited, final, work, level11(dovi_tool, original) if original else None)
        shutil.move(str(final), str(rpu))
    changes = len(json.loads(Path(l5_json).read_text(encoding="utf-8"))["active_area"]["edits"])
    return (f"RPU written (profile {PROFILE}, {frames} frames, L5 checked: {changes} range{'s' if changes != 1 else ''}, "
            f"L6 MaxCLL / MaxFALL {light[0]} / {light[1]} from L1)")


def l1_light(dovi_tool, rpu_file) -> dict:
    """Level 6 as DoVi_Scripts sets it for XML input (DoVi_Scripts_MKV.bat,
    "EDIT L6", Auto.L6.XML=YES): MaxCLL / MaxFALL are the whole-number parts
    of `dovi_tool info -s`'s "RPU content light level (L1)" line, the mastering
    display comes from its "RPU mastering display" line (min in 0.0001 nits)."""
    text = _out([dovi_tool, "info", "-s", "-i", rpu_file])
    light = re.search(r"content light level \(L1\): MaxCLL: ([\d.]+) nits, MaxFALL: ([\d.]+) nits", text)
    display = re.search(r"RPU mastering display: ([\d.]+)/([\d.]+) nits", text)
    if not light or not display:
        raise RpuError("dovi_tool info did not give the RPU's L1 light levels or mastering display")
    return {"max_display_mastering_luminance": int(float(display.group(2))),
            "min_display_mastering_luminance": int(round(float(display.group(1)) * 10000)),
            "max_content_light_level": int(float(light.group(1))),
            "max_frame_average_light_level": int(float(light.group(2)))}


def l6_from_l1(dovi_tool, rpu_in, rpu_out, work: Path, keep_l11: dict | None = None) -> tuple[int, int]:
    """Write rpu_in's L6 from its own L1 (l1_light), and Level 11 when given, to
    rpu_out and read them back. Returns (MaxCLL, MaxFALL)."""
    level6 = l1_light(dovi_tool, rpu_in)
    config = Path(work) / "level6.json"
    config.write_text(json.dumps({"level6": level6, **({"level11": keep_l11} if keep_l11 else {})}), encoding="utf-8")
    _run([dovi_tool, "editor", "-i", rpu_in, "-j", config, "-o", rpu_out])
    want = (level6["max_content_light_level"], level6["max_frame_average_light_level"])
    got = light_levels(dovi_tool, rpu_out)
    if got != want and any(want):
        raise RpuError(f"the RPU's L6 reads {got}, not {want}")
    if keep_l11 and level11(dovi_tool, rpu_out) != keep_l11:
        raise RpuError("the RPU's L11 does not match the original RPU's")
    return want


LEVELS_INTO_DISC = [1, 2, 3, 5, 6, 8, 9, 10]   # the live flow's [1,2,3,8,9,10], plus the editor's L5 and L6


def _out(args) -> str:
    run = diag.Run(args[0])
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True, errors="replace",
                            creationflags=NO_WINDOW)
    run.end(result.returncode, result.stderr or result.stdout)
    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise RpuError(f"{Path(str(args[0])).stem} {args[1]} failed: " + (lines[-1] if lines else f"exit {result.returncode}"))
    return result.stdout


def summary(dovi_tool, rpu_file) -> dict:
    """Frames, profile and CM version from dovi_tool info."""
    text = _out([dovi_tool, "info", "-s", "-i", rpu_file])
    frames, profile = re.search(r"Frames:\s*(\d+)", text), re.search(r"Profile:\s*(\d)", text)
    cm = re.search(r"\(CM (v[\d.]+)\)", text)
    return {"frames": int(frames.group(1)) if frames else 0, "profile": int(profile.group(1)) if profile else 0,
            "fel": "(FEL)" in text, "cm": cm.group(1) if cm else "?"}


def _first_frame(dovi_tool, rpu_file, level: str) -> list[dict]:
    """The blocks of one level ("Level6") in the RPU's first frame."""
    text = _out([dovi_tool, "info", "-i", rpu_file, "-f", "0"])
    try:
        frame = json.loads(text[text.index("{"):])
    except ValueError:
        return []
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == level and isinstance(value, dict):
                    found.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(frame)
    return found


def level11(dovi_tool, rpu_file) -> dict | None:
    """The RPU's Level 11 as dovi_tool editor takes it, or None. Read from the
    first frame: it is one setting for the whole film."""
    for block in _first_frame(dovi_tool, rpu_file, "Level11"):
        return {key: block[key] for key in ("content_type", "whitepoint", "reference_mode_flag") if key in block}
    return None


def light_levels(dovi_tool, rpu_file) -> tuple[int, int] | None:
    """MaxCLL / MaxFALL from the RPU's first frame (its Level 6), or None
    when it has none or both are 0. dovi_meta convert writes 0 / 0 into the
    XML whatever the RPU says (seen on two films), so the editor
    reads them from the RPU itself."""
    for level6 in _first_frame(dovi_tool, rpu_file, "Level6"):
        cll, fall = level6.get("max_content_light_level"), level6.get("max_frame_average_light_level")
        if isinstance(cll, int) and isinstance(fall, int) and (cll or fall):
            return cll, fall
    return None


def original_rpu(xml) -> Path | None:
    """The RPU a <name>.from_rpu[.edited].xml was made from, if it is still beside it."""
    xml = Path(xml)
    stem = xml.stem[:-7] if xml.stem.endswith(".edited") else xml.stem
    if not stem.endswith(".from_rpu"):
        return None
    base = stem[:-9]
    names = []
    try:
        names.append(json.loads(sidecar(xml.with_name(stem + ".xml")).read_text(encoding="utf-8"))["from_rpu"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    names += [base + ext for ext in (".bin", ".rpu")]
    for name in names:
        if isinstance(name, str) and (xml.parent / name).is_file():
            return xml.parent / name
    return None


def _scenes(dovi_tool, rpu_file, work: Path, tag: str) -> list:
    out = work / f"scenes_{tag}.txt"
    _run([dovi_tool, "export", "-i", rpu_file, "-d", f"scenes={out}"])
    return [int(line) for line in out.read_text(encoding="utf-8").split()]


def into_disc(dovi_tool, generated, disc, out) -> str:
    """The disc's own profile 7 RPU with the new CM v4.0 levels in it,
    made with dovi_tool editor (allow_cmv4_transfer): its
    composer data (the FEL / MEL mapping) stays, levels 1, 2, 3, 5, 6, 8, 9
    and 10 come from the generated RPU. The level copy keeps the disc's scene
    cuts, so the generated RPU's cuts are set afterwards. Then checked: profile
    kept, CM v4.0, frame count, cuts and Level 5 equal to the generated RPU's."""
    out = Path(out)
    disc_facts, new_facts = summary(dovi_tool, disc), summary(dovi_tool, generated)
    if disc_facts["frames"] != new_facts["frames"]:
        raise RpuError(f"the original RPU has {disc_facts['frames']} frames, the edited one {new_facts['frames']}")
    with tempfile.TemporaryDirectory(prefix="dvshot_disc_") as work:
        work = Path(work)
        config, merged = work / "levels.json", work / "merged.bin"
        config.write_text(json.dumps({"allow_cmv4_transfer": True, "source_rpu": str(Path(generated).resolve()),
                                      "rpu_levels": LEVELS_INTO_DISC}), encoding="utf-8")
        _run([dovi_tool, "editor", "-i", disc, "-j", config, "-o", merged])
        want, have = _scenes(dovi_tool, generated, work, "new"), _scenes(dovi_tool, merged, work, "merged")
        flags = {f"{f}-{f}": True for f in sorted(set(want) - set(have))}
        flags.update({f"{f}-{f}": False for f in sorted(set(have) - set(want))})
        if flags:
            cuts, final = work / "cuts.json", work / "final.bin"
            cuts.write_text(json.dumps({"scene_cuts": flags}), encoding="utf-8")
            _run([dovi_tool, "editor", "-i", merged, "-j", cuts, "-o", final])
            merged = final
        facts = summary(dovi_tool, merged)
        if facts["profile"] != disc_facts["profile"] or facts["cm"] != "v4.0" or facts["frames"] != new_facts["frames"]:
            raise RpuError(f"the merged RPU is profile {facts['profile']}, CM {facts['cm']}, {facts['frames']} frames")
        if _scenes(dovi_tool, merged, work, "check") != want:
            raise RpuError("the merged RPU's scene cuts do not match the edited RPU's")
        l5_new, l5_merged = work / "l5_new.json", work / "l5_merged.json"
        _run([dovi_tool, "export", "-i", generated, "-d", f"level5={l5_new}"])
        _run([dovi_tool, "export", "-i", merged, "-d", f"level5={l5_merged}"])
        frames = new_facts["frames"]
        if (per_frame(json.loads(l5_new.read_text(encoding="utf-8")), frames)
                != per_frame(json.loads(l5_merged.read_text(encoding="utf-8")), frames)):
            raise RpuError("the merged RPU's Level 5 does not match the edited RPU's")
        shutil.move(str(merged), str(out))
    kind = "FEL" if disc_facts["fel"] else "MEL"
    return f"P7 {kind} RPU written ({out.name}: the original RPU with the new CM v4.0 levels, cuts and L5 checked)"


def sidecar(xml) -> Path:
    """Where the exact blanking (and, after Save, the Analyse list) of an XML is kept."""
    xml = Path(xml)
    return xml.with_name(xml.stem + ".blanking.json")


def digest(path) -> str:
    """Ties a .blanking.json to the very XML it was written with."""
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def common_bars(dovi_tool, rpu_file) -> tuple[int, int, int, int]:
    """The (left, right, top, bottom) most of the RPU's frames have."""
    with tempfile.TemporaryDirectory(prefix="dvshot_rpu_l5_") as work:
        l5_file = Path(work) / "l5.json"
        _run([dovi_tool, "export", "-i", rpu_file, "-d", f"level5={l5_file}"])
        bars = per_frame(json.loads(l5_file.read_text(encoding="utf-8")), summary(dovi_tool, rpu_file)["frames"])
    return Counter(tuple(b) if b else (0, 0, 0, 0) for b in bars).most_common(1)[0][0] if bars else (0, 0, 0, 0)


def one_level9(dovi_tool, rpu_file, work: Path) -> Path:
    """A copy of the RPU with DCI-P3 as the Level 9 of every frame that has one,
    made as DoVi_Scripts edits L9."""
    config, out = Path(work) / "level9.json", Path(work) / "level9.bin"
    config.write_text(json.dumps({"mode": 0, "level9": "DCIP3D65"}), encoding="utf-8")
    _run([dovi_tool, "editor", "-i", rpu_file, "-j", config, "-o", out])
    return out


def from_rpu(rpu_file, size, rate, dovi_meta, dovi_tool, metafier, need_bars: bool = False) -> Path:
    """The XML for an RPU: <rpu name>.from_rpu.xml beside it, with its
    .blanking.json. Made again only when the RPU is newer or the frame size
    differs, or when need_bars (a cropped video) finds the film's bars not
    noted in it; otherwise the one made before is opened."""
    from .analyse import letterbox
    from .convert import MixedLevel9, cm40_to_402
    from .dvxml import DvXml, DvXmlError
    rpu_file = Path(rpu_file)
    width, height = size
    out = rpu_file.with_name(rpu_file.stem + ".from_rpu.xml")
    side = sidecar(out)
    if out.is_file() and side.is_file() and out.stat().st_mtime >= rpu_file.stat().st_mtime:
        try:
            known = json.loads(side.read_text(encoding="utf-8"))
            if (known.get("from_rpu") == rpu_file.name and known.get("video_size") == [width, height]
                    and known.get("xml_sha1") == digest(out) and ("bars" in known or not need_bars)):
                return out
        except (OSError, ValueError, AttributeError):
            pass
    with tempfile.TemporaryDirectory(prefix="dvshot_rpu_in_", dir=plainpath.temp_root()) as work:
        work = Path(work)
        made, l5_file = work / "from_rpu.xml", work / "l5.json"

        def to_xml(source):
            _run([dovi_meta, "convert", "-s", f"{width}x{height}", "-r", f"{rate[0]}/{rate[1]}", source, made])
        to_xml(rpu_file)
        # 5.1.0 says <Version>5.1.0</Version>; 2.0.5 says <DolbyLabsMDF version="2.0.5">
        version = re.search(r"<Version>([\d.]+)</Version>|<DolbyLabsMDF[^>]*version=\"([\d.]+)\"",
                            made.read_text(encoding="utf-8", errors="replace"))
        version = next(v for v in version.groups() if v) if version else "?"
        changed = ""
        if version in ("5.1.0", "4.0.2"):           # CM v4.0: 4.0.2 when the RPU has no L11, and then
            # without the namespace; metafier saves both as the 4.0.2 the editor edits
            try:
                try:
                    text, changed = cm40_to_402(made.read_bytes(), metafier)
                except MixedLevel9:
                    to_xml(one_level9(dovi_tool, rpu_file, work))
                    text, changed = cm40_to_402(made.read_bytes(), metafier)
                    changed = f"L9 changed inside a shot; it is now DCI-P3 for the whole film. {changed}".strip()
            except DvXmlError as error:
                raise RpuError(f"This RPU cannot be opened: {error}") from error
            made.write_bytes(text)
        elif version != "2.0.5":
            raise RpuError(f"dovi_meta wrote metadata version {version}; this editor knows 5.1.0, 4.0.2 (CM v4.0) and 2.0.5 (v2.9).")
        _run([dovi_tool, "export", "-i", rpu_file, "-d", f"level5={l5_file}"])
        try:
            doc = DvXml.load(made)
        except DvXmlError as error:
            raise RpuError(f"The XML made from the RPU could not be read: {error}") from error
        base = doc.shots[0].start
        frames = doc.shots[-1].start + doc.shots[-1].duration - base
        bars = per_frame(json.loads(l5_file.read_text(encoding="utf-8")), frames)
        shots, mixed = [], 0
        for number, shot in enumerate(doc.shots, 1):
            first = shot.start - base
            own = bars[first]
            if any(b != own for b in bars[first:first + shot.duration]):
                mixed += 1                          # L5 changes inside the shot: its first frame's is kept
            if own is None or tuple(own) == tuple(letterbox(width, height, doc.shot_aspect(shot))):
                continue                            # no L5, or the centred bars its shape gives anyway
            left, right, top, bottom = own
            shots.append({"shot": number, "uid": shot.uid, "start": shot.start, "duration": shot.duration,
                          "top": top, "bottom": height - bottom, "left": left, "right": width - right})
            if not doc.converted_from:              # its Level 5 becomes the open area's shape
                shape = (width - left - right) / (height - top - bottom)
                if abs(doc.shot_aspect(shot) - shape) > 0.005 * shape:
                    shot.set_aspect(doc.canvas_aspect, round(shape, 6))
        if doc.converted_from:
            shutil.copyfile(made, out)              # a CM v2.9 file is converted when it is opened
        else:
            doc.save(out)
    summary = (f"Made from the RPU {rpu_file.name}: {len(doc.shots)} shots, "
               f"{len(shots)} with uneven or off-centre blanking")
    if mixed:
        summary += (f"; the L5 changes inside {mixed} shot{'s' if mixed != 1 else ''}, "
                    "where the shot's first frame is kept")
    side.write_text(json.dumps({"version": 2, "from_rpu": rpu_file.name, "video_size": [width, height],
                                "bars": list(Counter(tuple(b) if b else (0, 0, 0, 0) for b in bars).most_common(1)[0][0]),
                                "xml_sha1": digest(out), "summary": f"{summary}. {changed}".strip(),
                                "note": "Blanking edges in pixels of the video, from the RPU's Level 5; "
                                        "the XML holds only each shot's shape.", "shots": shots}, indent=1),
                    encoding="utf-8")
    return out
