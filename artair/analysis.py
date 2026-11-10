"""The questions you actually ask off grid.

Not "is node 7 alive" but "can I still reach the north site, and what breaks
first if the ridge relay drops".
"""

import time

FRESH = 15 * 60      # heard within this window: the link counts as live
STALE = 60 * 60      # heard within this window: degraded but not written off


# HF is a different scale. JS8 decodes down to about -24 dB in a 2.5 kHz
# window and stations are heard minutes apart, not seconds, so the same
# numbers that mean a dying LoRa link mean a solid HF path.
HF = {"fresh": 60 * 60, "stale": 6 * 60 * 60, "strong": -10, "fair": -18}
LORA = {"fresh": FRESH, "stale": STALE, "strong": 6, "fair": 1}


def grade(link, now=None):
    now = now or time.time()
    t = HF if link.get("kind") == "hf" else LORA
    age = now - (link.get("last_seen") or 0)
    if age > t["stale"]:
        return "lost"
    snr = link.get("ewma_snr")
    if age > t["fresh"]:
        return "stale"
    if snr is None:
        return "fair"
    if snr >= t["strong"]:
        return "strong"
    if snr >= t["fair"]:
        return "fair"
    return "marginal"


def build_graph(links, now=None):
    now = now or time.time()
    adj = {}
    for ln in links:
        if grade(ln, now) == "lost":
            continue
        adj.setdefault(ln["a"], set()).add(ln["b"])
        adj.setdefault(ln["b"], set()).add(ln["a"])
    return adj


def reachable(adj, root):
    seen, order, queue = {root: 0}, [root], [root]
    while queue:
        nxt = []
        for n in queue:
            for m in adj.get(n, ()):
                if m not in seen:
                    seen[m] = seen[n] + 1
                    order.append(m)
                    nxt.append(m)
        queue = nxt
    return seen


def articulation_points(adj, root):
    """Nodes whose loss splits the graph. Iterative DFS, no recursion limits."""
    if root not in adj:
        return set()
    disc, low, parent = {}, {}, {root: None}
    cuts, timer = set(), [0]
    stack = [(root, iter(sorted(adj[root])))]
    disc[root] = low[root] = timer[0]
    timer[0] += 1
    root_children = 0
    while stack:
        node, it = stack[-1]
        advanced = False
        for nb in it:
            if nb not in disc:
                parent[nb] = node
                disc[nb] = low[nb] = timer[0]
                timer[0] += 1
                if node == root:
                    root_children += 1
                stack.append((nb, iter(sorted(adj.get(nb, ())))))
                advanced = True
                break
            if nb != parent.get(node):
                low[node] = min(low[node], disc[nb])
        if not advanced:
            stack.pop()
            if stack:
                up = stack[-1][0]
                low[up] = min(low[up], low[node])
                if up != root and low[node] >= disc[up]:
                    cuts.add(up)
    if root_children > 1:
        cuts.add(root)
    return cuts


VROOT = -1   # stands for "this laptop", joined to every local radio


def summary(nodes, links, root):
    """root is this laptop's node on each network it is attached to. One
    number still works. Every local node hangs off a virtual root so one
    pass answers reachability and failure points for all networks at once,
    without ever pretending the networks are connected to each other."""
    now = time.time()
    roots = [r for r in (root if isinstance(root, (list, tuple)) else [root]) if r]
    adj = build_graph(links, now)
    for r in roots:
        adj.setdefault(VROOT, set()).add(r)
        adj.setdefault(r, set()).add(VROOT)
    if roots:
        hops = {n: d - 1 for n, d in reachable(adj, VROOT).items() if n != VROOT}
        cuts = articulation_points(adj, VROOT) - {VROOT} - set(roots)
    else:
        hops, cuts = {}, set()
    root = roots[0] if roots else 0

    by_num = {n["num"]: n for n in nodes}

    # The link graph only knows about paths Artair has actually measured. Plenty
    # of nodes are heard perfectly well without ever producing a measurable
    # link, especially on a busy mesh or through MQTT. If we heard it recently,
    # it is reachable, and the device's own hop count is the best number we
    # have.
    heard_only = {}
    for n in nodes:
        num = n["num"]
        if num in hops or num in roots:
            continue
        if now - (n.get("last_heard") or 0) > STALE:
            continue
        h = n.get("hops_away")
        heard_only[num] = h if h is not None else 1
    hops = dict(hops)
    hops.update(heard_only)
    graded = []
    for ln in links:
        g = grade(ln, now)
        graded.append(dict(ln, health=g, age=int(now - (ln["last_seen"] or 0))))

    orphans = [n["num"] for n in nodes
               if n["num"] not in roots and n["num"] not in hops]
    silent = [n["num"] for n in nodes if n["num"] in heard_only]

    risks = []
    for num in sorted(cuts):
        behind = _cut_off_by(adj, VROOT, num)
        if not behind:
            continue
        risks.append({
            "num": num,
            "name": _name(by_num.get(num), num),
            "isolates": [{"num": b, "name": _name(by_num.get(b), b)}
                         for b in sorted(behind)],
        })
    risks.sort(key=lambda r: -len(r["isolates"]))

    return {
        "root": root,
        "roots": roots,
        "hops": {str(k): v for k, v in hops.items()},
        "links": graded,
        "orphans": orphans,
        "single_points_of_failure": risks,
        "heard_without_path": silent,
        "counts": {
            "reachable": max(0, len(hops) - sum(1 for r in roots if r in hops)),
            "unreachable": len(orphans),
            "live_links": sum(1 for g in graded if g["health"] in
                              ("strong", "fair", "marginal")),
            "degraded_links": sum(1 for g in graded if g["health"] in
                                  ("marginal", "stale")),
        },
    }


def _cut_off_by(adj, root, removed):
    trimmed = {n: {m for m in nb if m != removed}
               for n, nb in adj.items() if n != removed}
    still = reachable(trimmed, root) if root in trimmed else {root: 0}
    return [n for n in adj if n not in (removed, root, VROOT)
            and n not in still]


def _name(node, num):
    if node:
        return node.get("long_name") or node.get("short_name") or "!%08x" % num
    return "!%08x" % num
