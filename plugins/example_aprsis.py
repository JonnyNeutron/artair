"""An example comms port plugin. Copy this to start your own.

This one connects to APRS-IS, the internet backbone, which is useful for
testing the APRS panels indoors with real traffic before you take a radio
outside. It is receive-only on purpose: gating internet traffic onto RF is
a thing you should decide to do deliberately, with a proper igate, not a
thing a dashboard plugin does as a side effect.

    python3 artair.py --source aprsis:N0CALL,filter=r/30.50/-98.82/50

The filter is APRS-IS server-side filter syntax. r/lat/lon/km is a radius.
"""

import socket

from artair import ax25, links, ports, sources


class APRSISLink(links.Link):
    """A line-oriented TCP feed. APRS-IS sends TNC2 text, not KISS, so this
    link converts to AX.25 frames and hands them over packetized."""

    packetized = True

    def __init__(self, call, filt, host="rotate.aprs2.net", port=14580):
        self.call, self.filt = call.upper(), filt
        self.host, self.port, self.sock = host, int(port), None
        self.buf = b""

    def open(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=10)
        self.sock.settimeout(0.5)
        # Passcode -1 is the read-only login. Anything else would let this
        # transmit, which is not what this plugin is for.
        self.sock.sendall(("user %s pass -1 vers Artair 1.0 filter %s\r\n"
                           % (self.call, self.filt)).encode())

    def read(self):
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return []
        if not data:
            raise IOError("APRS-IS closed the connection")
        self.buf += data
        out = []
        while b"\n" in self.buf:
            line, _, self.buf = self.buf.partition(b"\n")
            line = line.strip()
            if not line or line.startswith(b"#"):
                continue
            frame = _tnc2_to_ax25(line.decode("utf-8", "replace"))
            if frame:
                out.append(ax25.kiss_wrap(frame))
        return out

    def write(self, data):
        pass                      # receive-only, deliberately

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def describe(self):
        return "aprsis:%s" % self.call


def _tnc2_to_ax25(line):
    """'SRC>DST,PATH:info' back into a real AX.25 frame, so everything
    downstream sees the same shape it would off the air."""
    head, _, info = line.partition(":")
    if not info:
        return None
    src, _, rest = head.partition(">")
    hops = rest.split(",")
    dst = hops[0] if hops else "APRS"
    path = [h for h in hops[1:] if not h.startswith("qA")]
    try:
        return ax25.encode_ui(src, dst, path, info)
    except Exception:
        return None


def build(rest, name, store):
    head, opt = sources._opts(rest)
    if not head:
        raise ValueError("aprsis needs a callsign, e.g. aprsis:N0CALL")
    link = APRSISLink(head, opt.get("filter", "m/50"),
                      opt.get("host", "rotate.aprs2.net"),
                      opt.get("port", 14580))
    # No callsign passed to the source: receive-only ports must not transmit.
    return sources.RFSource(name, store, link, callsign="",
                            spec="aprsis:%s" % head)


ports.register("aprsis", build,
               "APRS-IS, receive only: aprsis:CALL[,filter=r/lat/lon/km]")
