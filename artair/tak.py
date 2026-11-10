"""TAK: ATAK, WinTAK and iTAK, through Cursor on Target.

This is a bridge, not another map. Artair already knows where every node on
every radio is; this puts those nodes on the phones running ATAK, and puts
the phones in Artair. Nothing new appears in Artair's own screen except one
more network in Chat and a new pin shape.

    --source tak                          LAN multicast, no setup at all
    --source tak,iface=192.168.137.1      pick the network card to use
    --source tak,server=10.0.0.5:8087     a TAK Server, plain TCP
    --source tak,relay=meshtastic         bridge All Chat to that channel
    --source tak,share=meshcore|js8       only send these networks out
    --source tak,friendly=MAG|N0NETC      names that show as friendly

Out: every node with a position and heard in the last two hours goes out
as a dot every 30 seconds. Its remarks carry the network, when it was last
heard and the chance a message from Artair gets to it. Dots go stale in
ATAK five minutes after Artair stops sending them, so a dead laptop never
leaves a confident-looking map behind.

Friend or unknown: a node is only drawn friendly (blue) if its name
starts with one of the friendly= names, or it is this laptop. Everything
else is unknown (yellow). Most public mesh nodes are not your people.

In: ATAK users heard on the network show up in Artair as their own
network. All Chat Rooms is that network's channel.

Chat relay: with relay=NETWORK, All Chat and that network's channel are
mirrored both ways, rate limited and trimmed so the mesh is not flooded.
A line in All Chat that starts with @NAME goes as a direct message to the
node of that name instead. Raw CoT never goes over a radio.

The Meshtastic ATAK plugin already puts Meshtastic nodes on phones that
run it. If yours do, leave Meshtastic out of share= or you get two dots
per node.

Windows will ask about the firewall the first time. Allow it on private
networks. Some Wi-Fi access points drop multicast between clients; a
laptop hotspot usually passes it, and server= is the fallback.
"""

import random
import select
import socket
import struct
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from xml.sax.saxutils import escape, quoteattr

from . import links as L
from . import ports
from . import reach
from . import sources

NETWORK = "tak"
TAG = 4 << 32
BROADCAST = 0xFFFFFFFF
SA_GROUP = ("239.2.3.1", 6969)
CHAT_GROUP = ("224.10.10.1", 17012)
ALL_CHAT = "All Chat Rooms"
UID_PREFIX = "ARTAIR-"
MAX_EVENT = 64 * 1024
MAX_PEERS = 500            # a noisy LAN must not fill the database
NET_NAME = {"meshtastic": "Meshtastic", "meshcore": "MeshCore",
            "reticulum": "Reticulum", "js8": "JS8", "aprs": "APRS"}


def num_for(uid):
    return TAG | (zlib.crc32(uid.encode()) & 0xFFFFFFFF)


def cot_time(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


def _ago(sec):
    sec = max(0, int(sec))
    if sec < 90:
        return "%ds" % sec
    if sec < 5400:
        return "%dm" % round(sec / 60)
    return "%dh" % round(sec / 3600)


# --- building CoT -----------------------------------------------------------

def sa(uid, callsign, lat, lon, kind="a-u-G", remarks="", stale=300,
       now=None, hae=None, team=None, battery=None, endpoint=None):
    """One position report. kind is the CoT type: a-f-G-U-C friendly ground
    unit, a-u-G unknown ground."""
    now = now or time.time()
    detail = ["<contact callsign=%s%s/>" % (
        quoteattr(callsign), " endpoint=%s" % quoteattr(endpoint) if endpoint else "")]
    if team:
        detail.append('<__group name=%s role="Team Member"/>' % quoteattr(team))
    if battery is not None:
        detail.append('<status battery="%d"/>' % max(0, min(100, int(battery))))
    if remarks:
        detail.append("<remarks>%s</remarks>" % escape(remarks))
    detail.append('<_artair v="1"/>')
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<event version="2.0" uid=%s type=%s how="m-g" time="%s" start="%s" stale="%s">'
            '<point lat="%.6f" lon="%.6f" hae="%s" ce="9999999" le="9999999"/>'
            '<detail>%s</detail></event>' % (
                quoteattr(uid), quoteattr(kind), cot_time(now), cot_time(now),
                cot_time(now + stale), lat, lon,
                "%.1f" % hae if hae is not None else "9999999", "".join(detail))
            ).encode()


