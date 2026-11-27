"""Connectivity check for a drawn schematic: find wiring mistakes that compile
cleanly but change the netlist.

It reads a saved .SchDoc (through schematic_check.Sheet, no Altium needed) or
a state dump made by the sch_state.pas script (lines C/P/W/J/PP/NL, which also
sees edits not yet saved). Points are joined the way Altium joins them:

  * the vertices of one wire;
  * a wire vertex, pin end, label, power port or port end on another wire's
    end or vertex;
  * a wire end or pin end landing in the MIDDLE of another wire. Altium joins
    these too; they are kept as "weak" joins, because an accidental touch
    (a resistor's pin dropped on a rail, a wire end dragged onto another wire)
    is always one of them;
  * crossing wires only where a junction sits;
  * objects with the same net label / power port / port name.

Findings, most serious first:

  short           two different nets joined into one: two power names (GND
                  and VCC3.3), or two names that each also name other wiring.
                  The weak joins that cause it are listed ("culprits"), else
                  the long wires in that island, since a wire stretched by
                  dragging a part is the other usual cause
  single_label    a net label whose name appears nowhere else, so it connects
                  nothing (a label missing at the other end, a typo)
  unconnected_pin a pin touching nothing, without a No ERC marker
  dangling_end    a wire end touching nothing
  weak_join       a wire end or pin end joining the middle of another wire
                  without a junction there (not a short, but check it)
  alias           one island carrying two names where one of them is used
                  only there (a pin-name tag such as PA0 beside WK_UP): fine
                  in most sheets, so only counted

Run as a script:  python3 net_check.py <.SchDoc | .PrjPcb | state.txt> [...]
"""
import collections
import csv
import json
import math
import sys
from pathlib import Path

TOL = 2.0          # mil
CELL = 500.0       # spatial hash cell, mil
LONG_WIRE = 1500.0  # mil: in a shorted island, wires this long are listed


# ---------------------------------------------------------------- the model

class Model:
    def __init__(self, name):
        self.name = name
        self.pins = []       # {ref, pin, pname, at}
        self.wires = []      # [pts]
        self.junctions = []
        self.labels = []     # {text, at}
        self.power = []      # {text, at}
        self.ports = []      # {name, ends}
        self.no_erc = []


def from_schdoc(path) -> Model:
    from schdoc_reader import read_schdoc_streams
    from schematic_check import Sheet
    s = Sheet(*read_schdoc_streams(path))
    m = Model(str(path))
    for p in s.pins:
        m.pins.append({"ref": p["comp"]["designator"], "pin": p["name"], "pname": "", "at": p["hot"]})
    m.wires = [w for w in s.wires if len(w) >= 2]
    m.junctions = list(s.junctions)
    m.labels = [{"text": lab["text"], "at": lab["anchor"]} for lab in s.labels]
    m.power = [dict(pp) for pp in s.power_ports]
    m.ports = [dict(po) for po in s.ports]
    m.no_erc = list(s.no_erc)
    return m


def from_state(path) -> Model:
    """A sch_state.pas dump (mil). Ports are not in it."""
    m = Model(str(path))
    with open(path, encoding="latin-1", newline="") as f:
        for r in csv.reader(f):
            if not r:
                continue
            k = r[0]
            try:
                if k == "P":
                    m.pins.append({"ref": r[1], "pin": r[2], "pname": r[7] if len(r) > 7 else "",
                                   "at": (float(r[5]), float(r[6]))})
                elif k == "W":
                    v = list(map(float, r[1:]))
                    pts = list(zip(v[::2], v[1::2]))
                    if len(pts) >= 2:
                        m.wires.append(pts)
                elif k == "J":
                    m.junctions.append((float(r[1]), float(r[2])))
                elif k == "PP":
                    m.power.append({"text": r[1], "at": (float(r[2]), float(r[3]))})
                elif k == "NL":
                    m.labels.append({"text": r[1], "at": (float(r[2]), float(r[3]))})
            except (IndexError, ValueError):
                continue
    return m


def load(path) -> list:
    p = Path(path)
    if p.suffix.lower() == ".prjpcb":
        from schematic_check import project_sheets
        return [from_schdoc(s) for s in project_sheets(p) if Path(s).is_file()]
    if p.suffix.lower() == ".schdoc":
        return [from_schdoc(p)]
    return [from_state(p)]


