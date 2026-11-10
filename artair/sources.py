"""Where packets come from, and what happens to them when they arrive.

A source is a thread that owns a link, feeds bytes to a protocol, and never
gives up reconnecting. The protocol decides what the bytes mean: Meshtastic
frames on one side, AX.25 on the other.
"""

import random
import struct
import threading
import time

from . import ax25
from . import links as L
from . import meshtastic as mt
from . import ports
from . import proto as P


def _position_cols(pos):
    """Position fields renamed to the columns the store actually has."""
    if not pos:
        return {}
    cols = {k: pos[k] for k in ("lat", "lon", "alt") if k in pos}
    if "time" in pos:
        cols["pos_time"] = pos["time"]
    return cols


class Ingest:
    """Turns decoded FromRadio messages into rows. Shared by every source."""

    def __init__(self, store, source_name):
        self.store = store
        self.name = source_name
        self.my_num = 0
        self.last_packet = 0

    def handle(self, kind, val):
        if kind == "my_info":
            self.my_num = val["num"]
            self.store.event("connected", "%s local node %s" %
                             (self.name, mt.node_id(self.my_num)))
        elif kind == "node_info":
            self._node_info(val)
        elif kind == "packet":
            self._packet(val)

    def _node_info(self, n):
        cols = {"network": "meshtastic"}
        u = n.get("user") or {}
        if u:
            cols.update(node_id=u["id"], long_name=u["long_name"],
                        short_name=u["short_name"], hw=u["hw"], role=u["role"])
        cols.update(_position_cols(n.get("position")))
        cols.update(n.get("metrics") or {})
        if "snr" in n:
            cols["snr"] = n["snr"]
        if "hops_away" in n:
            cols["hops_away"] = n["hops_away"]
        # The radio hands over its whole node list on connect. Each entry
        # was heard when the radio says, not now; stamping them all fresh
        # would make weeks-old nodes look reachable the moment you plug in.
        now = time.time()
        heard = n.get("last_heard") or 0
        heard_at = heard if 0 < heard <= now + 300 else None
        self.store.touch_node(n["num"], self.name, heard_at=heard_at, **cols)
        recent = heard_at is None or now - heard_at < 900
        if n.get("hops_away") == 0 and self.my_num and recent:
            self.store.observe_link(self.my_num, n["num"], snr=n.get("snr"))

    def _packet(self, p):
        self.last_packet = time.time()
        src = p["from"]
        cols = {}
        if p["snr"] is not None:
            cols["snr"] = p["snr"]
        if p["rssi"] is not None:
            cols["rssi"] = p["rssi"]

        cols["network"] = "meshtastic"
        port, payload = p["portnum"], p["payload"] or {}
        hops = None
        if p["hop_start"] is not None:
            hops = p["hop_start"] - p["hop_limit"]
            cols["hops_away"] = hops

        if port == mt.PORT_NODEINFO:
            cols.update(node_id=payload.get("id"),
                        long_name=payload.get("long_name"),
                        short_name=payload.get("short_name"),
                        hw=payload.get("hw"), role=payload.get("role"))
        elif port == mt.PORT_POSITION:
            cols.update(_position_cols(payload))
        elif port == mt.PORT_TELEMETRY:
            cols.update(payload)
        elif port == mt.PORT_TEXT:
            self.store.add_message(p["id"], src, p["to"], p["channel"],
                                   payload.get("text", ""), self.name,
                                   p["rx_time"])
        elif port == mt.PORT_ROUTING:
            # This is the acknowledgement path. A routing packet carrying a
            # request_id is the mesh answering something we sent: error 0
            # means it arrived, anything else says how it failed.
            self._routing(p, payload, hops)

        self.store.touch_node(src, self.name, **cols)

        # A packet that has not been relayed came straight off the air.
        direct = (hops == 0) or (hops is None and p["snr"] is not None
                                 and not p["via_mqtt"])
        if direct and self.my_num and src != self.my_num:
            self.store.observe_link(self.my_num, src, p["snr"], p["rssi"])

        if port == mt.PORT_NEIGHBORINFO:
            for nb in payload.get("neighbors", []):
                self.store.observe_link(payload.get("node", src), nb["node"],
                                        snr=nb.get("snr"), kind="neighbor")
        elif port == mt.PORT_TRACEROUTE:
            route = [src] + list(payload.get("route", [])) + [p["to"]]
            snrs = payload.get("snr_towards", [])
            for i in range(len(route) - 1):
                snr = snrs[i] if i < len(snrs) else None
                self.store.observe_link(route[i], route[i + 1], snr=snr,
                                        kind="traceroute")

    def _routing(self, p, payload, hops):
        rid = p.get("request_id") or 0
        if not rid:
            return
        ok = payload.get("is_ack", False)
        if self.store.resolve_ack(rid, ok, payload.get("reason", ""), hops):
            if not ok:
                self.store.event("message_failed", "%s: %s" %
                                 (mt.node_id(p["from"]),
                                  payload.get("reason", "unknown")))


