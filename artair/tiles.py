"""Map tiles that survive losing the internet.

Tiles are cached to disk the moment they are drawn, and you can pull a whole
region ahead of time while you still have signal. Nothing here needs a tile
server; the cache is just files.
"""

import math
import os
import threading
import time
import urllib.request

USER_AGENT = ("Artair/0.1 (+https://github.com/JonnyNeutron/artair; self "
              "hosted off-grid comms hub, single user)")

# OpenStreetMap and OpenTopoMap are volunteer run. Their usage policy allows
# casual browsing but forbids bulk downloading, and they return 403 if you try.
# So browsing uses them and prefetch does not. To cache a region you point
# Artair at a source that permits it: your own tile server, or a provider you
# have a key with. --tiles-url sets one at startup.
# Credit lines each provider asks for. Shown in the map's corner whenever
# that provider is drawing; getting these right is the condition of use.
ESRI_STREET = 'Tiles &copy; Esri &mdash; Source: Esri, DeLorme, NAVTEQ, USGS, Intermap, iPC, NRCAN, Esri Japan, METI, Esri China (Hong Kong), Esri (Thailand), TomTom'
ESRI_TOPO = 'Tiles &copy; Esri &mdash; Esri, DeLorme, NAVTEQ, TomTom, Intermap, iPC, USGS, FAO, NPS, NRCAN, GeoBase, Kadaster NL, Ordnance Survey, Esri Japan, METI, Esri China (Hong Kong), and the GIS User Community'
ESRI_IMAGERY = 'Tiles &copy; Esri &mdash; Source: Esri, i-cubed, USDA, USGS, AEX, GeoEye, Getmapping, Aerogrid, IGN, IGP, UPR-EGP, and the GIS User Community'
OSM = "&copy; OpenStreetMap contributors"

# Presets you can pick with --tiles. Esri and Carto are commercial CDNs that
# tolerate ordinary use far better than the volunteer OSM servers, which is
# why they are the default. None of them permit bulk downloading, so none of
# them enable the area cache. For that, use --mbtiles or --tiles-url.
PRESETS = {
    "esri": {
        "street": {"url": "https://server.arcgisonline.com/ArcGIS/rest/services"
                          "/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
                   "max_zoom": 19, "label": "Esri street",
                   "attribution": ESRI_STREET},
        "topo": {"url": "https://server.arcgisonline.com/ArcGIS/rest/services"
                        "/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
                 "max_zoom": 19, "label": "Esri topo",
                 "attribution": ESRI_TOPO},
    },
    "satellite": {
        "street": {"url": "https://server.arcgisonline.com/ArcGIS/rest/services"
                          "/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                   "max_zoom": 19, "label": "Esri imagery",
                   "attribution": ESRI_IMAGERY},
        "topo": {"url": "https://server.arcgisonline.com/ArcGIS/rest/services"
                        "/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
                 "max_zoom": 19, "label": "Esri topo",
                 "attribution": ESRI_TOPO},
    },
    "carto": {
        "street": {"url": "https://basemaps.cartocdn.com/rastertiles/voyager"
                          "/{z}/{x}/{y}.png",
                   "max_zoom": 19, "label": "Carto",
                   "attribution": OSM + " &copy; CARTO"},
        "topo": {"url": "https://server.arcgisonline.com/ArcGIS/rest/services"
                        "/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
                 "max_zoom": 19, "label": "Esri topo",
                 "attribution": ESRI_TOPO},
    },
    "osm": {
        "street": {"url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                   "max_zoom": 19, "label": "OpenStreetMap",
                   "attribution": OSM},
        "topo": {"url": "https://a.tile.opentopomap.org/{z}/{x}/{y}.png",
                 "max_zoom": 16, "label": "OpenTopoMap",
                 "attribution": "Map data: " + OSM + ", SRTM | Map style: "
                                "&copy; OpenTopoMap (CC-BY-SA)"},
    },
}

LAYERS = {}


def use_preset(name):
    """Switch both layers to one of the presets above."""
    preset = PRESETS.get(name)
    if not preset:
        return False
    for layer, spec in preset.items():
        LAYERS[layer] = dict(spec, prefetch=False)
    return True


use_preset("esri")

