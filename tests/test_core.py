"""Codec, storage and analysis tests. No hardware, no network, no packages.

    python -m unittest discover -s tests -v
"""

import os
import sqlite3
import struct
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.append(os.path.join(ROOT, "vendor"))

from artair import analysis, ax25, meshcore as mc, meshtastic as mt  # noqa: E402
from artair import ports, sources, store  # noqa: E402

mc.register()


def cleanup(st, path, *threads):
    """Stop writers, close the database, then delete it. Windows will not
    delete a file that is still open."""
    for t in threads:
        if t is None or not t.is_alive():
            continue
        t.stop()
        if hasattr(t, "refresh"):
            t.refresh()
        t.join(timeout=5)
    st.close()
    try:
        os.remove(path)
    except OSError:
        pass


def temp_store():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return store.Store(path), path


class AX25(unittest.TestCase):
    def test_position_round_trip(self):
        frame = ax25.encode_ui("N0CALL-9", "APRS", ["WIDE1-1"],
                               "!3030.00N/09848.00W>test")
        fr = ax25.decode(frame)
        self.assertEqual(fr["src"], "N0CALL-9")
        ap = ax25.parse_aprs(fr)
        self.assertEqual(ap["kind"], "position")
        self.assertAlmostEqual(ap["lat"], 30.5, places=3)
        self.assertAlmostEqual(ap["lon"], -98.8, places=3)

    def test_kiss_framing(self):
        frame = ax25.encode_ui("N0CALL", "APRS", [], ">status")
        got = list(ax25.KissFramer().feed(ax25.kiss_wrap(frame)))
        self.assertEqual(got[0][2], frame)


class Meshtastic(unittest.TestCase):
    def test_demo_frames_decode(self):
        link = sources.DemoLink()
        link.open()
        kinds = []
        for payload in mt.Framer().feed(link.read()):
            kinds.append(mt.decode_from_radio(payload)[0])
        self.assertIn("my_info", kinds)
        self.assertEqual(kinds.count("node_info"), len(sources.DEMO_NODES))


class MeshCoreCodec(unittest.TestCase):
    def frames(self, *payloads):
        return b"".join(bytes([0x3E]) + struct.pack("<H", len(p)) + p
                        for p in payloads)

    def test_framer_skips_noise_and_reassembles(self):
        data = b"boot log > junk\r\n" + self.frames(b"\x00", b"\x0a")
        f = mc.Framer()
        out = []
        for i in range(0, len(data), 3):          # arrives in dribbles
            out += f.feed(data[i:i + 3])
        self.assertEqual(out, [b"\x00", b"\x0a"])

    def test_command_header(self):
        self.assertEqual(mc.frame(b"\x16\x03"), b"<\x02\x00\x16\x03")

    def test_contact(self):
        link = mc.DemoLink()
        raw = link._contact_frame(mc.RESP_CONTACT, 0)
        kind, c = mc.decode(raw)
        self.assertEqual(kind, "contact")
        self.assertEqual(c["name"], mc.DEMO[0][0])
        self.assertEqual(c["type"], 2)
        self.assertAlmostEqual(c["lat"], mc.DEMO[0][2], places=5)

    def test_direct_message_v3(self):
        prefix = bytes(range(6))
        raw = (bytes([mc.RESP_CONTACT_MSG_V3, 22, 0, 0]) + prefix
               + bytes([0xFF, 0]) + mc.u32(1700000000) + "on my way".encode())
        kind, m = mc.decode(raw)
        self.assertEqual(kind, "dm")
        self.assertEqual(m["text"], "on my way")
        self.assertEqual(m["snr"], 5.5)
        self.assertIsNone(mc.hop_count(m["path_len"]))   # 0xFF: routed direct

    def test_channel_message_splits_sender(self):
        raw = (bytes([mc.RESP_CHANNEL_MSG_V3, 0, 0, 0, 1, 2, 0])
               + mc.u32(1700000000) + "Rover: at the gate: north side".encode())
        kind, m = mc.decode(raw)
        self.assertEqual((m["channel"], m["sender"], m["text"]),
                         (1, "Rover", "at the gate: north side"))

    def test_raw_packet_path_with_two_byte_hashes(self):
        # transport flood, advert, path_len says 2 hops of 2 byte hashes
        header = (4 << 2) | 0
        key = bytes(range(32))
        raw = (bytes([header]) + b"\x00" * 4 + bytes([(1 << 6) | 2])
               + b"\xaa\xbb\xcc\xdd" + key + mc.u32(1))
        p = mc.decode_packet(raw)
        self.assertTrue(p["flood"])
        self.assertEqual(p["path"], [b"\xaa\xbb", b"\xcc\xdd"])
        self.assertEqual(p["advert_key"], key)

    def test_unknown_code_does_not_raise(self):
        self.assertEqual(mc.decode(b"\x7f\x01")[0], "other")

    def test_node_numbers_do_not_collide_with_meshtastic(self):
        self.assertGreater(mc.num_for(b"\x00" * 4), 0xFFFFFFFF)