def chat(sender_uid, sender_call, text, to_uid=None, to_call=None,
         lat=0.0, lon=0.0, now=None, msg_id=None):
    """A GeoChat line. No to_uid means All Chat Rooms."""
    now = now or time.time()
    msg_id = msg_id or "%032x" % random.getrandbits(128)
    room = to_call if to_uid else ALL_CHAT
    room_id = to_uid if to_uid else ALL_CHAT
    marti = ('<marti><dest callsign=%s/></marti>' % quoteattr(to_call)
             if to_uid and to_call else "")
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<event version="2.0" uid=%s type="b-t-f" how="h-g-i-g-o" time="%s" start="%s" stale="%s">'
            '<point lat="%.6f" lon="%.6f" hae="9999999" ce="9999999" le="9999999"/>'
            '<detail>'
            '<__chat parent="RootContactGroup" groupOwner="false" messageId=%s chatroom=%s id=%s senderCallsign=%s>'
            '<chatgrp uid0=%s uid1=%s id=%s/></__chat>'
            '<link uid=%s type="a-f-G-U-C" relation="p-p"/>'
            '<remarks source=%s to=%s time="%s">%s</remarks>%s<_artair v="1"/>'
            '</detail></event>' % (
                quoteattr("GeoChat.%s.%s.%s" % (sender_uid, room_id, msg_id)),
                cot_time(now), cot_time(now), cot_time(now + 86400),
                lat, lon,
                quoteattr(msg_id), quoteattr(room), quoteattr(room_id),
                quoteattr(sender_call),
                quoteattr(sender_uid), quoteattr(room_id), quoteattr(room_id),
                quoteattr(sender_uid),
                quoteattr("BAO.F.ATAK." + sender_uid), quoteattr(room_id),
                cot_time(now), escape(text), marti)).encode()


# --- reading CoT ------------------------------------------------------------

def parse(xml):
    """One <event> to a flat dict, or None. Anything with a DTD is refused
    outright: that is how entity expansion attacks start, and real CoT never
    has one."""
    if len(xml) > MAX_EVENT or b"<!" in xml:
        return None
    try:
        ev = ET.fromstring(xml)
    except ET.ParseError:
        return None
    if ev.tag != "event":
        return None
    out = {"uid": ev.get("uid") or "", "type": ev.get("type") or ""}
    pt = ev.find("point")
    if pt is not None:
        try:
            lat, lon = float(pt.get("lat")), float(pt.get("lon"))
            if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
                out["lat"], out["lon"] = lat, lon
            hae = float(pt.get("hae", "9999999"))
            if abs(hae) < 9000:
                out["alt"] = hae
        except (TypeError, ValueError):
            pass
    d = ev.find("detail")
    if d is not None:
        _detail(d, out)
    return out


def _detail(d, out):
    """Fill out from a <detail> element. Shared by XML and protobuf, whose
    xmlDetail holds whatever has no protobuf field of its own (chat,
    remarks)."""
    out["ours"] = out.get("ours") or d.find("_artair") is not None
    c = d.find("contact")
    if c is not None:
        out["callsign"] = c.get("callsign") or ""
    g = d.find("__group")
    if g is not None:
        out["team"] = g.get("name") or ""
    st = d.find("status")
    if st is not None and st.get("battery"):
        try:
            out["battery"] = int(float(st.get("battery")))
        except ValueError:
            pass
    tv = d.find("takv")
    if tv is not None:
        out["device"] = " ".join(x for x in (tv.get("platform"), tv.get("device")) if x)
    ch = d.find("__chat")
    if ch is not None:
        out["chat"] = {
            "room": ch.get("chatroom") or "", "room_id": ch.get("id") or "",
            "sender": ch.get("senderCallsign") or "",
            "msg_id": ch.get("messageId") or ""}
        grp = ch.find("chatgrp")
        if grp is not None:
            out["chat"]["sender_uid"] = grp.get("uid0") or ""
    r = d.find("remarks")
    if r is not None:
        out["remarks"] = (r.text or "").strip()


