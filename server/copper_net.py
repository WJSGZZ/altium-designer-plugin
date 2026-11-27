"""Unrouted connections found from the copper itself, for
get_unrouted_connections and route_connections.

Altium 26 hands a script no ratsnest: iterating eConnectionObject finds
nothing, after AnalyzeNet or PCB:UpdateConnectivity too (seen on several
boards), so a reader of the ratsnest alone always says
"nothing to route" while DRC reports Un-Routed Net violations. This module
works the connections out the way DRC's Un-Routed Net check does: each net's
pads, tracks, arcs, vias, fills, copper regions and polygon pours are joined
where they touch on a shared copper layer; a net whose pads fall in more
than one island has (islands - 1) connections missing, chosen as a minimum
spanning tree over the closest points of the islands.

Simplifications, all on the side of reporting fewer gaps: a pour counts as
copper over its whole outline (a pour split by other copper can hide a gap),
a via joins every signal layer, and a fill ignores its rotation. Islands
without a pad (a stub left by a router, dead copper) are never a missing
connection themselves, but their ends are offered as the place to route
from when they hang on a pad's island.

All geometry in mils, from a get_layout result read with include_pads.
"""
import math

TOUCH = 0.05   # mil: copper this close counts as joined (rounding of the bridge's coordinates)


def _seg_seg(a, b, c, d):
    """Distance between segments ab and cd."""
    if _cross(a, b, c, d):
        return 0.0
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def _pt_seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _orient(a, b, c):
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)


def _cross(a, b, c, d):
    o1, o2, o3, o4 = _orient(a, b, c), _orient(a, b, d), _orient(c, d, a), _orient(c, d, b)
    return o1 != o2 and o3 != o4 and 0 not in (o1, o2, o3, o4)


