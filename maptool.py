#!/usr/bin/env python3
"""Build and inspect the offline map files Artair reads.

    python3 maptool.py info hill-country.mbtiles
    python3 maptool.py build out.mbtiles --bbox 30.45 -98.97 30.95 -98.35 \\
        --zoom 8 15 --url "https://tiles.example.com/{z}/{x}/{y}.png"
    python3 maptool.py merge combined.mbtiles a.mbtiles b.mbtiles

Only point `build` at a tile source you are entitled to pull in bulk: your own
server, a provider you pay or hold a key with, or one whose terms allow it.
Public community servers do not, and they will block your address if you try.
"""

import argparse
import os
import sqlite3
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artair.tiles import IMAGE_MAGIC, USER_AGENT, deg2num, tile_span  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (name text, value text);
CREATE TABLE IF NOT EXISTS tiles (
  zoom_level integer, tile_column integer, tile_row integer, tile_data blob);
CREATE UNIQUE INDEX IF NOT EXISTS tile_index
  ON tiles (zoom_level, tile_column, tile_row);
"""


def open_db(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def set_meta(db, **kw):
    for k, v in kw.items():
        db.execute("DELETE FROM metadata WHERE name=?", (k,))
        db.execute("INSERT INTO metadata VALUES (?,?)", (k, str(v)))
    db.commit()


def cmd_info(args):
    if not os.path.isfile(args.path):
        sys.exit("No such file: %s" % args.path)
    db = sqlite3.connect(args.path)
    meta = dict(db.execute("SELECT name, value FROM metadata"))
    lo, hi, n = db.execute(
        "SELECT MIN(zoom_level), MAX(zoom_level), COUNT(*) FROM tiles").fetchone()
    size = os.path.getsize(args.path)
    print("%s" % meta.get("name", os.path.basename(args.path)))
    print("  %d tiles, zoom %s to %s, %.1f MB" % (n or 0, lo, hi, size / 1e6))
    if meta.get("bounds"):
        print("  covers %s" % meta["bounds"])
    if meta.get("format"):
        print("  format %s" % meta["format"])
    sample = db.execute("SELECT tile_data FROM tiles LIMIT 1").fetchone()
    if sample:
        head = bytes(sample[0])[:4]
        kind = "raster image" if any(head.startswith(m) for m in IMAGE_MAGIC) \
            else "vector or compressed, which Artair cannot draw"
        print("  tiles are %s" % kind)
    for k in ("attribution", "description"):
        if meta.get(k):
            print("  %s: %s" % (k, meta[k]))


def cmd_build(args):
    south, west, north, east = args.bbox
    zmin, zmax = args.zoom
    total = sum(1 for _ in tile_span((south, west, north, east),
                                     range(zmin, zmax + 1)))
    mb = total * 18 / 1000.0  # tiles average roughly 18 KB
    print("%d tiles across zoom %d to %d, roughly %.0f MB."
          % (total, zmin, zmax, mb))
    if total > args.limit:
        sys.exit("That is over the %d tile limit. Narrow the area or lower the "
                 "maximum zoom, or raise --limit if you know what you are "
                 "asking for." % args.limit)
    if not args.yes:
        try:
            if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
                return
        except EOFError:
            return

    db = open_db(args.out)
    set_meta(db, name=args.name, format="png", type="baselayer", version="1",
             bounds="%s,%s,%s,%s" % (west, south, east, north),
             minzoom=zmin, maxzoom=zmax,
             description="Built with Artair maptool on %s"
                         % time.strftime("%Y-%m-%d"))

    done = skipped = failed = 0
    started = time.time()
    for z, x, y in tile_span((south, west, north, east), range(zmin, zmax + 1)):
        row = (1 << z) - 1 - y
        if db.execute("SELECT 1 FROM tiles WHERE zoom_level=? AND tile_column=?"
                      " AND tile_row=?", (z, x, row)).fetchone():
            skipped += 1
            continue
        url = args.url.format(z=z, x=x, y=y)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            if not any(data.startswith(m) for m in IMAGE_MAGIC):
                raise IOError("not an image")
            db.execute("INSERT INTO tiles VALUES (?,?,?,?)",
                       (z, x, row, sqlite3.Binary(data)))
            done += 1
        except Exception as exc:
            failed += 1
            if failed == 1 or failed % 25 == 0:
                print("\n  %s: %s" % (url, exc))
            if failed > 30 and done == 0:
                db.commit()
                sys.exit("\nEverything is failing. Check the URL, and check "
                         "whether that server allows bulk downloads.")
        if (done + skipped + failed) % 50 == 0:
            db.commit()
            pct = 100.0 * (done + skipped + failed) / total
            rate = done / max(1e-6, time.time() - started)
            sys.stdout.write("\r  %5.1f%%  %d saved  %d failed  %.0f tiles/s"
                             % (pct, done, failed, rate))
            sys.stdout.flush()
        time.sleep(args.delay)

    db.commit()
    db.execute("VACUUM")
    db.close()
    print("\nWrote %s: %d tiles saved, %d already there, %d failed, %.1f MB."
          % (args.out, done, skipped, failed, os.path.getsize(args.out) / 1e6))
    print("Use it with:  python3 artair.py --mbtiles %s" % args.out)


def cmd_merge(args):
    out = open_db(args.out)
    set_meta(out, name=args.name, format="png", type="baselayer", version="1")
    total = 0
    for src in args.inputs:
        db = sqlite3.connect(src)
        rows = db.execute("SELECT zoom_level, tile_column, tile_row, tile_data"
                          " FROM tiles")
        n = 0
        for r in rows:
            out.execute("INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)", r)
            n += 1
        out.commit()
        total += n
        print("  %s: %d tiles" % (os.path.basename(src), n))
        db.close()
    out.execute("VACUUM")
    out.close()
    print("Wrote %s with %d tiles, %.1f MB."
          % (args.out, total, os.path.getsize(args.out) / 1e6))


def main():
    ap = argparse.ArgumentParser(
        prog="maptool", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("info", help="what is inside a map file")
    p.add_argument("path")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("build", help="pull a region into a new map file")
    p.add_argument("out")
    p.add_argument("--bbox", nargs=4, type=float, required=True,
                   metavar=("SOUTH", "WEST", "NORTH", "EAST"))
    p.add_argument("--zoom", nargs=2, type=int, default=[8, 14],
                   metavar=("MIN", "MAX"))
    p.add_argument("--url", required=True,
                   help="tile template using {z} {x} {y}")
    p.add_argument("--name", default="Artair offline map")
    p.add_argument("--delay", type=float, default=0.08,
                   help="seconds between requests, be polite")
    p.add_argument("--limit", type=int, default=150000)
    p.add_argument("--yes", action="store_true", help="skip the confirmation")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("merge", help="combine several map files into one")
    p.add_argument("out")
    p.add_argument("inputs", nargs="+")
    p.add_argument("--name", default="Artair offline map")
    p.set_defaults(func=cmd_merge)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