# --- TAK Protocol version 1 -------------------------------------------------
# Newer ATAK can send mesh traffic as protobuf: 0xbf 0x01 0xbf, then a
# TakMessage. Only the handful of fields Artair uses are read, by hand, so
# there is no protobuf dependency. Field numbers are from takmessage.proto,
# cotevent.proto and detail.proto in the TAK Protocol definition.

MESH_HEADER = b"\xbf\x01\xbf"


def _varint(b, i):
    n = shift = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("bad varint")
        c = b[i]
        i += 1
        n |= (c & 0x7F) << shift
        if not c & 0x80:
            return n, i
        shift += 7


def _fields(b):
    """{field number: [value, ...]}: ints for varints, bytes otherwise."""
    out, i = {}, 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 1:
            v, i = b[i:i + 8], i + 8
        elif wire == 2:
            ln, i = _varint(b, i)
            v, i = b[i:i + ln], i + ln
        elif wire == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError("unsupported wire type %d" % wire)
        if i > len(b):
            raise ValueError("truncated")
        out.setdefault(num, []).append(v)
    return out


def _s(f, n):
    v = f.get(n)
    return v[0].decode("utf-8", "replace") if v and isinstance(v[0], bytes) else ""


def _d(f, n):
    v = f.get(n)
    return struct.unpack("<d", v[0])[0] if v and len(v[0]) == 8 else None


def parse_proto(data):
    """A TAK Protocol mesh message to the same dict parse() gives, or None."""
    if not data.startswith(MESH_HEADER) or len(data) > MAX_EVENT:
        return None
    try:
        msg = _fields(data[3:])
        ev = _fields(msg[2][0]) if msg.get(2) else None
        if ev is None:
            return None
        out = {"uid": _s(ev, 5), "type": _s(ev, 1)}
        lat, lon, hae = _d(ev, 10), _d(ev, 11), _d(ev, 12)
        if lat is not None and lon is not None and -90 <= lat <= 90 \
                and -180 <= lon <= 180 and (lat or lon):
            out["lat"], out["lon"] = lat, lon
        if hae is not None and abs(hae) < 9000:
            out["alt"] = hae
        if not ev.get(15):
            return out
        det = _fields(ev[15][0])
        xml = _s(det, 1)
        if xml and b"<!" not in xml.encode():
            try:
                _detail(ET.fromstring("<detail>" + xml + "</detail>"), out)
            except ET.ParseError:
                pass
        if det.get(2):
            out["callsign"] = _s(_fields(det[2][0]), 2)
        if det.get(3):
            out["team"] = _s(_fields(det[3][0]), 1)
        if det.get(5):
            bat = _fields(det[5][0]).get(1)
            if bat:
                out["battery"] = int(bat[0])
        if det.get(6):
            tv = _fields(det[6][0])
            out["device"] = " ".join(x for x in (_s(tv, 2), _s(tv, 1)) if x)
        return out
    except (ValueError, IndexError, struct.error):
        return None


def split_events(buf):
    """Pull whole events off a stream. Returns (events, leftover)."""
    events = []
    while True:
        end = buf.find(b"</event>")
        if end < 0:
            break
        end += len(b"</event>")
        start = buf.find(b"<event", 0, end)
        if start >= 0:
            # keep an XML declaration in front of it if there is one
            decl = buf.rfind(b"<?xml", 0, start)
            events.append(buf[decl if decl >= 0 else start:end].strip())
        buf = buf[end:]
    if len(buf) > MAX_EVENT:
        buf = b""
    return events, buf


# --- transport --------------------------------------------------------------