class Source(threading.Thread):
    """Base transport. Reconnects forever, because field power is unreliable."""

    daemon = True
    family = "mesh"          # 'mesh' or 'rf'; the interface groups by this

    def __init__(self, name, store, link, spec=None):
        super().__init__(name=name)
        self.name_ = name
        self.link = link
        self.spec = spec or link.describe()
        self.store = store
        self.status = "starting"
        self.error = ""
        self.connected_at = 0
        self.rx_bytes = 0
        self._halt = threading.Event()

    # --- protocol hooks ----------------------------------------------------

    def on_connect(self):
        pass

    def on_bytes(self, chunk):
        pass

    def on_idle(self):
        pass

    # --- link passthrough --------------------------------------------------

    def write(self, data):
        self.link.write(data)

    def stop(self):
        self._halt.set()

    def run(self):
        backoff = 1
        last_logged = None
        while not self._halt.is_set():
            opened = 0
            try:
                self.status = "connecting"
                self.link.open()
                self.status = "up"
                self.error = ""
                self.connected_at = opened = time.time()
                self.on_connect()
                while not self._halt.is_set():
                    chunk = self.link.read()
                    if self.link.packetized:
                        for one in chunk or []:
                            self.rx_bytes += len(one)
                            self._safe_bytes(one)
                    elif chunk:
                        self.rx_bytes += len(chunk)
                        self._safe_bytes(chunk)
                    self.on_idle()
            except Exception as exc:
                self.status = "down"
                self.error = str(exc) or exc.__class__.__name__
                # Log a failure once, not on every retry: an unplugged
                # dongle should be one line in the history, not hundreds.
                if self.error != last_logged:
                    self.store.event("source_down",
                                     "%s: %s" % (self.name_, self.error))
                    last_logged = self.error
            finally:
                try:
                    self.link.close()
                except Exception:
                    pass
            # Only a connection that actually held counts as success. One
            # that drops within seconds keeps backing off, or a missing
            # device would be retried every second forever.
            if opened and time.time() - opened > 30:
                backoff, last_logged = 1, None
            self._halt.wait(backoff)
            backoff = min(backoff * 2, 30)

    def _safe_bytes(self, chunk):
        try:
            self.on_bytes(chunk)
        except Exception as exc:      # one bad frame is not fatal
            self.store.event("decode_error", repr(exc))

    def info(self):
        return {
            "name": self.name_, "spec": self.spec, "status": self.status,
            "error": self.error, "rx_bytes": self.rx_bytes,
            "family": self.family,
            "network": getattr(self, "network", None),
            "can_broadcast": hasattr(self, "send_text"),
            "my_num": getattr(getattr(self, "ingest", None), "my_num", 0),
            "callsign": getattr(self, "callsign", ""),
            "uptime": int(time.time() - self.connected_at) if self.connected_at
                      else 0,
        }


# --- Meshtastic -------------------------------------------------------------

