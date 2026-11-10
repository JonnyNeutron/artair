"""MeshCore, through a node running the companion radio firmware.

MeshCore and Meshtastic both run LoRa, but they are separate networks with
separate identities and they do not hear each other's traffic. Artair keeps
them apart the same way it keeps APRS apart: different pins on the map,
different chat channels, no bridge.

The companion protocol is published in the MeshCore firmware source
(examples/companion_radio/MyMesh.cpp). Over USB serial and TCP every frame is

    '<' len_lo len_hi payload        laptop to radio
    '>' len_lo len_hi payload        radio to laptop

and over Bluetooth the same payloads arrive without the three byte header.

A contact is identified by a 32 byte public key. The rest of Artair keys
nodes by a number, so a MeshCore node becomes 0x1_xxxxxxxx: the first four
bytes of its key with a network tag above them. That keeps it well inside
what a browser can hold in a number and well away from any Meshtastic node
number, which never goes above 32 bits.
"""

import hashlib
import random
import struct
import threading
import time

from . import links as L
from . import ports

NETWORK = "meshcore"
TAG = 1 << 32
BROADCAST = 0xFFFFFFFF

START_TO_RADIO = 0x3C       # '<'
START_FROM_RADIO = 0x3E     # '>'
MAX_FRAME = 300             # firmware caps at 176; anything bigger is noise
MAX_TEXT = 150              # firmware MAX_TEXT_LEN is 160 bytes

# Commands, laptop to radio.
CMD_APP_START = 1
CMD_SEND_TXT_MSG = 2
CMD_SEND_CHANNEL_TXT_MSG = 3
CMD_GET_CONTACTS = 4
CMD_SET_DEVICE_TIME = 6
CMD_SEND_SELF_ADVERT = 7
CMD_SYNC_NEXT_MESSAGE = 10
CMD_GET_BATT_AND_STORAGE = 20
CMD_DEVICE_QUERY = 22
CMD_GET_CONTACT_BY_KEY = 30
CMD_GET_CHANNEL = 31

# Replies and pushes, radio to laptop.
RESP_OK = 0
RESP_ERR = 1
RESP_CONTACTS_START = 2
RESP_CONTACT = 3
RESP_END_OF_CONTACTS = 4
RESP_SELF_INFO = 5
RESP_SENT = 6
RESP_CONTACT_MSG = 7
RESP_CHANNEL_MSG = 8
RESP_CURR_TIME = 9
RESP_NO_MORE_MESSAGES = 10
RESP_BATT = 12
RESP_DEVICE_INFO = 13
RESP_CONTACT_MSG_V3 = 16
RESP_CHANNEL_MSG_V3 = 17
RESP_CHANNEL_INFO = 18
PUSH_ADVERT = 0x80
PUSH_PATH_UPDATED = 0x81
PUSH_SEND_CONFIRMED = 0x82
PUSH_MSG_WAITING = 0x83
PUSH_LOG_RX_DATA = 0x88
PUSH_NEW_ADVERT = 0x8A

ERRORS = {1: "unsupported command", 2: "not found", 3: "table full",
          4: "busy", 5: "storage error", 6: "illegal argument"}

TYPES = {0: "unknown", 1: "companion", 2: "repeater", 3: "room server",
         4: "sensor"}

PAYLOAD_TYPES = {0: "request", 1: "response", 2: "text", 3: "ack",
                 4: "advert", 5: "group text", 6: "group data",
                 7: "anon request", 8: "path", 9: "trace", 10: "multipart",
                 11: "control", 15: "raw"}

TXT_PLAIN = 0
TXT_SIGNED = 2
OUT_PATH_UNKNOWN = 0xFF


def num_for(key):
    """Node number for a public key, or for the 6 byte prefix messages use."""
    return TAG | int.from_bytes(bytes(key[:4]), "big")


def node_id(key):
    return "mc:" + bytes(key[:6]).hex()