NO_PREFETCH_NOTE = (
    "%s does not allow bulk downloading, so Artair will not do it. Start Artair "
    "with --tiles-url pointing at your own tile server or a provider you have "
    "a key with, then cache all you like. Tiles you browse are still saved.")

MAX_PREFETCH = 40000
IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"GIF8")


def set_layer(name, url, label="custom", max_zoom=19, attribution=None):
    """Point a layer at a tile source that permits caching."""
    LAYERS[name] = {"url": url, "prefetch": True, "max_zoom": max_zoom,
                    "label": label, "attribution": attribution or label}


class MBTiles:
    """Read tiles straight out of a .mbtiles file.

    An .mbtiles file is a SQLite database with the map already inside it. Point
    Artair at one and the map needs no network at all, ever, for anywhere the
    file covers. This is the real answer to offline maps: download the region
    once, keep the file, forget about tile servers.
    """

    def __init__(self, path):
        import sqlite3
        from . import mvt
        self.mvt = mvt
        self.path = path
        self.vector = False
        self.rendered = {}
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.meta = {}
        try:
            for k, v in self.db.execute("SELECT name, value FROM metadata"):
                self.meta[k] = v
        except Exception:
            pass
        row = self.db.execute(
            "SELECT MIN(zoom_level), MAX(zoom_level), COUNT(*) FROM tiles"
        ).fetchone()
        self.min_zoom, self.max_zoom, self.count = (row or (0, 0, 0))
        sample = self.db.execute("SELECT tile_data FROM tiles LIMIT 1").fetchone()
        if sample:
            self.vector = mvt.looks_vector(bytes(sample[0]))
        if self.vector and not mvt.HAVE_PIL:
            raise SystemExit(
                "%s holds vector tiles, which Artair draws using Pillow. "
                "Install it with: pip install pillow" % os.path.basename(path))

    def label(self):
        return self.meta.get("name") or os.path.basename(self.path)

    def get(self, z, x, y):
        key = (z, x, y)
        if key in self.rendered:
            return self.rendered[key]
        # mbtiles stores rows bottom up
        flipped = (1 << z) - 1 - y
        with self.lock:
            row = self.db.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND"
                " tile_column=? AND tile_row=?", (z, x, flipped)).fetchone()
        if not row:
            return None
        data = bytes(row[0])
        if not self.vector:
            return data
        png = self.mvt.render(data, z)
        if png and len(self.rendered) < 4000:
            self.rendered[key] = png
        return png

    def info(self):
        return {"label": self.label(), "tiles": self.count,
                "attribution": self.meta.get("attribution") or self.label(),
                "min_zoom": self.min_zoom, "max_zoom": self.max_zoom,
                "path": self.path, "vector": self.vector}


def deg2num(lat, lon, z):
    lat_r = math.radians(lat)
    n = 2.0 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return max(0, min(int(n) - 1, x)), max(0, min(int(n) - 1, y))


def tile_span(bbox, zooms):
    south, west, north, east = bbox
    for z in zooms:
        x0, y0 = deg2num(north, west, z)
        x1, y1 = deg2num(south, east, z)
        for x in range(min(x0, x1), max(x0, x1) + 1):
            for y in range(min(y0, y1), max(y0, y1) + 1):
                yield z, x, y