class MeshSource(Source):
    """Meshtastic over anything that carries its byte stream."""

    family = "mesh"
    network = "meshtastic"

    def __init__(self, name, store, link, spec=None):
        super().__init__(name, store, link, spec)
        self.ingest = Ingest(store, name)
        self.framer = mt.Framer()
        self.last_hb = 0

    def on_connect(self):
        self.framer = mt.Framer()
        self.write(mt.want_config(random.getrandbits(30)))
        self.last_hb = time.time()

    def on_bytes(self, chunk):
        for payload in self.framer.feed(chunk):
            kind, val = mt.decode_from_radio(payload)
            self.ingest.handle(kind, val)

    def on_idle(self):
        if time.time() - self.last_hb > 60:
            self.write(mt.heartbeat())
            self.last_hb = time.time()

    def send_text(self, dest, channel, body, want_ack=None):
        """Broadcast or direct message. A direct message asks for an ack and
        stays pending until a routing reply resolves it."""
        pkt_id = random.getrandbits(31)
        self.write(mt.text_message(dest, channel, body, pkt_id, want_ack))
        self.store.add_message(pkt_id, self.ingest.my_num or 0, dest, channel,
                               body, self.name_, outgoing=1)
        if dest == mt.BROADCAST:
            # Nothing will ever ack a broadcast, so do not leave it pending.
            self.store.resolve_ack(pkt_id, True, "broadcast")
        return pkt_id


class MeshBLELink(L.BLELink):
    """Meshtastic over Bluetooth hands you whole FromRadio messages with no
    stream framing. Re-adding the frame header here means the existing
    decoder works unchanged rather than needing a second code path."""

    SERVICE = "6ba1b218-15a8-461f-9fa8-5dcae273eafd"
    TORADIO = "f75c76d2-129e-4dad-a1dd-7866124401e7"
    FROMRADIO = "2c55e69e-4993-11ed-b878-0242ac120002"
    FROMNUM = "ed9da18c-a800-4f66-a670-aa7547e34453"

    def __init__(self, address):
        super().__init__(address, self.SERVICE, self.TORADIO,
                         self.FROMRADIO, self.FROMNUM, drain_on_notify=True)

    def read(self):
        return [mt.frame(p) for p in super().read() if p]

    def write(self, data):
        # Strip the stream header the protocol module added; BLE does not
        # want it.
        if len(data) > 4 and data[0] == mt.START1 and data[1] == mt.START2:
            data = data[4:]
        super().write(data)


# --- AX.25 / APRS -----------------------------------------------------------

