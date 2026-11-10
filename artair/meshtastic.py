"""Meshtastic stream protocol: framing plus the decoding we actually use.

The device speaks the same byte stream over USB serial and over TCP 4403:
0x94 0xC3, a big-endian uint16 length, then a FromRadio protobuf.
"""

import struct
import time

from . import proto as P

START1 = 0x94
START2 = 0xC3
MAX_FRAME = 512

BROADCAST = 0xFFFFFFFF

PORT_TEXT = 1
PORT_POSITION = 3
PORT_NODEINFO = 4
PORT_ROUTING = 5
PORT_TELEMETRY = 67
PORT_TRACEROUTE = 70
PORT_NEIGHBORINFO = 71

# Routing.Error, in the plain words you would want to read in the field
# rather than the enum name. 0 is the ack: the packet arrived.
ROUTING_ERRORS = {
    0: "",
    1: "no route to that node",
    2: "a relay refused it",
    3: "timed out waiting for an ack",
    4: "no interface could carry it",
    5: "gave up after too many retransmits",
    6: "no channel matched",
    7: "message too large",
    8: "no response",
    9: "duty cycle limit reached",
    32: "bad request",
    33: "not authorized for that channel",
    34: "encryption failed",
    35: "no public key for that node",
}

HW_MODELS = {
    0: "unset", 1: "TLORA V2", 2: "TLORA V1", 4: "TBEAM", 5: "Heltec V2.0",
    9: "RAK4631", 10: "Heltec V2.1", 12: "T-Echo", 31: "Heltec V3",
    39: "T-Deck", 43: "RAK11310", 47: "Station G2", 71: "T-Deck Plus",
    9998: "Portduino", 9999: "Private",
}


def frame(payload):
    """Wrap a ToRadio protobuf for the wire."""
    return bytes([START1, START2]) + struct.pack(">H", len(payload)) + payload


def want_config(config_id):
    return frame(P.enc_uint(3, config_id))


def heartbeat():
    return frame(P.enc_bytes(7, b""))


def text_message(dest, channel, body, packet_id, want_ack=None):
    """A text packet. Direct messages ask for an ack by default; broadcasts
    do not, because every node in earshot would answer at once."""
    if want_ack is None:
        want_ack = dest != BROADCAST
    data = P.enc_uint(1, PORT_TEXT) + P.enc_bytes(2, body.encode())
    packet = (
        P.enc_fixed32(2, dest)
        + P.enc_uint(3, channel)
        + P.enc_bytes(4, data)
        + P.enc_fixed32(6, packet_id)
        + P.enc_uint(9, 3)
    )
    if want_ack:
        packet += P.enc_uint(10, 1)
    return frame(P.enc_bytes(1, packet))