def hop_count(path_len):
    """Newer firmware packs the hash size into the top two bits."""
    if path_len is None or path_len == OUT_PATH_UNKNOWN:
        return None
    return path_len & 63


# --- framing ----------------------------------------------------------------

def frame(payload):
    return bytes([START_TO_RADIO]) + struct.pack("<H", len(payload)) + payload


class Framer:
    """Pulls '>' frames out of a byte stream. Anything between frames, such
    as boot text on the USB port, is skipped rather than trusted."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, chunk):
        self.buf += chunk
        out = []
        while True:
            start = self.buf.find(bytes([START_FROM_RADIO]))
            if start < 0:
                self.buf.clear()
                return out
            if start:
                del self.buf[:start]
            if len(self.buf) < 3:
                return out
            n = self.buf[1] | (self.buf[2] << 8)
            if n == 0 or n > MAX_FRAME:
                del self.buf[:1]           # a stray '>', look further on
                continue
            if len(self.buf) < 3 + n:
                return out
            out.append(bytes(self.buf[3:3 + n]))
            del self.buf[:3 + n]


# --- commands ---------------------------------------------------------------

def u32(v):
    return struct.pack("<I", int(v) & 0xFFFFFFFF)


def device_query(version=3):
    return bytes([CMD_DEVICE_QUERY, version])


def app_start(name="artair"):
    # byte 1 is the protocol version, bytes 2 to 7 are reserved
    return bytes([CMD_APP_START, 3]) + b"      " + name.encode()[:20]


def set_time(t=None):
    return bytes([CMD_SET_DEVICE_TIME]) + u32(t or time.time())


def get_contacts(since=0):
    return bytes([CMD_GET_CONTACTS]) + (u32(since) if since else b"")


def get_contact(key):
    return bytes([CMD_GET_CONTACT_BY_KEY]) + bytes(key)


def sync_next():
    return bytes([CMD_SYNC_NEXT_MESSAGE])


def get_battery():
    return bytes([CMD_GET_BATT_AND_STORAGE])


def get_channel(idx):
    return bytes([CMD_GET_CHANNEL, idx])


def send_text(prefix, text, ts=None, attempt=0):
    return (bytes([CMD_SEND_TXT_MSG, TXT_PLAIN, attempt]) + u32(ts or time.time())
            + bytes(prefix[:6]) + text.encode())


def send_channel_text(idx, text, ts=None):
    return (bytes([CMD_SEND_CHANNEL_TXT_MSG, TXT_PLAIN, idx])
            + u32(ts or time.time()) + text.encode())


# --- replies ----------------------------------------------------------------

def _cstr(b):
    return bytes(b).split(b"\0", 1)[0].decode("utf-8", "replace")


def _i32(b, at):
    return struct.unpack_from("<i", b, at)[0]


def _u32(b, at):
    return struct.unpack_from("<I", b, at)[0]


def _latlon(b, at):
    lat, lon = _i32(b, at) / 1e6, _i32(b, at + 4) / 1e6
    if lat == 0 and lon == 0:
        return None, None              # zero means "not shared"
    return lat, lon


def decode_contact(b):
    key = b[1:33]
    lat, lon = (None, None)
    if len(b) >= 144:
        lat, lon = _latlon(b, 136)
    return {
        "key": key, "type": b[33], "flags": b[34], "out_path_len": b[35],
        "name": _cstr(b[100:132]),
        "last_advert": _u32(b, 132) if len(b) >= 136 else 0,
        "lat": lat, "lon": lon,
        "lastmod": _u32(b, 144) if len(b) >= 148 else 0,
    }


def decode(b):
    """One frame from the radio -> (kind, dict). Unknown codes come back as
    ('other', ...) rather than raising: newer firmware adds codes and an
    older Artair should keep working through them."""
    if not b:
        return "other", {}
    code = b[0]
    if code == RESP_OK:
        return "ok", {}
    if code == RESP_ERR:
        err = b[1] if len(b) > 1 else 0
        return "err", {"code": err, "reason": ERRORS.get(err, "error %d" % err)}
    if code == RESP_DEVICE_INFO:
        return "device_info", {
            "fw": b[1],
            "maker": _cstr(b[20:60]) if len(b) >= 60 else "",
            "version": _cstr(b[60:80]) if len(b) >= 80 else "",
        }
    if code == RESP_SELF_INFO:
        lat, lon = _latlon(b, 36)
        return "self_info", {
            "type": b[1], "tx_power": b[2], "key": b[4:36],
            "lat": lat, "lon": lon,
            "freq_mhz": _u32(b, 48) / 1000.0 if len(b) >= 52 else None,
            "bw_khz": _u32(b, 52) / 1000.0 if len(b) >= 56 else None,
            "sf": b[56] if len(b) > 56 else None,
            "cr": b[57] if len(b) > 57 else None,
            "name": b[58:].decode("utf-8", "replace") if len(b) > 58 else "",
        }
    if code in (RESP_CONTACT, PUSH_NEW_ADVERT):
        return ("contact" if code == RESP_CONTACT else "new_contact",
                decode_contact(b))
    if code == RESP_CONTACTS_START:
        return "contacts_start", {"count": _u32(b, 1) if len(b) >= 5 else 0}
    if code == RESP_END_OF_CONTACTS:
        return "contacts_end", {"lastmod": _u32(b, 1) if len(b) >= 5 else 0}
    if code == RESP_SENT:
        return "sent", {"flood": bool(b[1]), "ack": _u32(b, 2),
                        "timeout_ms": _u32(b, 6) if len(b) >= 10 else 0}
    if code == PUSH_SEND_CONFIRMED:
        return "confirmed", {"ack": _u32(b, 1),
                             "trip_ms": _u32(b, 5) if len(b) >= 9 else 0}
    if code in (RESP_CONTACT_MSG, RESP_CONTACT_MSG_V3):
        i, snr = 1, None
        if code == RESP_CONTACT_MSG_V3:
            snr = struct.unpack_from("<b", b, 1)[0] / 4.0
            i = 4
        prefix = b[i:i + 6]
        path_len, txt_type = b[i + 6], b[i + 7]
        ts = _u32(b, i + 8)
        j = i + 12 + (4 if txt_type == TXT_SIGNED else 0)
        return "dm", {"prefix": prefix, "path_len": path_len,
                      "txt_type": txt_type, "ts": ts, "snr": snr,
                      "text": b[j:].decode("utf-8", "replace")}
    if code in (RESP_CHANNEL_MSG, RESP_CHANNEL_MSG_V3):
        i, snr = 1, None
        if code == RESP_CHANNEL_MSG_V3:
            snr = struct.unpack_from("<b", b, 1)[0] / 4.0
            i = 4
        text = b[i + 7:].decode("utf-8", "replace")
        sender, sep, body = text.partition(": ")
        if not sep:
            sender, body = "", text
        return "channel_msg", {"channel": b[i], "path_len": b[i + 1],
                               "txt_type": b[i + 2], "ts": _u32(b, i + 3),
                               "snr": snr, "sender": sender, "text": body}
    if code == RESP_NO_MORE_MESSAGES:
        return "no_more", {}
    if code == PUSH_MSG_WAITING:
        return "msg_waiting", {}
    if code in (PUSH_ADVERT, PUSH_PATH_UPDATED):
        return ("advert" if code == PUSH_ADVERT else "path_updated",
                {"key": b[1:33]})
    if code == RESP_BATT:
        return "battery", {"mv": struct.unpack_from("<H", b, 1)[0]}
    if code == RESP_CHANNEL_INFO:
        return "channel_info", {"idx": b[1], "name": _cstr(b[2:34])}
    if code == RESP_CURR_TIME:
        return "time", {"t": _u32(b, 1)}
    if code == PUSH_LOG_RX_DATA:
        return "rx_log", {"snr": struct.unpack_from("<b", b, 1)[0] / 4.0,
                          "rssi": struct.unpack_from("<b", b, 2)[0],
                          "raw": bytes(b[3:])}
    return "other", {"code": code}


def decode_packet(raw):
    """A raw over-the-air packet from PUSH_LOG_RX_DATA. Only the plain
    header is readable: everything past it is encrypted unless it is an
    advert, which carries the sender's public key in the clear."""
    if len(raw) < 2:
        return None
    header = raw[0]
    route = header & 0x03
    ptype = (header >> 2) & 0x0F
    i = 1
    if route in (0, 3):                 # transport codes present
        i += 4
    if i >= len(raw):
        return None
    path_len = raw[i]
    i += 1
    size = (path_len >> 6) + 1
    count = path_len & 63
    path = [bytes(raw[i + k * size:i + (k + 1) * size]) for k in range(count)]
    i += count * size
    if i > len(raw):
        return None
    payload = bytes(raw[i:])
    return {
        "flood": route in (0, 1), "type": ptype,
        "type_name": PAYLOAD_TYPES.get(ptype, "type %d" % ptype),
        "path": path, "hash_size": size,
        "advert_key": payload[:32] if ptype == 4 and len(payload) >= 32 else None,
    }


