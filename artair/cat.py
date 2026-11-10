"""Radio control: Kenwood CAT, as spoken by the (u)SDX and most of the QRP
world, plus hamlib's rigctld for when something else owns the serial port.

Unlike the UV-Pro, none of this is guesswork. The uSDX firmware emulates a
Kenwood TS-480, and that command set is published: an ASCII command, some
parameters, a semicolon. FA sets the frequency, MD sets the mode, IF asks
for everything at once, TX and RX key the transmitter.

A word about who owns the port, because it is the thing that actually bites
people. A serial device has one owner. If Artair holds /dev/ttyUSB0 then
WSJT-X, fldigi and Direwolf cannot have it, and if one of them got there
first Artair will fail to open it. The fix is hamlib: run rigctld once, let
it own the radio, and point everything at it.

    rigctld -m 2014 -r /dev/ttyUSB0 -s 38400
    python3 artair.py --source rigctl:127.0.0.1:4532

Model 2014 is Kenwood TS-480 in hamlib, which is what the uSDX answers as.
"""

import time

from . import links as L
from . import ports
from . import sources


# --- band plan --------------------------------------------------------------

# Only the HF bands a five-band QRP rig is likely to have. Each entry is
# (name, low Hz, high Hz, phone allowed). 30m is data and CW only, which is
# worth encoding rather than remembering: it is the band an APRS-minded
# operator is most likely to reach for and the easiest one to get wrong.
BANDS = [
    ("160m", 1800000, 2000000, True),
    ("80m", 3500000, 4000000, True),
    ("60m", 5330500, 5406400, True),
    ("40m", 7000000, 7300000, True),
    ("30m", 10100000, 10150000, False),
    ("20m", 14000000, 14350000, True),
    ("17m", 18068000, 18168000, True),
    ("15m", 21000000, 21450000, True),
    ("12m", 24890000, 24990000, True),
    ("10m", 28000000, 29700000, True),
]

# Dial frequencies a comms hub actually wants. Mode is the dial mode, which
# for the data ones means upper sideband with the modem doing the work.
PRESETS = [
    ("HF APRS 30m", 10147600, "USB", "300 baud packet, the main HF APRS channel"),
    ("HF APRS 20m", 14105000, "USB", "secondary, quieter"),
    ("JS8Call 40m", 7078000, "USB", "keyboard to keyboard, weak signal"),
    ("JS8Call 30m", 10130000, "USB", ""),
    ("JS8Call 20m", 14078000, "USB", ""),
    ("FT8 40m", 7074000, "USB", ""),
    ("FT8 30m", 10136000, "USB", ""),
    ("FT8 20m", 14074000, "USB", ""),
    ("WSPR 30m", 10138700, "USB", "propagation beacon"),
    ("QRP CW 40m", 7030000, "CW", "QRP calling frequency"),
    ("QRP CW 30m", 10106000, "CW", "QRP calling frequency"),
    ("QRP CW 20m", 14060000, "CW", "QRP calling frequency"),
    ("QRP SSB 40m", 7285000, "LSB", "QRP calling frequency"),
    ("QRP SSB 20m", 14285000, "USB", "QRP calling frequency"),
]

MODES = {1: "LSB", 2: "USB", 3: "CW", 4: "FM", 5: "AM", 6: "DATA",
         7: "CW-R", 9: "DATA-R"}
MODE_NUMS = {v: k for k, v in MODES.items()}


def band_for(hz):
    for name, lo, hi, phone in BANDS:
        if lo <= hz <= hi:
            return {"name": name, "low": lo, "high": hi, "phone": phone}
    return None


def check(hz, mode):
    """What is wrong with tuning here, in one sentence, or ''.

    This is advice, not enforcement. It does not know your licence class or
    your country, so it flags the two mistakes that are the same everywhere:
    transmitting outside a band, and phone on a band that does not allow it.
    """
    b = band_for(hz)
    if not b:
        return ("%.6f MHz is not inside an amateur band. Check before you "
                "transmit." % (hz / 1e6))
    if not b["phone"] and mode in ("LSB", "USB", "AM", "FM"):
        return "%s is CW and data only. Voice is not permitted here." % b["name"]
    return ""


# --- Kenwood CAT ------------------------------------------------------------