class TileCache:
    def __init__(self, root, mbtiles=None):
        self.root = root
        self.lock = threading.Lock()
        self.job = None
        self.last_error = ""
        self.mbtiles = mbtiles
        os.makedirs(root, exist_ok=True)
        self.scrub()

    def scrub(self):
        """Delete anything cached that is not actually an image.

        An earlier version happily saved error pages as .png, which is why a
        map can come up covered in 'Access blocked'. This runs at startup and
        clears them out.
        """
        removed = 0
        for dirpath, _, files in os.walk(self.root):
            for f in files:
                full = os.path.join(dirpath, f)
                try:
                    with open(full, "rb") as fh:
                        head = fh.read(4)
                    if not any(head.startswith(m) for m in IMAGE_MAGIC):
                        os.remove(full)
                        removed += 1
                except OSError:
                    pass
        return removed

    def path(self, layer, z, x, y):
        return os.path.join(self.root, layer, str(z), str(x), "%d.png" % y)

    def get(self, layer, z, x, y, allow_network=True):
        """Returns (bytes, source) or (None, reason)."""
        if self.mbtiles:
            data = self.mbtiles.get(z, x, y)
            if data:
                return data, "mbtiles"
        p = self.path(layer, z, x, y)
        if os.path.exists(p):
            with open(p, "rb") as fh:
                return fh.read(), "cache"
        if not allow_network or layer not in LAYERS:
            return None, "missing"
        if self.last_error.startswith("blocked:" + layer):
            return None, "blocked"
        try:
            data = self._download(layer, z, x, y)
        except Exception as exc:
            self.last_error = str(exc)
            return None, str(exc)
        self._store(p, data)
        return data, "network"

    def _download(self, layer, z, x, y):
        url = LAYERS[layer]["url"].format(z=z, x=x, y=y)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                self.last_error = ("blocked:%s %s is refusing requests (%d). "
                                   "It is a volunteer server and it rate limits."
                                   % (layer, LAYERS[layer]["label"], exc.code))
                raise IOError(self.last_error)
            raise
        if not any(data.startswith(m) for m in IMAGE_MAGIC):
            # an error page dressed up as a tile
            raise IOError("%s returned something that is not an image"
                          % LAYERS[layer]["label"])
        return data

    def _store(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)

    def layers(self):
        return {k: {"prefetch": v["prefetch"], "label": v["label"],
                    "max_zoom": v["max_zoom"],
                    "attribution": v.get("attribution") or v["label"]}
                for k, v in LAYERS.items()}

    def stats(self):
        count = size = 0
        for dirpath, _, files in os.walk(self.root):
            for f in files:
                if f.endswith(".png"):
                    count += 1
                    size += os.path.getsize(os.path.join(dirpath, f))
        out = {"tiles": count, "bytes": size, "error": self.last_error,
               "layers": self.layers()}
        if self.mbtiles:
            out["mbtiles"] = self.mbtiles.info()
        return out

    # --- region prefetch ---------------------------------------------------

    def plan(self, bbox, zmin, zmax):
        return sum(1 for _ in tile_span(bbox, range(zmin, zmax + 1)))

    def prefetch(self, layer, bbox, zmin, zmax):
        with self.lock:
            if self.job and self.job["state"] == "running":
                return self.job
            spec = LAYERS.get(layer)
            if not spec:
                return {"state": "refused", "total": 0,
                        "note": "No such map layer."}
            if not spec["prefetch"]:
                return {"state": "refused", "total": 0,
                        "note": NO_PREFETCH_NOTE % spec["label"]}
            total = self.plan(bbox, zmin, zmax)
            if total > MAX_PREFETCH:
                return {"state": "refused", "total": total,
                        "note": "%d tiles is over the %d cap. Zoom in or lower the"
                                " maximum zoom." % (total, MAX_PREFETCH)}
            self.job = {"state": "running", "layer": layer, "total": total,
                        "done": 0, "cached": 0, "failed": 0,
                        "started": int(time.time()), "note": ""}
        threading.Thread(target=self._run_prefetch,
                         args=(layer, bbox, zmin, zmax), daemon=True).start()
        return self.job

    def _run_prefetch(self, layer, bbox, zmin, zmax):
        job = self.job
        for z, x, y in tile_span(bbox, range(zmin, zmax + 1)):
            if job["state"] != "running":
                return
            p = self.path(layer, z, x, y)
            if os.path.exists(p):
                job["cached"] += 1
                job["done"] += 1
                continue
            try:
                self._store(p, self._download(layer, z, x, y))
                job["done"] += 1
            except Exception as exc:
                job["failed"] += 1
                job["done"] += 1
                job["note"] = str(exc)
                if job["failed"] > 20 and job["failed"] == job["done"]:
                    job["state"] = "failed"
                    job["note"] = ("Every tile failed. %s" % exc)
                    return
            # deliberately gentle on public tile servers
            time.sleep(0.06)
        job["state"] = "done"

    def cancel(self):
        if self.job and self.job["state"] == "running":
            self.job["state"] = "cancelled"
        return self.job or {"state": "idle"}