class RFSource(Source):
    """Anything that speaks KISS: a TNC, Direwolf, or a UV-Pro bridge.

    This is the shared pipe. APRS, plain packet, BBS traffic and Winlink are
    all AX.25 with different things in the info field, so they are decoded
    once here and the panels above just filter what they want.
    """

    family = "rf"

    def __init__(self, name, store, link, callsign="", path=None, spec=None):
        super().__init__(name, store, link, spec)
        self.framer = ax25.KissFramer()
        self.callsign = (callsign or "").upper()
        self.path = path or ["WIDE1-1", "WIDE2-1"]
        self.msg_no = 1

    def on_connect(self):
        self.framer = ax25.KissFramer()

    def on_bytes(self, chunk):
        for _port, cmd, payload in self.framer.feed(chunk):
            if cmd != 0:
                continue                      # a TNC parameter, not traffic
            self._frame(payload)

    def _frame(self, payload):
        fr = ax25.decode(payload)
        if not fr:
            return
        ap = ax25.parse_aprs(fr) if fr["ui"] else None
        self.store.add_packet(self.name_, fr, ap, ax25.digest(fr, ap))
        if not ap:
            return
        if ap["kind"] == "position":
            self.store.touch_station(
                fr["src"], self.name_, symbol=ap.get("symbol"),
                lat=ap["lat"], lon=ap["lon"], course=ap.get("course"),
                speed=ap.get("speed"), comment=ap.get("comment"),
                status=ap.get("status"), path=",".join(fr["path"]))
        elif ap["kind"] in ("status", "weather", "telemetry"):
            self.store.touch_station(fr["src"], self.name_,
                                     comment=ap.get("comment"))
        elif ap["kind"] == "ack":
            self.store.ack_aprs_message(fr["src"], ap.get("text", "")[3:].strip())
        elif ap["kind"] == "message":
            self.store.add_aprs_message(fr["src"], ap.get("to", ""),
                                        ap.get("text", ""),
                                        ap.get("msg_no", ""), self.name_)
            self._maybe_ack(fr, ap)

    def _maybe_ack(self, fr, ap):
        """Acknowledge a message addressed to us. Only to us: acking traffic
        for other stations is how you become the station everyone complains
        about."""
        if not self.callsign or not ap.get("msg_no"):
            return
        if ap.get("to", "").upper() != self.callsign:
            return
        self.send_aprs_message(fr["src"], "ack%s" % ap["msg_no"], numbered=False)

    def send_frame(self, frame_bytes, summary=""):
        self.write(ax25.kiss_wrap(frame_bytes))
        fr = ax25.decode(frame_bytes) or {}
        ap = ax25.parse_aprs(fr) if fr else None
        self.store.add_packet(self.name_, fr, ap,
                              summary or ax25.digest(fr, ap), outgoing=1)

    def send_aprs_message(self, to_call, text, numbered=True):
        self._require_callsign()
        num = None
        if numbered:
            num = "%d" % self.msg_no
            self.msg_no = (self.msg_no % 999) + 1
        frame = ax25.aprs_message(self.callsign, "APZALT", self.path,
                                  to_call, text, num)
        self.send_frame(frame)
        if numbered:
            self.store.add_aprs_message(self.callsign, to_call.upper(), text,
                                        num, self.name_, outgoing=1)
        return num

    def send_beacon(self, lat, lon, symbol="/-", comment=""):
        self._require_callsign()
        self.send_frame(ax25.aprs_position(self.callsign, "APZALT", self.path,
                                           lat, lon, symbol, comment))

    def _require_callsign(self):
        if not self.callsign:
            raise ValueError(
                "This port has no callsign. Transmitting on amateur "
                "frequencies without one is not legal, so Artair will not do "
                "it. Add call=YOURCALL to the port, for example "
                "--source kiss:/dev/ttyUSB1,call=N0CALL-9")


# --- demo -------------------------------------------------------------------

# The demo lives in the Texas hill country around Enchanted Rock: real
# terrain, so relay siting on the topo layer makes sense, and nobody's house.
DEMO_NODES = [
    (0xA1B20001, "!a1b20001", "Base Camp", "BASE", 31, 30.4930, -98.7850, 450),
    (0xA1B20002, "!a1b20002", "Ridge Relay", "RDGE", 9, 30.5180, -98.8160, 560),
    (0xA1B20003, "!a1b20003", "North Site", "NRTH", 4, 30.5690, -98.8300, 480),
    (0xA1B20004, "!a1b20004", "Truck 1", "TRK1", 71, 30.5030, -98.7980, 455),
    (0xA1B20005, "!a1b20005", "Water Tank", "TANK", 31, 30.4800, -98.7560, 470),
]
DEMO_DIRECT = {1, 3, 4}
DEMO_EDGES = [(0, 1), (1, 2), (0, 3), (1, 3), (0, 4)]
DEMO_CHATTER = [
    "north site up on solar, 14.1v",
    "roger, holding on ch2",
    "ridge relay battery down to 41 percent",
    "moving to the tank, back in 20",
    "traceroute to north looks like 2 hops now",
    "wx: gusts to 25, antenna guy line checked",
]


