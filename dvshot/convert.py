"""CM v2.9 metadata (Dolby's 2.0.5 XML, as `dovi_meta convert` writes it from a
disc RPU) turned into a 4.0.2 (CM v4.0) XML the editor can open.

What carries over: the cuts (every shot's first frame and length), the frame
rate, the canvas and image aspect ratios, the mastering display, the target
displays and MaxCLL / MaxFALL. Each shot also keeps its v2.9 analysis (L1) and
v2.9 trims (L2), but only as STAND-INS: the editor marks every shot as waiting
for Analyse, which measures the picture again (cropped to the blanking) and
writes the v4.0 L1, L3 and L2: the disc's cuts are kept and the analysis is
new; its v4.0 trims (L8) are neutral. Each shot gets the all-zero Level8 for the
100-nit target that Resolve writes after an analysis (seen in its 4.0.2
export of the same film), so the two files have the same levels.

Left out: the per-frame values some v2.9 shots carry (<Frame> inside a shot),
which the new analysis replaces anyway. A per-shot Level 5 is kept.

The analysis is brought within the L1 limits of CM v4.0, as dovi_tool does when
it makes the RPU; outside them metafier calls the XML invalid.

The layout copies cm_analyze 5.6.4's own 4.0.2 output, which metafier passes.

cm40_to_402() is for the other CM v4.0 XMLs: 5.1.0, and the 4.0.2 without a
namespace that dovi_meta writes for an RPU with no Level 11.
"""
from __future__ import annotations

import copy
import re
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

from . import diag, plainpath
from .dvxml import DvXmlError

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# dovi_tool's L1 limits for CM v4.0, in PQ: min at most code 12 of 4095, average
# from 1229 to one code below the max, max at least 2081.
L1_MIN, L1_AVERAGE, L1_MAX, L1_STEP = 0.00293, 0.3, 0.508078, 0.000245


def is_cm29(root: ET.Element) -> bool:
    """A 2.0.5 document: <DolbyLabsMDF version="2.0.5"> with no namespace."""
    return root.tag == "DolbyLabsMDF" and (root.get("version") or "").startswith("2.")


def _nums(text: str | None) -> list[str]:
    """'0.1,0.2' or '0.1 0.2' -> ['0.1', '0.2']."""
    return (text or "").replace(",", " ").split()


def _need(node: ET.Element, path: str, what: str) -> ET.Element:
    found = node.find(path)
    if found is None:
        raise DvXmlError(f"This CM v2.9 file has no {what} ({path}).")
    return found


def _text(node: ET.Element, path: str, default: str = "") -> str:
    found = node.find(path)
    return (found.text or "").strip() if found is not None and found.text is not None else default


def _display(node: ET.Element, tag: str, indent: str) -> str:
    """A <MasteringDisplay> / <TargetDisplay> in 4.0.2 form."""
    eotf = _text(node, "Encoding")
    rows = [f"<ID>{escape(_text(node, 'ID'))}</ID>", f"<Name>{escape(_text(node, 'Name'))}</Name>",
            "<Primaries>",
            *(f"  <{c}>{' '.join(_nums(_text(node, f'Primaries/{c}')))}</{c}>" for c in ("Red", "Green", "Blue")),
            "</Primaries>",
            f"<WhitePoint>{' '.join(_nums(_text(node, 'WhitePoint')))}</WhitePoint>",
            f"<PeakBrightness>{escape(_text(node, 'PeakBrightness'))}</PeakBrightness>",
            f"<MinimumBrightness>{escape(_text(node, 'MinimumBrightness'))}</MinimumBrightness>"]
    if tag == "TargetDisplay" and eotf:
        rows.append(f"<EOTF>{escape(eotf)}</EOTF>")
    rows.append(f"<DiagonalSize>{escape(_text(node, 'DiagonalSize', '42'))}</DiagonalSize>")
    inner = "\n".join(indent + "  " + row for row in rows)
    return f"{indent}<{tag}>\n{inner}\n{indent}</{tag}>"


