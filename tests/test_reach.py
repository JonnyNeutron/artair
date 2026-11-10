"""The reach model: the chance a message gets to a node right now."""

import os
import sqlite3
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from artair import reach  # noqa: E402

NOW = 1_800_000_000
ME = 1


class FakeStore:
    """Just the two tables reach reads."""
    def __init__(self):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.execute("CREATE TABLE link_samples (ts, a, b, snr)")
        self.db.execute("CREATE TABLE messages (ts, dst, outgoing, ack)")

    def samples(self, a, b, snrs, age=600):
        for s in snrs:
            self.db.execute("INSERT INTO link_samples VALUES (?,?,?,?)",
                            (NOW - age, min(a, b), max(a, b), s))

    def sent(self, dst, ack, n=1):
        for _ in range(n):
            self.db.execute("INSERT INTO messages VALUES (?,?,1,?)", (NOW - 600, dst, ack))


def node(num, age=60, **kw):
    d = {"num": num, "network": "meshtastic", "last_heard": NOW - age}
    d.update(kw)
    return d


def run(st, nodes, links=(), floors=None):
    return reach.estimate(st, [node(ME)] + nodes, list(links), {"meshtastic": ME},
                          floors or {"meshtastic": -17.5}, now=NOW)


class Reach(unittest.TestCase):
    def test_floor_follows_spreading_factor(self):
        self.assertEqual(reach.floor_for_sf(7), -7.5)
        self.assertEqual(reach.floor_for_sf(11), -17.5)
        self.assertEqual(reach.floor_for_sf(12), -20.0)

    def test_buckets(self):
        self.assertEqual(reach.bucket(0.95), "likely")
        self.assertEqual(reach.bucket(0.8), "likely")
        self.assertEqual(reach.bucket(0.7), "probable")
        self.assertEqual(reach.bucket(0.4), "doubtful")
        self.assertEqual(reach.bucket(0.1), "unlikely")
        self.assertEqual(reach.bucket(None), "unknown")

    def test_strong_signal_is_likely_weak_is_not(self):
        st = FakeStore()
        st.samples(ME, 2, [6, 7, 5, 6])
        st.samples(ME, 3, [-15, -16, -14, -17])
        out, _ = run(st, [node(2), node(3)])
        self.assertEqual(out[2]["bucket"], "likely")
        self.assertEqual(out[2]["basis"], "signal")
        self.assertIn(out[3]["bucket"], ("unlikely", "doubtful"))
        self.assertLess(out[3]["p"], out[2]["p"])

    def test_same_reading_depends_on_radio_settings(self):
        # -5 dB is comfortable on LongFast and nearly hopeless at SF7.
        st = FakeStore()
        st.samples(ME, 2, [-5, -5, -5, -5])
        slow, _ = run(st, [node(2)], floors={"meshtastic": reach.floor_for_sf(11)})
        fast, _ = run(st, [node(2)], floors={"meshtastic": reach.floor_for_sf(7)})
        self.assertGreater(slow[2]["p"], 0.9)
        self.assertLess(fast[2]["p"], 0.5)

    def test_messages_outweigh_signal(self):
        st = FakeStore()
        st.samples(ME, 2, [8, 8, 8, 8])
        st.sent(2, ack=2, n=6)                 # six failures this week
        out, _ = run(st, [node(2)])
        self.assertEqual(out[2]["basis"], "messages")
        self.assertLess(out[2]["p"], 0.5)
        self.assertIn("0 of 6", out[2]["why"])

    def test_path_is_no_better_than_its_weakest_hop(self):
        st = FakeStore()
        st.samples(ME, 2, [8, 8, 8, 8])
        st.samples(2, 3, [-16, -16, -17, -16])
        links = [{"a": ME, "b": 2, "last_seen": NOW - 60},
                 {"a": 2, "b": 3, "last_seen": NOW - 60}]
        out, lr = run(st, [node(2), node(3, hops_away=1)], links)
        self.assertEqual(out[3]["basis"], "path")
        self.assertLessEqual(out[3]["p"], out[2]["p"])
        self.assertIn("1,2", lr)

    def test_stale_node_gets_no_number(self):
        st = FakeStore()
        st.samples(ME, 2, [8, 8, 8, 8], age=600)
        out, _ = run(st, [node(2, age=3 * 86400)])
        self.assertIsNone(out[2]["p"])
        self.assertEqual(out[2]["bucket"], "unknown")

    def test_busy_channel_discounts(self):
        st = FakeStore()
        st.samples(ME, 2, [0, 0, 0, 0])
        quiet, _ = run(st, [node(2)])
        busy, _ = reach.estimate(st, [node(ME, ch_util=60), node(2)], [],
                                 {"meshtastic": ME}, {"meshtastic": -17.5}, now=NOW)
        self.assertLess(busy[2]["p"], quiet[2]["p"])
        self.assertIn("busy", busy[2]["why"])

    def test_own_node_is_not_rated(self):
        out, _ = run(FakeStore(), [node(2)])
        self.assertNotIn(ME, out)


class NodeListOnConnect(unittest.TestCase):
    """A Meshtastic radio's stored node list must keep its real ages."""

    def test_old_entries_stay_old(self):
        import tempfile
        import time as _t
        from artair import sources, store
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        st = store.Store(path)
        try:
            ing = sources.Ingest(st, "usb")
            ing.my_num = 1
            month = _t.time() - 30 * 86400
            ing.handle("node_info", {"num": 7, "last_heard": int(month),
                                     "hops_away": 0, "snr": 9.0,
                                     "user": {"id": "!00000007", "long_name": "Old",
                                              "short_name": "OLD", "hw": 0, "role": 0}})
            n = st.node(7)
            self.assertLess(n["last_heard"], _t.time() - 29 * 86400)
            self.assertEqual(st.links(), [])          # no fresh link either
        finally:
            st.close()
            os.remove(path)


if __name__ == "__main__":
    unittest.main()
