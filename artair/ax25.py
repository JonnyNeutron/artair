"""AX.25, KISS and APRS, with no dependencies and no assumptions about radio.

Everything above the transport is the same for a UV-Pro over Bluetooth, a
Direwolf TNC over TCP, and a Kenwood over a serial cable. They all hand you
KISS frames containing AX.25, so the decoding lives here once and every
transport reuses it.
"""

import struct
import time

# --- KISS -------------------------------------------------------------------

FEND = 0xC0
FESC = 0xDB
TFEND = 0xDC
TFESC = 0xDD


def kiss_wrap(payload, port=0, cmd=0):
    """One AX.25 frame, escaped and delimited, ready for the wire."""
    out = bytearray([FEND, ((port & 0x0F) << 4) | (cmd & 0x0F)])
    for b in payload:
        if b == FEND:
            out += bytes([FESC, TFEND])
        elif b == FESC:
            out += bytes([FESC, TFESC])
        else:
            out.append(b)
    out.append(FEND)
    return bytes(out)


class KissFramer:
    """Feed it bytes, get back (port, command, payload) tuples.

    Deliberately forgiving: a TNC that powers up mid-frame, or a serial line
    that drops bytes, produces garbage between FENDs rather than a wedged
    parser. Anything that does not unescape cleanly is dropped and the next
    FEND starts over.
    """

    MAX = 2048

    def __init__(self):
        self.buf = bytearray()

    def feed(self, chunk):
        self.buf.extend(chunk)
        out = []
        while True:
            start = self.buf.find(FEND)
            if start < 0:
                del self.buf[:]
                return out
            end = self.buf.find(FEND, start + 1)
            if end < 0:
                del self.buf[:start]
                if len(self.buf) > self.MAX:
                    del self.buf[:]
                return out
            raw = bytes(self.buf[start + 1:end])
            del self.buf[:end]          # leave the trailing FEND as next start
            if len(raw) < 2:
                continue                # empty frame, a common keepalive
            hdr = raw[0]
            body = _unescape(raw[1:])
            if body is not None:
                out.append((hdr >> 4, hdr & 0x0F, body))


def _unescape(raw):
    out = bytearray()
    i = 0
    while i < len(raw):
        b = raw[i]
        if b == FESC:
            i += 1
            if i >= len(raw):
                return None
            nxt = raw[i]
            if nxt == TFEND:
                out.append(FEND)
            elif nxt == TFESC:
                out.append(FESC)
            else:
                return None
        else:
            out.append(b)
        i += 1
    return bytes(out)


# --- AX.25 addresses --------------------------------------------------------

def _dec_addr(raw):
    """Seven bytes to (callsign, ssid, has_been_repeated, last)."""
    call = "".join(chr(b >> 1) for b in raw[:6]).rstrip()
    ssid = (raw[6] >> 1) & 0x0F
    return call, ssid, bool(raw[6] & 0x80), bool(raw[6] & 0x01)


def _enc_addr(call, ssid, last=False, cbit=False):
    call = (call.upper() + "      ")[:6]
    out = bytearray(ord(c) << 1 for c in call)
    b = 0x60 | ((ssid & 0x0F) << 1)
    if last:
        b |= 0x01
    if cbit:
        b |= 0x80
    out.append(b)
    return bytes(out)


def fmt_call(call, ssid):
    return "%s-%d" % (call, ssid) if ssid else call


def parse_call(text):
    text = (text or "").strip().upper()
    call, _, ssid = text.partition("-")
    try:
        return call, int(ssid) if ssid else 0
    except ValueError:
        return call, 0


def decode(frame):
    """An AX.25 frame to a dict. Returns None if it is not one.

    Only UI frames carry APRS, but connected-mode frames are decoded far
    enough to be logged, because seeing a BBS handshake happen is often the
    only way to work out why it is not happening.
    """
    if len(frame) < 15:
        return None
    addrs = []
    i = 0
    while i + 7 <= len(frame):
        call, ssid, rpt, last = _dec_addr(frame[i:i + 7])
        addrs.append((call, ssid, rpt))
        i += 7
        if last:
            break
        if len(addrs) > 10:
            return None
    if len(addrs) < 2 or i >= len(frame):
        return None

    ctrl = frame[i]
    i += 1
    ui = (ctrl & 0xEF) == 0x03
    pid = None
    if ui and i < len(frame):
        pid = frame[i]
        i += 1

    dst, src = addrs[0], addrs[1]
    return {
        "dst": fmt_call(dst[0], dst[1]),
        "src": fmt_call(src[0], src[1]),
        "dst_raw": dst[0],
        "path": [fmt_call(a, s) + ("*" if r else "") for a, s, r in addrs[2:]],
        "control": ctrl,
        "pid": pid,
        "ui": ui,
        "info": frame[i:] if ui else b"",
        "frame_type": _frame_type(ctrl),
    }