def _fill_level9(root: ET.Element, q) -> int:
    """Give every shot without a Level 9 the one the file has in its other shots.
    Nothing is done when it has none, or more than one. Returns how many got it."""
    shots = root.findall(f".//{q('Shot')}/{q('PluginNode')}/{q('DVDynamicData')}")
    own = [found for found in (levels.find(q("Level9")) for levels in shots) if found is not None]
    if len({tuple((child.tag, " ".join(_nums(child.text))) for child in level9) for level9 in own}) != 1:
        return 0
    missing = [levels for levels in shots if levels.find(q("Level9")) is None]
    for levels in missing:
        levels.append(copy.deepcopy(own[0]))
    return len(missing)


class MixedLevel9(DvXmlError):
    """metafier found two L2 targets of the same nits in one frame. dovi_meta writes
    that when Level 9 is not the same for a whole shot: each L9 has its own targets."""


def _reason(output: str) -> str:
    """metafier's first complaint, with the shot's frames instead of its ID."""
    found = re.search(r"^ERROR: (.+)$", output, re.M)
    if not found:
        lines = output.strip().splitlines()
        return lines[-1] if lines else "no reason given"
    text = re.sub(r" and frame: .*", "", found.group(1).strip())
    return re.sub(r"at shot: UniqueID = \S+\s*@\[(\d+)-(\d+)\]", r"in the shot at frames \1 to \2", text)


def _same_ids(made: bytes, ids: list[str]) -> bytes:
    """metafier gives every shot a new random ID each time it saves; put the
    source's back, so a film has the same ones every time it is opened."""
    pattern = re.compile(rb"(<Shot>\s*<UniqueID>)[^<]*(</UniqueID>)")
    if "" in ids or len(set(ids)) != len(ids) or len(pattern.findall(made)) != len(ids):
        return made
    back = iter(ids)
    return pattern.sub(lambda match: match.group(1) + escape(next(back)).encode("utf-8") + match.group(2), made)


