"""Draw vector tiles as ordinary map images.

Most offline map files you can download are vector tiles: geometry and tags
rather than pictures. Browsers normally need a whole GL renderer and a style
sheet to show them. Artair renders them here instead, in about two hundred
lines, so the rest of the program keeps treating everything as plain images
and nothing else has to change.

The result is a clean, quiet basemap. No labels, because labels need font
atlases that would triple the download. Roads, water, buildings and land, in
the right places, which is what you need behind a node map.
"""

import gzip
import io
import math

from . import proto as P

try:
    from PIL import Image, ImageDraw
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

TILE_PX = 256

MOVE_TO = 1
LINE_TO = 2
CLOSE = 7

# Palette tuned to sit underneath the node overlay without competing with it.
# Nothing here is saturated; the map is background and the mesh is foreground.
INK = {
    "water": (58, 84, 104),
    "waterway": (58, 84, 104),
    "building": (92, 100, 104),
    "road_major": (150, 146, 136),
    "road_minor": (112, 110, 104),
    "rail": (96, 92, 88),
    "land": (46, 58, 52),
    "boundary": (120, 112, 100),
    "other": (86, 90, 88),
}
BACKDROP = (26, 34, 32)


def _classify(layer_name, keys, tags):
    """Work out what a feature is, from its layer name or its tags.

    Purpose built exports often put everything in one layer named after the
    download, so the layer name alone is not enough. The tags are.
    """
    name = (layer_name or "").lower()
    tagset = set(keys)
    if "water" in name or "water" in tagset or "waterway" in tagset:
        return "water"
    if "building" in name or "building" in tagset:
        return "building"
    if "rail" in name or "railway" in tagset:
        return "rail"
    if any(k in name for k in ("road", "highway", "transport", "street")) \
            or "highway" in tagset:
        major = tags.get("highway") in (
            "motorway", "trunk", "primary", "secondary", "motorway_link",
            "trunk_link", "primary_link")
        return "road_major" if major else "road_minor"
    if any(k in name for k in ("landuse", "landcover", "park", "forest")):
        return "land"
    if "boundary" in name or "boundary" in tagset:
        return "boundary"
    return "other"


def _geometry(buf):
    """Decode the command stream into rings of (x, y) in tile units."""
    vals, i = [], 0
    while i < len(buf):
        v, i = P._varint(buf, i)
        vals.append(v)
    rings, cur = [], []
    x = y = 0
    i = 0
    n = len(vals)
    while i < n:
        cmd = vals[i] & 0x7
        count = vals[i] >> 3
        i += 1
        if cmd == CLOSE:
            if cur:
                rings.append(cur)
                cur = []
            continue
        for _ in range(count):
            if i + 1 >= n:
                break
            x += P.zigzag(vals[i])
            y += P.zigzag(vals[i + 1])
            i += 2
            if cmd == MOVE_TO:
                if cur:
                    rings.append(cur)
                cur = [(x, y)]
            else:
                cur.append((x, y))
    if cur:
        rings.append(cur)
    return rings


def _strings(layer_fields):
    out = []
    for v in layer_fields:
        out.append(P.text(v))
    return out


def _values(layer_fields):
    out = []
    for raw in layer_fields:
        f = P.parse(raw)
        if 1 in f:
            out.append(P.text(f[1]))
        elif 2 in f:
            out.append(P.f32(f[2]))
        elif 4 in f:
            out.append(f[4])
        elif 6 in f:
            out.append(P.zigzag(f[6]))
        elif 7 in f:
            out.append(bool(f[7]))
        else:
            out.append("")
    return out


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def decode(blob):
    """Return [(layer_name, extent, [(geom_type, rings, keys, tags)])]."""
    data = bytes(blob)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    tile = P.parse(data)
    out = []
    for raw_layer in _as_list(tile.get(3)):
        L = P.parse(raw_layer)
        name = P.text(L.get(1, b""))
        extent = L.get(5, 4096)
        if isinstance(extent, bytes):
            extent = 4096
        keys = _strings(_as_list(L.get(3)))
        vals = _values(_as_list(L.get(4)))
        feats = []
        for raw_feat in _as_list(L.get(2)):
            F = P.parse(raw_feat)
            gtype = F.get(3, 0)
            if isinstance(gtype, bytes):
                gtype = 0
            geom = F.get(4)
            if not isinstance(geom, (bytes, bytearray)):
                continue
            tag_idx, i = [], 0
            raw_tags = F.get(2, b"")
            if isinstance(raw_tags, (bytes, bytearray)):
                while i < len(raw_tags):
                    v, i = P._varint(raw_tags, i)
                    tag_idx.append(v)
            tags = {}
            for a in range(0, len(tag_idx) - 1, 2):
                ki, vi = tag_idx[a], tag_idx[a + 1]
                if ki < len(keys) and vi < len(vals):
                    tags[keys[ki]] = vals[vi]
            feats.append((gtype, _geometry(geom), list(tags), tags))
        out.append((name, extent, feats))
    return out


def render(blob, zoom):
    """Vector tile bytes in, PNG bytes out."""
    if not HAVE_PIL:
        return None
    img = Image.new("RGB", (TILE_PX, TILE_PX), BACKDROP)
    draw = ImageDraw.Draw(img)

    # Draw in a fixed order so roads land on top of land and water.
    buckets = {k: [] for k in INK}
    for name, extent, feats in decode(blob):
        scale = float(TILE_PX) / float(extent or 4096)
        for gtype, rings, keys, tags in feats:
            kind = _classify(name, keys, tags)
            pts = [[(p[0] * scale, p[1] * scale) for p in ring] for ring in rings]
            buckets[kind].append((gtype, pts))

    order = ("land", "water", "waterway", "building", "boundary", "other",
             "rail", "road_minor", "road_major")
    for kind in order:
        colour = INK[kind]
        for gtype, rings in buckets.get(kind, ()):
            width = _width(kind, zoom)
            for ring in rings:
                if len(ring) < 2:
                    if ring:
                        x, y = ring[0]
                        draw.ellipse([x - 1.5, y - 1.5, x + 1.5, y + 1.5],
                                     fill=colour)
                    continue
                if gtype == 3:  # polygon
                    draw.polygon(ring, fill=colour)
                else:
                    draw.line(ring, fill=colour, width=width, joint="curve")

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def _width(kind, zoom):
    if kind == "road_major":
        return 3 if zoom >= 13 else 2
    if kind in ("road_minor", "rail"):
        return 2 if zoom >= 14 else 1
    if kind in ("water", "waterway"):
        return 2
    return 1


def looks_vector(blob):
    data = bytes(blob[:4])
    if data[:2] == b"\x1f\x8b":
        return True
    return not (data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8\xff"))
