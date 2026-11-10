"""Running other programs as links: rtl_fm, multimon-ng, rtl_433.

Artair starts them itself, hidden, and reads what they print. That removes
the extra console windows, and it removes the shell from the middle of the
rtl_fm pipe. Python joins the two processes directly, so there is no
PowerShell to corrupt the audio and no batch file escaping to get wrong.

When one of them stops, the link raises with the last thing it said on
stderr, the source shows that in the interface, and the usual reconnect
loop starts it again.
"""

import atexit
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

from . import links as L

# Places people actually unzip these tools on Windows, checked after PATH.
WINDOWS_DIRS = [r"C:\sdr", r"C:\rtl-sdr", r"C:\rtlsdr", r"C:\multimon-ng",
                r"C:\rtl_433", r"C:\Program Files\rtl_433",
                r"C:\Program Files\multimon-ng", r"C:\direwolf"]

MISSING_HINTS = ("No supported devices", "No matching devices")
BUSY_HINTS = ("usb_claim_interface", "Failed to open rtlsdr",
              "LIBUSB_ERROR_ACCESS", "LIBUSB_ERROR_BUSY")


# Every helper Artair starts, so they can all be stopped when it exits. A
# leftover rtl_fm keeps the dongle, and the next start would find it busy.
_LIVE = set()
_PIDFILE = [None]


def _remember():
    path = _PIDFILE[0]
    if not path:
        return
    try:
        pids = [str(p.pid) for link in list(_LIVE) for p in link.procs
                if p.poll() is None]
        with open(path, "w") as fh:
            fh.write("\n".join(pids))
    except OSError:
        pass


def stop_all():
    for link in list(_LIVE):
        link.close()


atexit.register(stop_all)


def clean_leftovers(data_dir):
    """Stop helpers a previous run left behind, for example after Artair was
    ended from Task Manager. Only processes whose name is one of our tools
    are touched, so a recycled process id is never a risk."""
    _PIDFILE[0] = os.path.join(data_dir, "helpers.pid")
    try:
        pids = [int(x) for x in open(_PIDFILE[0]).read().split()]
    except (OSError, ValueError):
        return 0
    ours = ("rtl_fm", "direwolf", "multimon-ng", "rtl_433")
    killed = 0
    for pid in pids:
        name = _process_name(pid)
        if name and name.lower().replace(".exe", "") in ours:
            try:
                if sys.platform.startswith("win"):
                    subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                   capture_output=True, creationflags=0x08000000)
                else:
                    os.kill(pid, 9)
                killed += 1
            except Exception:
                pass
    try:
        os.remove(_PIDFILE[0])
    except OSError:
        pass
    return killed


def _process_name(pid):
    try:
        if sys.platform.startswith("win"):
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO",
                                  "CSV", "/NH"], capture_output=True, text=True,
                                 creationflags=0x08000000).stdout
            return out.split('","')[0].strip('"') if out.startswith('"') else ""
        with open("/proc/%d/comm" % pid) as fh:
            return fh.read().strip()
    except Exception:
        return ""


def program_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_tool(name, folder=None):
    """Full path to a program, or None. Looks in the folder given with
    bin=, then tools/ next to Artair, then PATH, then the usual spots."""
    exe = name + (".exe" if sys.platform.startswith("win") else "")
    dirs = [d for d in (folder, os.path.join(program_dir(), "tools")) if d]
    for d in dirs:
        for cand in (os.path.join(d, exe), os.path.join(d, name)):
            if os.path.isfile(cand):
                return cand
    hit = shutil.which(name)
    if hit:
        return hit
    if sys.platform.startswith("win"):
        for d in WINDOWS_DIRS:
            if not os.path.isdir(d):
                continue
            for root, _dirs, files in os.walk(d):
                if exe in files:
                    return os.path.join(root, exe)
    return None


