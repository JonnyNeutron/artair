#!/usr/bin/env python3
"""Artair: an off-grid mesh monitor that runs on the laptop in your bag.

    python3 artair.py                     auto-detect a Meshtastic node on USB
    python3 artair.py --source /dev/ttyUSB0
    python3 artair.py --source tcp:192.168.1.50
    python3 artair.py --source meshcore:COM4      a MeshCore companion node
    python3 artair.py --source rns                Reticulum, via rnsd or Sideband
    python3 artair.py --source demo       synthetic mesh, no hardware needed

Everything lives in one directory: artair.db and a tiles cache. Copy the
directory to another machine and it comes up with the same history.
"""

import argparse
import glob
import os
import sys
import threading
import time
import webbrowser


def attach_console():
    """A windowed .exe has nowhere to print. If it was started from a command
    prompt, borrow that one so messages are actually visible."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", buffering=1)
            sys.stderr = open("CONOUT$", "w", buffering=1)
    except Exception:
        pass


def alert(title, message):
    """Say something the user can actually see, console or not."""
    print("%s: %s" % (title, message))
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
            return
        except Exception:
            pass


def program_dir():
    """The folder the program lives in, whether frozen or running as source."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return HERE


def find_map():
    """Any .mbtiles sitting next to the program is the map. No flags needed."""
    for folder in (program_dir(), os.path.join(program_dir(), "maps")):
        hits = sorted(glob.glob(os.path.join(folder, "*.mbtiles")))
        if hits:
            return hits[0]
    return None

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.append(os.path.join(HERE, "vendor"))  # pyserial ships with Artair

from artair import desktop, links, ports, server, sources, store, tiles  # noqa: E402
from artair import cat, sdr, uvpro  # noqa: F401,E402  (registers ports)
from artair import alerts, js8, meshcore, reticulum, sensors, tak, winlink  # noqa: E402


def pick_serial():
    ports = sources.autodetect_serial()
    if not ports:
        return None
    likely = [p for p in ports if p["vid"] in (0x10C4, 0x1A86, 0x303A, 0x239A)]
    # Only boards with a known LoRa USB chip. Falling back to "any port"
    # picked Bluetooth serial links on Windows, which are never a node.
    return likely[0]["device"] if likely else None


SETUP_NAME = "my-setup.txt"


def read_setup(path):
    """A setup file is the command line written down, one item per line:

        usb                       a --source, written bare
        aprs-sdr:144.39,gain=40
        --callsign N0CALL-9       any other option, as on the command line
        # anything after a hash is ignored

    Relative paths after --data are taken from the file's own folder."""
    out = []
    base = os.path.dirname(os.path.abspath(path))
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            line = raw.split(" #")[0].strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("--"):
                key, _, val = line.partition(" ")
                out.append(key)
                val = val.strip()
                if val:
                    if key in ("--data", "--mbtiles", "--plugins") and \
                            not os.path.isabs(val):
                        val = os.path.normpath(os.path.join(base, val))
                    out.append(val)
            else:
                out += ["--source", line]
    return out


def already_running(port):
    """True if an Artair already answers on this port."""
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port,
                                    timeout=1.5) as r:
            return r.headers.get("Server", "").startswith("Artair")
    except Exception:
        return False


def make_shortcut():
    """Put an Artair icon on the Windows desktop. It starts Artair with no
    console window and uses my-setup.txt, so the icon is the whole launcher."""
    import subprocess
    if not sys.platform.startswith("win"):
        print("Desktop shortcuts are made on Windows only. On Linux and macOS, "
              "point a launcher at: python3 %s" % os.path.abspath(__file__))
        return False
    if getattr(sys, "frozen", False):
        target, args = sys.executable, ""
    else:
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        target = pyw if os.path.isfile(pyw) else sys.executable
        args = '"%s"' % os.path.abspath(__file__)

    def ps(v):
        return "'" + v.replace("'", "''") + "'"

    # The standalone build carries its icon inside the exe.
    icon = os.path.join(program_dir(), "artair.ico")
    if not os.path.isfile(icon):
        icon = target

    script = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
        "(Join-Path $d 'Artair.lnk'));"
        "$s.TargetPath=%s;$s.Arguments=%s;$s.WorkingDirectory=%s;"
        "$s.IconLocation=%s;$s.Description='Artair off-grid comms hub';"
        "$s.Save();Write-Output (Join-Path $d 'Artair.lnk')"
        % (ps(target), ps(args), ps(program_dir()),
           ps(icon)))
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                          "-Command", script], capture_output=True, text=True)
    if out.returncode != 0:
        alert("Artair", "Could not make the desktop icon:\n\n%s"
              % (out.stderr.strip() or out.stdout.strip()))
        return False
    print("Made %s" % out.stdout.strip())
    return True


