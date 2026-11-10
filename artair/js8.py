"""JS8Call: keyboard to keyboard text over HF, built for weak signals.

Artair does not touch the rig for this. JS8Call does the modem, the timing
and the radio; Artair talks to JS8Call's TCP API, which is newline
separated JSON on port 2442. Turn it on in JS8Call under Settings,
Reporting: "Enable TCP Server API" and "Accept TCP Requests".

    --source js8call                       JS8Call on this machine
    --source js8call:192.168.1.40          on another one
    --source js8call,group=@MAGNET         your group as the chat channel

In the interface JS8 is another network in Chat. @ALLCALL, or the group
you name, is its channel; any station you hear can be messaged directly.
Stations show up under "HF stations" in Nodes and on the map at the
centre of their grid square, which can be fifty miles out, so they are
drawn as approximate and the map never zooms out to fit them.

There is no delivery receipt on JS8 for a plain message. Outgoing ones
are marked "sent" when JS8Call has them, not "delivered".

Sharing the radio: if Artair's own Radio tab also controls the rig, point
both at hamlib's rigctld (JS8Call: Settings, Radio, Rig "Hamlib NET
rigctl"), or the two will fight over the serial port.
"""

import json
import random
import time
import zlib

from . import cat
from . import links as L
from . import ports
from . import sources

NETWORK = "js8"
TAG = 3 << 32
BROADCAST = 0xFFFFFFFF
EOM = "♢"                 # JS8Call's end of message mark
ERR = "…"                 # and its "part of this was lost" mark
PLAIN = {"", "MSG"}            # commands that are a person typing


def num_for(call):
    return TAG | (zlib.crc32(call.upper().encode()) & 0xFFFFFFFF)


def grid_to_latlon(grid):
    """Centre of a Maidenhead square. Four characters is about 70 by 100
    miles, six is about 3 by 4; anything else is not a grid."""
    g = (grid or "").strip()
    if len(g) < 4 or not (g[:2].isalpha() and g[2:4].isdigit()):
        return None
    g = g[:2].upper() + g[2:4] + g[4:6].lower()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6 and g[4:6].isalpha():
        lon += (ord(g[4]) - 97) * (2 / 24.0) + 1 / 24.0
        lat += (ord(g[5]) - 97) * (1 / 24.0) + 0.5 / 24.0
    else:
        lon += 1.0
        lat += 0.5
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return round(lat, 4), round(lon, 4)


def clean_text(value, to=None):
    """'W0ABCD: N0CALL  HELLO THERE ♢' -> 'HELLO THERE'."""
    text = value or ""
    if ":" in text:
        text = text.split(":", 1)[1]
    text = text.strip()
    first, _, rest = text.partition(" ")
    if to is None or first.upper().split(">")[-1] == to.upper() or ">" in first:
        text = rest
    return text.replace(EOM, "").strip()


def request(kind, value="", **params):
    params["_ID"] = int(time.time() * 1000)
    return (json.dumps({"type": kind, "value": value, "params": params})
            + "\r\n").encode()