def cm40_to_402(raw: bytes, metafier) -> tuple[bytes, str]:
    """A CM v4.0 XML that is not the plain 4.0.2 the editor edits, saved as that
    by metafier. metafier refuses shots without a Level 9, so those get the file's
    own first. Returns the new file and a sentence on what was changed ("" when
    nothing was); raises DvXmlError with metafier's reason when it refuses."""
    root = ET.fromstring(raw)
    ns = root.tag[:root.tag.index("}") + 1] if root.tag.startswith("{") else ""
    if ns:
        ET.register_namespace("", ns[1:-1])

    def q(tag):
        return ns + tag
    filled = _fill_level9(root, q)
    with tempfile.TemporaryDirectory(prefix="dvshot_402_", dir=plainpath.temp_root()) as work:
        source, made = Path(work) / "source.xml", Path(work) / "made.xml"
        source.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True) if filled else raw)
        run = diag.Run(metafier)
        result = subprocess.run([str(metafier), "--save-version", "4.0.2", "-o", str(made), str(source)],
                                capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        output = result.stdout + result.stderr
        run.end(result.returncode, output)
        if result.returncode != 0 or not made.is_file():
            kind = MixedLevel9 if "Multiple Level2 Targets" in output else DvXmlError
            raise kind(f"metafier refuses this metadata: {_reason(output)}")
        text = _same_ids(made.read_bytes(), [_text(shot, q("UniqueID")) for shot in root.iter(q("Shot"))])
    note = f"{filled} shot{'s' if filled != 1 else ''} had no L9 and got the one the file has." if filled else ""
    return text, note


def l2_from_l8(text: str, metafier) -> list[tuple[int, dict[int, tuple[float, ...]]]]:
    """Every shot's L2 (the CM v2.9 trims) as metafier works it out from the L8
    trims in this 4.0.2 XML (--update-cm29-metadata), as Resolve does when a trim
    is changed: per shot, in order, its first frame and target id -> nine numbers.
    metafier does it for every shot; the caller takes what it needs. Raises
    DvXmlError with metafier's reason when it refuses."""
    from .dvxml import DvXml
    with tempfile.TemporaryDirectory(prefix="dvshot_l2_", dir=plainpath.temp_root()) as work:
        source, made = Path(work) / "source.xml", Path(work) / "made.xml"
        source.write_text(text, encoding="utf-8", newline="")
        run = diag.Run(metafier)
        result = subprocess.run([str(metafier), "--update-cm29-metadata", "-o", str(made), str(source)],
                                capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        output = result.stdout + result.stderr
        run.end(result.returncode, output)
        if result.returncode != 0 or not made.is_file():
            raise DvXmlError(f"metafier refuses this metadata: {_reason(output)}")
        doc = DvXml.from_text(made.read_text(encoding="utf-8"))
    return [(shot.start, {tid: shot.l2(tid) for tid in shot.targets}) for shot in doc.shots]


def _within_limits(character: list[str]) -> list[str]:
    """Level 1 (min, average, max) within the CM v4.0 limits; sound values stay as written."""
    low, average, high = character
    if float(low) > L1_MIN:
        low = str(L1_MIN)
    if float(high) < L1_MAX:
        high = str(L1_MAX)
    if float(average) < L1_AVERAGE:
        average = str(L1_AVERAGE)
    elif float(average) > float(high) - L1_STEP:
        average = str(round(float(high) - L1_STEP, 6))
    return [low, average, high]


def cm29_to_402(root: ET.Element) -> str:
    """The 4.0.2 text for a parsed 2.0.5 document."""
    output = _need(root, "Outputs/Output", "output")
    track = _need(output, "Video/Track", "video track")
    edr = _need(track, "PluginNode/DolbyEDR/Characteristics", "mastering / target displays")
    mastering = _need(edr, "MasteringDisplay", "mastering display")
    targets = edr.findall("TargetDisplay")
    rate = (_text(track, "Rate/n"), _text(track, "Rate/d"))
    if not all(rate):
        raise DvXmlError("This CM v2.9 file has no frame rate (Rate/n, Rate/d).")
    colour = track.find("ColorEncoding")
    shots = track.findall("Shot")
    if not shots:
        raise DvXmlError("This CM v2.9 file has no shots.")
    tids = [_text(t, "ID") for t in targets]
    neutral_tid = "1" if "1" in tids else (tids[0] if tids else None)       # Resolve: the 100-nit target
    primaries = " ".join(" ".join(_nums(_text(mastering, f"Primaries/{c}"))) for c in ("Red", "Green", "Blue"))
    primaries += " " + " ".join(_nums(_text(mastering, "WhitePoint")))

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<DolbyLabsMDF xmlns="http://www.dolby.com/schemas/dvmd/4_0_2">',
           "  <Version>4.0.2</Version>",
           "  <RevisionHistory>",
           "    <Revision>",
           "      <DateTime>2000-01-01T00:00:00Z</DateTime>",
           "      <Author>DoVi Shot Editor</Author>",
           "      <Software>DoVi Shot Editor</Software>",
           "      <SoftwareVersion>1</SoftwareVersion>",
           "      <Comment>Converted from CM v2.9 (2.0.5): cuts kept, analysis to be redone</Comment>",
           "    </Revision>",
           "  </RevisionHistory>",
           "  <Outputs>",
           "    <Output>",
           f"      <CompositionName>{escape(output.get('name') or 'Untitled')}</CompositionName>",
           f"      <UniqueID>{escape(_text(output, 'UniqueID') or str(uuid.uuid4()))}</UniqueID>",
           "      <NumberVideoTracks>1</NumberVideoTracks>",
           f"      <CanvasAspectRatio>{escape(_text(output, 'CanvasAspectRatio', '1.777778'))}</CanvasAspectRatio>",
           f"      <ImageAspectRatio>{escape(_text(output, 'ImageAspectRatio', '1.777778'))}</ImageAspectRatio>",
           "      <Video>",
           "        <Track>",
           f"          <TrackName>{escape(track.get('name') or 'V1')}</TrackName>",
           f"          <UniqueID>{escape(_text(track, 'UniqueID') or str(uuid.uuid4()))}</UniqueID>",
           f"          <EditRate>{escape(rate[0])} {escape(rate[1])}</EditRate>"]
    if colour is not None:
        out.append("          <ColorEncoding>")
        out.append("            <Primaries>")
        out += [f"              <{c}>{' '.join(_nums(_text(colour, f'Primaries/{c}')))}</{c}>" for c in ("Red", "Green", "Blue")]
        out.append("            </Primaries>")
        out.append(f"            <WhitePoint>{' '.join(_nums(_text(colour, 'WhitePoint')))}</WhitePoint>")
        for tag in ("PeakBrightness", "MinimumBrightness", "Encoding", "ColorSpace", "SignalRange"):
            if colour.find(tag) is not None:
                out.append(f"            <{tag}>{escape(_text(colour, tag))}</{tag}>")
        out.append("          </ColorEncoding>")
    out += ["          <Level6 level=\"6\">",
            f"            <MaxCLL>{escape(_text(track, 'Level6/MaxCLL', '0'))}</MaxCLL>",
            f"            <MaxFALL>{escape(_text(track, 'Level6/MaxFALL', '0'))}</MaxFALL>",
            "          </Level6>",
            "          <PluginNode>",
            "            <DVGlobalData level=\"0\">",
            _display(mastering, "MasteringDisplay", "              "),
            *(_display(t, "TargetDisplay", "              ") for t in targets),
            "            </DVGlobalData>",
            "            <Level254 level=\"254\">",
            "              <DMMode>0</DMMode>",
            "              <DMVersion>2</DMVersion>",
            "              <CMVersion>4 1</CMVersion>",
            "            </Level254>",
            "          </PluginNode>"]
    for shot in shots:
        first, length = _text(shot, "Record/In"), _text(shot, "Record/Duration")
        if not first or not length:
            raise DvXmlError("A shot in this CM v2.9 file has no Record In / Duration.")
        levels = {}
        for node in shot.findall("PluginNode/DolbyEDR"):          # shot level only, not <Frame>
            levels.setdefault(node.get("level"), []).append(node)
        l1 = levels.get("1")
        character = _nums(_text(l1[0], "ImageCharacter")) if l1 else []
        if len(character) != 3:
            raise DvXmlError(f"The shot at frame {first} has no v2.9 analysis (Level 1).")
        out += ["          <Shot>",
                f"            <UniqueID>{escape(_text(shot, 'UniqueID') or str(uuid.uuid4()))}</UniqueID>",
                "            <Record>",
                f"              <In>{escape(first)}</In>",
                f"              <Duration>{escape(length)}</Duration>",
                "            </Record>",
                "            <PluginNode>",
                "              <DVDynamicData>",
                "                <Level1 level=\"1\">",
                f"                  <ImageCharacter>{' '.join(_within_limits(character))}</ImageCharacter>",
                "                </Level1>"]
        for node in levels.get("2", []):
            trim = _nums(_text(node, "Trim"))
            out += ["                <Level2 level=\"2\">",
                    f"                  <TID>{escape(_text(node, 'TID'))}</TID>",
                    f"                  <Trim>{' '.join(trim)}</Trim>",
                    "                </Level2>"]
        out += ["                <Level3 level=\"3\">",                # filled by Analyse
                "                  <L1Offset>0 0 0</L1Offset>",
                "                </Level3>"]
        for node in levels.get("5", []):
            ratios = _nums(_text(node, "AspectRatios"))
            if len(ratios) == 2:
                out += ["                <Level5 level=\"5\">",
                        f"                  <AspectRatios>{' '.join(ratios)}</AspectRatios>",
                        "                </Level5>"]
        if neutral_tid:
            out += ["                <Level8 level=\"8\">",
                    f"                  <TID>{escape(neutral_tid)}</TID>",
                    "                  <L8Trim>0 0 0 0 0 0</L8Trim>",
                    "                  <MidContrastBias>0</MidContrastBias>",
                    "                  <HighlightClipping>0</HighlightClipping>",
                    "                  <SaturationVectorField>0 0 0 0 0 0</SaturationVectorField>",
                    "                  <HueVectorField>0 0 0 0 0 0</HueVectorField>",
                    "                </Level8>"]
        out += ["                <Level9 level=\"9\">",
                "                  <SourceColorModel>255</SourceColorModel>",
                f"                  <SourceColorPrimary>{primaries}</SourceColorPrimary>",
                "                </Level9>",
                "              </DVDynamicData>",
                "            </PluginNode>",
                "          </Shot>"]
    out += ["        </Track>", "      </Video>", "    </Output>", "  </Outputs>", "</DolbyLabsMDF>", ""]
    return "\n".join(out)