def log_to_file(data_dir):
    """Started from a shortcut there is no console, and print() goes
    nowhere. Keep the last run's output in a file instead."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        fh = open(os.path.join(data_dir, "artair.log"), "w", buffering=1,
                  encoding="utf-8")
        sys.stdout = sys.stderr = fh
    except OSError:
        pass


def main():
    attach_console()
    ap = argparse.ArgumentParser(prog="artair", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--make-shortcut", action="store_true",
                    help="put an Artair icon on the Windows desktop and exit")
    ap.add_argument("--setup", metavar="FILE",
                    help="read ports and options from a setup file. With no "
                         "--source at all, %s next to the program is used "
                         "if it exists." % SETUP_NAME)
    ap.add_argument("--source", action="append", default=[],
                    help="a comms port. Repeatable. --list-ports shows every "
                         "scheme that is registered.")
    ap.add_argument("--callsign", default="",
                    help="your amateur callsign, for example N0CALL-7. "
                         "Required before Artair will transmit on any radio "
                         "port. Applies to ports that do not set their own.")
    ap.add_argument("--plugins", default=None,
                    help="folder of comms port plugins. Defaults to "
                         "plugins/ next to the program.")
    ap.add_argument("--list-ports", action="store_true",
                    help="print every comms port scheme and exit")
    ap.add_argument("--ble-scan", action="store_true",
                    help="list nearby Bluetooth devices and exit")
    ap.add_argument("--ble-inspect", metavar="ADDRESS",
                    help="dump a Bluetooth device's services and exit. Use "
                         "this to work out which characteristic a radio uses.")
    # Next to the program, not next to this file: a standalone build
    # unpacks to a temporary folder that is deleted on exit.
    ap.add_argument("--data", default=os.path.join(program_dir(), "data"),
        help="where the database and tile cache live")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8711)
    ap.add_argument("--tiles", default="esri",
                    choices=["esri", "satellite", "carto", "osm"],
                    help="which online map provider to draw from. Default esri.")
    ap.add_argument("--mbtiles",
                    help="path to an .mbtiles file. The map then works with no "
                         "network at all, anywhere the file covers.")
    ap.add_argument("--tiles-url",
                    help="a tile server that permits caching, for example "
                         "https://tiles.example.com/{z}/{x}/{y}.png. Replaces "
                         "the street layer and enables area caching.")
    ap.add_argument("--tiles-label", default="custom tiles",
                    help="what to call your tile source in the interface")
    ap.add_argument("--tiles-credit", default=None,
                    help="the credit line your tile source asks for, shown "
                         "in the map's corner")
    ap.add_argument("--offline", action="store_true",
                    help="never touch the network, serve cached tiles only")
    ap.add_argument("--browser", action="store_true",
                    help="open in your web browser instead of its own window")
    ap.add_argument("--headless", action="store_true",
                    help="serve only, open nothing")
    ap.add_argument("--no-browser", dest="headless", action="store_true",
                    help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.make_shortcut:
        make_shortcut()
        return

    # The setup file goes first so anything typed on the command line wins.
    setup = args.setup
    if not setup and not args.source:
        cand = os.path.join(program_dir(), SETUP_NAME)
        if os.path.isfile(cand) and not (args.list_ports or args.ble_scan
                                         or args.ble_inspect):
            setup = cand
    if setup:
        try:
            args = ap.parse_args(read_setup(setup) + sys.argv[1:])
        except OSError as exc:
            alert("Artair", "Could not read the setup file:\n\n%s" % exc)
            return
        print("Setup from %s" % setup)

    os.makedirs(args.data, exist_ok=True)
    log_to_file(args.data)

    if not (args.list_ports or args.ble_scan or args.ble_inspect) and \
            already_running(args.port):
        # Double-clicking the icon twice should not start a second copy
        # fighting the first for the radios.
        url = "http://localhost:%d/" % args.port
        if not args.headless:
            webbrowser.open(url)
        print("Artair is already running at %s." % url)
        return

    # Being told to stop is a normal exit, so helpers get stopped with it.
    import signal
    try:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    except (ValueError, AttributeError):
        pass

    from artair import proc
    gone = proc.clean_leftovers(args.data)
    if gone:
        print("Stopped %d helper program(s) left over from the last run." % gone)

    # Comms ports: the built-ins register themselves when sources is
    # imported; the UV-Pro needs to know where its profile lives, and
    # plugins are whatever the user dropped in the folder.
    uvpro.register(args.data)
    meshcore.register()
    sdr.register_aprs_sdr(args.data)
    js8.register()
    alerts.register()
    sensors.register()
    winlink.register()
    tak.register()
    reticulum.register(args.data)
    plugin_dir = args.plugins or os.path.join(program_dir(), "plugins")
    loaded, failed = ports.load_plugins(plugin_dir)
    for fn, err in failed:
        print("Plugin %s did not load: %s" % (fn, err))
    if loaded:
        print("Loaded %d comms port plugin(s): %s"
              % (len(loaded), ", ".join(loaded)))

    if args.list_ports:
        print("Comms ports:\n")
        for p in ports.describe():
            print("  %-12s %s" % (p["scheme"], p["help"]))
        print("\nAdd options after a comma, for example:")
        print("  --source kiss-tcp:127.0.0.1:8001,call=N0CALL-9")
        print("  --source uvpro:AA:BB:CC:DD:EE:FF,call=N0CALL-7,"
              "path=WIDE1-1|WIDE2-1")
        return

    if args.ble_scan:
        res = links.scan()
        if res.get("error"):
            print(res["error"])
        for d in res["devices"]:
            print("  %-20s %s" % (d["address"], d["name"] or "(no name)"))
        if not res["devices"] and not res.get("error"):
            print("Nothing found. Make sure the radio is on and not already "
                  "paired to a phone, which will hold the connection.")
        return

    if args.ble_inspect:
        res = links.inspect(args.ble_inspect)
        if res.get("error"):
            print(res["error"])
            return
        for s in res["services"]:
            print("service %s  %s" % (s["uuid"], s["description"]))
            for c in s["characteristics"]:
                print("    %s  %-28s %s" % (c["uuid"], ",".join(c["properties"]),
                                            c["description"]))
        print("\nA serial-style radio usually shows one characteristic you can "
              "write to and one that notifies. Put those in %s."
              % uvpro.profile_path(args.data))
        return

    st = store.Store(os.path.join(args.data, "artair.db"))
    tiles.use_preset(args.tiles)
    if args.tiles_url:
        tiles.set_layer("street", args.tiles_url, args.tiles_label,
                        attribution=args.tiles_credit)

    book = None
    map_path = args.mbtiles or find_map()
    if map_path:
        if not os.path.isfile(map_path):
            alert("Artair", "There is no file at:\n\n%s\n\nDrop your .mbtiles "
                            "file in the same folder as Artair and it will be "
                            "found automatically." % map_path)
            return
        try:
            book = tiles.MBTiles(map_path)
        except SystemExit as exc:
            alert("Artair", str(exc))
            return
        except Exception as exc:
            alert("Artair", "Could not read the map file:\n\n%s\n\n%s"
                            % (map_path, exc))
            return
        print("Map from %s: %d tiles, zoom %s to %s, %s. No network needed."
              % (book.label(), book.count, book.min_zoom, book.max_zoom,
                 "vector, drawn on the fly" if book.vector else "raster"))

    cache = tiles.TileCache(os.path.join(args.data, "tiles"), mbtiles=book)
    scrubbed = cache.scrub()
    if scrubbed:
        print("Removed %d cached files that were not images." % scrubbed)

    specs = args.source
    if not specs:
        found = pick_serial()
        if found:
            print("Found a device on %s." % found)
            specs = [found]
        else:
            print("No serial device found. Starting in demo mode; pass --source "
                  "/dev/ttyUSB0 or --source tcp:HOST when your node is attached.")
            specs = ["demo"]

    srcs = []
    for i, spec in enumerate(specs):
        # Name a port by its kind ("usdx", "rigctl", "meshcore") and let the
        # chip show the details; a bare device path keeps its short name.
        scheme, rest = ports.split(spec)
        if scheme and rest and not rest.startswith(","):
            name = scheme
        else:
            name = spec.split(",")[0]
            name = os.path.basename(name.rstrip("/")) or spec
        if any(s.name_ == name for s in srcs):
            name = "%s-%d" % (name, i)
        try:
            s = ports.build(spec, name, st)
        except Exception as exc:
            # One misspelled port must not stop the others coming up.
            print("Could not open %s: %s" % (spec, exc))
            continue
        # A radio port with no callsign of its own inherits the global one.
        if getattr(s, "family", "") == "rf" and not s.callsign:
            s.callsign = args.callsign.upper()
        s.start()
        srcs.append(s)

    if not srcs:
        alert("Artair", "No comms port started. Run with --list-ports to see "
                        "what is available.")
        return

    app = server.App(st, cache, srcs, offline=args.offline)
    # Bridges like TAK need to see every node and every other port.
    for s in srcs:
        if hasattr(s, "attach"):
            s.attach(app)
    app.plugins = loaded
    app.callsign = args.callsign
    httpd = server.serve(app, args.host, args.port)
    url = "http://%s:%d/" % ("localhost" if args.host in ("0.0.0.0", "127.0.0.1")
                             else args.host, args.port)
    print("Artair is up at %s" % url)
    print("Data in %s. Press ctrl-c to stop." % args.data)

    def stop_sources():
        for s in srcs:
            s.stop()

    if not args.headless and not args.browser:
        if desktop.run(httpd, url, on_close=stop_sources):
            print("Window closed. Stopping.")
            return
        print(desktop.missing_note())

    if not args.headless:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
        stop_sources()
        httpd.shutdown()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        import traceback
        attach_console()
        traceback.print_exc()
        alert("Artair stopped", "%s\n\n%s" % (exc.__class__.__name__, exc))