class MulticastLink(L.Link):
    """The two groups ATAK uses on a LAN with no server: positions on
    239.2.3.1:6969, chat on 224.10.10.1:17012."""

    packetized = True

    def __init__(self, iface="", ttl=1):
        self.iface = iface or "0.0.0.0"
        self.ttl = int(ttl)
        self.rx, self.tx = [], None

    def _listener(self, group, port):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", port))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                     struct.pack("4s4s", socket.inet_aton(group),
                                 socket.inet_aton(self.iface)))
        s.setblocking(False)
        return s

    def open(self):
        self.close()
        self.rx = [self._listener(*SA_GROUP), self._listener(*CHAT_GROUP)]
        t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        t.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, self.ttl)
        t.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        if self.iface != "0.0.0.0":
            t.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                         socket.inet_aton(self.iface))
        self.tx = t

    def read(self):
        if not self.rx:
            raise IOError("multicast not open")
        ready, _, _ = select.select(self.rx, [], [], 0.5)
        out = []
        for s in ready:
            try:
                while True:
                    data, _ = s.recvfrom(MAX_EVENT)
                    out.append(data)
            except (BlockingIOError, InterruptedError):
                pass
            except OSError as exc:
                if getattr(exc, "winerror", None) != 10035:   # would block
                    raise
        return out

    def write(self, data):
        if self.tx:
            group = CHAT_GROUP if b'type="b-t-f"' in data[:400] else SA_GROUP
            self.tx.sendto(data, group)

    def close(self):
        for s in self.rx + ([self.tx] if self.tx else []):
            try:
                s.close()
            except OSError:
                pass
        self.rx, self.tx = [], None

    def describe(self):
        return "multicast" + ("" if self.iface == "0.0.0.0" else "@" + self.iface)


# --- the source -------------------------------------------------------------

