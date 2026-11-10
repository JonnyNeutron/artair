"""Everything Artair knows, in one SQLite file next to the program.

Link health is the point of this schema. Nodes are cheap to track; what you
need off grid is a record of which paths still work and when they stopped.
"""

import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  num INTEGER PRIMARY KEY,
  node_id TEXT, long_name TEXT, short_name TEXT, hw TEXT, role INTEGER,
  lat REAL, lon REAL, alt INTEGER, pos_time INTEGER,
  battery INTEGER, voltage REAL, ch_util REAL, air_util_tx REAL, uptime INTEGER,
  temperature REAL, humidity REAL, pressure REAL,
  snr REAL, rssi INTEGER, hops_away INTEGER,
  first_heard INTEGER, last_heard INTEGER, source TEXT
);

CREATE TABLE IF NOT EXISTS messages (
  rowid_ INTEGER PRIMARY KEY AUTOINCREMENT,
  pkt_id INTEGER, ts INTEGER, src INTEGER, dst INTEGER,
  channel INTEGER, body TEXT, source TEXT, outgoing INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS msg_ts ON messages(ts);

CREATE TABLE IF NOT EXISTS links (
  a INTEGER, b INTEGER, kind TEXT,
  snr REAL, rssi INTEGER, ewma_snr REAL,
  packets INTEGER DEFAULT 0,
  first_seen INTEGER, last_seen INTEGER,
  PRIMARY KEY (a, b)
);

CREATE TABLE IF NOT EXISTS link_samples (
  ts INTEGER, a INTEGER, b INTEGER, snr REAL, rssi INTEGER
);
CREATE INDEX IF NOT EXISTS ls_ts ON link_samples(ts);

CREATE TABLE IF NOT EXISTS telemetry (
  ts INTEGER, num INTEGER, key TEXT, value REAL
);
CREATE INDEX IF NOT EXISTS tel_node ON telemetry(num, key, ts);

CREATE TABLE IF NOT EXISTS positions (
  ts INTEGER, num INTEGER, lat REAL, lon REAL, alt INTEGER
);
CREATE INDEX IF NOT EXISTS pos_node ON positions(num, ts);

CREATE TABLE IF NOT EXISTS events (
  ts INTEGER, kind TEXT, detail TEXT
);

-- Stations heard over RF, keyed by callsign. Deliberately separate from
-- nodes: a mesh node number and an amateur callsign are different kinds of
-- identity and conflating them would let mesh traffic leak into APRS.
CREATE TABLE IF NOT EXISTS stations (
  call TEXT PRIMARY KEY,
  symbol TEXT, lat REAL, lon REAL, alt INTEGER,
  course INTEGER, speed REAL, comment TEXT, status TEXT,
  path TEXT, packets INTEGER DEFAULT 0,
  first_heard INTEGER, last_heard INTEGER, source TEXT
);

CREATE TABLE IF NOT EXISTS station_track (
  ts INTEGER, call TEXT, lat REAL, lon REAL
);
CREATE INDEX IF NOT EXISTS st_track ON station_track(call, ts);

-- Every frame off the air, decoded or not. This is the packet monitor, and
-- it is the thing you actually read when something is not working.
CREATE TABLE IF NOT EXISTS packets (
  rowid_ INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER, source TEXT, src_call TEXT, dst_call TEXT, path TEXT,
  kind TEXT, frame_type TEXT, summary TEXT, raw TEXT, outgoing INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS pkt_ts ON packets(ts);

-- APRS messages are acknowledged by number, so they need the same pending
-- and acked lifecycle that mesh direct messages have.
CREATE TABLE IF NOT EXISTS aprs_messages (
  rowid_ INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER, src_call TEXT, dst_call TEXT, body TEXT, msg_no TEXT,
  source TEXT, outgoing INTEGER DEFAULT 0, ack INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS am_ts ON aprs_messages(ts);

-- Weather and civil alerts decoded off NOAA Weather Radio. Keyed by the
-- header itself, because each one is sent three times in a row.
CREATE TABLE IF NOT EXISTS alerts (
  id TEXT PRIMARY KEY, ts INTEGER, header TEXT, org TEXT, event TEXT,
  event_name TEXT, severity TEXT, codes TEXT, areas TEXT,
  issued INTEGER, expires INTEGER, sender TEXT, source TEXT,
  ours INTEGER DEFAULT 1, heard INTEGER DEFAULT 1
);

-- Sensors heard by rtl_433. Most belong to the neighbours, so only the
-- ones you pin keep a reading history; the rest keep their last reading
-- and are forgotten after a week of silence.
CREATE TABLE IF NOT EXISTS sensors (
  key TEXT PRIMARY KEY, model TEXT, sid TEXT, channel TEXT, label TEXT,
  pinned INTEGER DEFAULT 0, data TEXT, packets INTEGER DEFAULT 0,
  first_heard INTEGER, last_heard INTEGER, source TEXT
);
CREATE TABLE IF NOT EXISTS sensor_readings (
  ts INTEGER, key TEXT, field TEXT, value REAL
);
CREATE INDEX IF NOT EXISTS sr_key ON sensor_readings(key, field, ts);

-- Plain notes, written by hand. They never leave this file.
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT, body TEXT, created INTEGER, updated INTEGER
);
"""

# Columns added after the first release. SQLite has no ADD COLUMN IF NOT
# EXISTS, so we look before we leap and leave existing databases intact.
MIGRATIONS = {
    "messages": [
        ("ack", "INTEGER DEFAULT 0"),        # 0 pending, 1 acked, 2 failed
        ("ack_err", "TEXT"),
        ("hops", "INTEGER"),
        ("tries", "INTEGER DEFAULT 1"),
        ("network", "TEXT"),                 # meshtastic, meshcore, reticulum
        ("sender", "TEXT"),                  # display name when src is unknown
    ],
    "nodes": [
        ("public_key", "TEXT"),
        ("network", "TEXT"),
    ],
}

COLUMNS = {
    "node_id", "long_name", "short_name", "hw", "role", "lat", "lon", "alt",
    "pos_time", "battery", "voltage", "ch_util", "air_util_tx", "uptime",
    "temperature", "humidity", "pressure", "snr", "rssi", "hops_away",
    "network", "public_key",
}

TELEMETRY_KEYS = ("battery", "voltage", "ch_util", "air_util_tx",
                  "temperature", "humidity", "pressure")


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()

    def _migrate(self):
        for table, cols in MIGRATIONS.items():
            have = {r[1] for r in self.db.execute(
                "PRAGMA table_info(%s)" % table)}
            for name, decl in cols:
                if name not in have:
                    self.db.execute("ALTER TABLE %s ADD COLUMN %s %s"
                                    % (table, name, decl))

    # --- writes ------------------------------------------------------------

    def event(self, kind, detail=""):
        with self.lock:
            self.db.execute("INSERT INTO events VALUES (?,?,?)",
                            (int(time.time()), kind, detail))
            self.db.commit()

    def touch_node(self, num, source, heard_at=None, **cols):
        """heard_at is for records that arrive late, like a MeshCore contact
        list: the node was heard then, not now, and must not look fresh."""
        if not num:
            return
        now = int(heard_at or time.time())
        cols = {k: v for k, v in cols.items()
                if v is not None and k in COLUMNS}
        with self.lock:
            cur = self.db.execute("SELECT num FROM nodes WHERE num=?", (num,))
            if cur.fetchone() is None:
                self.db.execute(
                    "INSERT INTO nodes (num, node_id, first_heard, last_heard, source)"
                    " VALUES (?,?,?,?,?)",
                    (num, "!%08x" % num, now, now, source))
            sets = ", ".join("%s=?" % k for k in cols)
            args = list(cols.values())
            if sets:
                sets += ", "
            self.db.execute(
                "UPDATE nodes SET %slast_heard=MAX(COALESCE(last_heard,0),?),"
                " first_heard=MIN(COALESCE(first_heard,?),?), source=?"
                " WHERE num=?" % sets,
                args + [now, now, now, source, num])
            for key in TELEMETRY_KEYS:
                if key in cols:
                    self.db.execute("INSERT INTO telemetry VALUES (?,?,?,?)",
                                    (now, num, key, float(cols[key])))
            if "lat" in cols and "lon" in cols:
                self.db.execute("INSERT INTO positions VALUES (?,?,?,?,?)",
                                (now, num, cols["lat"], cols["lon"], cols.get("alt")))
            self.db.commit()

    def add_message(self, pkt_id, src, dst, channel, body, source, ts=None,
                    outgoing=0, network="meshtastic", sender=None):
        with self.lock:
            if pkt_id:
                cur = self.db.execute(
                    "SELECT 1 FROM messages WHERE pkt_id=? AND src=?", (pkt_id, src))
                if cur.fetchone():
                    return False
            self.db.execute(
                "INSERT INTO messages (pkt_id, ts, src, dst, channel, body, source,"
                " outgoing, network, sender) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (pkt_id, ts or int(time.time()), src, dst, channel, body, source,
                 outgoing, network, sender))
            self.db.commit()
            return True

    def resolve_ack(self, pkt_id, ok, reason="", hops=None):
        """A routing reply arrived for one of our outgoing packets.

        Meshtastic dedupes on packet id, so a retry reuses the id and this
        stays correct across retransmits: the first definitive answer wins.
        """
        if not pkt_id:
            return False
        with self.lock:
            row = self.db.execute(
                "SELECT rowid_, ack FROM messages WHERE pkt_id=? AND outgoing=1"
                " ORDER BY rowid_ DESC LIMIT 1", (pkt_id,)).fetchone()
            if row is None or row["ack"] == 1:
                return False
            self.db.execute(
                "UPDATE messages SET ack=?, ack_err=?, hops=COALESCE(?,hops)"
                " WHERE rowid_=?",
                (1 if ok else 2, reason, hops, row["rowid_"]))
            self.db.commit()
            return True

    def rekey_message(self, old_id, new_id):
        """Some radios only tell you the id they will acknowledge after you
        have sent. Swap the placeholder for the real one."""
        with self.lock:
            self.db.execute("UPDATE messages SET pkt_id=? WHERE pkt_id=? AND"
                            " outgoing=1", (new_id, old_id))
            self.db.commit()

    def mark_sent(self, pkt_id, note="sent"):
        """For networks with no delivery receipt, like JS8: it went out, and
        that is all anyone can know."""
        with self.lock:
            self.db.execute("UPDATE messages SET ack=3, ack_err=? WHERE"
                            " pkt_id=? AND outgoing=1 AND ack=0", (note, pkt_id))
            self.db.commit()

    def expire_acks(self, older_than=180):
        """A direct message with no routing reply is not delivered, it is
        unknown. Say so rather than leaving a spinner going forever."""
        cutoff = int(time.time()) - older_than
        with self.lock:
            n = self.db.execute(
                "UPDATE messages SET ack=2, ack_err='no acknowledgement'"
                " WHERE outgoing=1 AND ack=0 AND ts<? AND dst!=?",
                (cutoff, 0xFFFFFFFF)).rowcount
            self.db.commit()
            return n

    @staticmethod
    def _mine(me):
        """One local node per network, so 'me' is a list now. A bare number
        still works for callers that predate that."""
        mine = [m for m in (me if isinstance(me, (list, tuple)) else [me]) if m]
        return mine or [0]

    def threads(self, me):
        """Direct-message conversations, most recently active first."""
        mine = self._mine(me)
        with self.lock:
            rows = self.db.execute(
                "SELECT CASE WHEN outgoing=1 THEN dst ELSE src END AS peer,"
                " COUNT(*) n, MAX(ts) last FROM messages"
                " WHERE dst!=? AND (outgoing=1 OR dst IN (%s))"
                " GROUP BY peer ORDER BY last DESC" % ",".join("?" * len(mine)),
                [0xFFFFFFFF] + mine).fetchall()
        return [dict(r) for r in rows]

    def thread(self, me, peer, limit=200):
        mine = self._mine(me)
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM messages WHERE"
                " (outgoing=1 AND dst=?) OR (outgoing=0 AND src=? AND dst IN (%s))"
                " ORDER BY ts DESC, rowid_ DESC LIMIT ?" % ",".join("?" * len(mine)),
                [peer, peer] + mine + [limit]).fetchall()
        return [dict(r) for r in reversed(rows)]

    # --- RF side -----------------------------------------------------------

    def add_packet(self, source, fr, ap, summary, outgoing=0):
        with self.lock:
            self.db.execute(
                "INSERT INTO packets (ts, source, src_call, dst_call, path,"
                " kind, frame_type, summary, raw, outgoing)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (int(time.time()), source, fr.get("src", ""), fr.get("dst", ""),
                 ",".join(fr.get("path") or []), (ap or {}).get("kind", "raw"),
                 fr.get("frame_type", ""), summary,
                 (ap or {}).get("raw", ""), outgoing))
            self.db.execute("DELETE FROM packets WHERE rowid_ <= "
                            "(SELECT MAX(rowid_) - 20000 FROM packets)")
            self.db.commit()

    def touch_station(self, call, source, **cols):
        if not call:
            return
        now = int(time.time())
        keep = ("symbol", "lat", "lon", "alt", "course", "speed", "comment",
                "status", "path")
        cols = {k: v for k, v in cols.items() if v is not None and k in keep}
        with self.lock:
            if self.db.execute("SELECT 1 FROM stations WHERE call=?",
                               (call,)).fetchone() is None:
                self.db.execute(
                    "INSERT INTO stations (call, packets, first_heard,"
                    " last_heard, source) VALUES (?,0,?,?,?)",
                    (call, now, now, source))
            sets = "".join("%s=?, " % k for k in cols)
            self.db.execute(
                "UPDATE stations SET %spackets=packets+1, last_heard=?,"
                " source=? WHERE call=?" % sets,
                list(cols.values()) + [now, source, call])
            if "lat" in cols and "lon" in cols:
                self.db.execute("INSERT INTO station_track VALUES (?,?,?,?)",
                                (now, call, cols["lat"], cols["lon"]))
            self.db.commit()

    def add_aprs_message(self, src, dst, body, msg_no, source, outgoing=0):
        with self.lock:
            self.db.execute(
                "INSERT INTO aprs_messages (ts, src_call, dst_call, body,"
                " msg_no, source, outgoing) VALUES (?,?,?,?,?,?,?)",
                (int(time.time()), src, dst, body, msg_no, source, outgoing))
            self.db.commit()

    def ack_aprs_message(self, dst_call, msg_no):
        with self.lock:
            self.db.execute(
                "UPDATE aprs_messages SET ack=1 WHERE outgoing=1 AND"
                " dst_call=? AND msg_no=?", (dst_call, str(msg_no)))
            self.db.commit()

    def stations(self):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM stations ORDER BY last_heard DESC")]

    def packets(self, limit=300, kind=None):
        sql = "SELECT * FROM packets"
        args = []
        if kind:
            sql += " WHERE kind=?"
            args.append(kind)
        sql += " ORDER BY rowid_ DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [dict(r) for r in reversed(rows)]

    def aprs_messages(self, limit=200):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM aprs_messages ORDER BY ts DESC, rowid_ DESC"
                " LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def station_track(self, call, since):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT ts, lat, lon FROM station_track WHERE call=? AND ts>=?"
                " ORDER BY ts", (call, since))]

    # --- alerts ------------------------------------------------------------

    def add_alert(self, a, source):
        """True the first time a header is heard, False for its repeats."""
        with self.lock:
            if self.db.execute("SELECT 1 FROM alerts WHERE id=?",
                               (a["id"],)).fetchone():
                self.db.execute("UPDATE alerts SET heard=heard+1 WHERE id=?",
                                (a["id"],))
                self.db.commit()
                return False
            self.db.execute(
                "INSERT INTO alerts (id, ts, header, org, event, event_name,"
                " severity, codes, areas, issued, expires, sender, source, ours)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (a["id"], int(time.time()), a["header"], a["org"], a["event"],
                 a["event_name"], a["severity"], json.dumps(a["areas"]),
                 json.dumps(a["area_names"]), a["issued"], a["expires"],
                 a["sender"], source, a.get("ours", 1)))
            self.db.commit()
            return True

    def alerts(self, since=0, active=False):
        sql = "SELECT * FROM alerts WHERE ts>=?"
        args = [since]
        if active:
            sql += " AND expires>?"
            args.append(int(time.time()))
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY ts DESC LIMIT 200",
                                   args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["codes"] = json.loads(d["codes"] or "[]")
            d["areas"] = json.loads(d["areas"] or "[]")
            out.append(d)
        return out

    # --- notes -------------------------------------------------------------

    def notes(self, since=0):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM notes WHERE updated>=? ORDER BY updated DESC",
                (since,))]

    def note(self, note_id):
        with self.lock:
            r = self.db.execute("SELECT * FROM notes WHERE id=?",
                                (note_id,)).fetchone()
        return dict(r) if r else None

    def save_note(self, note_id, title, body):
        now = int(time.time())
        title = (title or "").strip()[:200]
        body = body or ""
        with self.lock:
            if note_id and self.db.execute("SELECT 1 FROM notes WHERE id=?",
                                           (note_id,)).fetchone():
                self.db.execute("UPDATE notes SET title=?, body=?, updated=?"
                                " WHERE id=?", (title, body, now, note_id))
            else:
                note_id = self.db.execute(
                    "INSERT INTO notes (title, body, created, updated)"
                    " VALUES (?,?,?,?)", (title, body, now, now)).lastrowid
            self.db.commit()
        return note_id

    def delete_note(self, note_id):
        with self.lock:
            self.db.execute("DELETE FROM notes WHERE id=?", (note_id,))
            self.db.commit()

    # --- sensors -----------------------------------------------------------

    def touch_sensor(self, key, model, sid, channel, data, source,
                     readings=None, pinned=None, label=None):
        now = int(time.time())
        with self.lock:
            row = self.db.execute("SELECT pinned FROM sensors WHERE key=?",
                                  (key,)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO sensors (key, model, sid, channel, pinned,"
                    " label, first_heard, last_heard, source)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (key, model, sid, channel, 1 if pinned else 0, label, now,
                     now, source))
                is_pinned = bool(pinned)
            else:
                is_pinned = bool(row["pinned"]) or bool(pinned)
                if pinned and not row["pinned"]:
                    self.db.execute("UPDATE sensors SET pinned=1,"
                                    " label=COALESCE(label,?) WHERE key=?",
                                    (label, key))
            self.db.execute(
                "UPDATE sensors SET data=?, packets=packets+1, last_heard=?,"
                " source=? WHERE key=?", (json.dumps(data), now, source, key))
            if is_pinned:
                for field, value in (readings or {}).items():
                    self.db.execute("INSERT INTO sensor_readings VALUES"
                                    " (?,?,?,?)", (now, key, field, value))
            if now % 97 == 0:               # tidy now and then, not every packet
                self.db.execute("DELETE FROM sensors WHERE pinned=0 AND"
                                " last_heard<?", (now - 7 * 86400,))
                self.db.execute("DELETE FROM sensor_readings WHERE ts<?",
                                (now - 30 * 86400,))
            self.db.commit()

    def set_sensor(self, key, pinned=None, label=None):
        with self.lock:
            if pinned is not None:
                self.db.execute("UPDATE sensors SET pinned=? WHERE key=?",
                                (1 if pinned else 0, key))
            if label is not None:
                self.db.execute("UPDATE sensors SET label=? WHERE key=?",
                                (label.strip() or None, key))
            self.db.commit()

    def sensors(self, since=0):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM sensors WHERE pinned=1 OR last_heard>=?"
                " ORDER BY pinned DESC, last_heard DESC", (since,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["data"] = json.loads(d["data"] or "{}")
            out.append(d)
        return out

    def sensor_history(self, key, field, since):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT ts, value FROM sensor_readings WHERE key=? AND field=?"
                " AND ts>=? ORDER BY ts", (key, field, since))]

    def observe_link(self, a, b, snr=None, rssi=None, kind="direct"):
        """Record that a and b can hear each other. Stored undirected."""
        if not a or not b or a == b:
            return
        a, b = (a, b) if a < b else (b, a)
        now = int(time.time())
        with self.lock:
            row = self.db.execute("SELECT * FROM links WHERE a=? AND b=?",
                                  (a, b)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO links (a,b,kind,snr,rssi,ewma_snr,packets,"
                    "first_seen,last_seen) VALUES (?,?,?,?,?,?,1,?,?)",
                    (a, b, kind, snr, rssi, snr, now, now))
            else:
                ewma = row["ewma_snr"]
                if snr is not None:
                    ewma = snr if ewma is None else round(0.75 * ewma + 0.25 * snr, 2)
                self.db.execute(
                    "UPDATE links SET kind=?, snr=COALESCE(?,snr),"
                    " rssi=COALESCE(?,rssi), ewma_snr=?, packets=packets+1,"
                    " last_seen=? WHERE a=? AND b=?",
                    (kind if row["kind"] != "direct" else row["kind"], snr, rssi,
                     ewma, now, a, b))
            if snr is not None or rssi is not None:
                self.db.execute("INSERT INTO link_samples VALUES (?,?,?,?,?)",
                                (now, a, b, snr, rssi))
            self.db.commit()

    # --- reads -------------------------------------------------------------

    def node(self, num):
        with self.lock:
            r = self.db.execute("SELECT * FROM nodes WHERE num=?",
                                (num,)).fetchone()
        return dict(r) if r else None

    def nodes(self):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM nodes ORDER BY last_heard DESC")]

    def links(self):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM links ORDER BY last_seen DESC")]

    def messages(self, limit=300, source=None):
        sql, args = "SELECT * FROM messages", []
        if source:
            sql += " WHERE source=?"
            args.append(source)
        with self.lock:
            rows = self.db.execute(
                sql + " ORDER BY ts DESC, rowid_ DESC LIMIT ?",
                args + [limit]).fetchall()
        return [dict(r) for r in reversed(rows)]

    def link_history(self, a, b, since):
        a, b = (a, b) if a < b else (b, a)
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT ts, snr, rssi FROM link_samples WHERE a=? AND b=? AND ts>=?"
                " ORDER BY ts", (a, b, since))]

    def telemetry_history(self, num, key, since):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT ts, value FROM telemetry WHERE num=? AND key=? AND ts>=?"
                " ORDER BY ts", (num, key, since))]

    def track(self, num, since):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT ts, lat, lon FROM positions WHERE num=? AND ts>=? ORDER BY ts",
                (num, since))]

    def counts(self):
        with self.lock:
            c = {}
            for name in ("nodes", "messages", "links", "link_samples", "telemetry"):
                c[name] = self.db.execute(
                    "SELECT COUNT(*) FROM %s" % name).fetchone()[0]
            return c

    def export(self):
        return {
            "generated": int(time.time()),
            "nodes": self.nodes(),
            "links": self.links(),
            "messages": self.messages(5000),
        }

    def dump_json(self):
        return json.dumps(self.export(), indent=1)
