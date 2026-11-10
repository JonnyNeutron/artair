"""Winlink email over radio, through Pat.

Pat (getpat.io) is the Winlink client: it holds the mailbox, speaks to the
radio over telnet, AX.25, ARDOP or VARA, and handles the Winlink password
and your callsign. Artair does none of that. It talks to Pat's local web
API, the same one Pat's own browser interface uses, and gives you a Mail
tab: read the inbox, write a message, and connect to send and receive.

    pat http                                  start Pat's web API first
    --source pat                              Pat on this machine, port 8080
    --source pat:192.168.1.40:8080            on another one
    --source pat,connect=telnet               preselect a connect alias

The connect aliases are the ones you set up in Pat (pat configure, or its
web interface). Nothing goes out until you press Connect: Winlink traffic
is licensed traffic and the decision to key up stays with you.
"""

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from . import ports
from . import sources

BOXES = ("in", "out", "sent", "archive")


def _addr(a):
    if isinstance(a, dict):
        proto, addr = a.get("Proto") or "", a.get("Addr") or ""
        return "%s:%s" % (proto, addr) if proto and proto != "SMTP" else addr
    return str(a or "")


_GO_TIME = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?"
                      r"(Z|[+-]\d\d:\d\d)?$")


def _ts(s):
    """Go writes times like 2026-11-08T19:22:01.123456789Z. Older Pythons
    want at most six fraction digits and no Z, so tidy it first."""
    m = _GO_TIME.match((s or "").strip())
    if not m:
        return 0
    base, frac, zone = m.groups()
    zone = "+00:00" if zone in (None, "Z") else zone
    text = base + ("." + (frac + "000000")[:6] if frac else "") + zone
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return 0


def summarize(m):
    return {
        "mid": m.get("MID", ""), "date": _ts(m.get("Date") or ""),
        "from": _addr(m.get("From")),
        "to": [_addr(a) for a in (m.get("To") or [])],
        "cc": [_addr(a) for a in (m.get("Cc") or [])],
        "subject": m.get("Subject") or "(no subject)",
        "unread": bool(m.get("Unread")),
        "files": len(m.get("Files") or []),
        "body": m.get("Body"),
        "p2p": bool(m.get("P2POnly")),
    }


