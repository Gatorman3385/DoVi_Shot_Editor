"""Read and write Dolby Vision metadata XML (schema 4.0.2, CM v4.0).

Design, in three rules:

1. The parsed XML tree is the only copy of the data. `DvXml` and `Shot` are
   thin views on that tree, so anything this module does not know about
   (new levels, vendor elements, comments) is kept and written back untouched.
2. Numbers are stored as the text that was in the file. Reading gives floats,
   but a value's text only changes when YOU set it. An unedited file is
   written back byte for byte.
3. Nothing here calls a Dolby tool. Validation with `metafier` lives in the
   tests and, later, in the checks panel.

Only the standard library is used.
"""
from __future__ import annotations

import codecs
import copy
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

NS_402 = "http://www.dolby.com/schemas/dvmd/4_0_2"
_NS_RE = re.compile(r"^\{(.*)\}(.*)$")


# Level 8 trims. Order of the six <L8Trim> numbers as read by dovi_tool
# (dolby_vision/src/xml/parser.rs) - note it is NOT the order of Resolve's
# sliders (Lift, Gamma, Gain, Saturation Gain, Chroma Weight, Tone Detail).
L8TRIM_POSITION = {"lift": 0, "gain": 1, "gamma": 2, "chroma_weight": 3, "saturation_gain": 4, "tone_detail": 5}
L8_SINGLE = {"mid_contrast_bias": "MidContrastBias", "highlight_clipping": "HighlightClipping"}
L8_SIX = {"saturation": "SaturationVectorField", "hue": "HueVectorField"}
TRIM_NAMES = tuple(L8TRIM_POSITION) + tuple(L8_SINGLE)
COLOURS = ("red", "yellow", "green", "cyan", "blue", "magenta")   # order of Resolve's Secondary Trims page

# Target displays, as Dolby numbers them (cm_offline --show-targets) and as
# cm_analyze 5.6.4 lists them in its own 4.0.2 output. Every film is given the
# 600 and 1000-nit ones beside its 100-nit one, so Analyse writes L2 for all three.
_P3 = ("0.68 0.32", "0.265 0.69", "0.15 0.06")
_BT2020 = ("0.708 0.292", "0.17 0.797", "0.131 0.046")
STANDARD_TARGETS = {600: (27, "600-nit, P3, D65, ST.2084, Full (HOME)", _P3),
                    1000: (48, "1000-nit, P3, D65, ST.2084, Full (HOME)", _P3)}
# The 300-nit target that only the RPU gets, with a blank Level 8 (and from
# that dovi_tool writes its Level 10), as
# DoVi_Scripts' "Generate blank L8" does: 25 for a BT.2020 mastering
# display (IDs 8, 21, 31), else 24.
BT2020_MASTERING = (8, 21, 31)
TARGET_300 = {24: ("300-nit, P3, D65, ST.2084, Full (HOME)", _P3),
              25: ("300-nit, BT.2020, ST.2084, Full (HOME)", _BT2020)}


class DvXmlError(Exception):
    """The file is not a Dolby Vision XML this module can edit."""


def fmt(value: float) -> str:
    """Format a number the way cm_analyze / Resolve write it: at most six
    decimals, no trailing zeros, no '-0'."""
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _floats(text: str | None) -> tuple[float, ...]:
    return tuple(float(part) for part in (text or "").split())


class _View:
    """Shared helpers for objects that wrap one XML element."""

    def __init__(self, element: ET.Element, ns: str):
        self.element = element
        self._ns = ns

    def _q(self, path: str) -> str:
        """'Record/In' -> '{ns}Record/{ns}In'."""
        return "/".join(f"{{{self._ns}}}{part}" for part in path.split("/"))

    def _find(self, path: str) -> ET.Element | None:
        return self.element.find(self._q(path))

    def _need(self, path: str) -> ET.Element:
        found = self._find(path)
        if found is None:
            raise DvXmlError(f"<{path}> is missing")
        return found

    def _text(self, path: str) -> str | None:
        found = self._find(path)
        return None if found is None else (found.text or "").strip()


