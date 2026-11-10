"""NOAA Weather Radio alerts, decoded off the air with an SDR.

Every NWR transmitter sends a short digital burst before each warning: the
SAME header. It says what the alert is, which counties it covers, when it
was issued and how long it lasts. A weather radio uses it to decide whether
to sound. Artair uses it the same way, with no internet: it shows a strip
across the top while a warning is active for your counties and nothing at
all otherwise.

    rtl_fm  ->  multimon-ng -a EAS  ->  Artair

    --source noaa:162.550                       every alert this transmitter sends
    --source noaa:162.550,same=048299|048053    only alerts for these counties
    --source noaa:162.550,dev=1,gain=40         second dongle, fixed gain

A SAME header looks like this:

    ZCZC-WXR-TOR-048053+0030-3121845-KEWX/NWS-
         org event counties  length issued  sender

County codes are six digits: a part-of-county digit (0 for all of it), the
state FIPS and the county FIPS. 048299 is all of Llano County, Texas. Find
yours at https://www.weather.gov/nwr/counties.
"""

import hashlib
import os
import re
import time
from datetime import datetime, timedelta, timezone

from . import ports
from . import sdr
from . import sources
from .proc import ProcessLink

EVENTS = {
    # warnings and emergencies
    "TOR": "Tornado Warning", "SVR": "Severe Thunderstorm Warning",
    "FFW": "Flash Flood Warning", "FLW": "Flood Warning",
    "EWW": "Extreme Wind Warning", "HWW": "High Wind Warning",
    "WSW": "Winter Storm Warning", "BZW": "Blizzard Warning",
    "HUW": "Hurricane Warning", "TRW": "Tropical Storm Warning",
    "SSW": "Storm Surge Warning", "CFW": "Coastal Flood Warning",
    "DSW": "Dust Storm Warning", "FRW": "Fire Warning",
    "FSW": "Flash Freeze Warning", "FZW": "Freeze Warning",
    "ISW": "Ice Storm Warning", "SMW": "Special Marine Warning",
    "TSW": "Tsunami Warning", "AVW": "Avalanche Warning",
    "EQW": "Earthquake Warning", "VOW": "Volcano Warning",
    "HMW": "Hazardous Materials Warning", "NUW": "Nuclear Power Plant Warning",
    "RHW": "Radiological Hazard Warning", "CDW": "Civil Danger Warning",
    "LEW": "Law Enforcement Warning", "SPW": "Shelter in Place Warning",
    "EVI": "Evacuation Immediate", "CEM": "Civil Emergency Message",
    "LAE": "Local Area Emergency", "TOE": "911 Telephone Outage Emergency",
    "CAE": "Child Abduction Emergency", "BLU": "Blue Alert",
    "EAN": "Emergency Action Notification",
    # watches
    "TOA": "Tornado Watch", "SVA": "Severe Thunderstorm Watch",
    "FFA": "Flash Flood Watch", "FLA": "Flood Watch",
    "HWA": "High Wind Watch", "WSA": "Winter Storm Watch",
    "HUA": "Hurricane Watch", "TRA": "Tropical Storm Watch",
    "SSA": "Storm Surge Watch", "CFA": "Coastal Flood Watch",
    "TSA": "Tsunami Watch", "AVA": "Avalanche Watch",
    # statements
    "SVS": "Severe Weather Statement", "SPS": "Special Weather Statement",
    "FFS": "Flash Flood Statement", "FLS": "Flood Statement",
    "HLS": "Hurricane Statement", "MWS": "Marine Weather Statement",
    # tests and housekeeping
    "RWT": "Required Weekly Test", "RMT": "Required Monthly Test",
    "NPT": "National Periodic Test", "DMO": "Practice/Demo Warning",
    "ADR": "Administrative Message", "NMN": "Network Message Notification",
    "NIC": "National Information Center",
}

ORIGINATORS = {"WXR": "National Weather Service", "CIV": "Civil authorities",
               "EAS": "Broadcast station", "PEP": "Primary Entry Point"}

TESTS = {"RWT", "RMT", "NPT", "DMO", "ADR", "NMN", "NIC"}
EMERGENCY = {"EAN", "EVI", "CEM", "CDW", "SPW", "LAE", "HMW", "NUW", "RHW",
             "LEW", "TOE", "CAE", "BLU"}

