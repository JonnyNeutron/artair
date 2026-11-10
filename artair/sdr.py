"""What a cheap SDR dongle gets you.

Two things, and the first needs no code in here at all.

APRS with no radio. Point rtl_fm at 144.39 and pipe it into Direwolf, which
does the modem work and hands out KISS frames. Artair already reads those:

    rtl_fm -f 144.39M -s 22050 -g 40 - | direwolf -c sdr.conf -r 22050 -D 1 -
    python3 artair.py --source kiss-tcp:127.0.0.1:8001

That is a thirty dollar dongle turned into an APRS receiver. It is receive
only, needs no licence, and everything downstream is the code that was
already tested.

Aircraft. dump1090 decodes ADS-B and serves a plain text feed on port
30003. That is what this file reads. Aircraft are not stored in the
database on purpose: a position from four minutes ago is not history worth
keeping, it is a stale dot on a map, so they live in memory and expire.

    dump1090 --net
    python3 artair.py --source adsb:127.0.0.1
"""

import os
import time

from . import links as L
from . import ports
from . import sources


class LineSource(sources.Source):
    """Anything that sends one record per line. A surprising number of
    useful feeds do: ADS-B, AIS, GPS, DX clusters, APRS-IS."""

    family = "feed"

    def __init__(self, name, store, link, spec=None):
        super().__init__(name, store, link, spec)
        self.buf = ""

    def on_connect(self):
        self.buf = ""

    def on_bytes(self, chunk):
        self.buf += chunk.decode("utf-8", "replace")
        while "\n" in self.buf:
            line, _, self.buf = self.buf.partition("\n")
            line = line.strip()
            if line:
                self.on_line(line)
        if len(self.buf) > 8192:
            self.buf = ""

    def on_line(self, line):
        pass


class ADSBSource(LineSource):
    """Aircraft from dump1090. Receive only, and it always will be: this
    listens to a broadcast that aircraft are required to send anyway."""

    family = "feed"
    transmit = False
    EXPIRE = 300

    def __init__(self, name, store, host, port=30003):
        super().__init__(name, store, L.TCPLink(host, int(port)),
                         "adsb:%s:%s" % (host, port))
        self.aircraft = {}

    def on_line(self, line):
        f = line.split(",")
        if len(f) < 16 or f[0] != "MSG":
            return
        icao = f[4].strip().upper()
        if not icao:
            return
        a = self.aircraft.setdefault(icao, {"icao": icao, "call": "",
                                            "lat": None, "lon": None,
                                            "alt": None, "speed": None,
                                            "track": None})
        a["seen"] = time.time()
        kind = f[1].strip()

        def num(i, cast=float):
            try:
                return cast(f[i])
            except (ValueError, IndexError):
                return None

        if kind == "1":
            call = f[10].strip()
            if call:
                a["call"] = call
        elif kind == "3":
            lat, lon = num(14), num(15)
            if lat is not None and lon is not None:
                a["lat"], a["lon"] = round(lat, 5), round(lon, 5)
            a["alt"] = num(11, int) or a["alt"]
        elif kind == "4":
            a["speed"] = num(12) or a["speed"]
            a["track"] = num(13, int) or a["track"]

        self._expire()

    def _expire(self):
        cutoff = time.time() - self.EXPIRE
        for icao in [k for k, v in self.aircraft.items()
                     if v.get("seen", 0) < cutoff]:
            del self.aircraft[icao]

    def current(self):
        """Only the ones with a position. An aircraft heard but not yet
        located is real, but it is not something to draw."""
        self._expire()
        now = time.time()
        return [dict(a, age=int(now - a.get("seen", now)))
                for a in self.aircraft.values() if a["lat"] is not None]

    def info(self):
        d = super().info()
        d["aircraft"] = len(self.aircraft)
        return d


def _adsb(rest, name, store):
    head, _opt = sources._opts(rest)
    host, _, port = head.partition(":")
    return ADSBSource(name, store, host or "127.0.0.1", port or 30003)


ports.register("adsb", _adsb,
               "aircraft from dump1090, receive only: adsb:HOST[:PORT]")


# --- APRS from an SDR, with Artair running the radio side ---------------------

DIREWOLF_CONF = """# Written by Artair for the aprs-sdr port. Edits are overwritten at start.
ADEVICE stdin null
CHANNEL 0
MYCALL N0CALL
MODEM 1200
AGWPORT {agw}
KISSPORT {kiss}
"""


class SDRAPRSLink(L.Link):
    """rtl_fm into Direwolf, both started hidden, then Direwolf's KISS port.

    This is the old receiver window folded into Artair: same programs, same
    settings, but one process owns them, they stop when Artair stops, and
    there is no shell pipe to get wrong."""

    def __init__(self, data_dir, freq="144.39", gain="40", dev="0", ppm="0",
                 rate="24000", kiss=8001, folder=None):
        from .proc import ProcessLink
        self.data_dir = data_dir
        self.kiss = int(kiss)
        self.freq = freq
        self.conf = os.path.join(data_dir, "direwolf-artair.conf")
        rtl = ["rtl_fm", "-f", "%sM" % freq, "-M", "fm", "-s", rate,
               "-g", gain, "-p", ppm, "-d", dev, "-"]
        dw = ["direwolf", "-c", self.conf, "-r", rate, "-D", "1", "-t", "0", "-"]
        self.helpers = ProcessLink([rtl, dw], folder=folder, drain=True,
                                   label="rtl_fm %s MHz | direwolf" % freq)
        self.tcp = None

    def open(self):
        with open(self.conf, "w") as fh:
            fh.write(DIREWOLF_CONF.format(agw=self.kiss - 1, kiss=self.kiss))
        self.helpers.open()
        # Direwolf takes a moment to tune up and claim its port.
        deadline = time.time() + 20
        last = None
        while time.time() < deadline:
            if not self.helpers.alive():
                raise IOError(self.helpers.failure())
            try:
                self.tcp = L.TCPLink("127.0.0.1", self.kiss)
                self.tcp.open()
                return
            except OSError as exc:
                last = exc
                time.sleep(0.5)
        self.helpers.close()
        raise IOError("Direwolf started but its KISS port %d never opened (%s). "
                      "Is another Direwolf already running?" % (self.kiss, last))

    def read(self):
        if not self.helpers.alive():
            raise IOError(self.helpers.failure())
        return self.tcp.read()

    def write(self, data):
        if self.tcp:
            self.tcp.write(data)

    def close(self):
        if self.tcp:
            self.tcp.close()
            self.tcp = None
        self.helpers.close()

    def describe(self):
        return "aprs-sdr:%s" % self.freq


def register_aprs_sdr(data_dir):
    def build(rest, name, store):
        head, opt = sources._opts(rest)
        link = SDRAPRSLink(data_dir, freq=(head or "144.39").rstrip("Mm"),
                           gain=opt.get("gain", "40"), dev=opt.get("dev", "0"),
                           ppm=opt.get("ppm", "0"),
                           kiss=opt.get("kiss", 8001), folder=opt.get("bin"))
        path = [h for h in opt.get("path", "WIDE1-1|WIDE2-1").split("|") if h]
        return sources.RFSource(name, store, link, callsign=opt.get("call", ""),
                                path=path, spec="aprs-sdr:" + rest
                                if rest else "aprs-sdr")
    ports.register("aprs-sdr", build,
                   "APRS from an RTL-SDR, Artair runs rtl_fm and Direwolf: "
                   "aprs-sdr[:144.39][,gain=40][,dev=0]")