class JS8Source(sources.Source):
    family = "mesh"
    network = NETWORK

    def __init__(self, name, store, link, spec, group="@ALLCALL"):
        super().__init__(name, store, link, spec)
        self.group = group.upper() if group.startswith("@") else "@" + group.upper()
        self.callsign = ""
        self.grid = ""
        self.dial = 0
        self.offset = 0
        self.tx = False
        self.ingest = _Me()
        self.buf = ""
        self.last_poll = 0

    # --- protocol hooks ----------------------------------------------------

    def on_connect(self):
        self.buf = ""
        for kind in ("STATION.GET_CALLSIGN", "STATION.GET_GRID", "RIG.GET_FREQ"):
            self.write(request(kind))
        self.last_poll = time.time()

    def on_idle(self):
        # JS8Call does not push a change of callsign or grid, so ask now
        # and then. Cheap: it is a local socket.
        if time.time() - self.last_poll > 120:
            self.last_poll = time.time()
            self.write(request("STATION.GET_GRID"))
            self.write(request("RIG.GET_FREQ"))

    def on_bytes(self, chunk):
        self.buf += chunk.decode("utf-8", "replace")
        while "\n" in self.buf:
            line, _, self.buf = self.buf.partition("\n")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            self.handle(msg.get("type", ""), msg.get("value") or "",
                        msg.get("params") or {})
        if len(self.buf) > 65536:
            self.buf = ""

    # --- what JS8Call says ---------------------------------------------------

    def handle(self, kind, value, p):
        if kind == "STATION.CALLSIGN" and value:
            self.callsign = value.strip().upper()
            self.ingest.my_num = num_for(self.callsign)
            self._me()
            self.store.event("connected", "%s JS8Call as %s"
                             % (self.name_, self.callsign))
        elif kind == "STATION.GRID":
            self.grid = value.strip()
            self._me()
        elif kind == "RIG.FREQ":
            self.dial = int(p.get("DIAL") or self.dial or 0)
            self.offset = int(p.get("OFFSET") or self.offset or 0)
        elif kind == "RIG.PTT":
            self.tx = value.strip().lower() == "on"
        elif kind == "RX.SPOT":
            self._heard(p.get("CALL"), p.get("GRID"), p.get("SNR"))
        elif kind == "RX.DIRECTED":
            self._directed(value, p)

    def _me(self):
        if not self.ingest.my_num:
            return
        cols = dict(network=NETWORK, node_id="js8:" + self.callsign,
                    long_name=self.callsign, short_name=self.callsign[:4],
                    hw="JS8Call")
        pos = grid_to_latlon(self.grid)
        if pos:
            cols.update(lat=pos[0], lon=pos[1])
        self.store.touch_node(self.ingest.my_num, self.name_, **cols)

    def _band(self):
        b = cat.band_for(self.dial) if self.dial else None
        return b["name"] if b else ""

    def _heard(self, call, grid, snr):
        call = (call or "").strip().upper()
        if not call or call.startswith("@") or call == self.callsign:
            return 0
        num = num_for(call)
        cols = dict(network=NETWORK, node_id="js8:" + call, long_name=call,
                    short_name=call[:4], hops_away=0,
                    hw="JS8" + (" on " + self._band() if self._band() else ""))
        if snr is not None:
            try:
                cols["snr"] = float(snr)
            except (TypeError, ValueError):
                pass
        pos = grid_to_latlon(grid)
        if pos:
            cols.update(lat=pos[0], lon=pos[1])
        self.store.touch_node(num, self.name_, **cols)
        if self.ingest.my_num:
            self.store.observe_link(self.ingest.my_num, num, cols.get("snr"),
                                    kind="hf")
        return num

    def _directed(self, value, p):
        frm = (p.get("FROM") or "").strip().upper()
        to = (p.get("TO") or "").strip().upper()
        cmd = (p.get("CMD") or "").strip().upper()
        raw = p.get("TEXT") or value
        src = self._heard(frm, p.get("GRID"), p.get("SNR"))
        text = clean_text(raw, to)
        if cmd and text.upper().startswith(cmd):
            text = text[len(cmd):].strip()
        summary = "JS8 %s > %s%s %s" % (frm, to, (" " + cmd) if cmd else "",
                                        text)
        self.store.add_packet(self.name_, {"src": frm, "dst": to,
                                           "frame_type": "JS8"},
                              {"kind": "js8"}, summary.strip())
        if cmd not in PLAIN or not text or ERR in text or not src:
            return                          # protocol traffic, or garbled
        ts = int((p.get("UTC") or time.time() * 1000) / 1000)
        pkt = zlib.crc32(("%s|%s|%s|%d" % (frm, to, text, ts // 60)).encode()) \
            & 0x7FFFFFFF
        if to.startswith("@"):
            body = text if to == self.group else "%s  %s" % (to, text)
            self.store.add_message(pkt, src, BROADCAST, 0, body, self.name_,
                                   ts=ts, network=NETWORK, sender=frm)
        elif self.callsign and to.split("/")[0] == self.callsign.split("/")[0]:
            self.store.add_message(pkt, src, self.ingest.my_num, 0, text,
                                   self.name_, ts=ts, network=NETWORK,
                                   sender=frm)

    # --- sending -------------------------------------------------------------

    def send_text(self, dest, channel, body, want_ack=None):
        if not self.callsign:
            raise ValueError("JS8Call has not told Artair its callsign yet. "
                             "Set it in JS8Call under Settings, General.")
        body = " ".join(body.upper().split())
        if dest == BROADCAST:
            to = self.group
        else:
            node = self.store.node(dest) or {}
            to = (node.get("node_id") or "").replace("js8:", "")
            if not to:
                raise ValueError("Artair does not know that station's callsign.")
        pkt = random.getrandbits(31)
        # JS8Call reads a directed message as the callsign and two spaces;
        # one space would let a word like SNR be taken as a command.
        self.write(request("TX.SEND_MESSAGE", "%s  %s" % (to, body)))
        self.store.add_message(pkt, self.ingest.my_num, dest, 0, body,
                               self.name_, outgoing=1, network=NETWORK,
                               sender=self.callsign)
        self.store.mark_sent(pkt, "queued in JS8Call; JS8 has no delivery "
                                  "receipt")
        return pkt

    def info(self):
        out = super().info()
        out["network"] = NETWORK
        out["channel"] = self.group
        out["can_broadcast"] = True
        out["callsign"] = self.callsign
        out["dial"] = self.dial
        out["band"] = self._band()
        out["tx"] = self.tx
        return out


class _Me:
    my_num = 0


# --- demo -------------------------------------------------------------------

DEMO_CALLS = [("N0NETC", "EM10dk", -8), ("W0HFXX", "EM12", -14),
              ("K0QRPP", "EN34", -19), ("N4OPSS", "EM95", -11),
              ("VE3NORD", "FN03", -21)]


class DemoLink(L.Link):
    """Answers like JS8Call does and plays a little band activity."""

    def __init__(self):
        self.out = []
        self.tick = 0

    def open(self):
        self.out = []
        self.tick = 0

    def _push(self, kind, value="", **params):
        self.out.append(json.dumps({"type": kind, "value": value,
                                    "params": params}))

    def write(self, data):
        try:
            msg = json.loads(data.decode().strip())
        except ValueError:
            return
        t = msg.get("type")
        if t == "STATION.GET_CALLSIGN":
            self._push("STATION.CALLSIGN", "N0CALL")
        elif t == "STATION.GET_GRID":
            self._push("STATION.GRID", "EM10")
        elif t == "RIG.GET_FREQ":
            self._push("RIG.FREQ", "", DIAL=7078000, OFFSET=1500,
                       FREQ=7079500)
        elif t == "TX.SEND_MESSAGE":
            self._push("RIG.PTT", "on")
            self._push("RIG.PTT", "off")

    def read(self):
        if not self.out:
            time.sleep(1.0)
            self.tick += 1
            i = self.tick % len(DEMO_CALLS)
            call, grid, snr = DEMO_CALLS[i]
            if self.tick % 3 == 1:
                self._push("RX.SPOT", "", CALL=call, GRID=grid, SNR=snr,
                           DIAL=7078000, OFFSET=1200 + 50 * i)
            if self.tick % 11 == 4:
                self._push("RX.DIRECTED", "N0NETC: @MAGNET  NET CHECKIN 1900Z " + EOM,
                           FROM="N0NETC", TO="@MAGNET", CMD=" ", GRID="EM10dk",
                           SNR=-8, UTC=int(time.time() * 1000),
                           TEXT="N0NETC: @MAGNET  NET CHECKIN 1900Z " + EOM)
            if self.tick % 17 == 9:
                self._push("RX.DIRECTED", "W0HFXX: N0CALL  COPY YOUR SIGNAL GOOD " + EOM,
                           FROM="W0HFXX", TO="N0CALL", CMD=" ", GRID="EM12",
                           SNR=-14, UTC=int(time.time() * 1000),
                           TEXT="W0HFXX: N0CALL  COPY YOUR SIGNAL GOOD " + EOM)
            if self.tick % 13 == 6:
                self._push("RX.DIRECTED", "K0QRPP: @HB HEARTBEAT EN34 " + EOM,
                           FROM="K0QRPP", TO="@HB", CMD=" HEARTBEAT", GRID="EN34",
                           SNR=-19, UTC=int(time.time() * 1000),
                           TEXT="K0QRPP: @HB HEARTBEAT EN34 " + EOM)
        out, self.out = self.out, []
        return ("\n".join(out) + "\n").encode() if out else b""

    def describe(self):
        return "demo-js8"


def _build(rest, name, store):
    head, opt = sources._opts(rest)
    host, _, port = (head or "127.0.0.1").partition(":")
    return JS8Source(name, store, L.TCPLink(host or "127.0.0.1",
                                            int(port or 2442)),
                     "js8call:" + rest if rest else "js8call",
                     group=opt.get("group", "@ALLCALL"))


def register():
    ports.register("js8call", _build,
                   "JS8Call's TCP API: js8call[:HOST[:PORT]][,group=@NAME]")
    ports.register(
        "demo-js8",
        lambda rest, name, store: JS8Source(
            name, store, DemoLink(), "demo-js8",
            group=sources._opts(rest)[1].get("group", "@MAGNET")),
        "synthetic JS8Call band activity, no radio needed")
