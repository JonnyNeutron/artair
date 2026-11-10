"""Local HTTP server: JSON API, tile proxy, and the UI."""

import base64
import json
import mimetypes
import os
import posixpath
import re
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import analysis, links, ports, reach, report
from . import sources as src_mod

def _web_dir():
    # PyInstaller unpacks bundled data into _MEIPASS at run time
    base = getattr(sys, "_MEIPASS", None)
    if base and os.path.isdir(os.path.join(base, "web")):
        return os.path.join(base, "web")
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


WEB = _web_dir()
# A blank 256px tile, so a gap in the cache looks like empty map rather than a
# grid of broken image icons.
BLANK_TILE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAQAAAAEAAQMAAABmvDolAAAAA1BMVEUAAACnej3aAAAAAXRS"
    "TlMAQObYZgAAADRJREFUeNrtwTEBAAAAwqD1T20ND6AAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAgLsBQx4AAeYqBFwAAAAASUVORK5CYII=")

TILE_RE = re.compile(r"^/tiles/([a-z]+)/(\d+)/(\d+)/(\d+)\.png$")


class App:
    def __init__(self, store, cache, sources, offline=False):
        self.store = store
        self.cache = cache
        self.sources = sources
        self.offline = offline
        self.started = time.time()

    def root_node(self):
        # Only mesh sources have a node number. A radio or feed port has no
        # identity on the mesh at all, so asking it for one is a mistake
        # rather than a zero.
        for s in self.sources:
            ingest = getattr(s, "ingest", None)
            if ingest is not None and ingest.my_num:
                return ingest.my_num
        return 0

    def local_nodes(self):
        """This laptop's node on every mesh it is attached to."""
        out = []
        for s in self.sources:
            ingest = getattr(s, "ingest", None)
            if ingest is not None and ingest.my_num and ingest.my_num not in out:
                out.append(ingest.my_num)
        return out

    def source_for_node(self, num):
        """Reply on the network a node lives on, through the port that heard
        it. Never the other network: that would be a bridge."""
        node = self.store.node(num)
        if node:
            s = self.source_named(node.get("source"))
            if s is not None and hasattr(s, "send_text"):
                return s
            net = node.get("network") or "meshtastic"
            return next((s for s in self.mesh_sources()
                         if getattr(s, "network", "meshtastic") == net), None)
        return None

    def radio_sources(self):
        return [s for s in self.sources if getattr(s, "family", "") == "radio"]

    def aircraft(self):
        out = []
        for s in self.sources:
            if hasattr(s, "current"):
                out.extend(s.current())
        return out

    def rf_sources(self):
        return [s for s in self.sources if getattr(s, "family", "") == "rf"]

    def mesh_sources(self):
        return [s for s in self.sources if getattr(s, "family", "") == "mesh"]

    def source_named(self, name):
        return next((s for s in self.sources if s.name_ == name), None)

    def reach_inputs(self):
        """Which node is this laptop on each network, and how far below the
        noise that network's radios can still decode."""
        roots, floors = {}, {}
        for s in self.sources:
            net = getattr(s, "network", None)
            num = getattr(getattr(s, "ingest", None), "my_num", 0)
            if net and num:
                roots.setdefault(net, num)
            radio = getattr(s, "radio", None)
            if net == "meshcore" and isinstance(radio, dict) and radio.get("sf"):
                floors["meshcore"] = reach.floor_for_sf(radio["sf"])
            if net == "meshtastic" and getattr(s, "sf", None):
                floors["meshtastic"] = reach.floor_for_sf(s.sf)
        return roots, floors

    def mail_source(self, name=None):
        return next((s for s in self.sources if getattr(s, "family", "") == "mail"
                     and (not name or s.name_ == name)), None)

    def state(self):
        nodes = self.store.nodes()
        all_links = self.store.links()
        root = self.root_node()
        roots = self.local_nodes()
        # HF stations are heard, not networked: leave them out of the
        # reachability picture and the headline counts, and hand their
        # paths to the map separately.
        hf = {n["num"] for n in nodes if n.get("network") == "js8"}
        mesh_nodes = [n for n in nodes if n["num"] not in hf]
        mesh_links = [ln for ln in all_links
                      if ln["a"] not in hf and ln["b"] not in hf]
        now = time.time()
        roots_by_net, floors = self.reach_inputs()
        reach_out, link_reach = reach.estimate(self.store, nodes, all_links,
                                               roots_by_net, floors, now)
        hf_links = [dict(ln, health=analysis.grade(ln, now),
                         age=int(now - (ln["last_seen"] or 0)))
                    for ln in all_links if ln["a"] in hf or ln["b"] in hf]
        # A direct message with no reply is not delivered, it is unknown.
        self.store.expire_acks()
        return {
            "now": int(time.time()),
            "uptime": int(time.time() - self.started),
            "offline": self.offline,
            "root": root,
            "roots": roots,
            "sources": [s.info() for s in self.sources],
            "nodes": nodes,
            "stations": self.store.stations(),
            "has_rf": bool(self.rf_sources()),
            "has_radio": bool(self.radio_sources()),
            "aircraft": self.aircraft(),
            "analysis": analysis.summary(mesh_nodes, mesh_links, roots),
            "hf_links": hf_links,
            "reach": reach_out,
            "link_reach": link_reach,
            "alerts": self.store.alerts(active=True),
            "sensors": self.store.sensors(since=int(now) - 3600),
            "counts": self.store.counts(),
            "tiles": self.cache.stats(),
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "Artair"
    protocol_version = "HTTP/1.1"

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        pass

    # --- helpers -----------------------------------------------------------

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj), "application/json")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except ValueError:
            return {}

    def _query(self):
        q = urllib.parse.urlparse(self.path).query
        return {k: v[0] for k, v in urllib.parse.parse_qs(q).items()}

    # --- routing -----------------------------------------------------------

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        q = self._query()
        app = self.app

        if path == "/api/state":
            return self._json(app.state())
        if path == "/api/messages":
            return self._json(app.store.messages(int(q.get("limit", 300)),
                                                 q.get("source") or None))
        if path == "/api/link":
            hours = float(q.get("hours", 6))
            since = int(time.time() - hours * 3600)
            return self._json(app.store.link_history(
                int(q["a"]), int(q["b"]), since))
        if path == "/api/telemetry":
            hours = float(q.get("hours", 12))
            since = int(time.time() - hours * 3600)
            return self._json(app.store.telemetry_history(
                int(q["num"]), q.get("key", "battery"), since))
        if path == "/api/track":
            hours = float(q.get("hours", 12))
            return self._json(app.store.track(
                int(q["num"]), int(time.time() - hours * 3600)))
        if path == "/api/threads":
            return self._json(app.store.threads(app.local_nodes()))
        if path == "/api/thread":
            return self._json(app.store.thread(
                app.local_nodes(), int(q["peer"]), int(q.get("limit", 200))))
        if path == "/api/stations":
            return self._json(app.store.stations())
        if path == "/api/station-track":
            hours = float(q.get("hours", 12))
            return self._json(app.store.station_track(
                q["call"], int(time.time() - hours * 3600)))
        if path == "/api/packets":
            return self._json(app.store.packets(int(q.get("limit", 300)),
                                                q.get("kind") or None))
        if path == "/api/aprs/messages":
            return self._json(app.store.aprs_messages(int(q.get("limit", 200))))
        if path == "/api/radio":
            r = next(iter(app.radio_sources()), None)
            if r is None:
                return self._json({"error": "No radio is connected."}, 404)
            return self._json({"radio": r.radio, "name": r.name_,
                               "status": r.status,
                               "presets": [
                                   {"name": n, "hz": h, "mode": m, "note": d}
                                   for n, h, m, d in r.presets]})
        if path == "/api/notes":
            return self._json(app.store.notes())
        if path == "/api/note":
            n = app.store.note(int(q.get("id", 0)))
            return self._json(n or {"error": "That note is gone."}, 200 if n else 404)
        if path == "/api/alerts":
            hours = float(q.get("hours", 72))
            return self._json(app.store.alerts(int(time.time() - hours * 3600)))
        if path == "/api/sensor-history":
            hours = float(q.get("hours", 24))
            return self._json(app.store.sensor_history(
                q["key"], q.get("field", "temperature_C"),
                int(time.time() - hours * 3600)))
        if path == "/api/mail":
            m = app.mail_source(q.get("source"))
            if m is None:
                return self._json({"error": "Winlink is not attached."}, 404)
            return self._json(m.boxes.get(q.get("box", "in"), []))
        if path == "/api/mail/message":
            m = app.mail_source(q.get("source"))
            if m is None:
                return self._json({"error": "Winlink is not attached."}, 404)
            box = q.get("box", "in")
            try:
                msg = m.client.message(box, q["mid"])
                if box == "in" and msg.get("unread"):
                    m.client.mark_read(box, q["mid"])
                    m.refresh()
            except Exception as exc:
                return self._json({"error": str(exc)}, 502)
            return self._json(msg)
        if path == "/api/comms":
            return self._json({"ports": ports.describe(),
                               "plugins": getattr(app, "plugins", [])})
        if path == "/api/serial-ports":
            return self._json(src_mod.autodetect_serial())
        if path == "/api/ble/scan":
            return self._json(links.scan(float(q.get("seconds", 6))))
        if path == "/api/ble/inspect":
            return self._json(links.inspect(q["address"]))
        if path == "/api/tiles/job":
            return self._json(app.cache.job or {"state": "idle"})
        if path == "/api/export.json":
            return self._send(200, app.store.dump_json(), "application/json",
                              {"Content-Disposition":
                               "attachment; filename=artair-export.json"})
        if path == "/api/report.html":
            hours = float(q.get("hours", 12))
            html = report.build(app, hours)
            return self._send(200, html, "text/html; charset=utf-8",
                              {"Content-Disposition":
                               "attachment; filename=artair-report.html"})

        m = TILE_RE.match(path)
        if m:
            layer, z, x, y = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
            data, how = app.cache.get(layer, z, x, y, allow_network=not app.offline)
            if data is None:
                return self._send(200, BLANK_TILE, "image/png",
                                  {"X-Artair-Tile": "blank"})
            return self._send(200, data, "image/png",
                              {"X-Artair-Tile": how, "Cache-Control": "max-age=604800"})

        return self._static(path)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        app = self.app
        body = self._body()

        if path == "/api/send":
            text = (body.get("text") or "").strip()
            if not text:
                return self._json({"error": "Type a message first."}, 400)
            dest = int(body.get("dest", 0xFFFFFFFF))
            name = body.get("source")
            if dest != 0xFFFFFFFF:
                target = app.source_for_node(dest)
            else:
                target = (app.source_named(name) if name
                          else next(iter(app.mesh_sources()), None))
            if target is None or not hasattr(target, "send_text"):
                return self._json({"error": "No mesh node to send through."}, 404)
            if target.status != "up":
                return self._json(
                    {"error": "%s is %s. Reconnect it before sending."
                     % (target.name_, target.status)}, 409)
            try:
                pkt = target.send_text(dest, int(body.get("channel", 0)), text)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json({"sent": True, "id": pkt})

        if path == "/api/aprs/send":
            return self._rf_action(body, lambda s: s.send_aprs_message(
                (body.get("to") or "").strip().upper(),
                (body.get("text") or "").strip()))

        if path == "/api/aprs/beacon":
            lat, lon = body.get("lat"), body.get("lon")
            if lat is None or lon is None:
                return self._json({"error": "Pick a spot on the map first."}, 400)
            return self._rf_action(body, lambda s: s.send_beacon(
                float(lat), float(lon), body.get("symbol", "/-"),
                (body.get("comment") or "")))

        if path == "/api/tiles/prefetch":
            if app.offline:
                return self._json({"state": "refused", "total": 0, "note":
                                   "Artair is in offline mode. Turn it off to "
                                   "download tiles."})
            bbox = body.get("bbox")
            if not bbox or len(bbox) != 4:
                return self._json({"error": "Pan the map to the area you want."}, 400)
            job = app.cache.prefetch(body.get("layer", "street"), bbox,
                                     int(body.get("zmin", 8)),
                                     int(body.get("zmax", 14)))
            return self._json(job)

        if path.startswith("/api/radio/"):
            r = (app.source_named(body.get("source")) if body.get("source")
                 else next(iter(app.radio_sources()), None))
            if r is None:
                return self._json({"error": "No radio is connected. Add one "
                                            "with --source usdx:/dev/ttyUSB0"}, 404)
            if r.status != "up":
                return self._json({"error": "%s is %s." % (r.name_, r.status)}, 409)
            what = path.rsplit("/", 1)[-1]
            try:
                if what == "tune":
                    out = r.set_freq(body["hz"])
                elif what == "mode":
                    out = r.set_mode(body.get("mode"))
                elif what == "ptt":
                    on = bool(body.get("on"))
                    call = (getattr(app, "callsign", "") or "").upper()
                    if on and (not call or call.startswith("N0CALL")):
                        raise ValueError(
                            "Set your callsign before transmitting: add "
                            "--callsign YOURCALL to my-setup.txt. Nothing "
                            "keys up on the ham bands without one.")
                    out = r.set_ptt(on)
                else:
                    return self._json({"error": "Unknown radio command."}, 404)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            except Exception as exc:
                return self._json({"error": "Radio did not answer: %s" % exc}, 500)
            return self._json({"radio": out})

        if path == "/api/notes/save":
            nid = app.store.save_note(body.get("id"), body.get("title"),
                                      body.get("body"))
            return self._json({"id": nid, "saved": int(time.time())})
        if path == "/api/notes/delete":
            app.store.delete_note(int(body.get("id") or 0))
            return self._json({"ok": True})

        if path == "/api/sensors/pin":
            if not body.get("key"):
                return self._json({"error": "Which sensor?"}, 400)
            app.store.set_sensor(body["key"], body.get("pinned"),
                                 body.get("label"))
            return self._json({"ok": True})

        if path in ("/api/mail/send", "/api/mail/connect"):
            m = app.mail_source(body.get("source"))
            if m is None:
                return self._json({"error": "Winlink is not attached. Start "
                                            "Pat with: pat http, and add "
                                            "--source pat"}, 404)
            if m.status != "up":
                return self._json({"error": m.error or "Pat is not answering."},
                                  409)
            try:
                if path.endswith("send"):
                    return self._json({"sent": True, "note": m.send_mail(
                        body.get("to", ""), body.get("subject", ""),
                        body.get("body", ""))})
                return self._json({"session": m.start_session(body.get("target"))})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            except Exception as exc:
                return self._json({"error": "Pat: %s" % exc}, 502)

        if path == "/api/tiles/cancel":
            return self._json(app.cache.cancel())

        if path == "/api/offline":
            app.offline = bool(body.get("offline"))
            return self._json({"offline": app.offline})

        return self._json({"error": "Unknown endpoint."}, 404)

    def _rf_action(self, body, fn):
        """Every RF transmit shares the same checks. Transmitting without a
        callsign is not a validation error, it is illegal, so the failure is
        explicit rather than silent."""
        app = self.app
        name = body.get("source")
        target = (app.source_named(name) if name
                  else next(iter(app.rf_sources()), None))
        if target is None:
            return self._json(
                {"error": "No radio port is configured. Add one with "
                          "--source kiss:DEVICE,call=YOURCALL"}, 404)
        if getattr(target, "family", "") != "rf":
            return self._json({"error": "%s is not a radio port." % name}, 400)
        if target.status != "up":
            return self._json({"error": "%s is %s." % (target.name_,
                                                       target.status)}, 409)
        try:
            result = fn(target)
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)
        except Exception as exc:
            return self._json({"error": "Transmit failed: %s" % exc}, 500)
        return self._json({"sent": True, "msg_no": result})

    def _static(self, path):
        if path == "/":
            path = "/index.html"
        rel = posixpath.normpath(path).lstrip("/")
        full = os.path.join(WEB, rel)
        if not os.path.abspath(full).startswith(os.path.abspath(WEB)) \
                or not os.path.isfile(full):
            return self._send(404, "Not found", "text/plain")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as fh:
            # The interface is a few local files; always serve the current
            # ones so an update shows up without clearing anything.
            return self._send(200, fh.read(), ctype,
                              {"Cache-Control": "no-cache"})


def serve(app, host, port):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.app = app
    httpd.daemon_threads = True
    return httpd
