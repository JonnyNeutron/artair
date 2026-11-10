"""Wireless sensors heard by rtl_433: weather stations, thermometers, rain
gauges, soil probes, door contacts. Hundreds of cheap 433 and 915 MHz
devices broadcast in the clear, and rtl_433 decodes them from an SDR.

    --source rtl433                          433.92 MHz, the common band
    --source rtl433:915M,dev=1               the 915 MHz ones, second dongle
    --source rtl433,keep=Acurite-Tower:1234  pin your own from the start

You will hear the neighbours too, and every car that drives past announces
its tyre pressures. So Artair only keeps history for sensors you pin as
yours. Everything else sits folded under "others nearby", keeps only its
last reading, and is forgotten after a week of silence. Tyre sensors are
ignored unless you add tpms=1.

Receive only. These devices transmit whether anyone listens or not.
"""

import json
import random
import time

from . import ports
from . import sdr
from . import sources
from .proc import ProcessLink

# Fields that describe the packet rather than the weather.
META = {"time", "model", "id", "channel", "subtype", "mic", "mod", "freq",
        "freq1", "freq2", "rssi", "snr", "noise", "protocol", "flags",
        "message_type", "sequence_num", "button"}

# Plain names for the readings worth plotting, in the order worth showing.
LABELS = [
    ("temperature_C", "Temperature"), ("temperature_F", "Temperature"),
    ("humidity", "Humidity"), ("pressure_hPa", "Pressure"),
    ("wind_avg_km_h", "Wind"), ("wind_avg_m_s", "Wind"),
    ("wind_max_km_h", "Gust"), ("wind_max_m_s", "Gust"),
    ("wind_dir_deg", "Wind from"), ("rain_mm", "Rain total"),
    ("rain_in", "Rain total"), ("moisture", "Soil moisture"),
    ("uv", "UV"), ("light_lux", "Light"), ("battery_ok", "Battery"),
]


def key_for(d):
    parts = [str(d.get("model", "?")), str(d.get("id", ""))]
    if d.get("channel") not in (None, ""):
        parts.append(str(d["channel"]))
    return ":".join(parts)


def readings(d):
    out = {}
    for k, v in d.items():
        if k in META or isinstance(v, bool) and k != "battery_ok":
            continue
        if isinstance(v, (int, float)):
            out[k] = float(v)
    return out


class SensorSource(sdr.LineSource):
    family = "feed"
    transmit = False

    def __init__(self, name, store, link, spec, keep=(), tpms=False):
        super().__init__(name, store, link, spec)
        self.keep = [k for k in keep if k]
        self.tpms = tpms
        self.heard = 0

    def on_line(self, line):
        if not line.startswith("{"):
            return
        try:
            d = json.loads(line)
        except ValueError:
            return
        model = str(d.get("model", ""))
        if not model:
            return
        # rtl_433 names tyre sensors by car maker and says TPMS in "type"
        tyre = "TPMS" in model.upper() or str(d.get("type", "")).upper() == "TPMS"
        if tyre and not self.tpms:
            return
        self.heard += 1
        key = key_for(d)
        pin = any(key == k or key.startswith(k + ":") for k in self.keep)
        self.store.touch_sensor(key, model, str(d.get("id", "")),
                                str(d.get("channel", "")), d, self.name_,
                                readings=readings(d), pinned=pin or None)

    def info(self):
        out = super().info()
        out["sensors_heard"] = self.heard
        return out


class DemoLink(sources.L.Link):
    """Your weather station, a neighbour's, a soil probe, a passing car."""

    def __init__(self):
        self.tick = 0

    def open(self):
        self.tick = 0

    def read(self):
        time.sleep(1.0)
        self.tick += 1
        t = self.tick
        out = []
        if t % 4 == 1:
            out.append({"model": "Acurite-5n1", "id": 1234, "channel": "A",
                        "battery_ok": 1, "temperature_F": round(71 + 3 * random.random(), 1),
                        "humidity": 44 + t % 5, "wind_avg_km_h": round(9 + 4 * random.random(), 1),
                        "wind_dir_deg": 157.5, "rain_in": 1.21})
        if t % 6 == 2:
            out.append({"model": "LaCrosse-TX141THBv2", "id": 77, "channel": 0,
                        "battery_ok": 1, "temperature_C": round(19 + random.random(), 1),
                        "humidity": 61})
        if t % 9 == 3:
            out.append({"model": "Fineoffset-WH51", "id": "0d2f01", "battery_ok": 1,
                        "moisture": 23 + t % 3, "battery_mV": 1500})
        if t % 15 == 7:
            out.append({"model": "Toyota", "type": "TPMS", "id": "f1e2d3c4",
                        "pressure_kPa": 240.0})
        return "".join(json.dumps(x) + "\n" for x in out).encode()

    def describe(self):
        return "demo-sensors"


def _build(rest, name, store):
    head, opt = sources._opts(rest)
    freq = head or opt.get("freq") or "433.92M"
    if freq[-1].isdigit():
        freq += "M"
    argv = ["rtl_433", "-F", "json", "-M", "utc", "-M", "level",
            "-f", freq, "-d", opt.get("dev", "0")]
    if opt.get("gain"):
        argv += ["-g", opt["gain"]]
    link = ProcessLink([argv], folder=opt.get("bin"),
                       label="rtl_433 %s" % freq)
    return SensorSource(name, store, link, "rtl433:" + rest,
                        keep=opt.get("keep", "").split("|"),
                        tpms=opt.get("tpms") in ("1", "yes", "true"))


def register():
    ports.register("rtl433", _build,
                   "wireless sensors through an SDR, receive only: "
                   "rtl433[:FREQ][,dev=1][,keep=MODEL:ID]")
    ports.register(
        "demo-sensors",
        lambda rest, name, store: SensorSource(
            name, store, DemoLink(), "demo-sensors",
            keep=["Acurite-5n1:1234", "Fineoffset-WH51:0d2f01"]),
        "synthetic rtl_433 sensors, no SDR needed")
