"""Reach: the chance a message from this laptop gets to a node right now.

Nobody can measure that directly, so it is built from what Artair does see,
best evidence first:

  1. Your own messages. A direct message that was acknowledged, or failed,
     is the closest thing to a measurement there is. These count most.
  2. Signal. How far above the radio's decode limit you hear that node,
     averaged over the last few hours and allowing for how much it swings.
     A 3 dB margin is taken off because you only ever hear one direction:
     their transmitter, antenna and noise floor are not yours.
  3. Paths. A node you only reach through relays is as likely as the
     weakest chain of hops to it allows.

Then it is discounted for a busy channel and for age. A node not heard for
a day gets no number at all: the honest answer is "no current data".

The decode limit depends on the radio settings. LoRa demodulates below the
noise down to about -2.5 dB per spreading factor step: SF7 about -7.5 dB,
SF11 (Meshtastic LongFast) about -17.5 dB, SF12 about -20 dB. The same
reading can be a sure thing on one network and a coin flip on another.
"""

import math
import time

BROADCAST = 0xFFFFFFFF

MARGIN = 3.0            # dB held back for the direction we cannot hear
WINDOW = 6 * 3600       # signal history used
ACK_WINDOW = 7 * 86400  # message history used
STALE = 24 * 3600       # older than this: no number
JS8_FLOOR = -20.0       # JS8 normal speed decodes to about -24; keep margin

BUCKETS = [(0.8, "likely"), (0.6, "probable"), (0.3, "doubtful"), (0.0, "unlikely")]


def floor_for_sf(sf):
    return -2.5 * (int(sf) - 4)


def phi(z):
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def p_from_signal(mean, sd, n, floor):
    """Chance the next packet clears the decode limit, from a normal fit to
    recent SNR. Few samples means a wide, cautious spread."""
    spread = max(sd, 2.5) if n >= 3 else 4.0
    return phi((mean - floor - MARGIN) / spread)


def bucket(p):
    if p is None:
        return "unknown"
    for cut, name in BUCKETS:
        if p >= cut:
            return name
    return "unlikely"


def _best_paths(root, edges):
    """Most likely route from root to every node: Dijkstra on -log p."""
    import heapq
    best = {root: 1.0}
    heap = [(-1.0, root)]
    while heap:
        negp, n = heapq.heappop(heap)
        p = -negp
        if p < best.get(n, 0) - 1e-12:
            continue
        for m, q in edges.get(n, ()):
            cand = p * q
            if cand > best.get(m, 0):
                best[m] = cand
                heapq.heappush(heap, (-cand, m))
    return best


