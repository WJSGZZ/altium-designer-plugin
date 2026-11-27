"""Find parts in given libraries (a company or course library) for a list of parts, without
Altium: schematic symbols in .SchLib files, footprints in .PcbLib files
(a .lib that is really either is recognised by its header).

What a part is described by depends on what the course gave:
  * a BOM (.xlsx or .csv with Comment / Designator / Footprint columns):
    one item per row;
  * no BOM: what the PDF shows, e.g. {"designator": "Y1", "value": "8MHz"},
    or a plain search text ("KEY", "SOT-23", "0603").

A symbol scores on: its default designator prefix against the part's
(Y? for a crystal, K?/S?/RESET? for keys), the value or name text in its
name, comment, description and parameters, the footprint text in its
footprint models, and the pin count. Footprints score on name and pad count.
Each candidate symbol says whether its footprint is found in the given
footprint libraries.

The library names are the library owner's: use the candidates as they are, never
rename them. Run as a script:
  python3 lib_search.py <lib or folder>[,<lib>...] <query | bom.xlsx | parts.json> [...]
"""
import csv
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from pcblib_pads import _Tree, decode_name, parse_data

# Designator prefixes that name the same kind of part
PREFIX_CLASSES = [
    {"Y", "X", "XTAL", "OSC", "G"},
    {"K", "S", "SW", "KEY", "RESET", "BTN", "AN", "KEY_UP", "WK_UP"},
    {"R", "RN", "RP", "VR"},
    {"C", "CA", "CE", "EC", "CP"},
    {"L", "FB"},
    {"D", "LED", "DS", "ZD"},
    {"Q", "QN", "T", "VT"},
    {"U", "IC", "N"},
    {"J", "P", "CN", "CON", "JP", "H", "JTAG", "USB"},
    {"F", "FU"},
    {"B", "BZ", "BEEP", "LS"},
]


# ---------------------------------------------------------------- reading

def _records(stream: bytes) -> list:
    """|KEY=VALUE records of a SchLib Data stream, text decoded as Altium
    shows it (UTF-8 copies first, else GBK, else cp1252)."""
    out, off = [], 0
    while off + 4 <= len(stream):
        header = int.from_bytes(stream[off:off + 4], "little")
        length, kind = header & 0xFFFFFF, header >> 24
        body = stream[off + 4:off + 4 + length]
        off += 4 + length
        if kind != 0:
            continue
        rec = {}
        for field in body.rstrip(b"\x00").split(b"|"):
            if b"=" not in field:
                continue
            k, v = field.split(b"=", 1)
            key = k.decode("latin-1").upper()
            if key.startswith("%UTF8%"):
                rec[key[6:]] = v.decode("utf-8", "replace")
            else:
                rec.setdefault(key, decode_name(v))
        out.append(rec)
    return out


def _kind(path: Path, tree: _Tree) -> str:
    ext = path.suffix.lower()
    if ext == ".schlib":
        return "sch"
    if ext == ".pcblib":
        return "pcb"
    for i in tree.children(0):
        if tree.entries[i][0] == "FileHeader":
            head = tree.read(i)[:200]
            if b"Schematic" in head:
                return "sch"
            if b"PCB" in head:
                return "pcb"
    return ""


def read_symbols(path, tree=None) -> list:
    tree = tree or _Tree(Path(path).read_bytes())
    out = []
    for i in tree.children(0):
        if tree.entries[i][1] != 1:
            continue
        data = next((tree.read(c) for c in tree.children(i) if tree.entries[c][0] == "Data"), None)
        if data is None:
            continue
        recs = _records(data)
        comp = next((r for r in recs if r.get("RECORD") == "1"), None)
        if comp is None:
            continue
        sym = {"lib": Path(path).name, "name": comp.get("LIBREFERENCE") or tree.entries[i][0],
               "description": comp.get("COMPONENTDESCRIPTION", ""), "prefix": "", "comment": "",
               "params": {}, "footprints": [], "pins": 0}
        pins = set()
        for r in recs:
            kind = r.get("RECORD")
            if kind == "34":
                sym["prefix"] = r.get("TEXT", "")
            elif kind == "41":
                if r.get("NAME", "").lower() == "comment":
                    sym["comment"] = r.get("TEXT", "")
                elif not r.get("TEXT", "").startswith("="):
                    sym["params"][r.get("NAME", "")] = r.get("TEXT", "")
            elif kind == "45" and r.get("MODELTYPE", "").upper() == "PCBLIB":
                sym["footprints"].append(r.get("MODELNAME", ""))
            elif kind == "2" and r.get("OWNERPARTID", "1") in ("1", "-1", "0"):
                pins.add(r.get("DESIGNATOR", r.get("NAME", "")))
        sym["pins"] = int(comp.get("ALLPINCOUNT", 0) or 0) or len(pins)
        out.append(sym)
    return out