def _frame_type(ctrl):
    if (ctrl & 0x01) == 0:
        return "I"
    if (ctrl & 0x03) == 0x01:
        return {0x00: "RR", 0x04: "RNR", 0x08: "REJ", 0x0C: "SREJ"}.get(ctrl & 0x0C, "S")
    return {0x03: "UI", 0x2F: "SABM", 0x6F: "SABME", 0x43: "DISC",
            0x0F: "DM", 0x63: "UA", 0x87: "FRMR"}.get(ctrl & 0xEF, "U")


def encode_ui(src, dst, path, info):
    """Build a UI frame. src and dst are 'CALL-SSID' strings."""
    sc, ss = parse_call(src)
    dc, ds = parse_call(dst)
    hops = [parse_call(p.rstrip("*")) for p in (path or []) if p.strip()]
    out = bytearray()
    out += _enc_addr(dc, ds, last=False, cbit=True)
    out += _enc_addr(sc, ss, last=not hops)
    for n, (c, s) in enumerate(hops):
        out += _enc_addr(c, s, last=(n == len(hops) - 1))
    out += bytes([0x03, 0xF0])
    out += info.encode() if isinstance(info, str) else info
    return bytes(out)


# --- APRS -------------------------------------------------------------------

B91 = 91


def _b91(text):
    v = 0
    for c in text:
        v = v * B91 + (ord(c) - 33)
    return v


def _dm(text, deg_len):
    """DDMM.mmH or DDDMM.mmH to signed degrees. Spaces mean ambiguity."""
    try:
        d = int(text[:deg_len])
        mins = text[deg_len:deg_len + 5].replace(" ", "0")
        v = d + float(mins) / 60.0
    except ValueError:
        return None
    hemi = text[deg_len + 5:deg_len + 6].upper()
    if hemi in ("S", "W"):
        v = -v
    elif hemi not in ("N", "E"):
        return None
    return round(v, 6)


def _uncompressed(body):
    if len(body) < 19:
        return None
    lat = _dm(body[0:8], 2)
    lon = _dm(body[9:18], 3)
    if lat is None or lon is None:
        return None
    return {"lat": lat, "lon": lon, "symbol": body[8] + body[18],
            "comment": body[19:].strip()}


def _compressed(body):
    if len(body) < 13:
        return None
    try:
        lat = 90.0 - _b91(body[1:5]) / 380926.0
        lon = -180.0 + _b91(body[5:9]) / 190463.0
    except (ValueError, IndexError):
        return None
    out = {"lat": round(lat, 6), "lon": round(lon, 6),
           "symbol": body[0] + body[9], "comment": body[13:].strip()}
    c, s = body[10], body[11]
    if c != " " and "!" <= c <= "{":
        cs = ord(c) - 33
        if cs < 90:                       # course and speed
            out["course"] = cs * 4
            out["speed"] = round((1.08 ** (ord(s) - 33) - 1) * 1.15078, 1)
    return out


MICE_MSG = {
    0b111: "off duty", 0b110: "en route", 0b101: "in service",
    0b100: "returning", 0b011: "committed", 0b010: "special",
    0b001: "priority", 0b000: "emergency",
}