# --- the port ---------------------------------------------------------------

def _make_source_class():
    from . import sources

    class Source(sources.Source):
        family = "mesh"
        network = NETWORK

        def __init__(self, name, store, link, spec=None, channel=0):
            super().__init__(name, store, link, spec)
            self.framer = Framer()
            self.my_key = b""
            self.my_name = ""
            self.ingest = _Me()
            self.contacts = {}          # 6 byte prefix -> contact dict
            self.pending = []           # placeholder ids waiting for RESP_SENT
            self.since = 0
            self.channel = channel
            self.channels = {}
            self.last_poll = 0
            self.last_batt = 0
            self.syncing = False
            self.radio = {}
            self.lock = threading.Lock()

        # --- protocol hooks --------------------------------------------------

        def on_connect(self):
            self.framer = Framer()
            self.pending = []
            self.syncing = False
            self.cmd(device_query())
            self.cmd(app_start())
            self.cmd(set_time())
            self.cmd(get_contacts())
            self.cmd(get_channel(self.channel))
            self.cmd(get_battery())
            self.last_poll = self.last_batt = time.time()

        def on_bytes(self, chunk):
            frames = [chunk] if self.link.packetized else self.framer.feed(chunk)
            for f in frames:
                kind, val = decode(f)
                self.handle(kind, val)

        def on_idle(self):
            now = time.time()
            if now - self.last_poll > 300:
                # Catch contacts that changed without a push reaching us.
                self.last_poll = now
                self.cmd(get_contacts(self.since))
                self.cmd(sync_next())
            if now - self.last_batt > 120:
                self.last_batt = now
                self.cmd(get_battery())

        def cmd(self, payload):
            with self.lock:
                self.write(payload if self.link.packetized else frame(payload))

        # --- what the radio says ---------------------------------------------

        def handle(self, kind, v):
            st = self.store
            if kind == "device_info":
                self.radio.update(firmware=v["version"], maker=v["maker"])
            elif kind == "self_info":
                self.my_key = v["key"]
                self.my_name = v["name"]
                self.ingest.my_num = num_for(self.my_key)
                self.radio.update(freq_mhz=v["freq_mhz"], bw_khz=v["bw_khz"],
                                  sf=v["sf"], cr=v["cr"])
                st.touch_node(self.ingest.my_num, self.name_, network=NETWORK,
                              node_id=node_id(self.my_key),
                              long_name=self.my_name,
                              short_name=self.my_name[:4],
                              hw="companion" + (" " + self.radio.get("maker")
                                                if self.radio.get("maker") else ""),
                              public_key=self.my_key.hex(),
                              lat=v["lat"], lon=v["lon"])
                st.event("connected", "%s MeshCore node %s"
                         % (self.name_, self.my_name))
            elif kind in ("contact", "new_contact"):
                self._contact(v)
            elif kind == "contacts_end":
                self.since = max(self.since, v["lastmod"])
                self.cmd(sync_next())
            elif kind in ("msg_waiting",):
                self.cmd(sync_next())
            elif kind == "dm":
                self._dm(v)
                self.cmd(sync_next())
            elif kind == "channel_msg":
                self._channel_msg(v)
                self.cmd(sync_next())
            elif kind in ("advert", "path_updated"):
                self.cmd(get_contact(v["key"]))
            elif kind == "sent":
                if self.pending:
                    tmp = self.pending.pop(0)
                    st.rekey_message(tmp, v["ack"])
            elif kind == "err":
                if self.pending:
                    tmp = self.pending.pop(0)
                    st.resolve_ack(tmp, False, v["reason"])
            elif kind == "confirmed":
                st.resolve_ack(v["ack"], True, "")
            elif kind == "battery":
                if self.ingest.my_num and v["mv"]:
                    st.touch_node(self.ingest.my_num, self.name_,
                                  voltage=round(v["mv"] / 1000.0, 2),
                                  battery=_li_ion_percent(v["mv"]))
            elif kind == "channel_info":
                self.channels[v["idx"]] = v["name"] or "channel %d" % v["idx"]
            elif kind == "rx_log":
                self._rx_log(v)

        def _contact(self, c):
            key = c["key"]
            self.contacts[bytes(key[:6])] = c
            num = num_for(key)
            cols = dict(network=NETWORK, node_id=node_id(key),
                        long_name=c["name"] or node_id(key),
                        short_name=(c["name"] or "MC")[:4],
                        hw=TYPES.get(c["type"], "unknown"),
                        role=c["type"], public_key=bytes(key).hex(),
                        hops_away=hop_count(c["out_path_len"]),
                        lat=c["lat"], lon=c["lon"])
            if c["last_advert"]:
                cols["pos_time"] = c["last_advert"]
            # A contact list holds nodes not heard for days. Its lastmod is
            # the radio's own clock at the last advert, which is the honest
            # answer to "when was this heard", not the moment we asked.
            heard = min(c.get("lastmod") or c["last_advert"] or 0, time.time())
            self.store.touch_node(num, self.name_, heard_at=int(heard) or None,
                                  **cols)
            if c.get("lastmod"):
                self.since = max(self.since, c["lastmod"])

        def _dm(self, m):
            if m["txt_type"] not in (TXT_PLAIN, TXT_SIGNED):
                return                  # CLI traffic to a repeater, not chat
            src = num_for(m["prefix"])
            hops = hop_count(m["path_len"])
            pkt = _msg_id(m["prefix"], m["ts"], m["text"])
            c = self.contacts.get(bytes(m["prefix"]))
            self.store.add_message(pkt, src, self.ingest.my_num, 0, m["text"],
                                   self.name_, network=NETWORK,
                                   sender=c["name"] if c else None)
            cols = {"snr": m["snr"]}
            if hops is not None:
                cols["hops_away"] = hops
            self.store.touch_node(src, self.name_, network=NETWORK, **cols)
            if hops == 0 and self.ingest.my_num:
                self.store.observe_link(self.ingest.my_num, src, m["snr"])

        def _channel_msg(self, m):
            src = 0
            for pfx, c in self.contacts.items():
                if c["name"] and c["name"] == m["sender"]:
                    src = num_for(pfx)
                    break
            pkt = _msg_id(m["sender"].encode(), m["ts"], m["text"])
            self.store.add_message(pkt, src, BROADCAST, m["channel"], m["text"],
                                   self.name_, network=NETWORK,
                                   sender=m["sender"] or "unknown")

        def _rx_log(self, v):
            """Raw packets are mostly encrypted, but the path is not. The last
            hash in a flooded path is the node we heard it from, which is how
            repeaters show up as links even though they never chat."""
            p = decode_packet(v["raw"])
            if not p or not self.ingest.my_num:
                return
            me = self.ingest.my_num
            chain = [self._resolve(h) for h in p["path"]] if p["flood"] else []
            origin = num_for(p["advert_key"]) if p["advert_key"] else None
            if p["flood"]:
                if not chain and origin:
                    self.store.observe_link(me, origin, v["snr"], v["rssi"])
                elif chain and chain[-1]:
                    self.store.observe_link(me, chain[-1], v["snr"], v["rssi"])
                full = ([origin] if origin else []) + chain
                for a, b in zip(full, full[1:]):
                    if a and b:
                        self.store.observe_link(a, b, kind="path")
            names = [self._label(n) for n in chain]
            summary = "MeshCore %s%s%s, snr %.1f, rssi %d" % (
                p["type_name"],
                " from " + self._label(origin) if origin else "",
                " via " + " > ".join(names) if names else
                (" direct" if p["flood"] else " routed"),
                v["snr"], v["rssi"])
            self.store.add_packet(self.name_, {"src": self._label(origin) if origin
                                               else "", "frame_type": "meshcore"},
                                  {"kind": "meshcore"}, summary)

        def _resolve(self, h):
            """A path hash is the first byte or bytes of a key. Only trust it
            when exactly one known contact matches."""
            hits = [pfx for pfx in self.contacts if pfx[:len(h)] == h]
            if len(self.my_key) and self.my_key[:len(h)] == h:
                return self.ingest.my_num
            return num_for(hits[0]) if len(hits) == 1 else None

        def _label(self, num):
            if not num:
                return "?"
            for pfx, c in self.contacts.items():
                if num_for(pfx) == num:
                    return c["name"] or node_id(pfx)
            return "%08x" % (num & 0xFFFFFFFF)

        # --- sending ---------------------------------------------------------

        def send_text(self, dest, channel, body, want_ack=None):
            data = body.encode()
            if dest == BROADCAST:
                limit = MAX_TEXT - len(self.my_name.encode()) - 2
                if len(data) > limit:
                    raise ValueError("MeshCore channel messages are limited to "
                                     "%d bytes with your name on them." % limit)
                pkt = random.getrandbits(31)
                self.cmd(send_channel_text(self.channel, body))
                self.store.add_message(pkt, self.ingest.my_num, BROADCAST,
                                       self.channel, body, self.name_,
                                       outgoing=1, network=NETWORK,
                                       sender=self.my_name)
                self.store.resolve_ack(pkt, True, "broadcast")
                return pkt
            if len(data) > MAX_TEXT:
                raise ValueError("MeshCore messages are limited to %d bytes."
                                 % MAX_TEXT)
            c = next((c for p, c in self.contacts.items()
                      if num_for(p) == dest), None)
            if c is None:
                raise ValueError("That node is not in this radio's contacts. "
                                 "It has to advertise before you can message "
                                 "it.")
            # The ack code only comes back in the reply, so hold a placeholder
            # id until it does. Replies arrive in the order commands were sent.
            tmp = random.getrandbits(31)
            self.store.add_message(tmp, self.ingest.my_num, dest, 0, body,
                                   self.name_, outgoing=1, network=NETWORK,
                                   sender=self.my_name)
            with self.lock:
                self.pending.append(tmp)
            self.cmd(send_text(c["key"][:6], body))
            return tmp

        def info(self):
            out = super().info()
            out["network"] = NETWORK
            out["channel"] = self.channels.get(self.channel, "Public"
                                               if self.channel == 0 else
                                               "channel %d" % self.channel)
            out["can_broadcast"] = True
            out["radio"] = self.radio
            return out

    return Source


