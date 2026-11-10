"""B-Tech UV-Pro and its relatives over Bluetooth.

READ THIS BEFORE TRUSTING IT.

Meshtastic publishes its Bluetooth interface, so Artair can talk to a node
with confidence. The UV-Pro does not. Everything known about its protocol
comes from people who watched the traffic and worked it out: benlink
(github.com/khusmann/benlink) is the Python reference, and HTCommander
(github.com/Ylianst/HTCommander) is the Windows one. Both are worth reading
before you change anything here.

So this module does not hard-code a protocol it cannot verify. It reads a
profile, and ships with one marked unverified. The workflow is:

    python3 artair.py --ble-scan            find the radio's address
    python3 artair.py --ble-inspect ADDR    dump its GATT table
    edit data/uvpro.json                    fill in what you saw
    python3 artair.py --source uvpro:ADDR,call=N0CALL-7

The GATT dump is the point. A radio whose protocol is not published needs
to be looked at rather than assumed, and guessing UUIDs in source code just
moves the guess somewhere you cannot see it.

What is NOT guesswork, and is why this is still worth having: once you have
the right characteristic, what comes out of it is AX.25. The decoding in
ax25.py is standards-based and correct, so APRS, packet and BBS traffic all
work the moment the link does.
"""

import json
import os

from . import ax25
from . import links as L
from . import ports
from . import sources


# The Nordic UART service is the common serial-over-BLE profile and is a
# reasonable first guess for a radio that presents a serial TNC. It is a
# GUESS. Confirm it with --ble-inspect before believing it.
DEFAULT_PROFILE = {
    "_comment": "Unverified. Confirm with: python3 artair.py --ble-inspect ADDR",
    "verified": False,
    "service": "6e400001-b5a3-f393-e0a9-e50e24dcca9e",
    "write_uuid": "6e400002-b5a3-f393-e0a9-e50e24dcca9e",
    "notify_uuid": "6e400003-b5a3-f393-e0a9-e50e24dcca9e",
    "read_uuid": None,
    "framing": "kiss",
    "mtu": 20,
}

PROFILE_NAME = "uvpro.json"


def profile_path(data_dir):
    return os.path.join(data_dir, PROFILE_NAME)


def load_profile(data_dir):
    """Read the profile, writing the default out the first time so there is
    something on disk to edit rather than a file you have to invent."""
    path = profile_path(data_dir)
    if not os.path.isfile(path):
        try:
            os.makedirs(data_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(DEFAULT_PROFILE, fh, indent=2)
        except OSError:
            return dict(DEFAULT_PROFILE)
        return dict(DEFAULT_PROFILE)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            prof = dict(DEFAULT_PROFILE)
            prof.update(json.load(fh))
            return prof
    except (OSError, ValueError) as exc:
        raise IOError("%s is not readable JSON: %s" % (path, exc))


class UVProLink(L.BLELink):
    """A byte pipe to the radio, chunked to the negotiated MTU.

    Notifications carry the payload directly here rather than signalling a
    read, which is the usual arrangement for a serial-over-BLE profile.
    """

    packetized = True

    def __init__(self, address, profile):
        super().__init__(address, profile["service"], profile["write_uuid"],
                         profile.get("read_uuid"), profile.get("notify_uuid"),
                         drain_on_notify=bool(profile.get("read_uuid")))
        self.mtu = int(profile.get("mtu") or 20)
        self.profile = profile

    def write(self, data):
        for i in range(0, len(data), self.mtu):
            super().write(data[i:i + self.mtu])

    def describe(self):
        return "uvpro:%s" % self.address


class UVProSource(sources.RFSource):
    """The UV-Pro as a KISS TNC. Everything above the link is shared with
    every other radio, which is the whole point of the split."""

    def __init__(self, name, store, address, profile, callsign="", path=None):
        link = UVProLink(address, profile)
        super().__init__(name, store, link, callsign=callsign, path=path,
                         spec="uvpro:%s" % address)
        self.profile = profile
        self.unverified = not profile.get("verified")

    def on_connect(self):
        super().on_connect()
        if self.unverified:
            self.store.event(
                "uvpro_unverified",
                "%s is using an unconfirmed Bluetooth profile. If nothing "
                "decodes, run --ble-inspect and correct data/uvpro.json."
                % self.name_)

    def on_bytes(self, chunk):
        if self.profile.get("framing") == "raw-ax25":
            # Some bridges hand over bare frames with no KISS wrapper.
            self._frame(chunk)
        else:
            super().on_bytes(chunk)

    def write(self, data):
        if self.profile.get("framing") == "raw-ax25":
            # Undo the KISS wrapper the RF layer added.
            got = ax25.KissFramer().feed(data)
            for _p, _c, payload in got:
                self.link.write(payload)
            if got:
                return
        self.link.write(data)


def make_source(data_dir):
    """Return a factory bound to a data directory, so the profile is found."""

    def factory(rest, name, store):
        head, opt = sources._opts(rest)
        address = head.strip()
        if not address:
            raise ValueError(
                "uvpro needs the radio's Bluetooth address, for example "
                "--source uvpro:AA:BB:CC:DD:EE:FF,call=N0CALL-7. Run "
                "--ble-scan to find it.")
        prof = load_profile(data_dir)
        path = [h for h in opt.get("path", "WIDE1-1|WIDE2-1").split("|") if h]
        return UVProSource(name, store, address, prof,
                           callsign=opt.get("call", ""), path=path)

    return factory


def register(data_dir):
    ports.register("uvpro", make_source(data_dir),
                   "a B-Tech UV-Pro over Bluetooth: uvpro:ADDRESS[,call=CALL]")