def explain(tool, stderr_tail):
    """Turn a dead process's last words into a sentence a person can act on."""
    # Search everything kept: Direwolf's start-up banner can push rtl_fm's
    # one useful line out of a short window.
    text = " ".join(stderr_tail)
    if any(h in text for h in MISSING_HINTS):
        return ("No SDR dongle found. Plug it in and Artair will start it on "
                "its own. If it is plugged in, Windows may need the WinUSB "
                "driver for it (Zadig).")
    if any(h in text for h in BUSY_HINTS):
        return ("The SDR dongle is in use by another program. Each SDR feature needs its "
                "own dongle: if Direwolf or another Artair port already has "
                "dongle 0, add dev=1 to this port. %s" % (stderr_tail[-1]
                                                          if stderr_tail else ""))
    if stderr_tail:
        return "%s stopped: %s" % (tool, stderr_tail[-1])
    return "%s stopped" % tool


class ProcessLink(L.Link):
    """A pipeline of one or more programs. Bytes come from the last one's
    stdout. Each stage is a list of arguments; the first is a tool name
    that find_tool() resolves."""

    def __init__(self, stages, folder=None, label=None, drain=False):
        self.stages = stages
        self.folder = folder
        self.label = label or " | ".join(s[0] for s in stages)
        self.drain = drain          # discard stdout, keep its tail for errors
        self.procs = []
        self.readers = []
        self.q = queue.Queue()
        self.err = []

    def open(self):
        self.close()
        self.q = queue.Queue()
        self.err = []
        self.readers = []
        resolved = []
        for stage in self.stages:
            path = find_tool(stage[0], self.folder)
            if path is None:
                raise IOError(
                    "%s was not found. Install it, or put it in a tools folder "
                    "next to Artair, or add bin=C:\\path\\to\\folder to this "
                    "port." % stage[0])
            resolved.append([path] + list(stage[1:]))

        flags = 0
        if sys.platform.startswith("win"):
            flags = 0x08000000                  # CREATE_NO_WINDOW
        prev = None
        for i, argv in enumerate(resolved):
            p = subprocess.Popen(argv, stdin=prev.stdout if prev else
                                 subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 creationflags=flags, bufsize=0)
            if prev is not None:
                prev.stdout.close()              # the next stage owns it now
            self._drain_err(p, self.stages[i][0])
            self.procs.append(p)
            prev = p
        threading.Thread(target=self._pump, args=(prev.stdout,),
                         daemon=True).start()
        _LIVE.add(self)
        _remember()

    def _drain_err(self, p, tool):
        def run():
            for raw in iter(p.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self.err.append("%s: %s" % (tool, line))
                    del self.err[:-30]
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.readers.append((p, t))

    def _pump(self, out):
        if self.drain:
            tool = self.stages[-1][0]
            try:
                for raw in iter(out.readline, b""):
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        self.err.append("%s: %s" % (tool, line))
                        del self.err[:-30]
            except (OSError, ValueError):
                pass
            self.q.put(None)
            return
        try:
            for chunk in iter(lambda: out.read1(4096) if hasattr(out, "read1")
                              else out.read(4096), b""):
                self.q.put(chunk)
        except (OSError, ValueError):
            pass
        self.q.put(None)

    def read(self):
        try:
            chunk = self.q.get(timeout=0.5)
        except queue.Empty:
            for p in self.procs:
                if p.poll() is not None:
                    raise IOError(self.failure())
            return b""
        if chunk is None:
            raise IOError(self.failure())
        return chunk

    def failure(self):
        """Why the pipeline stopped. A program's last words arrive on a
        separate thread, so give them a moment before reading them."""
        # A program that has exited has said everything it will say; wait
        # for its words to finish arriving before reading them.
        deadline = time.time() + 2.0
        for p, t in list(self.readers):
            if p.poll() is not None:
                t.join(max(0.0, deadline - time.time()))
        return explain(self.label, self.err)

    def alive(self):
        return bool(self.procs) and all(p.poll() is None for p in self.procs)

    def close(self):
        _LIVE.discard(self)
        for p in self.procs:
            try:
                p.kill()
            except Exception:
                pass
        for p in self.procs:
            try:
                p.wait(timeout=3)
            except Exception:
                pass
        self.procs = []
        _remember()

    def describe(self):
        return self.label
