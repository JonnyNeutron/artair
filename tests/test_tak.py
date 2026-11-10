"""The TAK bridge: CoT out, CoT in, chat both ways, no echo."""

import os
import socket
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from artair import links as L  # noqa: E402
from artair import store, tak  # noqa: E402

BROADCAST = 0xFFFFFFFF


class Capture(L.Link):
    packetized = True

    def __init__(self):
        self.sent = []

    def open(self):
        pass

    def read(self):
        time.sleep(0.05)
        return []

    def write(self, data):
        self.sent.append(data)

    def describe(self):
        return "capture"


class Mesh:
    """Stands in for a Meshtastic port."""
    network = "meshtastic"
    family = "mesh"
    status = "up"
    name_ = "usb"

    def __init__(self, st):
        self.st, self.out = st, []

    def send_text(self, dest, channel, body, want_ack=None):
        self.out.append((dest, body))
        pkt = 4242 + len(self.out)
        self.st.add_message(pkt, 1, dest, 0, body, "usb", outgoing=1)
        return pkt


class App:
    def __init__(self, st, srcs):
        self.st, self.srcs = st, srcs

    def reach_inputs(self):
        return {"meshtastic": 1}, {}

    def local_nodes(self):
        return [1]

    def mesh_sources(self):
        return self.srcs


def make(**kw):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    st = store.Store(path)
    src = tak.TAKSource("tak", st, Capture(), "tak", **kw)
    mesh = Mesh(st)
    src.attach(App(st, [mesh, src]))
    return st, path, src, mesh


def done(st, path):
    st.close()
    try:
        os.remove(path)
    except OSError:
        pass


class CoT(unittest.TestCase):
    def test_sa_round_trips(self):
        raw = tak.sa("X-1", "Hill <Top>", 30.5, -98.8, "a-f-G-U-C", "a & b",
                     battery=77, hae=410)
        ev = tak.parse(raw)
        self.assertEqual(ev["callsign"], "Hill <Top>")
        self.assertAlmostEqual(ev["lat"], 30.5)
        self.assertEqual(ev["battery"], 77)
        self.assertEqual(ev["remarks"], "a & b")
        self.assertTrue(ev["ours"])

    def test_chat_round_trips(self):
        ev = tak.parse(tak.chat("ANDROID-1", "HAWK", "north gate"))
        self.assertEqual(ev["type"], "b-t-f")
        self.assertEqual(ev["chat"]["room"], tak.ALL_CHAT)
        self.assertEqual(ev["chat"]["sender_uid"], "ANDROID-1")
        self.assertEqual(ev["remarks"], "north gate")

    def test_refuses_entities(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE e [<!ENTITY a "aaaa">]>'
                b'<event uid="x" type="a-u-G"><point lat="1" lon="1"/></event>')
        self.assertIsNone(tak.parse(bomb))
        self.assertIsNone(tak.parse(b"<event" + b" " * tak.MAX_EVENT + b"/>"))

    def test_stream_splitting(self):
        a, b = tak.sa("A", "A", 1, 1), tak.sa("B", "B", 2, 2)
        whole = a + b
        evs, rest = tak.split_events(whole[:len(a) + 20])
        self.assertEqual(len(evs), 1)
        evs2, rest = tak.split_events(rest + whole[len(a) + 20:])
        self.assertEqual(len(evs2), 1)
        self.assertEqual(rest, b"")
        self.assertEqual(tak.parse(evs2[0])["uid"], "B")


class Protobuf(unittest.TestCase):
    """ATAK's binary mesh format, checked against the reference library
    when it is installed."""

    def test_against_takproto(self):
        try:
            import takproto
        except ImportError:
            self.skipTest("takproto not installed")
        xml = tak.sa("ANDROID-7", "BEAR", 30.25, -98.5, "a-f-G-U-C",
                     "on the ridge", battery=41, team="Cyan", hae=300)
        pb = bytes(takproto.xml2proto(xml.decode()))
        self.assertTrue(pb.startswith(tak.MESH_HEADER))
        ev = tak.parse_proto(pb)
        self.assertEqual(ev["uid"], "ANDROID-7")
        self.assertEqual(ev["callsign"], "BEAR")
        self.assertEqual(ev["team"], "Cyan")
        self.assertEqual(ev["battery"], 41)
        self.assertAlmostEqual(ev["lat"], 30.25)
        self.assertEqual(ev["remarks"], "on the ridge")
        chat = bytes(takproto.xml2proto(tak.chat("ANDROID-7", "BEAR", "copy").decode()))
        ev = tak.parse_proto(chat)
        self.assertEqual(ev["chat"]["sender_uid"], "ANDROID-7")
        self.assertEqual(ev["remarks"], "copy")

    def test_garbage_is_dropped(self):
        self.assertIsNone(tak.parse_proto(tak.MESH_HEADER + b"\xff\xff\xff"))
        self.assertIsNone(tak.parse_proto(b"not tak"))