class Shot(_View):
    """One <Shot>: a frame range and its per-shot metadata."""

    # -- frame range -------------------------------------------------------
    @property
    def uid(self) -> str:
        return self._text("UniqueID") or ""

    @property
    def start(self) -> int:
        return int(self._need("Record/In").text)

    @start.setter
    def start(self, frame: int) -> None:
        self._need("Record/In").text = str(int(frame))

    @property
    def duration(self) -> int:
        return int(self._need("Record/Duration").text)

    @duration.setter
    def duration(self, frames: int) -> None:
        self._need("Record/Duration").text = str(int(frames))

    @property
    def end(self) -> int:
        """First frame AFTER the shot."""
        return self.start + self.duration

    # -- frames with values of their own -------------------------------------
    # A <Frame> in a shot holds levels for that one frame, counted from the
    # shot's start (EditOffset); they win over the shot's.
    def take_frames(self) -> list[tuple[int, ET.Element]]:
        """Remove the shot's <Frame>s. Returns them with their frame numbers in the film."""
        taken = [(self.start + int(node.findtext(self._q("EditOffset"))), node)
                 for node in self.element.findall(self._q("Frame"))]
        if taken:
            closing = self.element[-1].tail
            for _, node in taken:
                self.element.remove(node)
            self.element[-1].tail = closing
        return taken

    def give_frames(self, frames) -> None:
        """Add those of take_frames()'s frames that lie in this shot."""
        for number, node in sorted(frames, key=lambda item: item[0]):
            if self.start <= number < self.end:
                node.find(self._q("EditOffset")).text = str(number - self.start)
                node.tail = self.element[-1].tail
                self.element[-1].tail = self.element.text
                self.element.append(node)

    def frames_with_trims(self, tid: int) -> int:
        """How many of the shot's frames have their own Level 8 for this target
        or their own Level 3, so the shot's do not reach them."""
        level = self._q("PluginNode/DVDynamicData") + "/*"
        return sum(any(one.get("level") == "3" or one.get("level") == "8" and one.findtext(self._q("TID")) == str(tid)
                       for one in node.iterfind(level)) for node in self.element.iterfind(self._q("Frame")))

    def has_frame_trims(self) -> bool:
        """Whether any of the shot's <Frame>s has a Level 8 of its own."""
        level = self._q("PluginNode/DVDynamicData") + "/*"
        return any(one.get("level") == "8" for node in self.element.iterfind(self._q("Frame"))
                   for one in node.iterfind(level))

    def drop_frame_analysis(self, targets, trims: bool = False) -> None:
        """Take Level 1, Level 3 and these targets' Level 2 out of the shot's
        <Frame>s, for a new analysis of the whole shot; with trims=True their
        Level 8 too (frame trims come only from the file: made on its analysis)."""
        keep = []
        for number, node in self.take_frames():
            levels = node.find(self._q("PluginNode/DVDynamicData"))
            for level in list(levels):
                tid = level.findtext(self._q("TID"))
                if (level.get("level") in ("1", "3") or level.get("level") == "2" and int(tid) in targets
                        or trims and level.get("level") == "8"):
                    levels.remove(level)
            if len(levels):
                keep.append((number, node))
        self.give_frames(keep)

    # -- generic access to any level ---------------------------------------
    @property
    def _dynamic(self) -> ET.Element:
        return self._need("PluginNode/DVDynamicData")

    def levels(self, number: int) -> list[ET.Element]:
        """All <LevelN> elements of this shot (L2 and L8 repeat per target)."""
        return self._dynamic.findall(self._q(f"Level{number}"))

    def _level_for_target(self, number: int, tid: int) -> ET.Element:
        for level in self.levels(number):
            node = level.find(self._q("TID"))
            if node is not None and int(node.text) == tid:
                return level
        raise DvXmlError(f"shot at frame {self.start}: no Level{number} for target {tid}")

    def get_values(self, number: int, field: str, tid: int | None = None) -> tuple[float, ...]:
        """Numbers of <LevelN>/<field>, e.g. get_values(2, 'Trim', tid=1)."""
        level = self._level_for_target(number, tid) if tid is not None else self._first(number)
        node = level.find(self._q(field))
        if node is None:
            raise DvXmlError(f"shot at frame {self.start}: Level{number} has no <{field}>")
        return _floats(node.text)

    def set_values(self, number: int, field: str, values, tid: int | None = None) -> None:
        """Replace the numbers of <LevelN>/<field>. The count must not change."""
        level = self._level_for_target(number, tid) if tid is not None else self._first(number)
        node = level.find(self._q(field))
        if node is None:
            raise DvXmlError(f"shot at frame {self.start}: Level{number} has no <{field}>")
        values = tuple(values)
        have = len((node.text or "").split())
        if len(values) != have:
            raise DvXmlError(f"Level{number} <{field}> holds {have} numbers, got {len(values)}")
        node.text = " ".join(fmt(v) for v in values)

    def _first(self, number: int) -> ET.Element:
        found = self.levels(number)
        if not found:
            raise DvXmlError(f"shot at frame {self.start}: no Level{number}")
        return found[0]

    # -- named shortcuts ----------------------------------------------------
    @property
    def l1(self) -> tuple[float, float, float]:
        """Analysis: (min, average, max) in PQ 0..1, before the L3 offset."""
        return self.get_values(1, "ImageCharacter")

    @l1.setter
    def l1(self, values) -> None:
        self.set_values(1, "ImageCharacter", values)

    @property
    def l3(self) -> tuple[float, float, float]:
        """Offset added to L1: (min, average, max)."""
        return self.get_values(3, "L1Offset") if self.levels(3) else (0.0, 0.0, 0.0)

    @l3.setter
    def l3(self, values) -> None:
        self.set_values(3, "L1Offset", values)

    @property
    def l1_effective(self) -> tuple[float, float, float]:
        """L1 + L3: what the display mapping actually uses."""
        return tuple(a + b for a, b in zip(self.l1, self.l3))

    @property
    def aspect(self) -> float | None:
        """This shot's own picture shape (Level 5, the image aspect ratio), or
        None when it has no Level 5 and the film's ImageAspectRatio applies."""
        found = self.levels(5)
        if not found:
            return None
        values = _floats(found[0].findtext(self._q("AspectRatios")))
        if len(values) != 2:
            raise DvXmlError(f"shot at frame {self.start}: Level5 <AspectRatios> needs two numbers")
        return values[1]

    def set_aspect(self, canvas: float, image: float | None) -> None:
        """Give the shot its own Level 5 (canvas and image aspect ratio), or
        remove it with image=None so the film's ratio applies again."""
        dynamic = self._dynamic
        for level in self.levels(5):
            children = list(dynamic)
            index = children.index(level)
            if index:                                    # keep the layout of what stays
                children[index - 1].tail = level.tail
            dynamic.remove(level)
        if image is None:
            return
        children = list(dynamic)
        after = None
        for number in (3, 2, 1):                         # Level 5 goes after 1 / 2 / 3, before 8 and 9
            found = [c for c in children if c.tag == self._q(f"Level{number}")]
            if found:
                after = found[-1]
                break
        if after is None:
            raise DvXmlError(f"shot at frame {self.start}: no Level 1 to place Level 5 after")
        outer = dynamic.text or "\n"
        level = ET.Element(self._q("Level5"), {"level": "5"})
        level.text = outer + "  "
        child = ET.SubElement(level, self._q("AspectRatios"))
        child.text = f"{fmt(canvas)} {fmt(image)}"
        child.tail = outer
        level.tail = after.tail
        after.tail = outer
        dynamic.insert(children.index(after) + 1, level)

    def set_canvas(self, canvas: float) -> None:
        """The canvas ratio in this shot's Level 5, if it has one."""
        for level in self.levels(5):
            node = level.find(self._q("AspectRatios"))
            node.text = f"{fmt(canvas)} {fmt(_floats(node.text)[1])}"

    @property
    def targets(self) -> list[int]:
        """Target display ids that have an L2 trim on this shot."""
        return [int(level.find(self._q("TID")).text) for level in self.levels(2)]

    def l2(self, tid: int) -> tuple[float, ...]:
        """The nine L2 trim numbers for one target display."""
        return self.get_values(2, "Trim", tid=tid)

    def set_l2(self, tid: int, values) -> None:
        self.set_values(2, "Trim", values, tid=tid)

    def put_l2(self, tid: int, values) -> None:
        """Set a target's L2, adding its block (after the other Level 2s, else
        after Level 1) when the shot has none for that target yet."""
        if tid in self.targets:
            return self.set_l2(tid, values)
        dynamic = self._dynamic
        children = list(dynamic)
        found = self.levels(2) or self.levels(1)
        if not found:
            raise DvXmlError(f"shot at frame {self.start}: no Level 1 to place Level 2 after")
        after = found[-1]
        outer = dynamic.text or "\n"
        level = ET.Element(self._q("Level2"), {"level": "2"})
        level.text = outer + "  "
        for index, (tag, text) in enumerate((("TID", str(int(tid))), ("Trim", " ".join(fmt(v) for v in values)))):
            child = ET.SubElement(level, self._q(tag))
            child.text = text
            child.tail = outer if index == 1 else outer + "  "
        level.tail = after.tail
        after.tail = outer
        dynamic.insert(children.index(after) + 1, level)

    # -- Level 8: the trims a CM v4.0 display actually uses ------------------
    def has_l8(self, tid: int) -> bool:
        return any(int(level.findtext(self._q("TID"))) == tid for level in self.levels(8))

    def trims(self, tid: int) -> dict:
        """The Level 8 trims for one target display, by name. A shot with no
        Level 8 block for that target reads as all zeros (= no trim)."""
        out = {name: 0.0 for name in TRIM_NAMES}
        out["saturation"] = [0.0] * 6
        out["hue"] = [0.0] * 6
        if not self.has_l8(tid):
            return out
        level = self._level_for_target(8, tid)
        six = _floats(level.findtext(self._q("L8Trim")))
        for name, position in L8TRIM_POSITION.items():
            if position < len(six):
                out[name] = six[position]
        for name, tag in L8_SINGLE.items():
            values = _floats(level.findtext(self._q(tag)))
            if values:
                out[name] = values[0]
        for name, tag in L8_SIX.items():
            values = _floats(level.findtext(self._q(tag)))
            if len(values) == 6:
                out[name] = list(values)
        return out

    def set_trims(self, tid: int, **changes) -> None:
        """Change Level 8 trims by name, e.g. set_trims(1, gain=0.05, lift=-0.01).
        The Level 8 block is created (all zeros) if the shot has none for that
        target. Names: see TRIM_NAMES, plus saturation= and hue= (six numbers,
        in the order of COLOURS)."""
        unknown = set(changes) - set(TRIM_NAMES) - set(L8_SIX)
        if unknown:
            raise DvXmlError(f"unknown trim name(s): {', '.join(sorted(unknown))}")
        current = self.trims(tid)
        current.update(changes)
        for name in L8_SIX:
            if len(tuple(current[name])) != 6:
                raise DvXmlError(f"{name} needs six numbers ({', '.join(COLOURS)})")
        level = self._level_for_target(8, tid) if self.has_l8(tid) else self._new_l8(tid)
        six = [0.0] * 6
        for name, position in L8TRIM_POSITION.items():
            six[position] = current[name]
        self._set_child(level, "L8Trim", " ".join(fmt(v) for v in six))
        for name, tag in L8_SINGLE.items():
            self._set_child(level, tag, fmt(current[name]))
        for name, tag in L8_SIX.items():
            self._set_child(level, tag, " ".join(fmt(v) for v in current[name]))

    def remove_l8(self, tid: int) -> None:
        """Take a target's Level 8 block out again (the reverse of creating it)."""
        if not self.has_l8(tid):
            return
        dynamic = self._dynamic
        level = self._level_for_target(8, tid)
        children = list(dynamic)
        index = children.index(level)
        if index > 0:
            children[index - 1].tail = level.tail
        else:
            dynamic.text = level.tail
        dynamic.remove(level)

    def _set_child(self, level: ET.Element, tag: str, text: str) -> None:
        node = level.find(self._q(tag))
        if node is None:
            raise DvXmlError(f"shot at frame {self.start}: Level8 has no <{tag}>")
        node.text = text

    def _new_l8(self, tid: int) -> ET.Element:
        """Add an all-zero Level 8 block for a target, laid out exactly as
        Resolve writes it, after the other Level 8 / 5 / 3 / 2 blocks."""
        dynamic = self._dynamic
        children = list(dynamic)
        after = None
        for number in (8, 5, 3, 2, 1):                  # in level order: a Level 5 comes before 8
            found = [c for c in children if c.tag == self._q(f"Level{number}")]
            if found:
                after = found[-1]
                break
        if after is None:
            raise DvXmlError(f"shot at frame {self.start}: no Level 1 to place Level 8 after")
        outer = dynamic.text or "\n"                    # line break + indent of a <LevelN>
        inner = outer + "  "                            # ... of its children
        level = ET.Element(self._q("Level8"), {"level": "8"})
        level.text = inner
        parts = [("TID", str(int(tid))), ("L8Trim", "0 0 0 0 0 0"), ("MidContrastBias", "0"),
                 ("HighlightClipping", "0"), ("SaturationVectorField", "0 0 0 0 0 0"),
                 ("HueVectorField", "0 0 0 0 0 0")]
        for index, (tag, text) in enumerate(parts):
            child = ET.SubElement(level, self._q(tag))
            child.text = text
            child.tail = outer if index == len(parts) - 1 else inner
        level.tail = after.tail
        after.tail = outer
        dynamic.insert(children.index(after) + 1, level)
        return level