class _Me:
    """Stands in for Ingest, which the server asks for the local node."""
    my_num = 0


def _msg_id(a, ts, text):
    h = hashlib.sha1(bytes(a) + u32(ts) + text.encode("utf-8", "replace"))
    return int.from_bytes(h.digest()[:4], "big") & 0x7FFFFFFF


def _li_ion_percent(mv):
    """Rough single cell state of charge. Close enough to tell you to swap a
    battery, which is all it is for."""
    pts = [(4200, 100), (4000, 85), (3850, 65), (3750, 45), (3650, 25),
           (3500, 10), (3300, 0)]
    if mv >= pts[0][0]:
        return 100
    for (v1, p1), (v2, p2) in zip(pts, pts[1:]):
        if v2 <= mv <= v1:
            return int(p2 + (p1 - p2) * (mv - v2) / (v1 - v2))
    return 0


# --- Bluetooth --------------------------------------------------------------

class BLELink(L.BLELink):
    """MeshCore over Bluetooth is the Nordic UART service: write commands to
    one characteristic, get notified with replies on the other. No header."""

    SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
    RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"     # we write here
    TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"     # it notifies here

    def __init__(self, address):
        super().__init__(address, self.SERVICE, self.RX, None, self.TX,
                         drain_on_notify=False)


