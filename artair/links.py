"""Physical links. Bytes in, bytes out, nothing about what they mean.

Separating this from the protocol is what lets one Bluetooth implementation
serve both a Meshtastic node and a UV-Pro, and lets a KISS TNC arrive over
serial or TCP without writing the framing twice.
"""

import socket
import time


class Link:
    """Every link is a byte pipe that can be reopened after it dies."""

    packetized = False      # True when read() returns whole messages

    def open(self):
        raise NotImplementedError

    def read(self):
        """Return bytes, possibly empty. Raise to trigger a reconnect."""
        raise NotImplementedError

    def write(self, data):
        pass

    def close(self):
        pass

    def describe(self):
        return self.__class__.__name__


class SerialLink(Link):
    def __init__(self, port, baud=115200):
        self.port, self.baud, self.ser = port, int(baud), None

    def open(self):
        import serial          # vendored, imported late so TCP needs nothing
        self.ser = serial.Serial(self.port, self.baud, timeout=0.4,
                                 exclusive=True)
        time.sleep(0.2)
        self.ser.reset_input_buffer()

    def read(self):
        return self.ser.read(4096)

    def write(self, data):
        if self.ser:
            self.ser.write(data)

    def close(self):
        if self.ser:
            self.ser.close()
            self.ser = None

    def describe(self):
        return "serial:%s@%d" % (self.port, self.baud)


class TCPLink(Link):
    def __init__(self, host, port):
        self.host, self.port, self.sock = host, int(port), None

    def open(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=8)
        self.sock.settimeout(0.5)

    def read(self):
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return b""
        if not data:
            raise IOError("peer closed connection")
        return data

    def write(self, data):
        if self.sock:
            self.sock.sendall(data)

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def describe(self):
        return "tcp:%s:%d" % (self.host, self.port)


# --- Bluetooth --------------------------------------------------------------

BLE_HELP = ("Bluetooth needs the bleak package, which Artair does not vendor "
            "because it is a compiled dependency that differs on every "
            "platform. Install it with:  pip install bleak")


class BLELink(Link):
    """Generic GATT link: write to one characteristic, read from another,
    with a third that notifies when something is waiting.

    Meshtastic and the UV-Pro both fit this shape; only the UUIDs differ.
    bleak is asynchronous and Artair's sources are threads, so each link
    owns a private event loop rather than imposing asyncio on the program.
    """

    packetized = True

    def __init__(self, address, service, write_uuid, read_uuid=None,
                 notify_uuid=None, drain_on_notify=True):
        self.address = address
        self.service = service
        self.write_uuid = write_uuid
        self.read_uuid = read_uuid
        self.notify_uuid = notify_uuid
        self.drain_on_notify = drain_on_notify
        self.loop = None
        self.client = None
        self.queue = []
        self.wake = False

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def open(self):
        try:
            import asyncio
            from bleak import BleakClient
        except ImportError:
            raise IOError(BLE_HELP)
        import asyncio
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.client = BleakClient(self.address, timeout=20.0)
        self._run(self.client.connect())
        if not self.client.is_connected:
            raise IOError("could not connect to %s" % self.address)

        def on_notify(_handle, data):
            if self.drain_on_notify and self.read_uuid:
                self.wake = True        # a counter, not the payload
            else:
                self.queue.append(bytes(data))

        if self.notify_uuid:
            self._run(self.client.start_notify(self.notify_uuid, on_notify))
        self.wake = True                # drain whatever queued before we came

    def read(self):
        import asyncio
        if not self.client:
            raise IOError("not connected")
        out = []
        if self.queue:
            out, self.queue = self.queue, []
        elif self.wake and self.read_uuid:
            self.wake = False
            # Read until the device gives us an empty packet: that is how
            # Meshtastic signals the backlog is drained.
            for _ in range(64):
                chunk = bytes(self._run(self.client.read_gatt_char(self.read_uuid)))
                if not chunk:
                    break
                out.append(chunk)
        else:
            self._run(asyncio.sleep(0.25))
        if out and not self.client.is_connected:
            raise IOError("bluetooth link dropped")
        return out

    def write(self, data):
        if self.client:
            self._run(self.client.write_gatt_char(self.write_uuid, data,
                                                  response=True))

    def close(self):
        try:
            if self.client and self.client.is_connected:
                self._run(self.client.disconnect())
        except Exception:
            pass
        finally:
            self.client = None
            if self.loop:
                self.loop.close()
                self.loop = None

    def describe(self):
        return "ble:%s" % self.address


def scan(seconds=6.0):
    """List nearby Bluetooth devices, so you can find an address without
    leaving the program. Returns [] with a note if bleak is missing."""
    try:
        import asyncio
        from bleak import BleakScanner
    except ImportError:
        return {"error": BLE_HELP, "devices": []}
    try:
        loop = asyncio.new_event_loop()
        found = loop.run_until_complete(BleakScanner.discover(timeout=seconds))
        loop.close()
        return {"devices": [{"address": d.address, "name": d.name or "",
                             "rssi": getattr(d, "rssi", None)} for d in found]}
    except Exception as exc:
        return {"error": str(exc), "devices": []}


def inspect(address):
    """Dump a device's GATT table. This exists because working out which
    characteristic a radio uses is otherwise guesswork, and a radio whose
    protocol is not published needs to be looked at rather than assumed."""
    try:
        import asyncio
        from bleak import BleakClient
    except ImportError:
        return {"error": BLE_HELP, "services": []}
    try:
        import asyncio
        loop = asyncio.new_event_loop()

        async def go():
            async with BleakClient(address, timeout=20.0) as c:
                out = []
                for s in c.services:
                    out.append({
                        "uuid": str(s.uuid), "description": s.description,
                        "characteristics": [
                            {"uuid": str(ch.uuid),
                             "properties": list(ch.properties),
                             "description": ch.description}
                            for ch in s.characteristics],
                    })
                return out

        services = loop.run_until_complete(go())
        loop.close()
        return {"services": services}
    except Exception as exc:
        return {"error": str(exc), "services": []}