class MeshCorePort(unittest.TestCase):
    def test_demo_end_to_end(self):
        st, path = temp_store()
        try:
            src = ports.build("demo-meshcore", "mc", st)
            src.start()
            deadline = time.time() + 10
            while time.time() < deadline and len(st.nodes()) < len(mc.DEMO) + 1:
                time.sleep(0.2)
            nets = {n["network"] for n in st.nodes()}
            self.assertEqual(nets, {"meshcore"})
            self.assertEqual(len(st.nodes()), len(mc.DEMO) + 1)

            rover = next(n["num"] for n in st.nodes() if n["long_name"] == "Rover")
            src.send_text(rover, 0, "test")
            deadline = time.time() + 6
            msg = None
            while time.time() < deadline:
                msg = st.thread([src.ingest.my_num], rover)[-1]
                if msg["ack"]:
                    break
                time.sleep(0.2)
            self.assertEqual(msg["ack"], 1)
            with self.assertRaises(ValueError):
                src.send_text(rover, 0, "x" * 200)
        finally:
            cleanup(st, path, locals().get("src"))


class Store(unittest.TestCase):
    def test_old_database_is_migrated(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            db = sqlite3.connect(path)
            db.executescript("CREATE TABLE messages (rowid_ INTEGER PRIMARY KEY"
                             " AUTOINCREMENT, pkt_id INTEGER, ts INTEGER,"
                             " src INTEGER, dst INTEGER, channel INTEGER,"
                             " body TEXT, source TEXT, outgoing INTEGER DEFAULT 0);"
                             "INSERT INTO messages (pkt_id, body) VALUES (1, 'old');")
            db.commit()
            db.close()
            st = store.Store(path)
            cols = {r[1] for r in st.db.execute("PRAGMA table_info(messages)")}
            self.assertTrue({"network", "sender", "ack"} <= cols)
            self.assertEqual(st.messages()[0]["body"], "old")
        finally:
            cleanup(st, path)

    def test_rekey_then_ack(self):
        st, path = temp_store()
        try:
            st.add_message(11, 1, 2, 0, "hi", "x", outgoing=1)
            st.rekey_message(11, 99)
            self.assertTrue(st.resolve_ack(99, True))
            self.assertEqual(st.messages()[0]["ack"], 1)
        finally:
            cleanup(st, path)

    def test_late_record_does_not_look_fresh(self):
        st, path = temp_store()
        try:
            old = int(time.time()) - 86400
            st.touch_node(5, "x", heard_at=old, long_name="far away")
            self.assertEqual(st.node(5)["last_heard"], old)
            st.touch_node(5, "x")
            self.assertGreater(st.node(5)["last_heard"], old)
            st.touch_node(5, "x", heard_at=old)
            self.assertGreater(st.node(5)["last_heard"], old)
        finally:
            cleanup(st, path)


class Analysis(unittest.TestCase):
    def link(self, a, b):
        return {"a": min(a, b), "b": max(a, b), "kind": "direct", "snr": 8,
                "rssi": -70, "ewma_snr": 8, "packets": 5,
                "last_seen": time.time()}

    def test_two_networks_each_get_their_own_risks(self):
        # Meshtastic: 1 - 2 - 3.  MeshCore: 10 - 20 - 30.  No link between.
        links = [self.link(1, 2), self.link(2, 3),
                 self.link(10, 20), self.link(20, 30)]
        nodes = [{"num": n, "long_name": str(n), "last_heard": time.time()}
                 for n in (1, 2, 3, 10, 20, 30)]
        s = analysis.summary(nodes, links, [1, 10])
        self.assertEqual(s["hops"]["3"], 2)
        self.assertEqual(s["hops"]["30"], 2)
        self.assertEqual(s["hops"]["1"], 0)
        risks = {r["num"]: [i["num"] for i in r["isolates"]]
                 for r in s["single_points_of_failure"]}
        self.assertEqual(risks, {2: [3], 20: [30]})

    def test_single_root_still_works(self):
        s = analysis.summary([], [self.link(1, 2)], 1)
        self.assertEqual(s["hops"]["2"], 1)


class Registry(unittest.TestCase):
    def test_new_ports_are_registered(self):
        schemes = {p["scheme"] for p in ports.describe()}
        self.assertTrue({"meshcore", "meshcore-tcp", "meshcore-ble",
                         "demo-meshcore"} <= schemes)
        self.assertEqual(ports.split("meshcore:COM4,channel=1"),
                         ("meshcore", "COM4,channel=1"))
        # a bare scheme with options must not fall through to serial
        self.assertEqual(ports.split("demo-meshcore,channel=1"),
                         ("demo-meshcore", ",channel=1"))
        self.assertEqual(ports.split("/dev/ttyUSB0"), (None, "/dev/ttyUSB0"))


if __name__ == "__main__":
    unittest.main()