def estimate(store, nodes, links, roots, floors, now=None):
    """roots: network -> this laptop's node number on it.
    floors: network -> decode limit in dB.
    Returns {num: {p, bucket, basis, why}} and {"a,b": bucket} for links."""
    now = now or time.time()
    net_of = {n["num"]: n.get("network") or "meshtastic" for n in nodes}
    by_num = {n["num"]: n for n in nodes}

    with store.lock:
        sig = {}
        for r in store.db.execute(
                "SELECT a, b, AVG(snr), AVG(snr*snr), COUNT(*) FROM link_samples"
                " WHERE ts>=? AND snr IS NOT NULL GROUP BY a, b",
                (int(now - WINDOW),)):
            a, b, mean, sq, n = r
            sd = math.sqrt(max(0.0, (sq or 0) - mean * mean)) if n > 1 else 0.0
            sig[(a, b)] = (mean, sd, n)
        acks = {r[0]: (r[1] or 0, r[2] or 0) for r in store.db.execute(
            "SELECT dst, SUM(ack=1), SUM(ack=2) FROM messages WHERE outgoing=1"
            " AND dst!=? AND ts>=? GROUP BY dst",
            (BROADCAST, int(now - ACK_WINDOW)))}

    def floor(net):
        return floors.get(net, JS8_FLOOR if net == "js8" else -17.5)

    # Every live link gets its own chance, used for colouring and routing.
    link_p, edges = {}, {}
    for ln in links:
        a, b = ln["a"], ln["b"]
        net = net_of.get(a) or net_of.get(b) or "meshtastic"
        if now - (ln.get("last_seen") or 0) > STALE:
            continue
        s = sig.get((a, b))
        if s:
            p = p_from_signal(s[0], s[1], s[2], floor(net))
        elif ln.get("ewma_snr") is not None:
            p = p_from_signal(ln["ewma_snr"], 0, 1, floor(net))
        elif ln.get("kind") == "path":
            p = 0.7                         # a relay chain we watched work
        else:
            continue
        link_p["%d,%d" % (a, b)] = p
        edges.setdefault(a, []).append((b, p))
        edges.setdefault(b, []).append((a, p))

    paths = {net: _best_paths(r, edges) for net, r in roots.items() if r}
    busy = {}
    for net, r in roots.items():
        me = by_num.get(r) or {}
        cu = me.get("ch_util")
        if cu is not None and cu > 25:
            busy[net] = (max(0.6, 1 - (cu - 25) / 100.0), cu)

    out = {}
    mine = set(roots.values())
    for n in nodes:
        num = n["num"]
        if num in mine:
            continue
        net = net_of[num]
        age = now - (n.get("last_heard") or 0)
        root = roots.get(net)
        why = []
        p, basis = None, "unknown"

        key = (min(root, num), max(root, num)) if root else None
        s = sig.get(key) if key else None
        if net == "tak":
            # IP, not radio: if the phone is still reporting, a message gets
            # there. The age discount below takes care of phones gone quiet.
            p, basis = 0.95, "network"
            why.append("on the TAK network")
        elif s:
            p = p_from_signal(s[0], s[1], s[2], floor(net))
            basis = "signal"
            m = s[0] - floor(net)
            why.append("heard at %.1f dB, %.0f dB %s the decode limit" % (
                s[0], abs(m), "over" if m >= 0 else "under"))
        elif root and paths.get(net, {}).get(num) and num != root:
            p = paths[net][num]
            basis = "path"
            why.append("best relay path")
        elif n.get("hops_away") == 0 and n.get("snr") is not None:
            p = p_from_signal(n["snr"], 0, 1, floor(net))
            basis = "signal"
            why.append("last heard at %.1f dB" % n["snr"])
        elif n.get("hops_away") and age < STALE:
            p = 0.9 ** n["hops_away"] * 0.8
            basis = "hops"
            why.append("%d hop%s away, no signal data" % (
                n["hops_away"], "" if n["hops_away"] == 1 else "s"))

        ok, bad = acks.get(num, (0, 0))
        if ok or bad:
            prior = p if p is not None else 0.5
            k = 3.0 if p is not None else 2.0
            p = (prior * k + ok) / (k + ok + bad)
            basis = "messages"
            why.insert(0, "%d of %d messages delivered this week" % (ok, ok + bad))

        if p is not None and net in busy:
            p *= busy[net][0]
            why.append("channel %.0f%% busy" % busy[net][1])

        if p is not None and age > 3600:
            p *= 0.5 + 0.5 * math.exp(-(age - 3600) / 21600.0)
            why.append("quiet for %s" % _ago(age))

        if age > STALE:
            out[num] = {"p": None, "bucket": "unknown", "basis": "stale",
                        "why": "no current data, last heard %s ago" % _ago(age)}
            continue
        if p is None:
            out[num] = {"p": None, "bucket": "unknown", "basis": "unknown",
                        "why": "no signal data for this node yet"}
            continue
        # Never claim a sure thing either way: radio is radio.
        p = max(0.02, min(0.98, p))
        out[num] = {"p": round(p, 2), "bucket": bucket(p), "basis": basis,
                    "why": "; ".join(why)}

    return out, {k: bucket(v) for k, v in link_p.items()}


def _ago(sec):
    if sec < 3600:
        return "%dm" % (sec // 60)
    if sec < 86400:
        return "%dh" % (sec // 3600)
    return "%dd" % (sec // 86400)