class CatFramer:
    """Kenwood replies end with a semicolon and nothing else."""

    def __init__(self):
        self.buf = ""

    def feed(self, chunk):
        self.buf += chunk.decode("ascii", "replace")
        out = []
        while ";" in self.buf:
            one, _, self.buf = self.buf.partition(";")
            one = one.strip()
            if one:
                out.append(one)
        if len(self.buf) > 256:
            self.buf = ""            # nothing sane is that long
        return out


def parse_if(body):
    """The IF reply, which is every important thing in one string.

    Firmware varies, so this reads by offset and tolerates a short answer
    rather than refusing anything that is not exactly a TS-480.
    """
    if len(body) < 30:
        return {}
    out = {}
    try:
        out["freq"] = int(body[0:11])
    except ValueError:
        return {}
    try:
        out["rit_hz"] = int(body[16:21])
        out["rit"] = body[21] == "1"
        out["xit"] = body[22] == "1"
        out["tx"] = body[26] == "1"
        out["mode"] = MODES.get(int(body[27]), "?")
        out["vfo"] = "B" if body[28] == "1" else "A"
        out["split"] = body[30] == "1" if len(body) > 30 else False
    except (ValueError, IndexError):
        pass
    return out


class CATSource(sources.Source):
    """A radio you can steer. It polls rather than streams, because a
    Kenwood only speaks when spoken to."""

    family = "radio"

    def __init__(self, name, store, link, spec=None, poll=1.0):
        super().__init__(name, store, link, spec)
        self.framer = CatFramer()
        self.poll = poll
        self.last_poll = 0
        self.radio = {"freq": 0, "mode": "", "tx": False, "vfo": "A",
                      "smeter": None, "id": "", "band": "", "warning": ""}
        self.presets = PRESETS
        # After a command, replies already in flight still describe the old
        # setting. Ignore them for a moment, or the display jumps back and,
        # worse, the band check for PTT reads the old frequency.
        self.hold_until = 0
        self.commanded_hz = None

    HOLD = 1.5

    def _hold(self):
        self.hold_until = time.time() + self.HOLD

    def _holding(self):
        return time.time() < self.hold_until

    def _rig_said_freq(self, hz):
        if self._holding():
            return
        self.radio["freq"] = hz
        self.commanded_hz = None          # the rig has spoken since

    def _ptt_check(self):
        """Refuse to key up unless every frequency the radio might be on
        is inside a ham band: the one it last reported and the one it was
        last told to go to."""
        for hz in (self.radio["freq"], self.commanded_hz):
            if hz is not None and not band_for(hz):
                raise ValueError(check(hz, self.radio["mode"]) or
                                 "%s is outside the amateur bands; not "
                                 "transmitting." % (hz,))

    def on_connect(self):
        self.framer = CatFramer()
        self.link.write(b"AI0;")      # do not volunteer updates, we poll
        self.link.write(b"ID;")
        self.last_poll = 0

    def on_bytes(self, chunk):
        for msg in self.framer.feed(chunk):
            self._reply(msg)

    def _reply(self, msg):
        cmd, body = msg[:2].upper(), msg[2:]
        if cmd == "IF":
            got = parse_if(body)
            if got and not self._holding():
                freq = got.pop("freq")
                self.radio.update(got)
                self._rig_said_freq(freq)
                self._annotate()
        elif cmd == "FA":
            try:
                self._rig_said_freq(int(body))
                self._annotate()
            except ValueError:
                pass
        elif cmd == "MD":
            if not self._holding():
                self.radio["mode"] = MODES.get(int(body[0]) if body[:1].isdigit()
                                               else 0, "?")
                self._annotate()
        elif cmd == "SM":
            try:
                self.radio["smeter"] = int(body[1:])
            except ValueError:
                pass
        elif cmd == "ID":
            self.radio["id"] = body

    def _annotate(self):
        b = band_for(self.radio["freq"])
        self.radio["band"] = b["name"] if b else ""
        self.radio["warning"] = check(self.radio["freq"], self.radio["mode"])

    def on_idle(self):
        now = time.time()
        if now - self.last_poll >= self.poll:
            self.last_poll = now
            self.link.write(b"IF;")
            self.link.write(b"SM0;")

    # --- control -----------------------------------------------------------

    def set_freq(self, hz):
        hz = int(hz)
        if not 100000 <= hz <= 500000000:
            raise ValueError("%d Hz is not a frequency this radio can reach."
                             % hz)
        self.link.write(("FA%011d;" % hz).encode())
        self._hold()
        self.commanded_hz = hz
        self.radio["freq"] = hz
        self._annotate()
        return self.radio

    def set_mode(self, mode):
        num = MODE_NUMS.get((mode or "").upper())
        if not num:
            raise ValueError("Unknown mode %r. Try one of %s."
                             % (mode, ", ".join(sorted(MODE_NUMS))))
        self.link.write(("MD%d;" % num).encode())
        self._hold()
        self.radio["mode"] = mode.upper()
        self._annotate()
        return self.radio

    def set_ptt(self, on):
        """Key or unkey. Transmitting is the one thing here that can cause
        real trouble, so a frequency outside a band refuses rather than
        warns."""
        if on:
            self._ptt_check()
        self.link.write(b"TX;" if on else b"RX;")
        self._hold()
        self.radio["tx"] = bool(on)
        return self.radio

    def info(self):
        d = super().info()
        d["radio"] = dict(self.radio)
        return d