class PatClient:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def _req(self, path, data=None, method=None, timeout=10):
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if data is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _json(self, path, timeout=10):
        code, body = self._req(path, timeout=timeout)
        if code >= 400:
            raise IOError("Pat said %d: %s" % (code, body.decode(
                "utf-8", "replace").strip()[:200]))
        return json.loads(body.decode("utf-8") or "null")

    def status(self):
        return self._json("/api/status")

    def mailbox(self, box):
        return [summarize(m) for m in (self._json("/api/mailbox/%s" % box) or [])]

    def message(self, box, mid):
        return summarize(self._json("/api/mailbox/%s/%s" % (
            box, urllib.parse.quote(mid))))

    def mark_read(self, box, mid):
        self._req("/api/mailbox/%s/%s/read" % (box, urllib.parse.quote(mid)),
                  data=b"", method="POST")

    def aliases(self):
        try:
            return sorted((self._json("/api/config/connect_aliases") or {}).keys())
        except Exception:
            return []

    def send(self, to, subject, body, cc=""):
        form = {"to": to, "cc": cc, "subject": subject, "body": body,
                "date": datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")}
        code, text = self._req("/api/mailbox/out",
                               data=urllib.parse.urlencode(form).encode(),
                               method="POST")
        if code >= 400:
            raise ValueError(text.decode("utf-8", "replace").strip()
                             or "Pat refused the message")
        return text.decode("utf-8", "replace").strip()

    def connect(self, target):
        """Blocks for the whole session, which over HF can be many minutes."""
        code, text = self._req("/api/connect?url=" + urllib.parse.quote(target),
                               timeout=1800)
        if code >= 400:
            raise IOError(text.decode("utf-8", "replace").strip()
                          or "session failed")
        try:
            return json.loads(text.decode()).get("NumReceived", 0)
        except ValueError:
            return 0


class WinlinkSource(sources.Source):
    """Not a byte link: a polling loop over Pat's API."""

    family = "mail"

    def __init__(self, name, store, client, spec, default_connect=""):
        super().__init__(name, store, sources.L.Link(), spec)
        self.client = client
        self.default_connect = default_connect
        self.boxes = {b: [] for b in BOXES}
        self.pat = {}
        self.aliases = []
        self.session = {"state": "idle", "note": "", "target": "",
                        "started": 0, "ended": 0}
        self.lock = threading.Lock()
        self.wake = threading.Event()

    def run(self):
        backoff = 2
        seen = None
        while not self._halt.is_set():
            try:
                self.pat = self.client.status() or {}
                for b in ("in", "out", "sent"):
                    self.boxes[b] = self.client.mailbox(b)
                if not self.aliases:
                    self.aliases = self.client.aliases()
                mids = {m["mid"] for m in self.boxes["in"]}
                if seen is not None:
                    for m in self.boxes["in"]:
                        if m["mid"] not in seen:
                            self.store.event("mail", "%s: from %s, %s" % (
                                self.name_, m["from"], m["subject"]))
                seen = mids
                if self.status != "up":
                    self.connected_at = time.time()
                self.status, self.error, backoff = "up", "", 2
            except Exception as exc:
                self.status = "down"
                self.error = ("Pat is not answering at %s. Start it with: "
                              "pat http" % self.client.base
                              if isinstance(exc, (urllib.error.URLError,
                                                  ConnectionError, OSError))
                              else str(exc))
                backoff = min(backoff * 2, 30)
            self.wake.wait(20 if self.status == "up" else backoff)
            self.wake.clear()

    def refresh(self):
        self.wake.set()

    def send_mail(self, to, subject, body):
        to = " ".join(to.replace(",", " ").split())
        if not to:
            raise ValueError("Who is it to?")
        if not body.strip():
            raise ValueError("The message is empty.")
        out = self.client.send(to, subject.strip() or "(no subject)", body)
        self.refresh()
        return out

    def start_session(self, target):
        target = (target or self.default_connect or "").strip()
        if not target:
            raise ValueError("Pick a connect alias, or type a connect URL "
                             "such as telnet or ardop:///W0ABCD.")
        with self.lock:
            if self.session["state"] == "connecting":
                raise ValueError("A session is already running.")
            self.session = {"state": "connecting", "target": target,
                            "note": "", "started": int(time.time()),
                            "ended": 0}

        def go():
            try:
                n = self.client.connect(target)
                note = ("%d new message%s" % (n, "" if n == 1 else "s")
                        if n else "no new mail")
                state = "done"
            except Exception as exc:
                note, state = str(exc), "failed"
            with self.lock:
                self.session.update(state=state, note=note,
                                    ended=int(time.time()))
            self.store.event("mail_session", "%s: %s via %s, %s" % (
                self.name_, state, target, note))
            self.refresh()

        threading.Thread(target=go, daemon=True).start()
        return self.session

    def info(self):
        out = super().info()
        out["unread"] = sum(1 for m in self.boxes["in"] if m["unread"])
        out["outbox"] = len(self.boxes["out"])
        out["session"] = dict(self.session)
        out["aliases"] = self.aliases
        out["default_connect"] = self.default_connect
        out["pat_connected"] = bool(self.pat.get("connected"))
        return out


class DemoClient:
    """An in-memory Pat, so the Mail tab can be tried with nothing set up."""

    base = "demo"

    def __init__(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.boxes = {"in": [
            {"MID": "DEMO1ABCDEF", "Date": now,
             "From": {"Proto": "", "Addr": "N0NETC"},
             "To": [{"Proto": "", "Addr": "N0CALL"}],
             "Subject": "Net schedule this week", "Unread": True,
             "Body": "Sunday 1900Z on 40m JS8, Wednesday 2000Z on the "
                     "146.94 machine. Bring your go-kit checklist."},
            {"MID": "DEMO2ABCDEF", "Date": now,
             "From": {"Proto": "SMTP", "Addr": "family@example.com"},
             "To": [{"Proto": "", "Addr": "N0CALL"}],
             "Subject": "All fine here", "Unread": False,
             "Body": "Power back on at the house. Water held. See you Friday."},
        ], "out": [], "sent": [], "archive": []}

    def status(self):
        return {"connected": False, "dialing": False}

    def mailbox(self, box):
        return [summarize(dict(m, Body=None)) for m in self.boxes[box]]

    def message(self, box, mid):
        for m in self.boxes[box]:
            if m["MID"] == mid:
                return summarize(m)
        raise ValueError("no such message")

    def mark_read(self, box, mid):
        for m in self.boxes[box]:
            if m["MID"] == mid:
                m["Unread"] = False

    def aliases(self):
        return ["telnet", "vara-hf-local"]

    def send(self, to, subject, body, cc=""):
        self.boxes["out"].append({
            "MID": "OUT%d" % int(time.time()), "Subject": subject,
            "Date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "From": {"Proto": "", "Addr": "N0CALL"},
            "To": [{"Proto": "", "Addr": a} for a in to.split()],
            "Body": body})
        return "Message posted"

    def connect(self, target):
        time.sleep(3)
        self.boxes["sent"] += self.boxes["out"]
        self.boxes["out"] = []
        return 0


def _build(rest, name, store):
    head, opt = sources._opts(rest)
    host, _, port = (head or "127.0.0.1").partition(":")
    base = "http://%s:%s" % (host or "127.0.0.1", port or "8080")
    return WinlinkSource(name, store, PatClient(base),
                         "pat:" + rest if rest else "pat",
                         default_connect=opt.get("connect", ""))


def register():
    ports.register("pat", _build,
                   "Winlink email through Pat's web API: "
                   "pat[:HOST[:PORT]][,connect=ALIAS]")
    ports.register(
        "demo-pat",
        lambda rest, name, store: WinlinkSource(name, store, DemoClient(),
                                                "demo-pat", "telnet"),
        "a synthetic Winlink mailbox, no Pat needed")
