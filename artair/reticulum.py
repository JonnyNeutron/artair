"""Reticulum, through LXMF: the message format Sideband, NomadNet and
MeshChat all speak.

Unlike Meshtastic and MeshCore there is no radio to plug in here. Reticulum
is a network stack that runs on the laptop and carries traffic over whatever
interfaces you have configured in ~/.reticulum/config: an RNode, a LoRa
radio, wifi, a serial link, packet radio, I2P. If rnsd, Sideband or MeshChat
is already running, Artair joins that shared instance instead of starting a
second stack, so they all see the same network.

It needs two packages Artair does not vendor:

    pip install rns lxmf

Destinations are 16 byte hashes. Artair numbers them 0x2_xxxxxxxx, the
first four bytes with a network tag above them, for the same reason it
numbers MeshCore nodes 0x1_xxxxxxxx.
"""

import os
import queue
import random
import struct
import threading
import time

from . import ports
from . import sources

NETWORK = "reticulum"
TAG = 2 << 32
HELP = ("Reticulum needs two packages Artair does not ship with. Install them "
        "with:  pip install rns lxmf")

# Sideband shares positions in an LXMF telemetry field. These are its ids.
FIELD_TELEMETRY = 0x02
SENSOR_LOCATION = 0x02

_RNS_STARTED = []          # RNS allows one Reticulum instance per process


def num_for(dest_hash):
    return TAG | int.from_bytes(bytes(dest_hash[:4]), "big")


def node_id(dest_hash):
    return "rns:" + bytes(dest_hash).hex()


class _Me:
    my_num = 0


class _NoLink:
    """The base Source wants a link. Reticulum owns its own interfaces."""
    packetized = False

    def open(self):
        pass

    def close(self):
        pass

    def write(self, data):
        pass

    def describe(self):
        return "reticulum"


