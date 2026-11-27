"""Read the pads of every footprint in a saved .PcbLib, without Altium.

Used by compare_footprint_pads and check_pin_pad_match: reading the file
needs no running Altium, so it works while Altium is busy or showing a
dialog, adds nothing to Altium's leaking memory, and never has to switch the
library Altium shows (PCBServer.GetPCBLibraryByPath ignores its path and
returns the library in front). It reads what is SAVED: unsaved edits in an
open library are not seen.

A .PcbLib is an OLE compound file with one storage per footprint. Its "Data"
stream holds the footprint name and then the primitives as binary records:
a type byte followed by length-prefixed subrecords. Pads (type 2) have six
subrecords: name, three unknown, the main geometry and an optional per-layer
size table. The layout follows KiCad's Altium importer
(altium_parser_pcb.cpp, APAD6). Coordinates are in Altium internal units
(10,000 per mil), relative to the footprint origin.
"""
import math
import struct
from pathlib import Path
from typing import Dict, List, Optional

from schdoc_reader import CompoundFile

UNITS_PER_MIL = 10000.0
# Subrecords per record type; anything else stops the reader
_SUBRECORDS = {1: 1, 2: 6, 3: 1, 4: 1, 5: 2, 6: 1, 11: 1, 12: 1}
SHAPES = {1: "round", 2: "rect", 3: "octagonal", 9: "roundrect"}
HOLE_SHAPES = {0: "round", 1: "square", 2: "slot"}
LAYERS = {1: "Top", 32: "Bottom", 74: "MultiLayer"}


class _Tree(CompoundFile):
    """CompoundFile plus the storage tree, to reach <footprint>/Data."""

    def __init__(self, data: bytes):
        super().__init__(data)
        dir_data = self._chain(struct.unpack_from("<I", data, 48)[0])
        self.links = []
        for off in range(0, len(dir_data), 128):
            left, right, child = struct.unpack_from("<III", dir_data, off + 68)
            self.links.append((left, right, child))

    def children(self, index: int) -> List[int]:
        out, todo = [], [self.links[index][2]]
        while todo:
            i = todo.pop()
            if i >= len(self.entries) or i == 0xFFFFFFFF:
                continue
            out.append(i)
            todo += [self.links[i][0], self.links[i][1]]
        return out

    def read(self, index: int) -> bytes:
        _, _, start, size = self.entries[index]
        raw = self._mini_chain(start) if size < self.mini_cutoff else self._chain(start)
        return raw[:size]


def _string(block: bytes) -> str:
    """A subrecord holding one length-prefixed string."""
    if not block:
        return ""
    n = block[0]
    return decode_name(block[1:1 + n])


def decode_name(raw: bytes) -> str:
    """A name as Altium shows it. Libraries keep names in the ANSI code page
    of the PC that saved them: GBK for libraries saved on Chinese Windows, where
    latin-1 turned 二号金属接线柱 into mojibake that matched no footprint
    (check_pin_pad_match, 2026-11-18). UTF-8, then GBK, then latin-1."""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _pad(subs: List[bytes]) -> Optional[dict]:
    main = subs[4]
    if len(main) < 110:
        return None
    p = 0
    layer, flags1 = main[0], main[1]
    p = 13      # layer, 2 flag bytes, net u16, 2 skipped, component u16, 4 skipped
    x, y, tx, ty, mx, my, bx, by, hole = struct.unpack_from("<9i", main, p)
    p += 36
    top_shape, mid_shape, bot_shape = main[p], main[p + 1], main[p + 2]
    p += 3
    rotation, = struct.unpack_from("<d", main, p)
    p += 8
    plated = main[p] != 0
    mode = main[p + 2]
    pad = {"name": _string(subs[0]), "x": x / UNITS_PER_MIL, "y": y / UNITS_PER_MIL,
           "w": tx / UNITS_PER_MIL, "h": ty / UNITS_PER_MIL, "shape": SHAPES.get(top_shape, str(top_shape)),
           "rot": round(rotation % 360.0, 3), "hole": hole / UNITS_PER_MIL, "plated": plated,
           "layer": LAYERS.get(layer, str(layer)), "mode": mode}
    if mode != 0:   # top-middle-bottom or full stack: the other layers count too
        pad.update(mid=(mx / UNITS_PER_MIL, my / UNITS_PER_MIL, mid_shape),
                   bot=(bx / UNITS_PER_MIL, by / UNITS_PER_MIL, bot_shape))
    table = subs[5]
    if len(table) >= 596:
        hole_shape = table[262]
        pad["hole_shape"] = HOLE_SHAPES.get(hole_shape, str(hole_shape))
        if hole_shape == 2:
            slot, = struct.unpack_from("<i", table, 263)
            slot_rot, = struct.unpack_from("<d", table, 267)
            pad["slot"] = slot / UNITS_PER_MIL
            pad["slot_rot"] = round(slot_rot % 360.0, 3)
        if top_shape in (1, 2, 9) and table[564]:
            pad["corner_pct"] = table[564]
            if top_shape == 9 or (top_shape == 1 and table[564] < 100):
                pad["shape"] = "roundrect"
    return pad