def _mic_e(dst_raw, info):
    """Mic-E hides the position in the destination callsign. Most trackers
    send this, so decoding it is not optional if you want to see vehicles."""
    if len(info) < 8 or len(dst_raw) < 6:
        return None
    digits, msg_bits, north, lon_off, west = "", 0, False, False, False
    for i, c in enumerate(dst_raw[:6]):
        if "0" <= c <= "9":
            d, bit = c, 0
        elif "A" <= c <= "J":
            d, bit = chr(ord(c) - 17), 1
        elif "P" <= c <= "Y":
            d, bit = chr(ord(c) - 32), 1
        elif c in "KLZ":
            d, bit = " ", (1 if c != "L" else 0)
        else:
            return None
        digits += d
        if i < 3:
            msg_bits = (msg_bits << 1) | bit
        elif i == 3:
            north = c >= "P"
        elif i == 4:
            lon_off = c >= "P"
        elif i == 5:
            west = c >= "P"

    try:
        lat = int(digits[:2]) + float(digits[2:4] + "." + digits[4:6]) / 60.0
    except ValueError:
        return None
    if not north:
        lat = -lat

    d = info[0] - 28 + (100 if lon_off else 0)
    if 180 <= d <= 189:
        d -= 80
    elif 190 <= d <= 199:
        d -= 190
    m = info[1] - 28
    if m >= 60:
        m -= 60
    lon = d + (m + (info[2] - 28) / 100.0) / 60.0
    if west:
        lon = -lon

    speed = (info[3] - 28) * 10 + (info[4] - 28) // 10
    course = ((info[4] - 28) % 10) * 100 + (info[5] - 28)
    if speed >= 800:
        speed -= 800
    if course >= 400:
        course -= 400

    return {
        "lat": round(lat, 6), "lon": round(lon, 6),
        "symbol": chr(info[7]) + chr(info[6]),
        "speed": round(speed * 1.15078, 1), "course": course,
        "status": MICE_MSG.get(msg_bits, ""),
        "comment": info[8:].decode("ascii", "replace").strip(),
    }


def parse_aprs(fr):
    """An AX.25 UI frame dict to an APRS dict. kind is always set."""
    if not fr or not fr["ui"]:
        return None
    raw = fr["info"]
    if not raw:
        return None
    text = raw.decode("utf-8", "replace")
    t = text[0]
    out = {"kind": "other", "raw": text}

    if t in ("!", "=", "/", "@"):
        body = text[1:]
        if t in ("/", "@"):
            body = body[7:]             # skip the timestamp
        pos = (_uncompressed(body) if body[:1].isdigit() or body[:1] == " "
               else _compressed(body))
        if pos:
            out.update(pos)
            out["kind"] = "position"
    elif t in ("`", "'", "\x1c", "\x1d"):
        pos = _mic_e(fr["dst_raw"], raw[1:])
        if pos:
            out.update(pos)
            out["kind"] = "position"
    elif t == ":":
        addressee = text[1:10].strip()
        body, _, num = text[11:].partition("{")
        out.update(kind="message", to=addressee, text=body.strip(),
                   msg_no=num.strip())
        if body.strip().lower().startswith("ack"):
            out["kind"] = "ack"
    elif t == ">":
        out.update(kind="status", comment=text[1:].strip())
    elif t in (";", ")"):
        name = text[1:10].strip() if t == ";" else text[1:].split("!")[0]
        out.update(kind="object", name=name, comment=text.strip())
    elif t == "_":
        out.update(kind="weather", comment=text[1:].strip())
    elif t == "T":
        out.update(kind="telemetry", comment=text.strip())

    out.setdefault("comment", "")
    return out


def aprs_message(src, dst, path, addressee, text, msg_no=None):
    """An APRS text message. The addressee field is fixed at nine characters,
    which is why short callsigns look padded on the wire."""
    body = ":%-9s:%s" % (addressee.upper()[:9], text[:67])
    if msg_no:
        body += "{%s" % str(msg_no)[:5]
    return encode_ui(src, dst, path, body)


def aprs_position(src, dst, path, lat, lon, symbol="/-", comment=""):
    la = abs(lat)
    lo = abs(lon)
    body = "!%02d%05.2f%s%s%03d%05.2f%s%s%s" % (
        int(la), (la - int(la)) * 60, "N" if lat >= 0 else "S", symbol[0],
        int(lo), (lo - int(lo)) * 60, "E" if lon >= 0 else "W", symbol[1],
        comment[:43])
    return encode_ui(src, dst, path, body)


def digest(fr, ap):
    """One line a human can read, for the packet monitor."""
    who = fr["src"] + (">" + fr["dst"] if fr["dst"] else "")
    if fr["path"]:
        who += "," + ",".join(fr["path"])
    if not ap:
        return "%s  [%s]" % (who, fr["frame_type"])
    if ap["kind"] == "position":
        return "%s  %.4f,%.4f %s" % (who, ap["lat"], ap["lon"],
                                     ap.get("comment", ""))
    if ap["kind"] in ("message", "ack"):
        return "%s  to %s: %s" % (who, ap.get("to", ""), ap.get("text", ""))
    return "%s  %s" % (who, ap.get("comment", ap["raw"])[:60])