class DemoLink(L.Link):
    """Synthesises real protobuf frames so the decoder gets exercised too."""

    def __init__(self):
        self.queue = bytearray()
        self.t0 = time.time()
        self.tick = 0
        self.my = 0xA1B20001

    def open(self):
        self.queue = bytearray()
        self.queue += mt.frame(P.enc_bytes(3, P.enc_fixed32(1, self.my)))
        for row in DEMO_NODES:
            self.queue += mt.frame(P.enc_bytes(4, self._node_info(*row)))
        self.queue += mt.frame(P.enc_uint(7, 1))

    def _node_info(self, num, nid, ln, sn, hw, lat, lon, alt):
        user = (P.enc_bytes(1, nid) + P.enc_bytes(2, ln) + P.enc_bytes(3, sn)
                + P.enc_uint(5, hw))
        pos = (P.enc_key(1, P.FIXED32) + struct.pack("<i", int(lat * 1e7))
               + P.enc_key(2, P.FIXED32) + struct.pack("<i", int(lon * 1e7))
               + P.enc_uint(3, alt) + P.enc_fixed32(4, int(time.time())))
        return (P.enc_uint(1, num) + P.enc_bytes(2, user) + P.enc_bytes(3, pos)
                + P.enc_key(4, P.FIXED32) + struct.pack("<f", 6.0)
                + P.enc_fixed32(5, int(time.time())))

    def _packet(self, src, port, payload, snr, rssi, hop_start=3, hop_limit=3,
                to=mt.BROADCAST):
        data = P.enc_uint(1, port) + P.enc_bytes(2, payload)
        pkt = (P.enc_fixed32(1, src) + P.enc_fixed32(2, to)
               + P.enc_uint(3, 0) + P.enc_bytes(4, data)
               + P.enc_fixed32(6, random.getrandbits(31))
               + P.enc_fixed32(7, int(time.time()))
               + P.enc_key(8, P.FIXED32) + struct.pack("<f", snr)
               + P.enc_uint(9, hop_limit) + P.enc_uint(12, rssi & ((1 << 64) - 1))
               + P.enc_uint(15, hop_start))
        return mt.frame(P.enc_bytes(2, pkt))

    def read(self):
        if self.queue:
            out, self.queue = bytes(self.queue), bytearray()
            return out
        time.sleep(1.0)
        self.tick += 1
        out = bytearray()
        elapsed = time.time() - self.t0

        for idx, (num, _nid, _ln, _sn, _hw, lat, lon, alt) in enumerate(DEMO_NODES):
            if idx == 0 or self.tick % (5 + idx):
                continue
            direct = idx in DEMO_DIRECT
            fading = idx == 1 and elapsed > 240
            if fading and random.random() < 0.7:
                continue
            snr = round(random.uniform(3, 11) - (7 if fading else 0), 2)
            rssi = int(random.uniform(-92, -58) - (18 if fading else 0))
            hops = 0 if direct else 1
            metrics = (P.enc_uint(1, max(5, int(96 - elapsed / 30) - idx * 7))
                       + P.enc_key(2, P.FIXED32) + struct.pack("<f", 3.9 - idx * 0.1)
                       + P.enc_key(3, P.FIXED32) + struct.pack("<f", random.uniform(2, 14))
                       + P.enc_key(4, P.FIXED32) + struct.pack("<f", random.uniform(0.4, 4)))
            tel = P.enc_fixed32(1, int(time.time())) + P.enc_bytes(2, metrics)
            out += self._packet(num, mt.PORT_TELEMETRY, tel, snr, rssi,
                                hop_start=3, hop_limit=3 - hops)
            if idx == 3:
                lat += 0.0009 * (self.tick % 40)
                lon += 0.0011 * (self.tick % 40)
                pos = (P.enc_key(1, P.FIXED32) + struct.pack("<i", int(lat * 1e7))
                       + P.enc_key(2, P.FIXED32) + struct.pack("<i", int(lon * 1e7))
                       + P.enc_uint(3, alt) + P.enc_fixed32(4, int(time.time())))
                out += self._packet(num, mt.PORT_POSITION, pos, snr, rssi,
                                    hop_start=3, hop_limit=3 - hops)

        if self.tick % 17 == 3:
            idx = random.randrange(1, len(DEMO_NODES))
            hops = 0 if idx in DEMO_DIRECT else 1
            out += self._packet(DEMO_NODES[idx][0], mt.PORT_TEXT,
                                random.choice(DEMO_CHATTER).encode(),
                                round(random.uniform(2, 9), 2), -74,
                                hop_start=3, hop_limit=3 - hops)

        if self.tick % 23 == 5:
            for a, b in DEMO_EDGES:
                if a == 0:
                    continue
                na, nb = DEMO_NODES[a][0], DEMO_NODES[b][0]
                nbrs = P.enc_bytes(4, P.enc_uint(1, nb) + P.enc_key(2, P.FIXED32)
                                   + struct.pack("<f", random.uniform(1, 9)))
                out += self._packet(na, mt.PORT_NEIGHBORINFO,
                                    P.enc_uint(1, na) + nbrs, 6.0, -70,
                                    hop_start=3,
                                    hop_limit=3 - (0 if a in DEMO_DIRECT else 1))
        return bytes(out)

    def write(self, data):
        pass

    def describe(self):
        return "demo"


