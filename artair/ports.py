"""The comms port registry.

Artair started with three hard-coded transports. This turns them into
entries in a table so that adding a TNC, a UV-Pro, an SDR bridge or
something that does not exist yet is a file you drop in a folder rather
than a patch to the core.

A port is named by a scheme prefix, the way a URL is:

    demo                        the synthetic mesh
    /dev/ttyUSB0                a Meshtastic node, the bare-path shorthand
    tcp:10.0.0.9:4403           a Meshtastic node over wifi
    ble:AA:BB:CC:DD:EE:FF       a Meshtastic node over Bluetooth
    kiss:/dev/ttyUSB1@9600      any KISS TNC on a serial line
    kiss-tcp:127.0.0.1:8001     Direwolf, or a TNC on the network
    uvpro:AA:BB:CC:DD:EE:FF     a B-Tech UV-Pro over Bluetooth

Writing a plugin means one file in plugins/ that calls register():

    from artair import ports

    class MyPort(ports.Source):
        def open(self): ...
        def read(self): return b""
        def write(self, data): ...

    def build(spec, name, store):
        return MyPort(name, store, spec)

    ports.register("myradio", build, "what it is, one line")
"""

import os
import sys
import traceback

REGISTRY = {}
_ORDER = []


def register(scheme, factory, help_text="", bare_path=False):
    """factory(spec_remainder, name, store) -> a started-on-demand Source."""
    if scheme in REGISTRY:
        raise ValueError("comms port %r is already registered" % scheme)
    REGISTRY[scheme] = {"factory": factory, "help": help_text,
                        "bare_path": bare_path}
    _ORDER.append(scheme)
    return factory


def split(spec):
    """'kiss:/dev/x@9600' -> ('kiss', '/dev/x@9600'). Bare paths and bare
    words fall through to whichever scheme claimed them."""
    spec = (spec or "").strip()
    scheme, sep, rest = spec.partition(":")
    if sep and scheme in REGISTRY:
        return scheme, rest
    if spec in REGISTRY:                     # a bare word, like 'demo'
        return spec, ""
    word, comma, opts = spec.partition(",")
    if comma and word in REGISTRY:           # a bare word with options,
        return word, comma + opts            # like rns,name=Base
    return None, spec


def build(spec, name, store):
    scheme, rest = split(spec)
    if scheme is None:
        # A bare device path. Historically this meant a Meshtastic node on
        # USB and it must keep meaning that, or every existing shortcut and
        # script breaks on upgrade.
        for s in _ORDER:
            if REGISTRY[s]["bare_path"]:
                return REGISTRY[s]["factory"](rest, name, store)
        raise ValueError("No comms port claims bare device paths.")
    return REGISTRY[scheme]["factory"](rest, name, store)


def describe():
    return [{"scheme": s, "help": REGISTRY[s]["help"]} for s in _ORDER]


def load_plugins(folder):
    """Run every .py in folder so it can call register(). A plugin that
    raises is reported and skipped: one bad file must not stop the program
    from coming up, because you may be reading the error on a tailgate."""
    loaded, failed = [], []
    if not os.path.isdir(folder):
        return loaded, failed
    if folder not in sys.path:
        sys.path.insert(0, folder)
    for fn in sorted(os.listdir(folder)):
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        path = os.path.join(folder, fn)
        try:
            src = open(path, "r", encoding="utf-8").read()
            mod = {"__name__": "artair_plugin_" + fn[:-3], "__file__": path}
            exec(compile(src, path, "exec"), mod)
            loaded.append(fn)
        except Exception as exc:
            failed.append((fn, "%s: %s" % (exc.__class__.__name__, exc)))
            traceback.print_exc()
    return loaded, failed