class DvXml(_View):
    """A whole Dolby Vision XML file."""
    load_note = ""                 # what had to be changed to open the file, for the page
    converted_from = None          # "2.0.5" when the file was CM v2.9 and was converted on opening,
                                   # "madVR" for a new film whose cuts madVR found (see newfilm.py)

    def __init__(self, tree: ET.ElementTree, ns: str, newline: str, declaration: str, tail: str):
        super().__init__(tree.getroot(), ns)
        self.tree = tree
        self._newline = newline
        self._declaration = declaration
        self._tail = tail
        self._track = self._need("Outputs/Output/Video/Track")
        self._output = self._need("Outputs/Output")

    # -- load / save ---------------------------------------------------------
    @classmethod
    def load(cls, path) -> "DvXml":
        return cls.from_bytes(Path(path).read_bytes(), path)

    @classmethod
    def from_text(cls, text: str, bom: bool = False) -> "DvXml":
        """A document from text made by to_text() (used to step back through edits)."""
        return cls.from_bytes((codecs.BOM_UTF8 if bom else b"") + text.encode("utf-8"), "the document")

    @classmethod
    def from_bytes(cls, raw: bytes, path="the document") -> "DvXml":
        bom = raw.startswith(codecs.BOM_UTF8)
        try:
            text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise DvXmlError(f"{path}: not UTF-8 text ({error})") from error
        newline = "\r\n" if "\r\n" in text else "\n"
        match = re.match(r"\s*(<\?xml[^>]*\?>)?", text)
        declaration = match.group(1) or ""
        tail = text[len(text.rstrip()):]

        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        try:
            root = ET.fromstring(raw, parser=parser)
        except ET.ParseError as error:
            raise DvXmlError(f"{path}: not well-formed XML ({error})") from error

        ns_match = _NS_RE.match(root.tag)
        ns, name = (ns_match.group(1), ns_match.group(2)) if ns_match else ("", root.tag)
        if name != "DolbyLabsMDF":
            raise DvXmlError(f"{path}: root element is <{name}>, not a Dolby Vision XML")
        if ns != NS_402:
            from .convert import cm29_to_402, is_cm29              # here: convert imports this module
            if not ns and is_cm29(root):
                # CM v2.9: opened as a 4.0.2 copy whose shots all wait for Analyse
                doc = cls.from_bytes(cm29_to_402(root).encode("utf-8"), path)
                doc.converted_from = root.get("version")
                return doc
            version = root.findtext(f"{{{ns}}}Version") or root.get("version") or "unknown"
            if version not in ("5.1.0", "4.0.2"):
                raise DvXmlError(f"{path}: metadata version {version} - this editor opens 4.0.2 and 5.1.0 (CM v4.0) "
                                 "and 2.0.5 (CM v2.9).")
            from . import settings
            from .convert import cm40_to_402
            metafier = settings.tool("metafier")
            if metafier is None:
                raise DvXmlError(f"{path}: a {version} XML is saved as 4.0.2 by metafier first. {settings.missing('metafier')}")
            made, note = cm40_to_402(raw, metafier)
            doc = cls.from_bytes(made, path)
            doc.load_note = note
            return doc
        doc = cls(ET.ElementTree(root), ns, newline, declaration, tail)
        doc._bom = bom
        from .newfilm import NEW_FILM_NOTE                       # here: newfilm imports this module
        if any((node.text or "").strip() == NEW_FILM_NOTE for node in root.iter(f"{{{ns}}}Comment")):
            doc.converted_from = "madVR"                         # a new film: its analysis is still a stand-in
        return doc

    def to_text(self) -> str:
        ET.register_namespace("", self._ns)
        body = ET.tostring(self.element, encoding="unicode", short_empty_elements=True)
        body = body.replace(" />", "/>")
        text = (self._declaration + "\n" if self._declaration else "") + body + self._tail
        if self._newline != "\n":
            text = text.replace("\r\n", "\n").replace("\n", self._newline)
        return text

    def save(self, path) -> None:
        """Write the file. A byte-order mark is kept if the source had one."""
        mark = codecs.BOM_UTF8 if getattr(self, "_bom", False) else b""
        Path(path).write_bytes(mark + self.to_text().encode("utf-8"))

    # -- whole-file facts ------------------------------------------------------
    @property
    def version(self) -> str:
        return self._text("Version") or ""

    @property
    def edit_rate(self) -> tuple[int, int]:
        """Frame rate as (numerator, denominator), e.g. (24000, 1001)."""
        parts = self._track.findtext(self._q("EditRate")).split()
        return int(parts[0]), int(parts[1]) if len(parts) > 1 else 1

    @property
    def fps(self) -> float:
        num, den = self.edit_rate
        return num / den

    @property
    def canvas_aspect(self) -> float:
        return float(self._output.findtext(self._q("CanvasAspectRatio")))

    @property
    def image_aspect(self) -> float:
        return float(self._output.findtext(self._q("ImageAspectRatio")))

    def set_canvas_aspect(self, canvas: float) -> None:
        """Another frame shape for the film, and for the shots that name it in their Level 5."""
        self._output.find(self._q("CanvasAspectRatio")).text = fmt(canvas)
        for shot in self.shots:
            shot.set_canvas(canvas)

    def set_image_aspect(self, image: float) -> None:
        self._output.find(self._q("ImageAspectRatio")).text = fmt(image)

    def shot_aspect(self, shot: Shot) -> float:
        """The picture shape of one shot: its own Level 5, else the film's."""
        own = shot.aspect
        return own if own else self.image_aspect

    @property
    def cm_version(self) -> str:
        return (self._track.findtext(self._q("PluginNode/Level254/CMVersion")) or "").strip()

    @property
    def max_cll_fall(self) -> tuple[float, float]:
        level6 = self._track.find(self._q("Level6"))
        if level6 is None:
            return (0.0, 0.0)
        return float(level6.findtext(self._q("MaxCLL"))), float(level6.findtext(self._q("MaxFALL")))

    def set_max_cll_fall(self, cll: float, fall: float) -> None:
        """MaxCLL / MaxFALL (Level 6), in nits. Adds the Level 6 if there is none."""
        level6 = self._track.find(self._q("Level6"))
        if level6 is None:
            plugin = self._track.find(self._q("PluginNode"))
            children = list(self._track)
            level6 = ET.Element(self._q("Level6"), {"level": "6"})
            indent = (children[children.index(plugin) - 1].tail if plugin is not None and children.index(plugin)
                      else self._track.text) or "\n"
            level6.text = indent + "  "
            for index, tag in enumerate(("MaxCLL", "MaxFALL")):
                ET.SubElement(level6, self._q(tag)).tail = indent if index else indent + "  "
            level6.tail = indent
            self._track.insert(children.index(plugin) if plugin is not None else len(children), level6)
        level6.find(self._q("MaxCLL")).text = fmt(cll)
        level6.find(self._q("MaxFALL")).text = fmt(fall)

    def _add_target(self, tid: int, name: str, primaries, peak: float, minimum: str) -> None:
        """A <TargetDisplay> after the last one, laid out as cm_analyze writes it."""
        globaldata = self._track.find(self._q("PluginNode/DVGlobalData"))
        nodes = globaldata.findall(self._q("TargetDisplay")) or globaldata.findall(self._q("MasteringDisplay"))
        after = nodes[-1]
        children = list(globaldata)
        indent = globaldata.text or "\n"
        display = ET.Element(self._q("TargetDisplay"))
        rows = [("ID", str(tid)), ("Name", name), ("Primaries", None), ("WhitePoint", "0.3127 0.329"),
                ("PeakBrightness", fmt(peak)), ("MinimumBrightness", minimum), ("EOTF", "pq"), ("DiagonalSize", "42")]
        display.text = indent + "  "
        for index, (tag, text) in enumerate(rows):
            child = ET.SubElement(display, self._q(tag))
            if text is None:
                child.text = indent + "    "
                for k, (colour, value) in enumerate(zip(("Red", "Green", "Blue"), primaries)):
                    leaf = ET.SubElement(child, self._q(colour))
                    leaf.text = value
                    leaf.tail = indent + ("  " if k == 2 else "    ")
            else:
                child.text = text
            child.tail = indent if index == len(rows) - 1 else indent + "  "
        display.tail = after.tail
        after.tail = indent
        globaldata.insert(children.index(after) + 1, display)

    def ensure_targets(self) -> list[int]:
        """Give the film the 600 and 1000-nit target displays it lacks (a
        target of that peak brightness counts, whatever its ID). Returns the
        IDs added. Shots get their L2 for them from Analyse."""
        have = {round(t["peak"]) for t in self.target_displays}
        ids = {t["id"] for t in self.target_displays}
        added = []
        for peak, (tid, name, primaries) in STANDARD_TARGETS.items():
            if peak not in have and tid not in ids:
                self._add_target(tid, name, primaries, peak, "0")
                added.append(tid)
        return added

    def for_rpu(self) -> "DvXml":
        """A copy for dovi_tool generate: with the 300-nit target and a blank
        Level 8 for it on every shot, so the RPU gets L8 for 100 and 300 nits
        and the 300-nit Level 10. The film
        itself is not changed (the 300-nit target is not one to trim here)."""
        doc = DvXml.from_text(self.to_text())
        if any(round(t["peak"]) == 300 for t in doc.target_displays):
            return doc
        tid = 25 if self.mastering_display["id"] in BT2020_MASTERING else 24
        name, primaries = TARGET_300[tid]
        doc._add_target(tid, name, primaries, 300, "0")
        for shot in doc.shots:
            shot.set_trims(tid)                    # an all-zero (neutral) Level 8
        return doc

    def _display(self, node: ET.Element) -> dict:
        get = lambda name: (node.findtext(self._q(name)) or "").strip()
        return {
            "id": int(get("ID")),
            "name": get("Name"),
            "peak": float(get("PeakBrightness")),
            "min": float(get("MinimumBrightness")),
        }

    @property
    def mastering_display(self) -> dict:
        node = self._track.find(self._q("PluginNode/DVGlobalData/MasteringDisplay"))
        if node is None:
            raise DvXmlError("<MasteringDisplay> is missing")
        return self._display(node)

    @property
    def target_displays(self) -> list[dict]:
        nodes = self._track.findall(self._q("PluginNode/DVGlobalData/TargetDisplay"))
        return [self._display(node) for node in nodes]

    def target_colour(self, tid: int) -> dict | None:
        """How a target display codes its picture: EOTF ("pq", "gamma_bt1886",
        ...), the x of its red primary and white point, and its brightness
        range. None if the file has no such target."""
        for node in self._track.findall(self._q("PluginNode/DVGlobalData/TargetDisplay")):
            get = lambda name: (node.findtext(self._q(name)) or "").strip()
            if get("ID") != str(tid):
                continue
            first = lambda text: float(text.split()[0]) if text.split() else 0.0
            return {"eotf": get("EOTF").lower(), "red_x": first(get("Primaries/Red")),
                    "white_x": first(get("WhitePoint")), "min": float(get("MinimumBrightness") or 0),
                    "peak": float(get("PeakBrightness") or 0)}
        return None

    # -- shots -----------------------------------------------------------------
    @property
    def shots(self) -> list[Shot]:
        return [Shot(node, self._ns) for node in self._track.findall(self._q("Shot"))]

    @property
    def frame_count(self) -> int:
        shots = self.shots
        return max((shot.end for shot in shots), default=0)

    # -- cuts ------------------------------------------------------------------
    # A cut is where one shot ends and the next begins. These three change the
    # cuts and nothing else (a frame with values of its own keeps them); the
    # brightness analysis of a changed shot is only a stand-in until the shot
    # has been analysed again (see analyse.py).
    def merge(self, first: int, last: int) -> Shot:
        """Remove every cut between shots[first] and shots[last]: they become
        one shot. It keeps the metadata (trims, ID) of the longest of them;
        its analysis becomes the darkest minimum, the brightest maximum and the
        average weighted by length, of what the mapping used for each."""
        shots = self.shots
        if not 0 <= first < last < len(shots):
            raise DvXmlError("merge needs two or more shots that are next to each other")
        group = shots[first:last + 1]
        for a, b in zip(group, group[1:]):
            if a.end != b.start:
                raise DvXmlError(f"the shots at frames {a.start} and {b.start} do not touch; they cannot be merged")
        keep = max(group, key=lambda shot: shot.duration)
        total = sum(shot.duration for shot in group)
        used = [shot.l1_effective for shot in group]
        wanted = (min(u[0] for u in used),
                  sum(u[1] * shot.duration for u, shot in zip(used, group)) / total,
                  max(u[2] for u in used))
        keep.l1 = tuple(min(max(value - offset, 0.0), 1.0) for value, offset in zip(wanted, keep.l3))
        frames = [frame for shot in group for frame in shot.take_frames()]
        keep.start, keep.duration = group[0].start, total
        keep.give_frames(frames)
        keep.element.tail = group[-1].element.tail
        for shot in group:
            if shot is not keep:
                self._track.remove(shot.element)
        return keep

    def split(self, index: int, frame: int) -> Shot:
        """Add a cut at `frame` inside shots[index]. Returns the new shot (the
        second part), a copy of the first with its own ID."""
        shot = self.shots[index]
        if not shot.start < frame < shot.end:
            raise DvXmlError(f"a new cut in this shot must be at a frame from {shot.start + 1} to {shot.end - 1}")
        frames = shot.take_frames()
        element = copy.deepcopy(shot.element)
        new = Shot(element, self._ns)
        identity = new._find("UniqueID")
        if identity is not None:
            identity.text = str(uuid.uuid4())
        new.start, new.duration = frame, shot.end - frame
        shot.duration = frame - shot.start
        for part in (shot, new):
            part.give_frames(frames)
        position = list(self._track).index(shot.element)
        if index + 1 == len(self.shots):                  # the last shot's tail closes the track
            before = self.shots[index - 1].element.tail if index else (shot.element.tail or "") + "  "
            shot.element.tail = before
        self._track.insert(position + 1, element)
        return new

    def move_cut(self, index: int, frame: int) -> None:
        """Move the cut at the start of shots[index] to `frame`."""
        shots = self.shots
        if not 1 <= index < len(shots):
            raise DvXmlError("there is no cut before the first shot")
        before, shot = shots[index - 1], shots[index]
        if not before.start < frame < shot.end:
            raise DvXmlError(f"this cut can move to a frame from {before.start + 1} to {shot.end - 1}")
        end = shot.end
        frames = before.take_frames() + shot.take_frames()
        before.duration = frame - before.start
        shot.start, shot.duration = frame, end - frame
        for part in (before, shot):
            part.give_frames(frames)

    def problems(self) -> list[str]:
        """Structural problems this module can see by itself (not a
        replacement for `metafier --validate`)."""
        found = []
        expected = 0
        for index, shot in enumerate(self.shots, start=1):
            if shot.duration <= 0:
                found.append(f"shot {index}: duration {shot.duration}")
            if shot.start > expected:
                found.append(f"shot {index}: gap, frames {expected}-{shot.start - 1} belong to no shot")
            elif shot.start < expected:
                found.append(f"shot {index}: overlaps the shot before it by {expected - shot.start} frames")
            expected = shot.end
        return found

    def summary(self) -> str:
        shots = self.shots
        md = self.mastering_display
        cll, fall = self.max_cll_fall
        lines = [
            f"metadata version : {self.version} (CM version field: {self.cm_version})",
            f"frame rate       : {self.fps:.3f} fps ({self.edit_rate[0]}/{self.edit_rate[1]})",
            f"shots / frames   : {len(shots)} / {self.frame_count}",
            f"aspect ratios    : canvas {fmt(self.canvas_aspect)}, image {fmt(self.image_aspect)}",
            f"mastering display: {md['name']} (id {md['id']}, {fmt(md['min'])}-{fmt(md['peak'])} nits)",
            "target displays  : " + ", ".join(f"{t['id']} = {fmt(t['peak'])} nits" for t in self.target_displays),
            f"MaxCLL / MaxFALL : {fmt(cll)} / {fmt(fall)}",
        ]
        problems = self.problems()
        lines.append("structure        : " + ("ok" if not problems else f"{len(problems)} problem(s)"))
        lines += [f"  - {problem}" for problem in problems]
        return "\n".join(lines)


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        sys.exit("usage: python -m dvshot.dvxml <file.xml>")
    try:
        print(DvXml.load(sys.argv[1]).summary())
    except DvXmlError as error:
        sys.exit(f"error: {error}")