# --- hamlib rigctld ---------------------------------------------------------

class RigctldSource(CATSource):
    """The same panel, but hamlib owns the serial port so WSJT-X, fldigi and
    Direwolf can have the radio at the same time."""

    def __init__(self, name, store, host, port):
        super().__init__(name, store, L.TCPLink(host, port),
                         "rigctl:%s:%d" % (host, int(port)))
        self.lines = ""

    def on_connect(self):
        self.lines = ""
        self.last_poll = 0

    def on_bytes(self, chunk):
        self.lines += chunk.decode("ascii", "replace")
        while "\n" in self.lines:
            one, _, self.lines = self.lines.partition("\n")
            one = one.strip()
            if not one or one.startswith("RPRT"):
                continue
            if self._holding():
                continue                  # an answer from before the command
            if one.isdigit():
                # rigctld answers with bare numbers and no labels. A reply to
                # m is the mode then its bandwidth, so a number in the middle
                # is a filter width, not a dial setting. Anything below 100
                # kHz that is not 0 or 1 is therefore ignored rather than
                # guessed at.
                v = int(one)
                if v >= 100000:
                    self._rig_said_freq(v)
                    self._annotate()
                elif v in (0, 1):
                    self.radio["tx"] = bool(v)
            elif one.upper() in MODE_NUMS or one.upper() in ("PKTUSB", "PKTLSB"):
                self.radio["mode"] = one.upper().replace("PKT", "")
                self._annotate()

    def on_idle(self):
        now = time.time()
        if now - self.last_poll >= self.poll:
            self.last_poll = now
            self.link.write(b"f\nm\nt\n")

    def set_freq(self, hz):
        hz = int(hz)
        self.link.write(("F %d\n" % hz).encode())
        self._hold()
        self.commanded_hz = hz
        self.radio["freq"] = hz
        self._annotate()
        return self.radio

    def set_mode(self, mode):
        mode = (mode or "").upper()
        if mode not in MODE_NUMS:
            raise ValueError("Unknown mode %r." % mode)
        self.link.write(("M %s 0\n" % mode).encode())
        self._hold()
        self.radio["mode"] = mode
        self._annotate()
        return self.radio

    def set_ptt(self, on):
        if on:
            self._ptt_check()
        self.link.write(b"T 1\n" if on else b"T 0\n")
        self._hold()
        self.radio["tx"] = bool(on)
        return self.radio


# --- registration -----------------------------------------------------------

def _usdx(rest, name, store):
    head, opt = sources._opts(rest)
    dev, baud = sources._dev_baud(head, 38400)
    if not dev:
        raise ValueError("usdx needs a serial device, e.g. "
                         "usdx:/dev/ttyUSB0@38400")
    return CATSource(name, store, L.SerialLink(dev, baud),
                     "usdx:%s@%d" % (dev, baud),
                     poll=float(opt.get("poll", 1.0)))


def _rigctl(rest, name, store):
    head, _opt = sources._opts(rest)
    host, _, port = head.partition(":")
    return RigctldSource(name, store, host or "127.0.0.1", int(port or 4532))


ports.register("usdx", _usdx,
               "a (u)SDX or any Kenwood-CAT rig: usdx:DEV[@baud]")
ports.register("cat", _usdx,
               "the same thing under a neutral name: cat:DEV[@baud]")
ports.register("rigctl", _rigctl,
               "a rig via hamlib rigctld, shareable: rigctl:HOST[:PORT]")
