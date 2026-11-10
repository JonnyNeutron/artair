"""One HTML file you can hand to somebody after an exercise.

No external assets, no javascript, no network. It opens on any machine.
"""

import html
import time

from . import analysis

CSS = """
body{background:#f6f4ef;color:#1d2321;font:15px/1.55 Charter,Georgia,serif;
 margin:0;padding:40px 28px;}
main{max-width:52rem;margin:0 auto;}
h1{font-size:30px;margin:0 0 4px;letter-spacing:-.01em;}
h2{font-size:18px;margin:34px 0 10px;border-bottom:1px solid #cfc9bd;
 padding-bottom:5px;font-weight:600;}
p.sub{color:#5d635f;margin:0 0 6px;}
table{border-collapse:collapse;width:100%;font-size:13.5px;}
th{text-align:left;font-weight:600;border-bottom:1px solid #cfc9bd;padding:5px 8px;}
td{padding:5px 8px;border-bottom:1px solid #e6e1d7;vertical-align:top;}
td.n{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;
 text-align:right;white-space:nowrap;}
.tag{font-size:11.5px;padding:1px 6px;border-radius:9px;border:1px solid;}
.strong{color:#1f5c3a;border-color:#9dc4ad;background:#e6f1e9;}
.fair{color:#66521a;border-color:#d2c08a;background:#f6f0dd;}
.marginal{color:#8a3d1c;border-color:#dfab90;background:#f9ebe3;}
.stale,.lost{color:#5d635f;border-color:#cfc9bd;background:#efece5;}
.warn{border-left:3px solid #a8452a;padding:8px 12px;background:#f9ebe3;margin:8px 0;}
.msg{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;}
footer{margin-top:36px;color:#5d635f;font-size:12.5px;}
"""


def _t(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "never"


def _name(n):
    return n.get("long_name") or n.get("short_name") or n.get("node_id") or "!%08x" % n["num"]


def build(app, hours=12):
    now = int(time.time())
    since = now - int(hours * 3600)
    nodes = app.store.nodes()
    links = app.store.links()
    root = app.root_node()
    sm = analysis.summary(nodes, links, app.local_nodes() or root)
    by_num = {n["num"]: n for n in nodes}
    msgs = [m for m in app.store.messages(4000) if m["ts"] >= since]

    def nm(num):
        n = by_num.get(num)
        return _name(n) if n else "!%08x" % (num or 0)

    out = ["<!doctype html><meta charset=utf-8><title>Artair after action report</title>",
           "<style>%s</style><main>" % CSS]
    out.append("<h1>After action report</h1>")
    out.append("<p class=sub>%s to %s &nbsp;&middot;&nbsp; local node %s</p>"
               % (_t(since), _t(now), nm(root)))

    c = sm["counts"]
    out.append("<h2>Network at close</h2><table>")
    out.append("<tr><th>Nodes heard</th><td class=n>%d</td>"
               "<th>Reachable from local</th><td class=n>%d</td></tr>" %
               (len(nodes), c["reachable"]))
    out.append("<tr><th>Live links</th><td class=n>%d</td>"
               "<th>Unreachable nodes</th><td class=n>%d</td></tr>" %
               (c["live_links"], c["unreachable"]))
    out.append("<tr><th>Messages in window</th><td class=n>%d</td>"
               "<th>Degraded links</th><td class=n>%d</td></tr>" %
               (len(msgs), c["degraded_links"]))
    out.append("</table>")

    if sm["single_points_of_failure"]:
        out.append("<h2>Single points of failure</h2>")
        for r in sm["single_points_of_failure"]:
            names = ", ".join(html.escape(i["name"]) for i in r["isolates"])
            out.append("<div class=warn><b>%s</b> carries the only path to %s.</div>"
                       % (html.escape(r["name"]), names))

    out.append("<h2>Nodes</h2><table><tr><th>Node</th><th>Hardware</th>"
               "<th>Hops</th><th>SNR</th><th>Battery</th><th>Last heard</th></tr>")
    for n in nodes:
        h = sm["hops"].get(str(n["num"]))
        out.append("<tr><td>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td>"
                   "<td class=n>%s</td><td class=n>%s</td></tr>" % (
                       html.escape(_name(n)), html.escape(n.get("hw") or ""),
                       h if h is not None else "unreachable",
                       n.get("snr") if n.get("snr") is not None else "",
                       ("%d%%" % n["battery"]) if n.get("battery") is not None else "",
                       _t(n.get("last_heard"))))
    out.append("</table>")

    out.append("<h2>Links</h2><table><tr><th>Path</th><th>Health</th><th>Mean SNR</th>"
               "<th>Packets</th><th>Last heard</th></tr>")
    for ln in sorted(sm["links"], key=lambda l: -(l["last_seen"] or 0)):
        out.append("<tr><td>%s &rarr; %s</td><td><span class='tag %s'>%s</span></td>"
                   "<td class=n>%s</td><td class=n>%d</td><td class=n>%s</td></tr>" % (
                       html.escape(nm(ln["a"])), html.escape(nm(ln["b"])),
                       ln["health"], ln["health"],
                       ln["ewma_snr"] if ln["ewma_snr"] is not None else "",
                       ln["packets"] or 0, _t(ln["last_seen"])))
    out.append("</table>")

    alerts = [x for x in app.store.alerts(since) if x["severity"] != "test"]
    if alerts:
        out.append("<h2>Weather and civil alerts</h2><table><tr><th>Alert</th>"
                   "<th>Areas</th><th>Issued</th><th>Until</th></tr>")
        for x in reversed(alerts):
            out.append("<tr><td>%s%s</td><td>%s</td><td class=n>%s</td>"
                       "<td class=n>%s</td></tr>" % (
                           html.escape(x["event_name"]),
                           "" if x["ours"] else " (outside your counties)",
                           html.escape("; ".join(x["areas"])),
                           _t(x["issued"]), _t(x["expires"])))
        out.append("</table>")

    notes = [n for n in app.store.notes(since) if (n["body"] or "").strip()]
    if notes:
        out.append("<h2>Notes</h2>")
        for n in reversed(notes):
            out.append("<h3 style='font-size:15px;margin:14px 0 2px'>%s</h3>"
                       "<p class=sub>last edited %s</p><pre class=msg "
                       "style='white-space:pre-wrap'>%s</pre>" % (
                           html.escape(n["title"] or "Untitled"),
                           _t(n["updated"]), html.escape(n["body"])))

    out.append("<h2>Message log</h2>")
    if not msgs:
        out.append("<p class=sub>No traffic in this window.</p>")
    else:
        out.append("<table>")
        for m in msgs:
            out.append("<tr><td class=n>%s</td><td>%s</td><td class=msg>%s</td></tr>"
                       % (_t(m["ts"]), html.escape(nm(m["src"])),
                          html.escape(m["body"] or "")))
        out.append("</table>")

    out.append("<footer>Generated by Artair on %s. Times are local to the machine "
               "that produced this file.</footer></main>" % _t(now))
    return "".join(out)