class DemoSource(MeshSource):
    def __init__(self, name, store):
        super().__init__(name, store, DemoLink(), "demo")

    def on_connect(self):
        self.framer = mt.Framer()
        self.last_hb = time.time()

    def send_text(self, dest, channel, body, want_ack=None):
        pkt_id = random.getrandbits(31)
        self.store.add_message(pkt_id, self.ingest.my_num or 0, dest, channel,
                               body, self.name_, outgoing=1)
        if dest == mt.BROADCAST:
            self.store.resolve_ack(pkt_id, True, "broadcast")
        else:
            # Let the ack lifecycle be visible without hardware attached.
            threading.Timer(1.6, lambda: self.store.resolve_ack(
                pkt_id, True, "", 1)).start()
        return pkt_id


class DemoRFSource(RFSource):
    """A handful of APRS stations, so the RF panels have something in them
    before you have a radio plugged in."""

    CALLS = [
        ("K0ABCD-9", 30.4500, -98.7200, "/>", "mobile, heading north"),
        ("W0DIGI-1", 30.5600, -98.6900, "/#", "digipeater, 50w"),
        ("N0HIKE-7", 30.5400, -98.8700, "/[", "ht on the summit trail"),
        ("K0WTHR", 30.4700, -98.9100, "/_", "wx station, 71F"),
    ]

    def __init__(self, name, store, callsign=""):
        # No default callsign on purpose: --callsign must reach this port the
        # same way it reaches a real one, or the demo tests a path the field
        # never takes.
        super().__init__(name, store, DemoRFLink(), callsign, spec="demo-rf")


class DemoRFLink(L.Link):
    def __init__(self):
        self.tick = 0

    def open(self):
        self.tick = 0

    def read(self):
        time.sleep(2.0)
        self.tick += 1
        out = bytearray()
        for i, (call, lat, lon, sym, note) in enumerate(DemoRFSource.CALLS):
            if (self.tick + i) % 4:
                continue
            jitter = 0.004 * ((self.tick % 7) - 3)
            body = "!%02d%05.2fN%s%03d%05.2fW%s%s" % (
                int(lat), (lat - int(lat) + jitter) * 60, sym[0],
                int(abs(lon)), (abs(lon) - int(abs(lon))) * 60, sym[1], note)
            out += ax25.kiss_wrap(ax25.encode_ui(call, "APRS",
                                                 ["WIDE1-1", "WIDE2-1"], body))
        if self.tick % 9 == 4:
            out += ax25.kiss_wrap(ax25.encode_ui(
                "K0ABCD-9", "APRS", ["WIDE1-1"],
                ":N0CALL   :net starts at 1900 on the 146.94 machine{7"))
        return bytes(out)

    def write(self, data):
        pass

    def describe(self):
        return "demo-rf"


# --- spec parsing and registration ------------------------------------------

def _opts(rest):
    """'/dev/ttyUSB0@9600,call=K0ABCD-1,path=WIDE1-1|WIDE2-1' -> (head, opts)."""
    parts = (rest or "").split(",")
    out = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        out[k.strip().lower()] = v.strip()
    return parts[0], out