class Framer:
    """Feed it bytes, get back complete FromRadio payloads."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, chunk):
        self.buf.extend(chunk)
        out = []
        while True:
            start = self.buf.find(bytes([START1, START2]))
            if start < 0:
                # keep one byte in case a header straddles the read boundary
                del self.buf[:max(0, len(self.buf) - 1)]
                return out
            if start:
                del self.buf[:start]
            if len(self.buf) < 4:
                return out
            length = struct.unpack(">H", self.buf[2:4])[0]
            if length > MAX_FRAME:
                del self.buf[:2]
                continue
            if len(self.buf) < 4 + length:
                return out
            out.append(bytes(self.buf[4:4 + length]))
            del self.buf[:4 + length]


def _position(buf):
    f = P.parse(buf)
    pos = {}
    if 1 in f and 2 in f:
        pos["lat"] = P.i32(f[1]) * 1e-7
        pos["lon"] = P.i32(f[2]) * 1e-7
    if 3 in f and not isinstance(f[3], bytes):
        # altitude is int32, so negatives arrive as a 10-byte varint
        v = f[3]
        pos["alt"] = v - (1 << 64) if v > (1 << 63) else v
    if 4 in f:
        pos["time"] = P.u32(f[4])
    if 19 in f:
        pos["sats"] = f[19]
    return pos if "lat" in pos else {}


def _user(buf):
    f = P.parse(buf)
    return {
        "id": P.text(f.get(1, b"")),
        "long_name": P.text(f.get(2, b"")),
        "short_name": P.text(f.get(3, b"")),
        "hw": HW_MODELS.get(f.get(5, 0), "hw:%s" % f.get(5, 0)),
        "role": f.get(7, 0),
    }


def _device_metrics(buf):
    f = P.parse(buf)
    m = {}
    if 1 in f:
        m["battery"] = f[1]
    if 2 in f:
        m["voltage"] = round(P.f32(f[2]), 3)
    if 3 in f:
        m["ch_util"] = round(P.f32(f[3]), 2)
    if 4 in f:
        m["air_util_tx"] = round(P.f32(f[4]), 2)
    if 5 in f:
        m["uptime"] = f[5]
    return m


def _environment_metrics(buf):
    f = P.parse(buf)
    m = {}
    for num, name in ((1, "temperature"), (2, "humidity"), (3, "pressure"),
                      (5, "ext_voltage"), (6, "current")):
        if num in f:
            m[name] = round(P.f32(f[num]), 2)
    return m


def _telemetry(buf):
    f = P.parse(buf)
    out = {}
    if 2 in f:
        out.update(_device_metrics(f[2]))
    if 3 in f:
        out.update(_environment_metrics(f[3]))
    return out


def _packed_fixed32(buf):
    return [struct.unpack("<I", buf[i:i + 4])[0] for i in range(0, len(buf) - 3, 4)]


def _traceroute(buf):
    f = P.parse(buf)
    route = _packed_fixed32(f[1]) if 1 in f else []
    back = _packed_fixed32(f[3]) if 3 in f else []
    snr = []
    if 2 in f:
        raw = f[2] if isinstance(f[2], bytes) else b""
        i = 0
        while i < len(raw):
            v, i = P._varint(raw, i)
            snr.append(P.zigzag(v) / 4.0)
    return {"route": route, "route_back": back, "snr_towards": snr}


def _neighbors(buf):
    f = P.parse(buf)
    node = P.u32(f.get(1, 0)) if not isinstance(f.get(1), bytes) else P.u32(f[1])
    raw = f.get(4, [])
    if isinstance(raw, (bytes, bytearray)):
        raw = [raw]
    out = []
    for nb in raw:
        g = P.parse(nb)
        out.append({
            "node": g.get(1, 0) if not isinstance(g.get(1), bytes) else P.u32(g[1]),
            "snr": round(P.f32(g[2]), 2) if 2 in g else None,
        })
    return {"node": node, "neighbors": out}


def _routing(buf):
    """Routing has three variants; only the error code matters to us, and
    error 0 with a request_id is what an acknowledgement actually is."""
    f = P.parse(buf)
    err = f.get(3, 0)
    if isinstance(err, bytes):
        err = 0
    return {"error": err, "reason": ROUTING_ERRORS.get(err, "error %d" % err),
            "is_ack": err == 0}


def decode_packet(buf):
    """MeshPacket -> a flat dict ready for the store."""
    f = P.parse(buf)
    pkt = {
        "from": P.u32(f[1]) if 1 in f else 0,
        "to": P.u32(f[2]) if 2 in f else 0,
        "channel": f.get(3, 0) if not isinstance(f.get(3), bytes) else 0,
        "id": P.u32(f[6]) if 6 in f else 0,
        "rx_time": P.u32(f[7]) if 7 in f else int(time.time()),
        "snr": round(P.f32(f[8]), 2) if 8 in f else None,
        "hop_limit": f.get(9, 0) if not isinstance(f.get(9), bytes) else 0,
        "rssi": None,
        "via_mqtt": bool(f.get(14, 0)),
        "hop_start": f.get(15, None) if not isinstance(f.get(15), bytes) else None,
        "encrypted": 5 in f,
        "portnum": None,
        "payload": None,
        "request_id": 0,
    }
    # rx_rssi is int32; negative values arrive as a 10-byte varint, not zigzag
    if 12 in f and not isinstance(f[12], bytes):
        raw = f[12]
        pkt["rssi"] = raw - (1 << 64) if raw > (1 << 63) else raw

    if 4 in f:
        d = P.parse(f[4])
        port = d.get(1, 0)
        port = port if not isinstance(port, bytes) else 0
        payload = d.get(2, b"")
        pkt["portnum"] = port
        # Data.request_id ties a reply back to the packet that caused it.
        if 6 in d:
            pkt["request_id"] = P.u32(d[6])
        if port == PORT_ROUTING:
            pkt["payload"] = _routing(payload)
        elif port == PORT_TEXT:
            pkt["payload"] = {"text": P.text(payload)}
        elif port == PORT_POSITION:
            pkt["payload"] = _position(payload)
        elif port == PORT_NODEINFO:
            pkt["payload"] = _user(payload)
        elif port == PORT_TELEMETRY:
            pkt["payload"] = _telemetry(payload)
        elif port == PORT_TRACEROUTE:
            pkt["payload"] = _traceroute(payload)
        elif port == PORT_NEIGHBORINFO:
            pkt["payload"] = _neighbors(payload)
        else:
            pkt["payload"] = {"bytes": len(payload)}
    return pkt


def decode_node_info(buf):
    f = P.parse(buf)
    num = f.get(1, 0)
    node = {"num": num if not isinstance(num, bytes) else P.u32(num)}
    if 2 in f:
        node["user"] = _user(f[2])
    if 3 in f:
        node["position"] = _position(f[3])
    if 4 in f:
        node["snr"] = round(P.f32(f[4]), 2)
    if 5 in f:
        node["last_heard"] = P.u32(f[5])
    if 6 in f:
        node["metrics"] = _device_metrics(f[6])
    if 9 in f and not isinstance(f[9], bytes):
        node["hops_away"] = f[9]
    return node


def decode_from_radio(buf):
    """Returns (kind, value). Kinds: packet, my_info, node_info, config_complete."""
    f = P.parse(buf)
    if 2 in f:
        return "packet", decode_packet(f[2])
    if 3 in f:
        g = P.parse(f[3])
        num = g.get(1, 0)
        return "my_info", {"num": num if not isinstance(num, bytes) else P.u32(num)}
    if 4 in f:
        return "node_info", decode_node_info(f[4])
    if 7 in f:
        return "config_complete", {}
    return "other", {}


def node_id(num):
    return "!%08x" % (num & 0xFFFFFFFF)