class TAKSource(sources.Source):
    family = "mesh"
    network = NETWORK

    def __init__(self, name, store, link, spec, callsign="ARTAIR",
                 share=None, friendly=(), relay="", interval=30,
                 max_age=7200, lat=None, lon=None):
        super().__init__(name, store, link, spec)
        self.callsign = callsign
        self.uid = UID_PREFIX + callsign.upper().replace(" ", "-")
        self.ingest = _Me()
        self.ingest.my_num = num_for(self.uid)
        self.share = set(share) if share else None       # None: everything
        self.friendly = [f.lower() for f in friendly if f]
        self.relay = relay.lower()
        self.interval = max(10, int(interval))
        self.max_age = int(max_age)
        self.fixed = (lat, lon) if lat is not None and lon is not None else None
        self.app = None
        self.buf = b""
        self.last_sa = 0
        self.last_poll = 0
        self.relay_after = None            # rowid_ of the last relayed message
        self.relayed = set()               # packet ids we put on the mesh
        self.outbox = []                   # TAK -> mesh, rate limited
        self.last_out = 0
        self.peers = set()
        self.shared = 0
        self.lock = threading.Lock()
        self.here = self.fixed or (0.0, 0.0)

    def _say(self, text, **kw):
        """A GeoChat line from Artair, placed where the laptop is."""
        kw.setdefault("sender_call", self.callsign)
        self.write(chat(self.uid, kw.pop("sender_call"), text,
                        lat=self.here[0], lon=self.here[1], **kw))

    def attach(self, app):
        """The server hands itself over once everything is up, so the
        bridge can see every node and every other port."""
        self.app = app

    # --- protocol hooks ------------------------------------------------------

    def on_connect(self):
        self.buf = b""
        self.store.touch_node(self.ingest.my_num, self.name_, network=NETWORK,
                              node_id="tak:" + self.uid, long_name=self.callsign,
                              short_name=self.callsign[:4], hw="Artair")
        self.store.event("connected", "%s on TAK as %s (%s)"
                         % (self.name_, self.callsign, self.link.describe()))
        self.last_sa = 0

    def on_bytes(self, chunk):
        if chunk.startswith(MESH_HEADER):          # one protobuf datagram
            ev = parse_proto(chunk)
            if ev:
                self.handle(ev)
            return
        self.buf += chunk
        events, self.buf = split_events(self.buf)
        for raw in events:
            ev = parse(raw)
            if ev:
                self.handle(ev)

    def on_idle(self):
        now = time.time()
        if now - self.last_sa >= self.interval:
            self.last_sa = now
            try:
                self.publish(now)
            except Exception as exc:          # never let a bad row stop SA
                self.store.event("tak", "%s: could not send positions: %s"
                                 % (self.name_, exc))
        if self.relay and now - self.last_poll >= 2:
            self.last_poll = now
            self.mesh_to_tak()
        self.drain_outbox(now)

    # --- inbound -------------------------------------------------------------

    def handle(self, ev):
        uid = ev.get("uid", "")
        if ev.get("ours") or uid.startswith(UID_PREFIX) or not uid:
            return                                   # our own, echoed back
        kind = ev.get("type", "")
        if kind == "b-t-f" and ev.get("chat"):
            return self._chat(ev)
        if kind.startswith("a-") and "lat" in ev and ev.get("callsign"):
            self._peer(ev)

    def _peer(self, ev):
        uid = ev["uid"]
        if uid not in self.peers:
            if len(self.peers) >= MAX_PEERS:
                return
            self.peers.add(uid)
        cs = ev["callsign"]
        cols = dict(network=NETWORK, node_id="tak:" + uid, long_name=cs,
                    short_name=cs[:4].upper(), hops_away=0,
                    hw=ev.get("device") or "TAK client", lat=ev["lat"], lon=ev["lon"])
        if ev.get("alt") is not None:
            cols["alt"] = int(ev["alt"])
        if ev.get("battery") is not None:
            cols["battery"] = ev["battery"]
        self.store.touch_node(num_for(uid), self.name_, **cols)

    def _chat(self, ev):
        c = ev["chat"]
        text = ev.get("remarks", "")
        sender_uid = c.get("sender_uid") or ""
        if not sender_uid and ev["uid"].startswith("GeoChat."):
            sender_uid = ev["uid"].split(".")[1]
        if not text or not sender_uid or sender_uid.startswith(UID_PREFIX):
            return
        sender = c.get("sender") or sender_uid
        src = num_for(sender_uid)
        if sender_uid not in self.peers and len(self.peers) < MAX_PEERS:
            self.peers.add(sender_uid)
            self.store.touch_node(src, self.name_, network=NETWORK,
                                  node_id="tak:" + sender_uid, long_name=sender,
                                  short_name=sender[:4].upper(), hw="TAK client")
        pkt = zlib.crc32((c.get("msg_id") or text).encode()) & 0x7FFFFFFF
        if c.get("room_id") == self.uid or c.get("room") == self.callsign:
            self.store.add_message(pkt, src, self.ingest.my_num, 0, text,
                                   self.name_, network=NETWORK, sender=sender)
            return
        if c.get("room") != ALL_CHAT and c.get("room_id") != ALL_CHAT:
            return                               # someone else's group chat
        fresh = self.store.add_message(pkt, src, BROADCAST, 0, text, self.name_,
                                       network=NETWORK, sender=sender)
        if fresh and self.relay:
            self.queue_relay(sender, text)

    # --- outbound: positions --------------------------------------------------

    def _kind(self, name, mine=False):
        n = (name or "").lower()
        if mine or any(n.startswith(f) for f in self.friendly):
            return "a-f-G-U-C"
        return "a-u-G"

    def publish(self, now):
        if self.app is None:
            return
        nodes = self.store.nodes()
        roots, floors = self.app.reach_inputs()
        try:
            odds, _ = reach.estimate(self.store, nodes, self.store.links(),
                                     roots, floors, now)
        except Exception:
            odds = {}
        mine = set(self.app.local_nodes())
        sent = 0
        me = self.fixed
        for n in nodes:
            if n["num"] in mine and n.get("lat") is not None and not me:
                me = (n["lat"], n["lon"])
        if me:
            self.here = me
            self.write(sa(self.uid, self.callsign, me[0], me[1], "a-f-G-U-C",
                          "Artair hub", stale=self.interval * 4, now=now,
                          team="Cyan"))
        for n in nodes:
            net = n.get("network") or "meshtastic"
            if net == NETWORK or n["num"] in mine or n.get("lat") is None:
                continue
            if self.share is not None and net not in self.share:
                continue
            age = now - (n.get("last_heard") or 0)
            if age > self.max_age:
                continue
            name = n.get("long_name") or n.get("short_name") or n.get("node_id") or "?"
            r = odds.get(n["num"]) or {}
            bits = ["%s, heard %s ago" % (NET_NAME.get(net, net), _ago(age))]
            if r.get("p") is not None:
                bits.append("%d%% chance a message from Artair gets there (%s)"
                            % (round(r["p"] * 100), r.get("bucket")))
            if n.get("battery") is not None and n["battery"] <= 100:
                bits.append("battery %d%%" % n["battery"])
            if net == "js8":
                bits.append("position is a grid square, approximate")
            self.write(sa("%s%s-%s" % (UID_PREFIX, net, n.get("node_id") or n["num"]),
                          name, n["lat"], n["lon"], self._kind(name),
                          ". ".join(bits) + ".", stale=300, now=now,
                          hae=n.get("alt")))
            sent += 1
        if self.share is None or "aprs" in self.share:
            for s in self.store.stations():
                if s.get("lat") is None:
                    continue
                age = now - (s.get("last_heard") or 0)
                if age > self.max_age:
                    continue
                note = "APRS, heard %s ago" % _ago(age)
                if s.get("comment"):
                    note += ". " + s["comment"][:120]
                self.write(sa(UID_PREFIX + "aprs-" + s["call"], s["call"],
                              s["lat"], s["lon"], self._kind(s["call"]), note,
                              stale=300, now=now, hae=s.get("alt")))
                sent += 1
        self.shared = sent

    # --- chat relay -------------------------------------------------------------

    def _relay_source(self):
        if self.app is None:
            return None
        return next((s for s in self.app.mesh_sources()
                     if getattr(s, "network", "meshtastic") == self.relay
                     and s is not self and hasattr(s, "send_text")), None)

    def queue_relay(self, sender, text):
        with self.lock:
            if len(self.outbox) >= 10:
                self.outbox.pop(0)
                self.store.event("tak", "%s: chat relay backed up, dropped the "
                                        "oldest line" % self.name_)
            self.outbox.append((sender, text))

    def drain_outbox(self, now):
        # One line every 8 seconds at most: a busy TAK chat must not eat
        # the mesh's airtime.
        if not self.outbox or now - self.last_out < 8:
            return
        target = self._relay_source()
        if target is None or target.status != "up":
            return
        with self.lock:
            sender, text = self.outbox.pop(0)
        self.last_out = now
        dest = BROADCAST
        if text.startswith("@"):
            name, _, rest = text[1:].partition(" ")
            num = self._find(name)
            if num and rest.strip():
                dest, text = num, rest.strip()
        line = ("%s: %s" % (sender, text))[:200]
        try:
            pkt = target.send_text(dest, 0, line)
            if pkt:
                self.relayed.add(pkt)
        except Exception as exc:
            self.store.event("tak", "%s: could not relay to %s: %s"
                             % (self.name_, target.name_, exc))
            if dest != BROADCAST:
                self._say("Could not reach %s: %s" % (text[:30], exc))

    def _find(self, name):
        name = name.strip().lower()
        if not name:
            return 0
        for n in self.store.nodes():
            if (n.get("network") or "meshtastic") != self.relay:
                continue
            if name in ((n.get("long_name") or "").lower().replace(" ", ""),
                        (n.get("short_name") or "").lower()):
                return n["num"]
        return 0

    def mesh_to_tak(self):
        """Channel messages on the relay network go to All Chat."""
        with self.store.lock:
            if self.relay_after is None:
                row = self.store.db.execute(
                    "SELECT MAX(rowid_) FROM messages").fetchone()
                self.relay_after = row[0] or 0
                return
            rows = [dict(r) for r in self.store.db.execute(
                "SELECT * FROM messages WHERE rowid_>? AND network=? AND dst=?"
                " ORDER BY rowid_ LIMIT 20",
                (self.relay_after, self.relay, BROADCAST))]
        for m in rows:
            self.relay_after = m["rowid_"]
            if m.get("pkt_id") in self.relayed:
                continue                          # one we put there
            who = m.get("sender")
            if not who:
                node = self.store.node(m["src"]) or {}
                who = node.get("long_name") or node.get("short_name") or "mesh"
            if m.get("outgoing"):
                who = self.callsign
            self._say(m["body"] or "", sender_call="%s via %s"
                      % (who, NET_NAME.get(self.relay, self.relay)))

    # --- sending from Artair's Chat --------------------------------------------

    def send_text(self, dest, channel, body, want_ack=None):
        pkt = random.getrandbits(31)
        if dest == BROADCAST:
            self._say(body)
        else:
            node = self.store.node(dest) or {}
            uid = (node.get("node_id") or "").replace("tak:", "", 1)
            if not uid:
                raise ValueError("Artair does not know that TAK user's ID.")
            self._say(body, to_uid=uid, to_call=node.get("long_name") or uid)
        self.store.add_message(pkt, self.ingest.my_num, dest, 0, body,
                               self.name_, outgoing=1, network=NETWORK,
                               sender=self.callsign)
        self.store.mark_sent(pkt, "sent to TAK; GeoChat has no delivery "
                                  "receipt here")
        if dest == BROADCAST and self.relay:
            self.queue_relay(self.callsign, body)
        return pkt

    def info(self):
        out = super().info()
        out["network"] = NETWORK
        out["channel"] = ALL_CHAT
        out["can_broadcast"] = True
        out["callsign"] = self.callsign
        out["shared"] = self.shared
        out["relay"] = self.relay
        return out