def read_footprints(path, tree=None) -> list:
    tree = tree or _Tree(Path(path).read_bytes())
    out = []
    for i in tree.children(0):
        if tree.entries[i][1] != 1 or tree.entries[i][0] in ("Library", "FileVersionInfo"):
            continue
        data = next((tree.read(c) for c in tree.children(i) if tree.entries[c][0] == "Data"), None)
        if data is None:
            continue
        try:
            fp = parse_data(data)
        except Exception:
            continue
        if fp["name"]:
            out.append({"lib": Path(path).name, "name": fp["name"],
                        "pads": len({p["name"] for p in fp["pads"] if p.get("name")})})
    return out


def load_libraries(paths) -> dict:
    """{"symbols": [...], "footprints": [...], "skipped": [...]} from files
    and folders (not recursive)."""
    files = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            files += sorted(q for q in p.iterdir() if q.suffix.lower() in (".schlib", ".pcblib", ".lib"))
        else:
            files.append(p)
    lib = {"symbols": [], "footprints": [], "skipped": []}
    for f in files:
        if f.suffix.lower() == ".intlib":
            lib["skipped"].append(f"{f.name}: an IntLib is compressed; use its SchLib/PcbLib")
            continue
        try:
            tree = _Tree(f.read_bytes())
            kind = _kind(f, tree)
            if kind == "sch":
                lib["symbols"] += read_symbols(f, tree)
            elif kind == "pcb":
                lib["footprints"] += read_footprints(f, tree)
            else:
                lib["skipped"].append(f"{f.name}: not a schematic or PCB library")
        except Exception as e:
            lib["skipped"].append(f"{f.name}: {type(e).__name__}: {e}")
    return lib


# ---------------------------------------------------------------- BOM

def _xlsx_rows(path) -> list:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
        sheet = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))[0]
        rows = []
        for row in ElementTree.fromstring(z.read(sheet)).iter(f"{{{ns['m']}}}row"):
            cells = {}
            for c in row.findall("m:c", ns):
                col = re.match(r"[A-Z]+", c.get("r", "A")).group(0)
                idx = 0
                for ch in col:
                    idx = idx * 26 + ord(ch) - 64
                v = c.find("m:v", ns)
                text = "".join(t.text or "" for t in c.iter(f"{{{ns['m']}}}t")) if v is None else v.text or ""
                if c.get("t") == "s" and v is not None:
                    text = shared[int(v.text)]
                cells[idx - 1] = text
            if cells:
                rows.append([cells.get(k, "") for k in range(max(cells) + 1)])
        return rows


BOM_COLUMNS = {"value": ("comment", "value", "名称", "型号", "值", "规格"),
               "designator": ("designator", "位号", "标号"),
               "footprint": ("footprint", "封装", "package")}


def read_bom(path) -> list:
    p = Path(path)
    if p.suffix.lower() == ".xlsx":
        rows = _xlsx_rows(p)
    else:
        rows = list(csv.reader(io.StringIO(p.read_bytes().decode("utf-8-sig", "replace"))))
    head = None
    for n, row in enumerate(rows):
        low = [c.strip().lower() for c in row]
        cols = {k: next((i for i, c in enumerate(low) if c in names), None) for k, names in BOM_COLUMNS.items()}
        if cols["designator"] is not None and (cols["value"] is not None or cols["footprint"] is not None):
            head = (n, cols)
            break
    if head is None:
        raise ValueError("no Designator column with Comment/Value or Footprint found")
    n, cols = head
    items = []
    for row in rows[n + 1:]:
        def get(k):
            i = cols[k]
            return row[i].strip() if i is not None and i < len(row) else ""
        if get("designator"):
            items.append({"designator": get("designator"), "value": get("value"), "footprint": get("footprint")})
    return items


# ---------------------------------------------------------------- scoring

def _norm(s: str) -> str:
    return re.sub(r"[\s_\-.*()/\\]+", "", s or "").upper()


def _tokens(s: str) -> list:
    return [t for t in re.split(r"[\s_\-.,;:*()/\\]+", (s or "").upper()) if t]


def _useful(token: str) -> bool:
    """Search tokens: 3+ characters, or letters with digits (C0, R1 are not)."""
    return len(token) >= 3 or (bool(re.search(r"[A-Z]", token)) and bool(re.search(r"\d", token))
                               and len(token) >= 2 and not re.fullmatch(r"[A-Z]\d", token))


UNIT_RE = re.compile(r"(\d)\s*(MHZ|KHZ|HZ|UF|NF|PF|UH|MH|NH|K|M|R|Ω|V)\b", re.IGNORECASE)


def _unit(s: str) -> str:
    m = UNIT_RE.search(s or "")
    return m.group(2).upper() if m else ""


def _prefix(designator: str) -> str:
    first = re.split(r"[,\s]+", designator.strip())[0] if designator else ""
    return re.sub(r"[\d?]+.*$", "", first.upper())


def _same_class(a: str, b: str) -> bool:
    a, b = a.upper(), b.upper()
    if not a or not b:
        return False
    if a == b:
        return True
    return any(a in c and b in c for c in PREFIX_CLASSES)


def _pin_count(item) -> int:
    try:
        return int(item.get("pins") or 0)
    except (TypeError, ValueError):
        return 0


