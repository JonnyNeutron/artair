"""JS8Call, NOAA alerts, rtl_433 sensors, Winlink and notes."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.append(os.path.join(ROOT, "vendor"))

from artair import alerts, analysis, js8, ports, proc, sensors, store, winlink  # noqa: E402

for mod in (alerts, js8, sensors, winlink):
    try:
        mod.register()
    except ValueError:
        pass                                    # already registered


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


class Alerts(unittest.TestCase):
    NOW = datetime(2026, 5, 2, 18, 0, tzinfo=timezone.utc)

    def test_parse_tornado_warning(self):
        a = alerts.parse("ZCZC-WXR-TOR-048299-148053+0030-1221745-KEWX/NWS-",
                         now=self.NOW)
        self.assertEqual(a["event_name"], "Tornado Warning")
        self.assertEqual(a["severity"], "warning")
        self.assertEqual(a["area_names"], ["Llano County, TX",
                                           "northwest Burnet County, TX"])
        issued = datetime.fromtimestamp(a["issued"], timezone.utc)
        self.assertEqual((issued.month, issued.day, issued.hour), (5, 2, 17))
        self.assertEqual(a["expires"] - a["issued"], 30 * 60)

    def test_codes_that_do_not_end_in_w_are_still_warnings(self):
        for code in ("TOR", "SVR", "EVI", "CEM"):
            self.assertEqual(alerts.severity(code), "warning", code)
        self.assertEqual(alerts.severity("TOA"), "watch")
        self.assertEqual(alerts.severity("RWT"), "test")

    def test_year_rolls_back_over_new_year(self):
        jan = datetime(2027, 1, 1, 0, 10, tzinfo=timezone.utc)
        a = alerts.parse("ZCZC-WXR-SVR-048299+0100-3652350-KEWX/NWS-", now=jan)
        self.assertEqual(datetime.fromtimestamp(a["issued"], timezone.utc).year, 2026)

    def test_county_filter(self):
        a = alerts.parse("ZCZC-WXR-SVR-048053+0030-1221745-KEWX/NWS-", now=self.NOW)
        self.assertTrue(alerts.matches(a, []))
        self.assertTrue(alerts.matches(a, ["048053"]))
        self.assertFalse(alerts.matches(a, ["048299"]))
        statewide = alerts.parse("ZCZC-CIV-CEM-048000+0100-1221745-TXDPS---",
                                 now=self.NOW)
        self.assertTrue(alerts.matches(statewide, ["048299"]))

    def test_garbage_is_rejected(self):
        self.assertIsNone(alerts.parse("ZCZC-WXR-TOR-04+00-xx-"))

    def test_source_dedupes_repeats(self):
        st, path = temp_store()
        try:
            src = alerts.AlertSource("wx", st, None, "noaa:162.55", ["048299"])
            stamp = datetime.now(timezone.utc).strftime("%j%H%M")
            line = "EAS: ZCZC-WXR-TOR-048299+0030-%s-KEWX/NWS-" % stamp
            for _ in range(3):              # every header is sent three times
                src.on_line(line)
            src.on_line("EAS: NNNN")
            act = st.alerts(active=True)
            self.assertEqual(len(act), 1)
            self.assertEqual(act[0]["ours"], 1)
        finally:
            cleanup(st, path, locals().get("src"))

    def test_noaa_port_refuses_wrong_frequency(self):
        with self.assertRaises(ValueError):
            ports.build("noaa:146.520", "x", None)


class Sensors(unittest.TestCase):
    def test_only_pinned_sensors_keep_history(self):
        st, path = temp_store()
        try:
            src = sensors.SensorSource("s", st, None, "rtl433",
                                       keep=["Acurite-Tower:1234"])
            mine = {"model": "Acurite-Tower", "id": 1234, "channel": "A",
                    "temperature_C": 21.5, "humidity": 40, "battery_ok": 1}
            theirs = {"model": "LaCrosse-TX141", "id": 9, "temperature_C": 3.0}
            car = {"model": "Ford", "type": "TPMS", "id": "abc",
                   "pressure_kPa": 230}
            for d in (mine, theirs, car):
                src.on_line(json.dumps(d))
            rows = {r["key"]: r for r in st.sensors()}
            self.assertEqual(set(rows), {"Acurite-Tower:1234:A", "LaCrosse-TX141:9"})
            self.assertEqual(rows["Acurite-Tower:1234:A"]["pinned"], 1)
            self.assertEqual(len(st.sensor_history("Acurite-Tower:1234:A",
                                                   "temperature_C", 0)), 1)
            self.assertEqual(st.sensor_history("LaCrosse-TX141:9",
                                               "temperature_C", 0), [])
        finally:
            cleanup(st, path, locals().get("src"))


class JS8(unittest.TestCase):
    def test_grid_squares(self):
        self.assertEqual(js8.grid_to_latlon("EM10"), (30.5, -97.0))
        lat, lon = js8.grid_to_latlon("EM10dk")
        self.assertAlmostEqual(lat, 30.4375, places=3)
        self.assertIsNone(js8.grid_to_latlon("hello"))

    def test_clean_text(self):
        self.assertEqual(js8.clean_text("W0ABCD: N0CALL  HELLO THERE ♢", "N0CALL"),
                         "HELLO THERE")

    def test_demo_end_to_end(self):
        st, path = temp_store()
        try:
            src = ports.build("demo-js8", "js8", st)
            src.start()
            deadline = time.time() + 25
            while time.time() < deadline:
                msgs = st.messages(source="js8")
                if any(m["dst"] == js8.BROADCAST for m in msgs) and \
                        any(m["dst"] != js8.BROADCAST for m in msgs):
                    break
                time.sleep(0.3)
            msgs = st.messages(source="js8")
            self.assertTrue(any(m["body"] == "NET CHECKIN 1900Z" and m["sender"] == "N0NETC"
                                for m in msgs), msgs)
            self.assertTrue(any(m["body"] == "COPY YOUR SIGNAL GOOD" for m in msgs))
            # heartbeats are protocol traffic, not chat
            self.assertFalse(any("HEARTBEAT" in m["body"] for m in msgs))
            pkt = src.send_text(js8.BROADCAST, 0, "testing")
            m = [x for x in st.messages(source="js8") if x["pkt_id"] == pkt][0]
            self.assertEqual((m["ack"], m["body"]), (3, "TESTING"))
        finally:
            cleanup(st, path, locals().get("src"))

    def test_hf_links_grade_on_hf_scale(self):
        ln = {"kind": "hf", "ewma_snr": -14, "last_seen": time.time()}
        self.assertEqual(analysis.grade(ln), "fair")
        ln["kind"] = "direct"
        self.assertEqual(analysis.grade(ln), "marginal")


class FakePat(BaseHTTPRequestHandler):
    posted = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode() if not isinstance(obj, bytes) else obj
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/status":
            return self._send(200, {"connected": False})
        if path == "/api/mailbox/in":
            return self._send(200, [{
                "MID": "ABC123", "Date": "2026-11-08T19:22:01.123456789Z",
                "From": {"Proto": "", "Addr": "N0NETC"},
                "To": [{"Proto": "SMTP", "Addr": "me@example.com"}],
                "Subject": "hi", "Unread": True, "Files": None}])
        if path.startswith("/api/mailbox/"):
            return self._send(200, [])
        if path == "/api/config/connect_aliases":
            return self._send(200, {"telnet": "telnet://...", "vara": "varahf://"})
        if path == "/api/connect":
            return self._send(200, {"NumReceived": 2})
        self._send(404, b"not found")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        FakePat.posted.append(form)
        if "date" not in form:
            return self._send(400, b"Missing date value")
        self._send(201, b"Message posted (0.00 kB)")


class Winlink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakePat)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.client = winlink.PatClient("http://127.0.0.1:%d" % cls.httpd.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_mailbox_parsing(self):
        m = self.client.mailbox("in")[0]
        self.assertEqual((m["from"], m["to"], m["unread"]),
                         ("N0NETC", ["me@example.com"], True))
        self.assertGreater(m["date"], 0)

    def test_send_posts_a_form_with_a_date(self):
        self.client.send("N0NETC W0ABCD", "test", "body text")
        form = FakePat.posted[-1]
        self.assertEqual(form["to"], ["N0NETC W0ABCD"])
        datetime.strptime(form["date"][0], "%Y-%m-%dT%H:%M:%SZ")

    def test_session_runs_in_background(self):
        st, path = temp_store()
        try:
            src = winlink.WinlinkSource("mail", st, self.client, "pat")
            src.start()
            deadline = time.time() + 5
            while time.time() < deadline and src.status != "up":
                time.sleep(0.1)
            self.assertEqual(src.aliases, ["telnet", "vara"])
            src.start_session("telnet")
            deadline = time.time() + 5
            while time.time() < deadline and src.session["state"] == "connecting":
                time.sleep(0.1)
            self.assertEqual(src.session["note"], "2 new messages")
        finally:
            cleanup(st, path, locals().get("src"))

    def test_pat_down_is_explained(self):
        st, path = temp_store()
        try:
            src = winlink.WinlinkSource("mail", st,
                                        winlink.PatClient("http://127.0.0.1:9"), "pat")
            src.start()
            # Windows takes about two seconds to refuse a connection to a
            # closed port; Linux refuses at once.
            deadline = time.time() + 10
            while time.time() < deadline and src.status != "down":
                time.sleep(0.1)
            self.assertEqual(src.status, "down")
            self.assertIn("pat http", src.error)
        finally:
            cleanup(st, path, locals().get("src"))


class Processes(unittest.TestCase):
    def test_pipeline_joins_two_programs(self):
        first = [sys.executable, "-c", "import sys; sys.stdout.write('eas: zczc\\n')"]
        second = [sys.executable, "-c",
                  "import sys; sys.stdout.write(sys.stdin.read().upper())"]
        link = proc.ProcessLink([first, second])
        link.open()
        got = b""
        try:
            for _ in range(20):
                got += link.read()
                if b"\n" in got:
                    break
        except IOError:
            pass
        link.close()
        self.assertEqual(got.strip(), b"EAS: ZCZC")

    def test_missing_tool_says_how_to_fix_it(self):
        link = proc.ProcessLink([["definitely-not-installed-xyz"]])
        with self.assertRaises(IOError) as cm:
            link.open()
        self.assertIn("bin=", str(cm.exception))

    def test_busy_dongle_is_explained(self):
        msg = proc.explain("rtl_fm", ["usb_claim_interface error -6"])
        self.assertIn("dev=1", msg)
        self.assertIn("Plug it in", proc.explain("rtl_fm", ["No supported devices found."]))


class Notes(unittest.TestCase):
    def test_save_update_delete(self):
        st, path = temp_store()
        try:
            nid = st.save_note(None, "Log", "1402 lost ridge relay")
            st.save_note(nid, "Log", "1402 lost ridge relay\n1410 back")
            self.assertEqual(len(st.notes()), 1)
            self.assertIn("1410", st.note(nid)["body"])
            st.delete_note(nid)
            self.assertIsNone(st.note(nid))
        finally:
            cleanup(st, path)


if __name__ == "__main__":
    unittest.main()


class Launcher(unittest.TestCase):
    def load_main(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "artair_main", os.path.join(ROOT, "artair.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_setup_file(self):
        main = self.load_main()
        d = tempfile.mkdtemp()
        path = os.path.join(d, "my-setup.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# comment\n\nusb\naprs-sdr:144.39,gain=40   # the SDR\n"
                     "--callsign N0CALL-9\n--data ../livedata\n# rns\n"
                     "js8call,group=@MAG#NET\n")
        args = main.read_setup(path)
        self.assertEqual(args[:4], ["--source", "usb", "--source",
                                    "aprs-sdr:144.39,gain=40"])
        self.assertIn("N0CALL-9", args)
        data = args[args.index("--data") + 1]
        self.assertTrue(os.path.isabs(data) and data.endswith("livedata"))
        self.assertNotIn("rns", args)
        self.assertIn("js8call,group=@MAG#NET", args)   # a # inside a spec stays

    def test_usb_port_waits_politely(self):
        from artair import sources
        link = sources.AutoUSBLink()
        sources.autodetect_serial, real = (lambda: [
            {"device": "COM5", "description": "Bluetooth", "vid": None, "pid": None}]), \
            sources.autodetect_serial
        try:
            with self.assertRaises(IOError) as cm:
                link.open()
            self.assertIn("No Meshtastic node", str(cm.exception))
        finally:
            sources.autodetect_serial = real


class RigSafety(unittest.TestCase):
    """A reply already in flight must not undo a command, and PTT must never
    key up on a frequency outside the ham bands, stale reply or not."""

    def make(self):
        from artair import cat
        from artair import links as Lk

        class Sink(Lk.Link):
            def __init__(self):
                self.sent = []

            def write(self, data):
                self.sent.append(data)

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        st = store.Store(path)
        self.addCleanup(cleanup, st, path)
        return cat, cat.CATSource("rig", st, Sink(), "usdx:test")

    def if_reply(self, hz, tx=0):
        body = ("%011d" % hz) + "     +0000000" + "00" + str(tx) + "2" + "0000" + "00 "
        return ("IF" + body + ";").encode()

    def test_stale_reply_cannot_unlock_ptt(self):
        cat, rig = self.make()
        rig.on_bytes(self.if_reply(7300000))
        rig.set_freq(8500000)                     # not a ham band
        rig.on_bytes(self.if_reply(7300000))      # sent before the tune
        self.assertEqual(rig.radio["freq"], 8500000)
        with self.assertRaises(ValueError):
            rig.set_ptt(True)
        self.assertNotIn(b"TX;", rig.link.sent)

    def test_rig_report_is_truth_after_the_hold(self):
        cat, rig = self.make()
        rig.set_freq(8500000)
        rig.hold_until = 0                        # the moment has passed
        rig.on_bytes(self.if_reply(7074000))      # someone turned the knob
        self.assertEqual(rig.radio["freq"], 7074000)
        self.assertIsNone(rig.commanded_hz)
        rig.set_ptt(True)
        self.assertIn(b"TX;", rig.link.sent)