class Bridge(unittest.TestCase):
    def test_phone_becomes_a_node(self):
        st, path, src, _ = make()
        try:
            raw = tak.sa("ANDROID-9", "HAWK", 30.5, -98.8, "a-f-G-U-C",
                         battery=60).replace(b'<_artair v="1"/>', b"")
            src.on_bytes(raw)
            n = st.node(tak.num_for("ANDROID-9"))
            self.assertEqual(n["long_name"], "HAWK")
            self.assertEqual(n["network"], "tak")
            self.assertEqual(n["battery"], 60)
        finally:
            done(st, path)

    def test_own_traffic_is_ignored(self):
        st, path, src, _ = make()
        try:
            src.on_bytes(tak.sa("SOMEONE", "ECHO", 30.5, -98.8))   # has our marker
            src.on_bytes(tak.sa(tak.UID_PREFIX + "x", "ECHO2", 30.5, -98.8)
                         .replace(b'<_artair v="1"/>', b""))
            self.assertEqual([n for n in st.nodes() if n.get("network") == "tak"
                              and n["num"] != src.ingest.my_num], [])
        finally:
            done(st, path)

    def test_publish_shares_nodes_and_marks_friends(self):
        st, path, src, _ = make(friendly=["mag"], share=["meshcore"])
        try:
            st.touch_node(1, "usb", network="meshtastic", long_name="Me",
                          lat=30.5, lon=-98.8)
            st.touch_node(2, "mc", network="meshcore", long_name="MAG Ridge",
                          lat=30.51, lon=-98.81)
            st.touch_node(3, "mc", network="meshcore", long_name="Stranger",
                          lat=30.52, lon=-98.82)
            st.touch_node(4, "usb", network="meshtastic", long_name="Skipped",
                          lat=30.53, lon=-98.83)
            src.publish(time.time())
            evs = {e["callsign"]: e for e in map(tak.parse, src.link.sent)}
            self.assertIn("ARTAIR", evs)                   # the laptop itself
            self.assertEqual(evs["MAG Ridge"]["type"], "a-f-G-U-C")
            self.assertEqual(evs["Stranger"]["type"], "a-u-G")
            self.assertNotIn("Skipped", evs)               # not in share=
            self.assertIn("MeshCore", evs["Stranger"]["remarks"])
        finally:
            done(st, path)

    def test_all_chat_relays_to_mesh_and_back(self):
        st, path, src, mesh = make(relay="meshtastic")
        try:
            src.mesh_to_tak()                     # sets the starting point
            src.on_bytes(tak.chat("ANDROID-1", "HAWK", "north gate quiet")
                         .replace(b'<_artair v="1"/>', b""))
            src.drain_outbox(time.time())
            self.assertEqual(mesh.out, [(BROADCAST, "HAWK: north gate quiet")])
            # the relayed line must not bounce back to TAK
            src.link.sent.clear()
            st.add_message(777, 5, BROADCAST, 0, "copy", "usb")
            src.mesh_to_tak()
            bodies = [tak.parse(x)["remarks"] for x in src.link.sent]
            self.assertEqual(bodies, ["copy"])
        finally:
            done(st, path)

    def test_at_name_goes_direct(self):
        st, path, src, mesh = make(relay="meshtastic")
        try:
            st.touch_node(9, "usb", network="meshtastic", long_name="Rover",
                          short_name="ROVR")
            src.queue_relay("HAWK", "@rover meet at the gate")
            src.drain_outbox(time.time())
            self.assertEqual(mesh.out, [(9, "HAWK: meet at the gate")])
        finally:
            done(st, path)

    def test_relay_is_rate_limited(self):
        st, path, src, mesh = make(relay="meshtastic")
        try:
            for i in range(3):
                src.queue_relay("HAWK", "line %d" % i)
            now = time.time()
            src.drain_outbox(now)
            src.drain_outbox(now + 1)
            self.assertEqual(len(mesh.out), 1)
            src.drain_outbox(now + 9)
            self.assertEqual(len(mesh.out), 2)
        finally:
            done(st, path)


class Multicast(unittest.TestCase):
    def test_loopback(self):
        link = tak.MulticastLink()
        try:
            link.open()
        except OSError as exc:
            self.skipTest("no multicast here: %s" % exc)
        try:
            got = []
            try:
                link.write(tak.sa("LOOP-1", "LOOP", 1.0, 1.0))
                for _ in range(6):
                    got += link.read()
                    if got:
                        break
            except OSError as exc:
                self.skipTest("multicast not usable here: %s" % exc)
            if not got:
                self.skipTest("multicast loopback not routed in this sandbox")
            self.assertEqual(tak.parse(got[0])["uid"], "LOOP-1")
        finally:
            link.close()


if __name__ == "__main__":
    unittest.main()