def _host_port(rest, default_port):
    host, _, port = rest.partition(":")
    return host, int(port or default_port)


def _dev_baud(rest, default_baud):
    if "@" in rest:
        dev, _, baud = rest.rpartition("@")
        return dev, int(baud or default_baud)
    return rest, default_baud


def _rf(link, rest, name, store, spec):
    _head, opt = _opts(rest)
    path = [h for h in opt.get("path", "WIDE1-1|WIDE2-1").split("|") if h]
    return RFSource(name, store, link, callsign=opt.get("call", ""),
                    path=path, spec=spec)


ports.register("demo", lambda rest, name, store: DemoSource(name, store),
               "a synthetic mesh, no hardware needed")

ports.register("demo-rf",
               lambda rest, name, store: DemoRFSource(name, store, rest),
               "synthetic APRS traffic, no radio needed")

ports.register(
    "serial",
    lambda rest, name, store: MeshSource(
        name, store, L.SerialLink(*_dev_baud(_opts(rest)[0], 115200))),
    "a Meshtastic node on a serial port", bare_path=True)

ports.register(
    "tcp",
    lambda rest, name, store: MeshSource(
        name, store, L.TCPLink(*_host_port(_opts(rest)[0], 4403))),
    "a Meshtastic node over wifi: tcp:host[:port]")

ports.register(
    "ble",
    lambda rest, name, store: MeshSource(
        name, store, MeshBLELink(_opts(rest)[0].strip())),
    "a Meshtastic node over Bluetooth: ble:ADDRESS")

ports.register(
    "kiss",
    lambda rest, name, store: _rf(
        L.SerialLink(*_dev_baud(_opts(rest)[0], 9600)), rest, name, store,
        "kiss:" + rest),
    "a KISS TNC on serial: kiss:DEV[@baud][,call=CALL]")

ports.register(
    "kiss-tcp",
    lambda rest, name, store: _rf(
        L.TCPLink(*_host_port(_opts(rest)[0], 8001)), rest, name, store,
        "kiss-tcp:" + rest),
    "a KISS TNC over TCP such as Direwolf: kiss-tcp:HOST[:PORT][,call=CALL]")


# USB serial chips that LoRa boards actually use: Silicon Labs CP210x, WCH
# CH340/CH9102, Espressif's own USB, Adafruit/Seeed nRF52 (0x239A, 0x2886).
RADIO_VIDS = (0x10C4, 0x1A86, 0x303A, 0x239A, 0x2886)


class AutoUSBLink(L.SerialLink):
    """Whatever USB port the node turns up on today. Windows hands out a new
    COM number when a board moves to another socket; this does not care.
    Bluetooth serial ports are skipped, they are never a LoRa node."""

    def __init__(self, baud=115200, skip=()):
        super().__init__("", baud)
        self.skip = set(skip)

    def open(self):
        found = [p for p in autodetect_serial()
                 if p["vid"] in RADIO_VIDS and p["device"] not in self.skip]
        if not found:
            raise IOError("No Meshtastic node on USB yet. Plug it in; Artair "
                          "keeps looking.")
        self.port = found[0]["device"]
        super().open()

    def describe(self):
        return "usb:%s" % (self.port or "auto")


ports.register(
    "usb",
    lambda rest, name, store: MeshSource(
        name, store, AutoUSBLink(skip=[x for x in _opts(rest)[1].get(
            "skip", "").split("|") if x]), "usb"),
    "a Meshtastic node on whichever USB port it shows up on: usb")


def build(spec, name, store):
    """Kept for callers that predate the registry."""
    return ports.build(spec, name, store)


def autodetect_serial():
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    good = []
    for p in list_ports.comports():
        desc = "%s %s" % (p.description or "", p.manufacturer or "")
        good.append({"device": p.device, "description": desc.strip(),
                     "vid": p.vid, "pid": p.pid})
    return good