# ---------------------------------------------------------------- geometry

def _near(a, b):
    return abs(a[0] - b[0]) <= TOL and abs(a[1] - b[1]) <= TOL


def _on(p, a, b):
    if not (min(a[0], b[0]) - TOL <= p[0] <= max(a[0], b[0]) + TOL
            and min(a[1], b[1]) - TOL <= p[1] <= max(a[1], b[1]) + TOL):
        return False
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length == 0:
        return _near(p, a)
    return abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length <= TOL


class _Segs:
    """Wire segments in a spatial hash: which segments a point lies on."""

    def __init__(self, wires):
        self.segs = [(wi, pts[k], pts[k + 1]) for wi, pts in enumerate(wires) for k in range(len(pts) - 1)]
        self.cells = collections.defaultdict(list)
        for si, (_, a, b) in enumerate(self.segs):
            for cx in range(int((min(a[0], b[0]) - TOL) // CELL), int((max(a[0], b[0]) + TOL) // CELL) + 1):
                for cy in range(int((min(a[1], b[1]) - TOL) // CELL), int((max(a[1], b[1]) + TOL) // CELL) + 1):
                    self.cells[(cx, cy)].append(si)

    def at(self, p):
        """(wire index, segment, at_vertex) for every segment under p."""
        out = []
        for si in self.cells.get((int(p[0] // CELL), int(p[1] // CELL)), ()):
            wi, a, b = self.segs[si]
            if _on(p, a, b):
                out.append((wi, (a, b), _near(p, a) or _near(p, b)))
        return out


class _UF:
    def __init__(self):
        self.par = {}

    def find(self, a):
        self.par.setdefault(a, a)
        while self.par[a] != a:
            self.par[a] = self.par[self.par[a]]
            a = self.par[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.par[ra] = rb


def _fmt(p):
    return [round(p[0]), round(p[1])]


# ---------------------------------------------------------------- the check

def _islands(m: Model, sheet_no: int):
    """Join one sheet geometrically. Returns a dict: strong/full union-finds,
    every join (node, node, kind, point, weak), pin nodes, name nodes, free
    wire ends and labels touching nothing."""
    segs = _Segs(m.wires)
    strong, full = _UF(), _UF()
    joins = []

    def W(i):
        return ("w", sheet_no, i)

    def join(a, b, kind, at, weak=False):
        full.union(a, b)
        if not weak:
            strong.union(a, b)
        joins.append((a, b, kind, at, weak))

    def junction_at(p):
        return any(_near(p, j) for j in m.junctions)

    for wi in range(len(m.wires)):
        strong.find(W(wi))
        full.find(W(wi))
    for wi, pts in enumerate(m.wires):
        for p in pts:
            for wj, seg, vertex in segs.at(p):
                if wj == wi:
                    continue
                if vertex:
                    join(W(wi), W(wj), "wires meet", p)
                elif junction_at(p):
                    join(W(wi), W(wj), "wire end on wire, junction", p)
                else:
                    join(W(wi), W(wj), "wire end on wire middle, no junction", p, weak=True)
    for p in m.junctions:
        hit = segs.at(p)
        for (wi, _, _), (wj, _, _) in zip(hit, hit[1:]):
            if wi != wj:
                join(W(wi), W(wj), "junction", p)

    pin_nodes = []
    for k, pin in enumerate(m.pins):
        n = ("p", sheet_no, k)
        pin_nodes.append(n)
        strong.find(n)
        full.find(n)
        for wj, seg, vertex in segs.at(pin["at"]):
            if vertex or junction_at(pin["at"]):
                join(n, W(wj), "pin end on wire", pin["at"])
            else:
                join(n, W(wj), "pin end on wire middle, no junction", pin["at"], weak=True)
    by_pt = collections.defaultdict(list)
    for k, pin in enumerate(m.pins):
        by_pt[(round(pin["at"][0] / TOL), round(pin["at"][1] / TOL))].append(k)
    for ks in by_pt.values():
        for a, b in zip(ks, ks[1:]):
            join(pin_nodes[a], pin_nodes[b], "pin end on pin end", m.pins[a]["at"])

    def attach(n, p, what):
        hit = segs.at(p)
        for wj, _, _ in hit:
            join(n, W(wj), what + " on wire", p)
        if hit:
            return True
        for k, pin in enumerate(m.pins):
            if _near(p, pin["at"]):
                join(n, pin_nodes[k], what + " on pin end", p)
                return True
        return False

    names, label_off = [], []
    for kind, objs, key in (("label", m.labels, "text"), ("power", m.power, "text"), ("port", m.ports, "name")):
        for k, o in enumerate(objs):
            n = ({"label": "l", "power": "pp", "port": "po"}[kind], sheet_no, k)
            strong.find(n)
            full.find(n)
            pts = o["ends"] if kind == "port" else [o["at"]]
            touched = [attach(n, p, kind) for p in pts]
            if kind == "label" and not any(touched):
                label_off.append(o)
            names.append((n, o[key], kind))

    points = [p["at"] for p in m.pins] + [lab["at"] for lab in m.labels] + [pp["at"] for pp in m.power] \
        + [e for po in m.ports for e in po["ends"]] + list(m.junctions)
    # a stub carrying a label, power port or port is a named net, not a loose end
    named = {b[2] for a, b, kind, at, weak in joins if a[0] in ("l", "pp", "po") and b[0] == "w"}
    dangling = []
    for wi, pts in enumerate(m.wires):
        if wi in named:
            continue
        for end in (pts[0], pts[-1]):
            if any(wj != wi for wj, _, _ in segs.at(end)):
                continue
            if any(_near(end, q) for q in points):
                continue
            dangling.append(end)
    return {"model": m, "strong": strong, "full": full, "joins": joins, "pins": pin_nodes,
            "names": names, "dangling": dangling, "label_off": label_off}


def _describe(m: Model, node):
    kind, _, k = node
    if kind == "w":
        pts = m.wires[k]
        return f"wire {_fmt(pts[0])}-{_fmt(pts[-1])}" + (f" ({len(pts)} vertices)" if len(pts) > 2 else "")
    if kind == "p":
        return f"pin {m.pins[k]['ref']}-{m.pins[k]['pin']}"
    if kind == "l":
        return f"label {m.labels[k]['text']} {_fmt(m.labels[k]['at'])}"
    if kind == "pp":
        return f"power {m.power[k]['text']} {_fmt(m.power[k]['at'])}"
    return f"port {m.ports[k]['name']}"


def _path(sh, island, name_a, name_b):
    """Shortest chain of joins from an object named name_a to one named
    name_b inside one island: where the two nets meet."""
    m, full = sh["model"], sh["full"]
    adj = collections.defaultdict(list)
    for a, b, kind, at, weak in sh["joins"]:
        if full.find(a) == island:
            adj[a].append((b, kind, at, weak))
            adj[b].append((a, kind, at, weak))
    src = [n for n, t, _ in sh["names"] if t == name_a and full.find(n) == island]
    dst = {n for n, t, _ in sh["names"] if t == name_b and full.find(n) == island}
    prev = {n: None for n in src}
    queue = collections.deque(src)
    while queue:
        n = queue.popleft()
        if n in dst:
            steps = []
            while prev[n] is not None:
                p, kind, at, weak = prev[n]
                steps.append(f"{_describe(m, n)} <- {kind} at {_fmt(at)}" + (" [suspect]" if weak else ""))
                n = p
            steps.append(_describe(m, n))
            return steps[::-1]
        for b, kind, at, weak in adj[n]:
            if b not in prev:
                prev[b] = (n, kind, at, weak)
                queue.append(b)
    return []


def check(models, max_items: int = 15) -> dict:
    multi = len(models) > 1
    result = {"sheets": [m.name for m in models]}
    sheets = [_islands(m, sn) for sn, m in enumerate(models)]

    # islands and their names, over all sheets (names are global)
    island_names = collections.defaultdict(set)
    name_islands = collections.defaultdict(set)
    name_count = collections.Counter()
    power_names = set()
    for sh in sheets:
        for n, text, kind in sh["names"]:
            isl = sh["full"].find(n)
            island_names[isl].add(text)
            name_islands[text].add(isl)
            name_count[(text, kind)] += 1
            if kind == "power":
                power_names.add(text)

    def where(sn, p):
        return {"sheet": Path(models[sn].name).name, "at": _fmt(p)} if multi else _fmt(p)

    shorts, aliases, alias_examples, suspect_pts = [], 0, [], set()
    for sn, sh in enumerate(sheets):
        m, full = sh["model"], sh["full"]
        for isl, nm in island_names.items():
            if isl[1] != sn or len(nm) < 2:
                continue
            pw = sorted(t for t in nm if t in power_names)
            shared = sorted(t for t in nm if len(name_islands[t]) > 1 and t not in power_names)
            if len(pw) >= 2:
                pair = pw[:2]
            elif pw and shared:
                pair = [pw[0], shared[0]]
            elif len(shared) >= 2:
                pair = shared[:2]
            else:
                aliases += 1
                if len(alias_examples) < 5:
                    alias_examples.append(sorted(nm))
                continue
            pins = sorted(f"{m.pins[k]['ref']}-{m.pins[k]['pin']}" for k, node in enumerate(sh["pins"])
                          if full.find(node) == isl)
            entry = {"names": sorted(nm), "pins": len(pins), "some_pins": pins[:8],
                     "where_they_meet": _path(sh, isl, *pair)}
            longs = [[_fmt(a), _fmt(b)] for wi, pts in enumerate(m.wires) if full.find(("w", sn, wi)) == isl
                     for a, b in zip(pts, pts[1:]) if math.hypot(b[0] - a[0], b[1] - a[1]) >= LONG_WIRE]
            if longs:
                entry["long_wires"] = longs[:5]
            if multi:
                entry["sheet"] = Path(m.name).name
            for a, b, kind, at, weak in sh["joins"]:
                if weak and full.find(a) == isl:
                    suspect_pts.add((sn, tuple(_fmt(at))))
            shorts.append(entry)

    single = []
    for text, isls in name_islands.items():
        if len(isls) != 1 or name_count[(text, "label")] != 1 or name_count[(text, "power")] \
                or name_count[(text, "port")]:
            continue
        others = sorted(t for t in island_names[next(iter(isls))] if t != text)
        # a pin-name tag next to a name used elsewhere is an alias, not a loose end
        if any(len(name_islands[t]) > 1 or t in power_names for t in others):
            continue
        single.append(text + (f" (with {', '.join(others)})" if others else ""))

    unconnected = collections.defaultdict(list)
    dangling_all, weak_list, off = [], [], []
    for sn, sh in enumerate(sheets):
        m, full = sh["model"], sh["full"]
        size = collections.Counter(full.find(x) for x in full.par)
        for k, node in enumerate(sh["pins"]):
            if size[full.find(node)] == 1 and not any(_near(m.pins[k]["at"], q) for q in m.no_erc):
                unconnected[m.pins[k]["ref"]].append(m.pins[k]["pin"])
        dangling_all += [where(sn, p) for p in sh["dangling"]]
        seen = set()
        for a, b, kind, at, weak in sh["joins"]:
            key = (sn, tuple(_fmt(at)))
            if weak and key not in suspect_pts and key not in seen:
                seen.add(key)
                weak_list.append(f"{kind}: {_describe(m, a)} at {_fmt(at)}")
        off += [{"label": lab["text"], "at": where(sn, lab["at"])} for lab in sh["label_off"]]

    def cap(xs):
        return xs[:max_items] + ([f"... {len(xs) - max_items} more"] if len(xs) > max_items else [])

    unconnected_list = [f"{ref}: {','.join(sorted(v, key=lambda s: (len(s), s)))}"
                        for ref, v in sorted(unconnected.items(), key=lambda kv: -len(kv[1]))]
    result["counts"] = {"short": len(shorts), "single_label": len(single),
                        "unconnected_pin": sum(len(v) for v in unconnected.values()),
                        "dangling_end": len(dangling_all), "weak_join": len(weak_list),
                        "label_off_wire": len(off), "alias": aliases}
    result["ok"] = not (shorts or single or dangling_all or off)
    for key, val in (("short", shorts), ("single_label", sorted(single)), ("unconnected_pin", unconnected_list),
                     ("dangling_end", dangling_all), ("weak_join", weak_list), ("label_off_wire", off)):
        if val:
            result[key] = cap(val)
    if alias_examples:
        result["alias_examples"] = alias_examples
    return result


def check_path(path, max_items: int = 15) -> dict:
    models = load(path)
    if not models:
        return {"error": f"no sheet found in {path}"}
    return check(models, max_items)


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        print(json.dumps(check_path(arg), ensure_ascii=False, indent=1))