class _Me:
    my_num = 0


# --- demo -------------------------------------------------------------------

DEMO_TEAM = [("ANDROID-demo-1", "HAWK", 30.5090, -98.8010),
             ("ANDROID-demo-2", "BEAR", 30.4890, -98.8250)]


class DemoLink(L.Link):
    """Two phones walking around, chatting now and then."""

    packetized = True

    def __init__(self):
        self.tick = 0

    def open(self):
        self.tick = 0

    def read(self):
        time.sleep(1.0)
        self.tick += 1
        out = []
        if self.tick % 5 == 1:
            for i, (uid, cs, lat, lon) in enumerate(DEMO_TEAM):
                drift = 0.0006 * ((self.tick // 5) % 10)
                out.append(sa(uid, cs, lat + drift * (1 if i else -1), lon + drift,
                              "a-f-G-U-C", stale=120, team="Cyan",
                              battery=80 - i * 23).replace(b'<_artair v="1"/>', b""))
        if self.tick % 23 == 12:
            out.append(chat("ANDROID-demo-1", "HAWK", "At the north gate, all quiet")
                       .replace(b'<_artair v="1"/>', b""))
        return out

    def write(self, data):
        pass

    def describe(self):
        return "demo-tak"


def _build(rest, name, store, demo=False):
    head, opt = sources._opts(rest)
    # share and friendly take several values. Options are split on commas,
    # so those are written with | between them: share=meshcore|js8
    multi = lambda v: [x.strip() for x in (v or "").split("|") if x.strip()]
    kw = dict(callsign=opt.get("call") or opt.get("callsign") or "ARTAIR",
              share=[x.lower() for x in multi(opt["share"])] if opt.get("share") else None,
              friendly=multi(opt.get("friendly")),
              relay=opt.get("relay", ""),
              interval=int(opt.get("interval") or 30),
              max_age=int(float(opt.get("age") or 2) * 3600),
              lat=float(opt["lat"]) if opt.get("lat") else None,
              lon=float(opt["lon"]) if opt.get("lon") else None)
    if demo:
        return TAKSource(name, store, DemoLink(), "demo-tak", **kw)
    server = opt.get("server") or head
    if server:
        host, _, port = server.partition(":")
        link = L.TCPLink(host, int(port or 8087))
    else:
        link = MulticastLink(opt.get("iface", ""), opt.get("ttl") or 1)
    spec = "tak" + (rest if rest.startswith(",") else (":" + rest if rest else ""))
    return TAKSource(name, store, link, spec, **kw)


def register():
    ports.register("tak", _build,
                   "ATAK, WinTAK and iTAK over Cursor on Target: tak[,server=HOST:8087]"
                   "[,iface=IP][,relay=NETWORK][,share=A|B][,friendly=NAME|NAME]"
                   "[,call=ARTAIR]")
    ports.register("demo-tak", lambda rest, name, store: _build(rest, name, store, True),
                   "two synthetic ATAK phones, no network needed")