# --- demo -------------------------------------------------------------------

DEMO = [
    # name, type, lat, lon, path_len
    ("Hilltop RPT", 2, 30.5262, -98.8132, 0),
    ("Valley RPT", 2, 30.4700, -98.7450, 1),
    ("Rover", 1, 30.4652, -98.7310, 2),
    ("Camp", 1, 30.5011, -98.8420, 1),
]


class DemoLink(L.Link):
    """Speaks the real companion protocol back at the decoder, so the demo
    exercises the same code a radio does."""

    packetized = False

    def __init__(self):
        self.out = bytearray()
        self.tick = 0
        self.key = hashlib.sha256(b"artair-demo-self").digest()
        self.keys = [hashlib.sha256(n[0].encode()).digest() for n in DEMO]

    def _f(self, payload):
        self.out += bytes([START_FROM_RADIO]) + struct.pack("<H", len(payload)) + payload

    def _contact_frame(self, code, i):
        name, typ, lat, lon, plen = DEMO[i]
        return (bytes([code]) + self.keys[i] + bytes([typ, 0, plen])
                + bytes(64) + name.encode().ljust(32, b"\0")
                + u32(time.time()) + struct.pack("<ii", int(lat * 1e6), int(lon * 1e6))
                + u32(time.time()))

    def open(self):
        self.out = bytearray()
        self.tick = 0

    def write(self, data):
        payload = data[3:]
        if not payload:
            return
        c = payload[0]
        if c == CMD_DEVICE_QUERY:
            self._f(bytes([RESP_DEVICE_INFO, 8, 50, 8]) + bytes(4)
                    + b"demo".ljust(12, b"\0") + b"Demo Board".ljust(40, b"\0")
                    + b"v1.9.0".ljust(20, b"\0"))
        elif c == CMD_APP_START:
            self._f(bytes([RESP_SELF_INFO, 1, 22, 22]) + self.key
                    + struct.pack("<ii", int(30.4985 * 1e6), int(-98.7700 * 1e6))
                    + bytes(4) + u32(910525) + u32(62500) + bytes([7, 5])
                    + b"Artair Demo")
        elif c == CMD_GET_CONTACTS:
            self._f(bytes([RESP_CONTACTS_START]) + u32(len(DEMO)))
            for i in range(len(DEMO)):
                self._f(self._contact_frame(RESP_CONTACT, i))
            self._f(bytes([RESP_END_OF_CONTACTS]) + u32(time.time()))
        elif c == CMD_GET_CONTACT_BY_KEY:
            for i, k in enumerate(self.keys):
                if k == payload[1:33]:
                    self._f(self._contact_frame(RESP_CONTACT, i))
        elif c == CMD_GET_CHANNEL:
            self._f(bytes([RESP_CHANNEL_INFO, payload[1]])
                    + b"Public".ljust(32, b"\0") + bytes(16))
        elif c == CMD_GET_BATT_AND_STORAGE:
            self._f(bytes([RESP_BATT]) + struct.pack("<H", 3950) + u32(10) + u32(400))
        elif c == CMD_SEND_TXT_MSG:
            ack = random.getrandbits(32)
            self._f(bytes([RESP_SENT, 0]) + u32(ack) + u32(4000))
            threading.Timer(2.0, lambda: self._f(
                bytes([PUSH_SEND_CONFIRMED]) + u32(ack) + u32(1800))).start()
        elif c in (CMD_SEND_CHANNEL_TXT_MSG, CMD_SET_DEVICE_TIME):
            self._f(bytes([RESP_OK]))
        elif c == CMD_SYNC_NEXT_MESSAGE:
            self._f(bytes([RESP_NO_MORE_MESSAGES]))

    def read(self):
        if not self.out:
            time.sleep(1.0)
            self.tick += 1
            if self.tick % 7 == 2:
                # A repeater advert heard straight off the air, then one
                # relayed through it, so the link view has a real chain.
                i = self.tick % 2
                self._rx(self.keys[i], [], snr=8.5 - i * 4)
                self._rx(self.keys[2], [self.keys[1][:1], self.keys[0][:1]],
                         snr=6.0)
            if self.tick % 19 == 9:
                txt = random.choice(["camp has power back", "rover at the gate",
                                     "anyone copy on public?"])
                sender = random.choice(["Rover", "Camp"])
                self._f(bytes([RESP_CHANNEL_MSG_V3, 24, 0, 0, 0, 1, 0])
                        + u32(time.time()) + ("%s: %s" % (sender, txt)).encode())
        out, self.out = bytes(self.out), bytearray()
        return out

    def _rx(self, key, path, snr):
        header = (4 << 2) | 1                         # advert, flood
        raw = bytes([header, len(path)]) + b"".join(path) + key + u32(time.time())
        self._f(bytes([PUSH_LOG_RX_DATA, int(snr * 4) & 0xFF, (-80) & 0xFF]) + raw)

    def describe(self):
        return "demo-meshcore"