PARTS = {0: "", 1: "northwest ", 2: "north ", 3: "northeast ", 4: "west ",
         5: "central ", 6: "east ", 7: "southwest ", 8: "south ",
         9: "southeast "}

HEADER = re.compile(r"ZCZC-([A-Z]{3})-([A-Z0-9]{3})-((?:\d{6}-?)+)\+(\d{4})"
                    r"-(\d{7})-([^-]{1,8})-?")

NOAA_FREQS = ["162.400", "162.425", "162.450", "162.475", "162.500",
              "162.525", "162.550"]

_FIPS = {}


def fips_names():
    if not _FIPS:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "same_fips.csv")
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("#") or "," not in line:
                        continue
                    code, rest = line.rstrip("\n").split(",", 1)
                    name, _, st = rest.rpartition(",")
                    _FIPS[code] = (name, st)
        except OSError:
            pass
    return _FIPS


def area_name(code):
    """'048299' -> 'Llano County, TX'. Unknown codes come back as is."""
    part, ssccc = int(code[0]), code[1:]
    if ssccc == "00000":
        return "the whole country"
    hit = fips_names().get(ssccc)
    if not hit:
        return code
    name, st = hit
    if ssccc.endswith("000"):
        return "all of %s" % name
    return "%s%s, %s" % (PARTS.get(part, ""), name, st)


def severity(event):
    """By what the code means, not how it is spelled: TOR and SVR are
    warnings that do not end in W. The last letter is only a fallback for
    codes newer than this table."""
    if event in TESTS:
        return "test"
    name = EVENTS.get(event, "")
    if event in EMERGENCY or name.endswith("Warning") or name.endswith("Immediate"):
        return "warning"
    if name.endswith("Watch"):
        return "watch"
    if name.endswith("Statement"):
        return "statement"
    if not name:
        return {"W": "warning", "E": "warning", "A": "watch",
                "S": "statement"}.get(event[-1:], "other")
    return "other"


def parse(header, now=None):
    """A SAME header -> dict, or None if it does not hold together. The
    header carries no year, so the issue time is placed in the year that
    puts it nearest to now."""
    m = HEADER.search(header.strip())
    if not m:
        return None
    org, event, locs, purge, issued, sender = m.groups()
    now = now or datetime.now(timezone.utc)
    try:
        jday, hh, mm = int(issued[:3]), int(issued[3:5]), int(issued[5:7])
        if not (1 <= jday <= 366 and hh < 24 and mm < 60):
            return None
        best = None
        for year in (now.year - 1, now.year, now.year + 1):
            t = (datetime(year, 1, 1, tzinfo=timezone.utc)
                 + timedelta(days=jday - 1, hours=hh, minutes=mm))
            if best is None or abs(t - now) < abs(best - now):
                best = t
        dur = timedelta(hours=int(purge[:2]), minutes=int(purge[2:]))
    except ValueError:
        return None
    codes = [c for c in locs.split("-") if c]
    return {
        "id": hashlib.sha1(m.group(0).encode()).hexdigest()[:16],
        "header": m.group(0),
        "org": org, "originator": ORIGINATORS.get(org, org),
        "event": event, "event_name": EVENTS.get(event, "Alert %s" % event),
        "severity": severity(event),
        "areas": codes,
        "area_names": [area_name(c) for c in codes],
        "issued": int(best.timestamp()),
        "expires": int((best + dur).timestamp()),
        "sender": sender.strip(),
    }


def matches(alert, wanted):
    """Does this alert cover any county in wanted? An empty filter means
    'everything this transmitter sends', which for a single NWR station is
    already a handful of nearby counties."""
    if not wanted:
        return True
    for code in alert["areas"]:
        ssccc = code[1:]
        for w in wanted:
            w = w[-5:]
            if ssccc == w or ssccc == "00000":
                return True
            if ssccc.endswith("000") and ssccc[:2] == w[:2]:
                return True                 # statewide
    return False