def parse_data(data: bytes) -> dict:
    """{"name", "pads": [...], "complete": bool} from a footprint's Data stream."""
    n, = struct.unpack_from("<I", data, 0)
    name = _string(data[4:4 + n])
    off = 4 + n
    pads, complete = [], True
    while off + 5 <= len(data):
        kind = data[off]
        off += 1
        count = _SUBRECORDS.get(kind)
        if count is None:
            complete = False
            break
        subs = []
        for _ in range(count):
            size, = struct.unpack_from("<I", data, off)
            off += 4
            subs.append(data[off:off + size])
            off += size
        if kind == 2:
            p = _pad(subs)
            if p is not None:
                pads.append(p)
    return {"name": name, "pads": pads, "complete": complete}


def read_library(path) -> Dict[str, dict]:
    """{footprint name: {"name", "pads", "complete"}} for a saved .PcbLib."""
    tree = _Tree(Path(path).read_bytes())
    out = {}
    for i in tree.children(0):
        name, kind = tree.entries[i][0], tree.entries[i][1]
        if kind != 1:   # storages only
            continue
        data = next((tree.read(c) for c in tree.children(i)
                     if tree.entries[c][0] == "Data" and tree.entries[c][1] == 2), None)
        if data is None or name in ("Library", "FileVersionInfo"):
            continue
        try:
            fp = parse_data(data)
        except (struct.error, IndexError):
            continue
        if fp["name"]:
            out[fp["name"]] = fp
    return out


def _close(a, b, tol):
    return abs(a - b) <= tol


def pad_differences(a: dict, b: dict, tol: float = 0.01) -> List[str]:
    """What differs between two pads (same name), as short texts in mils."""
    out = []
    if not (_close(a["x"], b["x"], tol) and _close(a["y"], b["y"], tol)):
        out.append(f"pos ({a['x']:g},{a['y']:g})->({b['x']:g},{b['y']:g})")
    if not (_close(a["w"], b["w"], tol) and _close(a["h"], b["h"], tol)):
        out.append(f"size {a['w']:g}x{a['h']:g}->{b['w']:g}x{b['h']:g}")
    for key in ("shape", "layer", "plated", "hole_shape"):
        if a.get(key) != b.get(key):
            out.append(f"{key} {a.get(key)}->{b.get(key)}")
    if not _close(a["hole"], b["hole"], tol):
        out.append(f"hole {a['hole']:g}->{b['hole']:g}")
    if not _close(a.get("slot", 0), b.get("slot", 0), tol):
        out.append(f"slot {a.get('slot', 0):g}->{b.get('slot', 0):g}")
    if not _close(a["rot"], b["rot"], 0.01):
        # A symmetric pad turned by 180 degrees is the same pad
        sym = a["shape"] in ("round", "rect", "roundrect") and b["shape"] == a["shape"]
        if not (sym and _close(math.fmod(abs(a["rot"] - b["rot"]), 180.0), 0.0, 0.01)):
            out.append(f"rot {a['rot']:g}->{b['rot']:g}")
    if a.get("mid") != b.get("mid") or a.get("bot") != b.get("bot"):
        out.append("layer stack sizes differ")
    return out


def _by_name(pads: List[dict]) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    for p in pads:
        out.setdefault(p["name"], []).append(p)
    for v in out.values():
        v.sort(key=lambda p: (round(p["x"], 2), round(p["y"], 2)))
    return out


def compare_footprints(a: dict, b: dict, tol: float = 0.01, max_items: int = 6) -> List[str]:
    """Differences between two footprints' pads; [] when they match. A
    footprint whose pads all moved by the same vector (another origin) is
    reported in one line; at most max_items lines per footprint."""
    pa, pb = _by_name(a["pads"]), _by_name(b["pads"])
    if set(pa) == set(pb) and all(len(pa[n]) == len(pb[n]) for n in pa) and pa:
        pairs = [(x, y) for n in pa for x, y in zip(pa[n], pb[n])]
        dx, dy = pairs[0][1]["x"] - pairs[0][0]["x"], pairs[0][1]["y"] - pairs[0][0]["y"]
        if (abs(dx) > tol or abs(dy) > tol) and all(
                _close(y["x"] - x["x"], dx, tol) and _close(y["y"] - x["y"], dy, tol) for x, y in pairs):
            shifted = [dict(y, x=y["x"] - dx, y=y["y"] - dy) for _, y in pairs]
            rest = [d for (x, _), y in zip(pairs, shifted) for d in pad_differences(x, y, tol)]
            line = f"all pads shifted by ({dx:+.4g},{dy:+.4g}) mil (another origin)"
            return [line] + (["and: " + "; ".join(rest[:max_items])] if rest else [])
    out = []
    for name in sorted(set(pa) | set(pb), key=_natural):
        la, lb = pa.get(name, []), pb.get(name, [])
        if len(la) != len(lb):
            out.append(f"pad {name or '(no name)'}: {len(la)} vs {len(lb)} pads")
            continue
        for x, y in zip(la, lb):
            d = pad_differences(x, y, tol)
            if d:
                out.append(f"pad {name or '(no name)'}: " + ", ".join(d))
    if len(out) > max_items:
        out = out[:max_items] + [f"... {len(out) - max_items} more pads differ"]
    return out


def _natural(s: str):
    import re
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def pad_names(fp: dict) -> List[str]:
    return sorted({p["name"] for p in fp["pads"]}, key=_natural)