# --- registration -----------------------------------------------------------

def _build(link, rest, name, store, spec):
    from .sources import _opts
    _head, opt = _opts(rest)
    return _make_source_class()(name, store, link, spec,
                                channel=int(opt.get("channel", 0) or 0))


def register():
    from .sources import _dev_baud, _host_port, _opts
    ports.register(
        "meshcore",
        lambda rest, name, store: _build(
            L.SerialLink(*_dev_baud(_opts(rest)[0], 115200)), rest, name,
            store, "meshcore:" + rest),
        "a MeshCore companion node on USB: meshcore:DEV[,channel=N]")
    ports.register(
        "meshcore-tcp",
        lambda rest, name, store: _build(
            L.TCPLink(*_host_port(_opts(rest)[0], 5000)), rest, name, store,
            "meshcore-tcp:" + rest),
        "a MeshCore companion node over wifi: meshcore-tcp:HOST[:PORT]")
    ports.register(
        "meshcore-ble",
        lambda rest, name, store: _build(
            BLELink(_opts(rest)[0].strip()), rest, name, store,
            "meshcore-ble:" + rest),
        "a MeshCore companion node over Bluetooth: meshcore-ble:ADDRESS")
    ports.register(
        "demo-meshcore",
        lambda rest, name, store: _build(DemoLink(), "", name, store,
                                         "demo-meshcore"),
        "a synthetic MeshCore mesh, no hardware needed")