class AlertSource(sdr.LineSource):
    """Reads multimon-ng's EAS lines. Receive only, by nature."""

    family = "feed"
    transmit = False

    def __init__(self, name, store, link, spec, wanted=(), freq=None):
        super().__init__(name, store, link, spec)
        self.wanted = [w for w in wanted if w]
        self.freq = freq
        self.heard = 0

    def on_line(self, line):
        if not line.startswith("EAS"):
            return
        body = line.partition(":")[2].strip()
        if body.startswith("NNNN"):
            return                          # end of message, nothing to do
        if "(part)" in line:
            return
        a = parse(body)
        if not a:
            self.store.event("decode_error", "%s: bad SAME header %s"
                             % (self.name_, body[:60]))
            return
        self.heard += 1
        a["ours"] = 1 if matches(a, self.wanted) else 0
        if self.store.add_alert(a, self.name_):
            self.store.event("alert", "%s: %s for %s" % (
                self.name_, a["event_name"], "; ".join(a["area_names"])))
        self.store.add_packet(self.name_, {"src": a["sender"],
                                           "frame_type": "SAME"},
                              {"kind": "alert"}, "SAME %s %s, %s" % (
                                  a["event"], a["event_name"],
                                  ", ".join(a["area_names"])))

    def info(self):
        d = super().info()
        d["freq"] = self.freq
        d["counties"] = [area_name("0" + w[-5:]) for w in self.wanted]
        return d


# --- demo -------------------------------------------------------------------

class DemoLink(sources.L.Link):
    """A weekly test, then a severe thunderstorm warning for the demo area,
    so the strip has something to show."""

    def __init__(self):
        self.t0 = 0
        self.sent = set()

    def open(self):
        self.t0 = time.time()
        self.sent = set()

    def read(self):
        time.sleep(1.0)
        now = datetime.now(timezone.utc)
        stamp = now.strftime("%j%H%M")
        out = []
        el = time.time() - self.t0
        if el > 3 and "rwt" not in self.sent:
            self.sent.add("rwt")
            out.append("EAS: ZCZC-WXR-RWT-048053-048299+0015-%s-KEWX/NWS-" % stamp)
        if el > 8 and "svr" not in self.sent:
            self.sent.add("svr")
            # Llano and Burnet counties, which the demo mesh sits in
            out.append("EAS: ZCZC-WXR-SVR-048299-048053+0045-%s-KEWX/NWS-" % stamp)
            out.append("EAS: NNNN")
        return ("\n".join(out) + "\n").encode() if out else b""

    def describe(self):
        return "demo-noaa"


# --- registration -----------------------------------------------------------

def _build(rest, name, store):
    head, opt = sources._opts(rest)
    freq = (head or opt.get("freq") or "162.550").rstrip("Mm")
    try:
        mhz = float(freq)
    except ValueError:
        raise ValueError("noaa: needs a frequency such as 162.550")
    if not 162.3 < mhz < 162.6:
        raise ValueError("%s MHz is not a NOAA Weather Radio channel. They are "
                         "%s." % (freq, ", ".join(NOAA_FREQS)))
    rate = "22050"
    rtl = ["rtl_fm", "-f", "%sM" % freq, "-M", "fm", "-s", rate,
           "-E", "dc", "-g", opt.get("gain", "40"),
           "-p", opt.get("ppm", "0"), "-d", opt.get("dev", "0"), "-"]
    mm = ["multimon-ng", "-q", "-a", "EAS", "-t", "raw", "-"]
    link = ProcessLink([rtl, mm], folder=opt.get("bin"),
                       label="rtl_fm %s MHz | multimon-ng" % freq)
    wanted = [w.strip() for w in opt.get("same", "").split("|")]
    return AlertSource(name, store, link, "noaa:" + rest, wanted, freq)


def register():
    ports.register("noaa", _build,
                   "NOAA Weather Radio alerts through an SDR, receive only: "
                   "noaa:162.550[,same=048299|048053][,dev=1]")
    ports.register(
        "demo-noaa",
        lambda rest, name, store: AlertSource(
            name, store, DemoLink(), "demo-noaa",
            [w for w in sources._opts(rest)[1].get("same", "").split("|")],
            "162.400"),
        "a synthetic weather alert, no SDR needed")