class ReticulumSource(sources.Source):
    family = "mesh"
    network = NETWORK

    def __init__(self, name, store, configdir=None, display_name="Artair",
                 data_dir=None, spec="rns", announce_every=1800):
        super().__init__(name, store, _NoLink(), spec)
        self.configdir = configdir or None
        self.display_name = display_name
        self.data_dir = data_dir or os.path.join(os.getcwd(), "data")
        self.announce_every = announce_every
        self.ingest = _Me()
        self.events = queue.Queue()
        self.router = None
        self.me = None
        self.identity = None
        self.known = {}            # num -> destination hash
        self.waiting = {}          # num -> list of (pkt_id, body) awaiting a path
        self.last_announce = 0
        self.boot_error = None
        # RNS installs signal handlers, which Python only allows from the
        # main thread. Ports are built on the main thread and run on their
        # own, so the stack comes up here and everything else in run().
        try:
            self._start()
        except Exception as exc:
            self.boot_error = exc

    # The base run() loop is built around a byte link. Reticulum does its own
    # networking in its own threads, so this loop only starts the stack once
    # and then works through what the callbacks hand it.
    def run(self):
        try:
            if self.boot_error is not None:
                raise self.boot_error
            self._announce_self()
        except Exception as exc:
            self.status = "down"
            self.error = str(exc) or exc.__class__.__name__
            self.store.event("source_down", "%s: %s" % (self.name_, self.error))
            return
        self.status = "up"
        self.connected_at = time.time()
        while not self._halt.is_set():
            try:
                fn = self.events.get(timeout=1.0)
            except queue.Empty:
                fn = None
            if fn is not None:
                try:
                    fn()
                except Exception as exc:
                    self.store.event("decode_error", "%s: %r" % (self.name_, exc))
            self._tick()

    def _start(self):
        try:
            import RNS
            import LXMF
        except ImportError:
            raise IOError(HELP)
        self.RNS, self.LXMF = RNS, LXMF
        if not _RNS_STARTED:
            # loglevel 2 keeps RNS from filling the console Artair prints to
            _RNS_STARTED.append(RNS.Reticulum(configdir=self.configdir,
                                              loglevel=2))
        home = os.path.join(self.data_dir, "reticulum")
        os.makedirs(home, exist_ok=True)
        id_path = os.path.join(home, "identity")
        if os.path.isfile(id_path):
            self.identity = RNS.Identity.from_file(id_path)
        else:
            self.identity = RNS.Identity()
            self.identity.to_file(id_path)

        self.router = LXMF.LXMRouter(identity=self.identity,
                                     storagepath=os.path.join(home, "lxmf"))
        self.me = self.router.register_delivery_identity(
            self.identity, display_name=self.display_name)
        self.router.register_delivery_callback(
            lambda m: self.events.put(lambda: self._delivered(m)))

        source = self

        class Announces:
            aspect_filter = "lxmf.delivery"

            def received_announce(self, destination_hash, announced_identity,
                                  app_data):
                source.events.put(lambda: source._announce(destination_hash,
                                                           app_data))

        RNS.Transport.register_announce_handler(Announces())

        self.ingest.my_num = num_for(self.me.hash)
        self.store.touch_node(self.ingest.my_num, self.name_, network=NETWORK,
                              node_id=node_id(self.me.hash),
                              long_name=self.display_name,
                              short_name=self.display_name[:4], hw="LXMF",
                              public_key=self.me.hash.hex())
        self.store.event("connected", "%s Reticulum as %s <%s>" % (
            self.name_, self.display_name, RNS.prettyhexrep(self.me.hash)))

    def _tick(self):
        # Announce again shortly after startup: interfaces such as an RNode
        # or a TCP link are often still coming up the first time.
        early = (self.connected_at and not getattr(self, "_second", False)
                 and time.time() - self.connected_at > 15)
        if early:
            self._second = True
        if early or time.time() - self.last_announce > self.announce_every:
            self._announce_self()
        for num in list(self.waiting):
            h = self.known.get(num)
            if h is not None and self.RNS.Identity.recall(h):
                for pkt, body in self.waiting.pop(num):
                    self._send_now(num, pkt, body)

    def _announce_self(self):
        self.last_announce = time.time()
        if self.router and self.me:
            self.router.announce(self.me.hash)

    # --- incoming --------------------------------------------------------

    def _announce(self, dest_hash, app_data):
        num = num_for(dest_hash)
        self.known[num] = dest_hash
        name = self.LXMF.display_name_from_app_data(app_data) or \
            self.RNS.prettyhexrep(dest_hash)
        hops = self.RNS.Transport.hops_to(dest_hash)
        hops = None if hops is None or hops >= self.RNS.Transport.PATHFINDER_M \
            else hops
        self.store.touch_node(num, self.name_, network=NETWORK,
                              node_id=node_id(dest_hash), long_name=name,
                              short_name=name[:4], hw="LXMF",
                              public_key=bytes(dest_hash).hex(),
                              hops_away=None if hops is None else max(0, hops - 1))
        # In Reticulum one hop means a direct neighbour on an interface.
        if hops == 1:
            self.store.observe_link(self.ingest.my_num, num)

    def _delivered(self, m):
        src_hash = m.source_hash
        num = num_for(src_hash)
        self.known[num] = src_hash
        body = m.content_as_string() or ""
        title = m.title_as_string() if hasattr(m, "title_as_string") else ""
        if title:
            body = "%s: %s" % (title, body) if body else title
        cols = {"network": NETWORK, "node_id": node_id(src_hash)}
        if getattr(m, "snr", None) is not None:
            cols["snr"] = m.snr
        if getattr(m, "rssi", None) is not None:
            cols["rssi"] = int(m.rssi)
        pos = _location(m)
        if pos:
            cols.update(lat=pos[0], lon=pos[1])
        node = self.store.node(num)
        if not node or not node.get("long_name"):
            cols["long_name"] = self.RNS.prettyhexrep(src_hash)
        self.store.touch_node(num, self.name_, **cols)
        if body:
            pkt = int.from_bytes(m.hash[:4], "big") & 0x7FFFFFFF if m.hash \
                else random.getrandbits(31)
            self.store.add_message(pkt, num, self.ingest.my_num, 0, body,
                                   self.name_, ts=int(m.timestamp or time.time()),
                                   network=NETWORK,
                                   sender=(node or {}).get("long_name"))

    # --- outgoing --------------------------------------------------------

    def send_text(self, dest, channel, body, want_ack=None):
        if dest == 0xFFFFFFFF:
            raise ValueError("Reticulum has no broadcast channel. Pick a "
                             "person to message instead.")
        if self.router is None:
            raise ValueError("Reticulum is not running yet.")
        pkt = random.getrandbits(31)
        self.store.add_message(pkt, self.ingest.my_num, dest, 0, body,
                               self.name_, outgoing=1, network=NETWORK,
                               sender=self.display_name)
        self.events.put(lambda: self._send(dest, pkt, body))
        return pkt

    def _send(self, num, pkt, body):
        RNS = self.RNS
        h = self.known.get(num)
        if h is None:
            node = self.store.node(num)
            if node and node.get("public_key"):
                h = bytes.fromhex(node["public_key"])
                self.known[num] = h
        if h is None:
            self.store.resolve_ack(pkt, False, "unknown destination")
            return
        if RNS.Identity.recall(h) is None:
            # No identity yet: ask the network for a path and send when the
            # answer comes back, rather than failing on the first try.
            RNS.Transport.request_path(h)
            self.waiting.setdefault(num, []).append((pkt, body))
            return
        self._send_now(num, pkt, body)

    def _send_now(self, num, pkt, body):
        RNS, LXMF = self.RNS, self.LXMF
        h = self.known[num]
        dest = RNS.Destination(RNS.Identity.recall(h), RNS.Destination.OUT,
                               RNS.Destination.SINGLE, "lxmf", "delivery")
        msg = LXMF.LXMessage(dest, self.me, body, "",
                             desired_method=LXMF.LXMessage.DIRECT)
        store = self.store

        def ok(m):
            hops = RNS.Transport.hops_to(h)
            store.resolve_ack(pkt, True, "",
                              None if hops is None else max(0, hops - 1))

        def failed(m):
            store.resolve_ack(pkt, False, "not delivered")

        msg.register_delivery_callback(ok)
        msg.register_failed_callback(failed)
        self.router.handle_outbound(msg)

    def info(self):
        out = super().info()
        out["can_broadcast"] = False
        out["network"] = NETWORK
        if self.me is not None:
            out["address"] = self.me.hash.hex()
        return out


def _location(m):
    """Sideband puts a position in the telemetry field. Read it if it is
    there and ignore it if it is shaped differently; it is a bonus."""
    try:
        fields = m.fields or {}
        tel = fields.get(FIELD_TELEMETRY)
        if not tel:
            return None
        from RNS.vendor import umsgpack
        data = umsgpack.unpackb(tel) if isinstance(tel, (bytes, bytearray)) else tel
        loc = data.get(SENSOR_LOCATION)
        if not loc:
            return None
        lat = struct.unpack("!i", loc[0])[0] / 1e6
        lon = struct.unpack("!i", loc[1])[0] / 1e6
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            return lat, lon
    except Exception:
        return None
    return None


def register(data_dir):
    def build(rest, name, store):
        head, opt = sources._opts(rest)
        return ReticulumSource(
            name, store, configdir=head or opt.get("config") or None,
            display_name=opt.get("name", "Artair"), data_dir=data_dir,
            spec="rns" + (":" + rest if rest else ""))

    ports.register("rns", build,
                   "Reticulum and LXMF, through rnsd or your RNS config: "
                   "rns[:CONFIGDIR][,name=DISPLAY NAME]")