def score_symbol(item: dict, sym: dict, fp_names: set):
    why, score = [], 0
    want = _prefix(item.get("designator", ""))
    have = _prefix(sym["prefix"])
    if want and _same_class(want, have):
        score += 3
        why.append(f"prefix {sym['prefix']}")
    text = " ".join(x for x in (item.get("value", ""), item.get("name", ""), item.get("text", "")) if x)
    fields = [sym["name"], sym["comment"], sym["description"]] + list(sym["params"].values())
    norm_fields = [_norm(f) for f in fields if f]
    if text:
        if _norm(text) == _norm(sym["name"]):
            score += 5
            why.append("name equal")
        elif _norm(text) == _norm(sym["comment"]):
            score += 3
            why.append("comment equal")
        else:
            hits = [t for t in _tokens(text) if _useful(t) and any(_norm(t) in f for f in norm_fields)]
            if hits:
                score += 2 * len(hits)
                why.append("text " + ",".join(hits))
        unit = _unit(text)
        if unit and unit in {_unit(f) for f in fields if f}:
            score += 2
            why.append(f"value in {unit}")
    fp = item.get("footprint", "")
    if fp:
        models = [_norm(m) for m in sym["footprints"]]
        if _norm(fp) in models:
            score += 6
            why.append(f"footprint {fp}")
        elif any(_norm(fp) in m or (m and m in _norm(fp)) for m in models):
            score += 2
            why.append("footprint similar")
        elif models:
            score -= 2
    pins = _pin_count(item)
    if pins and sym["pins"]:
        if pins == sym["pins"]:
            score += 2
            why.append(f"{pins} pins")
        else:
            score -= 3
    found = [m for m in sym["footprints"] if _norm(m) in fp_names] if fp_names else None
    return score, why, found


def score_footprint(item: dict, fp: dict):
    want = item.get("footprint") or item.get("text") or item.get("value", "")
    if not want:
        return 0, []
    why, score = [], 0
    if _norm(want) == _norm(fp["name"]):
        score += 6
        why.append("name equal")
    else:
        hits = [t for t in _tokens(want) if _useful(t) and _norm(t) in _norm(fp["name"])]
        if hits:
            score += 2 * len(hits)
            why.append("name " + ",".join(hits))
    pins = _pin_count(item)
    if score and pins and fp["pads"]:
        if pins == fp["pads"]:
            score += 2
            why.append(f"{pins} pads")
        else:
            score -= 2
    return score, why


def search(lib: dict, items: list, max_candidates: int = 3) -> list:
    fp_names = {_norm(f["name"]) for f in lib["footprints"]}
    out = []
    for item in items:
        if isinstance(item, str):
            item = {"text": item}
        entry = {"part": {k: v for k, v in item.items() if v}}
        syms = []
        for s in lib["symbols"]:
            sc, why, found = score_symbol(item, s, fp_names)
            if sc > 0:
                syms.append((sc, s, why, found))
        syms.sort(key=lambda t: (-t[0], t[1]["name"]))
        entry["symbols"] = []
        for sc, s, why, found in syms[:max_candidates]:
            line = f"{s['name']} [{s['lib']}] {s['prefix']} {s['pins']} pins"
            if s["footprints"]:
                line += " fp " + "/".join(s["footprints"])
                if found is not None:
                    line += " (found)" if found else " (fp NOT in the given PcbLibs)"
            entry["symbols"].append(f"{line}; score {sc}: {', '.join(why)}")
        fps = []
        for f in lib["footprints"]:
            sc, why = score_footprint(item, f)
            if sc > 0:
                fps.append((sc, f, why))
        fps.sort(key=lambda t: (-t[0], t[1]["name"]))
        entry["footprints"] = [f"{f['name']} [{f['lib']}] {f['pads']} pads; score {sc}: {', '.join(why)}"
                               for sc, f, why in fps[:max_candidates]]
        if not entry["symbols"] and not entry["footprints"]:
            entry["note"] = "nothing in these libraries: search by shape and pin count (another name, " \
                            "package size) before drawing a new one"
        out.append(entry)
    return out


def find_parts(libraries, parts=None, bom_path="", max_candidates: int = 3) -> dict:
    lib = load_libraries(libraries)
    items = list(parts or [])
    if bom_path:
        items = read_bom(bom_path) + items
    result = {"libraries": {"symbols": len(lib["symbols"]), "footprints": len(lib["footprints"])},
              "results": search(lib, items, max_candidates)}
    if lib["skipped"]:
        result["skipped"] = lib["skipped"]
    return result


if __name__ == "__main__":
    libs = sys.argv[1].split(",")
    parts, bom = [], ""
    for arg in sys.argv[2:]:
        if arg.lower().endswith((".xlsx", ".csv")):
            bom = arg
        elif arg.lower().endswith(".json"):
            parts += json.loads(Path(arg).read_text(encoding="utf-8"))
        elif arg.lstrip().startswith(("{", "[")):
            got = json.loads(arg)
            parts += got if isinstance(got, list) else [got]
        else:
            parts.append(arg)
    print(json.dumps(find_parts(libs, parts, bom), ensure_ascii=False, indent=1))