def _inside(p, pts):
    inside, j = False, len(pts) - 1
    for i in range(len(pts)):
        (xi, yi), (xj, yj) = pts[i], pts[j]
        if (yi > p[1]) != (yj > p[1]) and p[0] < (xj - xi) * (p[1] - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


class Piece:
    """One piece of copper: a core (a segment, a point, or a filled polygon)
    grown by radius, on some layers. anchors are (x, y, layer) points a route
    may start from: a pad's centre, a track's ends, a via."""

    def __init__(self, net, layers, radius=0.0, seg=None, poly=None, pad=None, anchors=()):
        self.net, self.layers, self.radius = net, set(layers), radius
        self.seg, self.poly, self.pad, self.anchors = seg, poly, pad, list(anchors)
        pts = poly if poly else list(seg)
        self.box = (min(p[0] for p in pts) - radius, min(p[1] for p in pts) - radius,
                    max(p[0] for p in pts) + radius, max(p[1] for p in pts) + radius)

    def edges(self):
        if self.poly:
            n = len(self.poly)
            return [(self.poly[i], self.poly[(i + 1) % n]) for i in range(n)]
        return [self.seg]

    def gap(self, other):
        """Distance between the two pieces' copper (0 when they overlap)."""
        core = min(_seg_seg(a, b, c, d) for a, b in self.edges() for c, d in other.edges())
        if self.poly and any(_inside(p, self.poly) for p in (other.poly or other.seg)):
            core = 0.0
        if other.poly and any(_inside(p, other.poly) for p in (self.poly or self.seg)):
            core = 0.0
        return max(0.0, core - self.radius - other.radius)


def _arc_pts(cx, cy, r, a1, a2, step=10.0):
    sweep = (a2 - a1) % 360 or 360
    n = max(2, int(sweep / step) + 1)
    return [(cx + r * math.cos(math.radians(a1 + sweep * k / (n - 1))),
             cy + r * math.sin(math.radians(a1 + sweep * k / (n - 1)))) for k in range(n)]


def _outline(vertices):
    pts = []
    for v in vertices:
        pts.append((v["x"], v["y"]))
        if v.get("arc"):
            a = v["arc"]
            pts.extend(_arc_pts(a["center"][0], a["center"][1], a["radius"], a["start_angle"], a["end_angle"])[1:-1])
    return pts


def signal_layers(layout):
    found = {p["layer"] for p in layout.get("pads", []) if p["layer"] != "Multi Layer"}
    for k in ("tracks", "arcs", "fills", "regions", "pours"):
        found |= {o["layer"] for o in layout.get(k, []) if o.get("layer") and o["layer"] != "Multi Layer"}
    return sorted(found | {"Top Layer", "Bottom Layer"})


def pieces(layout, nets=None):
    """{net: [Piece]} for the nets wanted (upper-case names; None = every net)."""
    sig = signal_layers(layout)
    want = None if nets is None else {n.upper() for n in nets}
    out = {}

    def add(net, piece_args, **kw):
        if not net or (want is not None and net.upper() not in want):
            return
        out.setdefault(net, []).append(Piece(net, **piece_args, **kw))

    for p in layout.get("pads", []):
        layers = sig if p["layer"] == "Multi Layer" else [p["layer"]]
        sx, sy = p["size"]
        c = (p["x"], p["y"])
        name = f"{p['designator']}-{p['pad']}"
        anchor = [(p["x"], p["y"], p["layer"])]
        if p["shape"] in ("round", "octagon", "rounded_rectangle") and abs(sx - sy) < 1e-6:
            add(p["net"], dict(layers=layers, radius=sx / 2, seg=(c, c)), pad=name, anchors=anchor)
        elif p["shape"] in ("round", "rounded_rectangle"):
            # an oblong: a segment along the long side grown by half the short side
            a = math.radians(p["rotation"] + (0 if sx >= sy else 90))
            h = abs(sx - sy) / 2
            d = (h * math.cos(a), h * math.sin(a))
            add(p["net"], dict(layers=layers, radius=min(sx, sy) / 2,
                               seg=((c[0] - d[0], c[1] - d[1]), (c[0] + d[0], c[1] + d[1]))), pad=name, anchors=anchor)
        else:
            a = math.radians(p["rotation"])
            co, si = math.cos(a), math.sin(a)
            poly = [(c[0] + x * co - y * si, c[1] + x * si + y * co)
                    for x, y in ((-sx / 2, -sy / 2), (sx / 2, -sy / 2), (sx / 2, sy / 2), (-sx / 2, sy / 2))]
            add(p["net"], dict(layers=layers, poly=poly), pad=name, anchors=anchor)
    for t in layout.get("tracks", []):
        a, b = tuple(t["start"]), tuple(t["end"])
        add(t["net"], dict(layers=[t["layer"]], radius=t["width"] / 2, seg=(a, b)),
            anchors=[(a[0], a[1], t["layer"]), (b[0], b[1], t["layer"])])
    for arc in layout.get("arcs", []):
        pts = _arc_pts(arc["center"][0], arc["center"][1], arc["radius"], arc["start_angle"], arc["end_angle"])
        for i, (a, b) in enumerate(zip(pts, pts[1:])):
            ends = ([(a[0], a[1], arc["layer"])] if i == 0 else []) + \
                   ([(b[0], b[1], arc["layer"])] if i == len(pts) - 2 else [])
            add(arc["net"], dict(layers=[arc["layer"]], radius=arc["width"] / 2, seg=(a, b)), anchors=ends)
    for v in layout.get("vias", []):
        c = (v["x"], v["y"])
        add(v["net"], dict(layers=sig, radius=v["diameter"] / 2, seg=(c, c)), anchors=[(v["x"], v["y"], "Multi Layer")])
    for f in layout.get("fills", []):
        (x1, y1), (x2, y2) = f["corner1"], f["corner2"]
        add(f["net"], dict(layers=[f["layer"]], poly=[(x1, y1), (x2, y1), (x2, y2), (x1, y2)]))
    for k in ("regions", "pours"):
        for r in layout.get(k, []):
            pts = _outline(r.get("outline") or [])
            if len(pts) >= 3:
                add(r["net"], dict(layers=[r["layer"]], poly=pts))
    return out


def islands(parts):
    """The pieces of one net grouped into islands of touching copper."""
    parent = list(range(len(parts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(parts)), key=lambda i: parts[i].box[0])
    for n, i in enumerate(order):
        bi = parts[i].box
        for j in order[n + 1:]:
            bj = parts[j].box
            if bj[0] > bi[2] + TOUCH:
                break
            if bj[1] > bi[3] + TOUCH or bj[3] < bi[1] - TOUCH or not (parts[i].layers & parts[j].layers):
                continue
            if find(i) != find(j) and parts[i].gap(parts[j]) <= TOUCH:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(parts)):
        groups.setdefault(find(i), []).append(parts[i])
    return list(groups.values())


def _closest(g1, g2):
    """The closest pair of anchors between two islands: (distance, a1, a2)."""
    best = None
    for a in (x for p in g1 for x in p.anchors):
        for b in (x for p in g2 for x in p.anchors):
            d = math.hypot(a[0] - b[0], a[1] - b[1])
            if best is None or d < best[0]:
                best = (d, a, b)
    return best


def missing_connections(layout, nets=None):
    """The connections each net still lacks, in get_unrouted_connections'
    form: {net, from, to, from_layer, to_layer, from_pad, to_pad, length}."""
    out = []
    for net, parts in sorted(pieces(layout, nets).items()):
        groups = [g for g in islands(parts) if any(p.pad for p in g)]
        if len(groups) < 2:
            continue
        pad_at = {(a[0], a[1]): p.pad for g in groups for p in g if p.pad for a in p.anchors}
        # Prim's tree over the islands, edge weight = closest anchors
        joined, rest = [groups[0]], groups[1:]
        while rest:
            d, a, b, k = min((_closest(g, r) + (k,) for g in joined for k, r in enumerate(rest)),
                             key=lambda t: t[0])
            joined.append(rest.pop(k))
            out.append({"net": net, "from": [round(a[0], 4), round(a[1], 4)], "to": [round(b[0], 4), round(b[1], 4)],
                        "from_layer": a[2], "to_layer": b[2], "from_pad": pad_at.get((a[0], a[1])),
                        "to_pad": pad_at.get((b[0], b[1])), "length": round(d, 2)})
    return out


def merge(ratsnest, copper):
    """The ratsnest's connections, each marked source "ratsnest", plus the
    copper's for every net the ratsnest says nothing about (source "copper").
    Altium 26 scripts get no ratsnest, so in practice all come from copper."""
    seen = {c["net"].upper() for c in ratsnest}
    return ([dict(c, source="ratsnest") for c in ratsnest] +
            [dict(c, source="copper") for c in copper if c["net"].upper() not in seen])


# Altium's internal units overflow a 32-bit integer near 214,000 mil from the
# absolute origin; the board origin itself can sit far from it, so read a box
# well inside that.
WHOLE_BOARD = [-50000.0, -50000.0, 50000.0, 50000.0]
