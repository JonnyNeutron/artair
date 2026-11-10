# Artair

An off-grid comms hub that runs on the laptop in your bag.

![Artair showing a mesh colored by the chance a message gets through](docs/screen-dark.png)

Plug in a Meshtastic or MeshCore node, join Reticulum, add an SDR or a
radio, and Artair puts everything on one map. Every node is colored by
the chance a message from you actually gets there, and one sentence at
the top tells you what breaks next. No Docker, no database server, no
internet.

New here? **[QUICKSTART.md](QUICKSTART.md)** gets you from download to a
working map in about ten minutes.

## What it talks to

| Network | How it connects | What you get |
|---|---|---|
| Meshtastic | USB, wifi, Bluetooth | nodes, links, telemetry, channel and direct messages with acks |
| MeshCore | USB, wifi, Bluetooth (companion firmware) | contacts, repeater paths, channel and direct messages with acks |
| Reticulum | rnsd, Sideband or MeshChat on the same machine | LXMF peers, encrypted direct messages with delivery receipts |
| APRS / AX.25 | KISS TNC, Direwolf, an RTL-SDR | stations, positions, messages, a raw packet monitor |
| JS8Call | JS8Call's TCP API | HF stations on the map, @group channels and direct messages |
| Winlink | Pat | email over radio: inbox, compose, connect |
| ATAK, WinTAK, iTAK | Cursor on Target, LAN multicast or a TAK Server | every node on the phones, the phones in Artair, All Chat |
| NOAA Weather Radio | an RTL-SDR, rtl_fm and multimon-ng | a red strip while a warning covers your counties |
| Wireless sensors | an RTL-SDR and rtl_433 | your weather station, rain gauge and soil probes |
| HF rigs | uSDX or any Kenwood CAT rig, hamlib rigctld | frequency, mode and PTT control (PTT needs your callsign) |
| ADS-B | dump1090 | aircraft on the map |

Plus a Notes tab for writing things down, kept on the laptop and folded
into the after action report.

## What it tells you

**Can I reach it?** Every pin, row and link is colored by one thing: the
chance a message from this laptop gets to that node right now. Cyan
likely, blue probable, amber doubtful, orange unlikely, grey no current
data. It comes from your own delivery history first, then how far above
the decode limit you hear the node, then the relay path to it. Click any
node for the number and the reason. See [Reach](#reach).

**What breaks next.** Node counts are easy. The question in the field is
whether you can still get to the north site. Artair works out the graph of
live links, finds the nodes everything else depends on, and says so in
words: *Ridge Relay carries the only path to North Site.* You want to know
that before the relay's battery dies, not after.

**Links, not just nodes.** A link is recorded whenever Artair sees an
unrelayed packet, a neighbor report or a traceroute. Each keeps a smoothed
SNR, a packet count and its full history, so you can see when a path
started going bad instead of guessing.

**Maps that keep working.** Every tile you look at is saved, a topo layer
is one click away, and an .mbtiles file next to Artair means it never
touches the network at all. See [Maps](#maps).

**Three themes for real conditions.** Dark is deep navy and dim for indoors
and evenings. Day uses solid white panels, heavy text and no transparency,
so it holds up in direct sun. Night vision is red on black and keeps your
eyes dark adapted. The button at the bottom cycles them, and Artair
remembers your pick.

![The same screen in the day theme](docs/screen-day.png)

**An after action report.** One self-contained HTML file with the summary,
node and link tables, alerts, notes and the message log. No scripts, no
outside files. It opens on any machine and you can hand it to someone.

## Install

Python 3.9 or newer. Nothing else is required; pyserial is already in
`vendor/`.

**Windows:** run `Install-Artair.bat` once. It installs the optional
packages, makes your `my-setup.txt`, and puts an Artair icon on the
desktop. After that the icon is the whole launcher.

**macOS and Linux:**

```
python3 artair.py
```

**No Python at all:** download a ready-made build for Windows, macOS or
Linux from the Releases page. Unzip it, rename `my-setup.example.txt` to
`my-setup.txt`, and run Artair.

To try it with no radios: `Artair-Demo.bat` on Windows, or

```
python3 artair.py --source demo --source demo-meshcore --source demo-js8 \
    --source demo-tak --source demo-noaa --source demo-sensors --data demodata
```

The demo keeps its own database, so it never mixes with your real history.

## Find what you need

Inside Artair, press **?** at the bottom of the map for a quick reference
that works offline: what each part of the screen means, the map symbols,
the line to add for each piece of gear, and fixes for the usual problems.

| I want to | Do this | Read |
|---|---|---|
| Start everything from one icon | `Install-Artair.bat` once, then edit `my-setup.txt` | [The setup file](#the-setup-file) |
| See it work with no hardware | `Artair-Demo.bat` | [Install](#install) |
| Plug in a Meshtastic node | `usb` in my-setup.txt | [Comms ports](#comms-ports) |
| Plug in a MeshCore node | `meshcore:COM4` | [MeshCore](#meshcore) |
| Talk to Sideband or MeshChat users | `rns` | [Reticulum](#reticulum) |
| Hear APRS with an SDR | `aprs-sdr:144.39` | [The RF side](#the-rf-side) |
| Send messages on HF | start JS8Call, then `js8call` | [JS8Call](#js8call) |
| Put every radio on ATAK phones | `tak` | [TAK](#tak) |
| Know if a message will get through | look at the pin color | [Reach](#reach) |
| Send and get Winlink email | `pat http`, then `pat` | [Winlink](#winlink) |
| Get weather warnings with no internet | `noaa:162.550,same=YOURCOUNTY` | [Weather alerts](#weather-alerts) |
| Read my weather station | `rtl433` and pin it | [Sensors](#sensors) |
| Control the uSDX | `usdx:COM5@38400` | [The RF side](#the-rf-side) |
| Have maps with no internet | drop an .mbtiles file next to Artair | [Maps](#maps) |
| Write something down | the Notes tab | [Notes](#notes) |
| Hand someone a summary | the Report button | |

A tab only appears when something that feeds it is attached, so a plain
Meshtastic setup shows Nodes, Links, Chat and Notes and nothing else.

## The setup file

`my-setup.txt` sits next to `artair.py` and is the command line written
down, one piece of gear per line. A `#` turns a line off. Save it, close
Artair, and open it again from the icon.

```
usb                              Meshtastic on whatever COM port it gets
aprs-sdr:144.39,gain=40,dev=0    APRS off an RTL-SDR; Artair runs rtl_fm and Direwolf
rns,name=Base Laptop             Reticulum
tak,relay=meshtastic             ATAK phones on the same network
# js8call                        turned off
--callsign N0CALL-9              any other option, as on the command line
```

`my-setup.example.txt` has a commented line for every kind of gear.

Artair starts its helper programs hidden and stops them when you close its
window, so an SDR is never left held by a stray rtl_fm. If something does
get left behind after a crash, the next start cleans it up. Opening Artair
while it is already running just brings up the running copy. With no
console window, startup messages go to `artair.log` in the data folder.

## Comms ports

A port is named the way a URL is. `--list-ports` prints every one that is
registered, including anything a plugin added.

```
python3 artair.py                          find a node on USB automatically
python3 artair.py --source /dev/ttyUSB0    a specific serial device
python3 artair.py --source COM5            same thing on Windows
python3 artair.py --source tcp:192.168.1.50   a node with wifi enabled
python3 artair.py --source ble:AA:BB:CC:DD:EE:FF   a node over Bluetooth
python3 artair.py --source usb             a Meshtastic node, whatever COM port it gets
python3 artair.py --source aprs-sdr:144.39 APRS from an RTL-SDR, rtl_fm and Direwolf run for you
python3 artair.py --source meshcore:COM4  a MeshCore companion node on USB
python3 artair.py --source rns            Reticulum, see below
python3 artair.py --source demo            a synthetic mesh, no hardware
python3 artair.py --source demo-meshcore   a synthetic MeshCore mesh
python3 artair.py --source demo-rf         synthetic APRS, no radio
```

Auto-detect assumes a USB node is Meshtastic, because that was all Artair
spoke at first. A MeshCore node needs the `meshcore:` prefix.

Radio ports carry AX.25 and need a callsign before they will transmit:

```
python3 artair.py --callsign N0CALL-9 \
    --source kiss-tcp:127.0.0.1:8001        Direwolf, or a TNC on the network
python3 artair.py --source kiss:/dev/ttyUSB1@9600,call=N0CALL-9
python3 artair.py --source uvpro:AA:BB:CC:DD:EE:FF,call=N0CALL-7
```

Options go after a comma: `call=` sets the callsign for that port alone and
`path=WIDE1-1|WIDE2-1` sets the digipeater path. Ports run side by side, so
a mesh node and a radio in the same window is the normal arrangement:

```
python3 artair.py --source /dev/ttyUSB0 --source kiss-tcp:127.0.0.1:8001 \
                 --callsign N0CALL-9
```

### Writing your own port

Drop a `.py` file in `plugins/` that calls `ports.register()`. There is a
working example in `plugins/example_aprsis.py` that pulls live APRS traffic
off the internet, which is a good way to fill the panels with real data
before you take a radio outside. A plugin that fails to load is reported
and skipped rather than stopping the program.

## Reach

Every pin, row and line is colored by one thing: the chance a message
from this laptop gets to that node right now. Cyan likely (80% or better),
blue probable, amber doubtful, orange unlikely (under 30%), grey no
current data. Shape says which network a node is on. Click a node for the
number and what it is based on.

It is an estimate built from what Artair can see, best evidence first:

1. **Your own messages.** Direct messages to that node this week that were
   acknowledged or failed. These outweigh everything else.
2. **Signal.** How far above the radio's decode limit you hear the node over
   the last six hours, allowing for how much it swings. The limit depends
   on the spreading factor: about -17.5 dB on Meshtastic LongFast, -7.5 dB
   at SF7, which is why the same SNR can be a sure thing on one network and
   a coin flip on another. 3 dB is held back because you only hear one
   direction.
3. **Paths.** A node reached through relays is no better than its weakest
   chain of hops.

Then it is discounted for a busy channel and for silence. After a day with
nothing heard, the node gets no number at all. What it cannot know:
terrain between you, their antenna, their noise floor, and anything that
changed since the last packet. Treat it as a guide, not a guarantee.

## MeshCore

MeshCore is a different LoRa mesh from Meshtastic. It routes direct
messages along learned paths instead of flooding everything, and its
repeaters are separate devices from the radios people carry. The two do not
hear each other, and Artair does not bridge them. They share the map but not
the chat: each network has its own channel in the Chat tab, and a direct
message always goes out on the network the other node lives on.

```
python3 artair.py --source meshcore:COM4              USB
python3 artair.py --source meshcore-tcp:192.168.1.60  wifi companion firmware
python3 artair.py --source meshcore-ble:AA:BB:CC:DD:EE:FF
python3 artair.py --source meshcore:COM4,channel=1    talk on a channel other than Public
```

The node has to be running **companion** firmware (USB, BLE or wifi
flavour), the same firmware the phone app talks to. Repeater and room server
firmware has no client interface. Close the phone app or the MeshCore web
client first; a companion only talks to one client at a time. Bluetooth on
Windows usually needs the radio paired in Settings first, using the PIN the
radio shows or the default 123456.

What you get:

- **Contacts become nodes.** Repeaters, companions, room servers and sensors,
  with the hop count the radio has learned and a position if they share one.
  Contacts the radio has not heard from in days keep their real last-heard
  time instead of looking fresh because Artair just asked.
- **Repeater paths become links.** Most MeshCore traffic is encrypted, but
  the path every flooded packet took is not. Artair reads it off each packet
  the radio hears, so you see which repeater you are actually hearing a
  network through, and the headline tells you when one repeater is the only
  way to reach part of the mesh.
- **Messages with delivery state.** Direct messages show sending, delivered,
  or failed, from the radio's own acknowledgement. Channel messages land in
  the Public channel (or whichever you picked).
- **Every packet in the monitor.** The Packets tab shows MeshCore frames with
  type, path, SNR and RSSI. Filter on MeshCore to see just those.

Limits worth knowing: MeshCore text is capped at 150 bytes (less on a
channel, because your name rides along), and only nodes in the radio's
contact list can be messaged directly. If someone is missing, have them send
an advert.

## Reticulum

Reticulum is a full network stack rather than a radio, and it runs over
almost anything: an RNode, a LoRa board, wifi, packet radio, a serial cable,
the internet. Artair joins it as an LXMF client, which is the message format
Sideband, NomadNet and MeshChat all use, so you can message anyone running
those.

```
pip install rns lxmf
python3 artair.py --source rns
python3 artair.py --source "rns,name=Base Laptop"
python3 artair.py --source rns:C:\Users\you\.reticulum-field
```

Artair uses your normal Reticulum configuration in `~/.reticulum`. If rnsd,
Sideband or MeshChat is already running on the machine, Artair joins its
shared instance rather than starting a second copy, so the interfaces you
already set up just work. Pass a folder after `rns:` to use a different
config.

What you get:

- **Peers from announces.** Anyone announcing an LXMF address shows up with
  their display name and hop count. Direct neighbors are drawn as links.
- **Encrypted direct messages with receipts.** Delivered means the other end
  confirmed it. If Artair has not seen someone's announce yet, it asks the
  network for a path and sends when one comes back.
- **Positions from Sideband.** If a Sideband user shares location in their
  messages, they appear on the map.

Artair keeps its own Reticulum identity in `data/reticulum/identity`. Back
that file up if you want your address to survive a reinstall. There is no
broadcast channel on Reticulum, so the Chat tab only offers people.

## JS8Call

JS8Call sends keyboard to keyboard text over HF and gets through at signal
levels where voice is long gone. Artair does not run the modem or touch the
rig for it: JS8Call does all of that, and Artair talks to JS8Call's API.

In JS8Call, open Settings, Reporting, and turn on **Enable TCP Server API**
and **Accept TCP Requests** (port 2442). Then:

```
python3 artair.py --source js8call
python3 artair.py --source js8call,group=@MAGNET     your group as the channel
python3 artair.py --source js8call:192.168.1.40      JS8Call on another machine
```

JS8 shows up as another network in Chat. Its channel is @ALLCALL, or the
group you name, and any station you have heard in the last six hours can be
messaged directly. Messages say **sent** rather than delivered, because
plain JS8 messages have no receipt. Heartbeats, SNR reports and other
automatic traffic go to the Packets tab, not Chat.

Stations you hear are listed under **HF stations** in Nodes, folded so they
do not bury your mesh, and drawn on the map at the centre of their grid
square with a dotted outline, because a four character grid is about 70 by
100 miles. The map never zooms out to fit them. The faint dotted lines from
you to them are a live picture of where the band is open.

If Artair's Radio tab also controls the rig, point both at hamlib's rigctld
(in JS8Call: Settings, Radio, "Hamlib NET rigctl") so they share the port.

## TAK

Artair is a bridge to ATAK, WinTAK and iTAK over Cursor on Target. It adds
no tab of its own. Phones on the same network see every node Artair knows
about, from every radio, and the phones show up in Artair as another
network.

    --source tak                          LAN multicast, nothing to set up
    --source tak,iface=192.168.137.1      choose the network card
    --source tak,server=10.0.0.5:8087     a TAK Server, plain TCP
    --source tak,relay=meshtastic         mirror All Chat and the mesh channel
    --source tak,share=meshcore|js8       only send these networks out
    --source tak,friendly=MAG|N0NETC      names drawn friendly in ATAK

- **Out:** nodes with a position, heard in the last two hours, go out every
  30 seconds. Remarks carry the network, last heard, and the chance a
  message from Artair gets there. They go stale in ATAK five minutes after
  Artair stops, so a dead laptop never leaves a map that looks current.
- **Friend or unknown:** only names that start with a `friendly=` entry, and
  the laptop itself, are drawn friendly. Everything else is unknown.
- **Chat:** All Chat Rooms is the TAK channel in Chat. With `relay=`, it is
  mirrored with that network's channel both ways, one line every 8 seconds
  at most, trimmed to 200 characters. A line in All Chat starting with
  `@NAME` goes as a direct message to that node instead. Raw CoT never goes
  over a radio.
- **Meshtastic ATAK plugin:** if your phones already run it, leave Meshtastic
  out of `share=` or every Meshtastic node shows twice.
- **Windows:** allow the firewall prompt on private networks. If phones on
  Wi-Fi see nothing, the access point is probably dropping multicast. Run
  the laptop as a hotspot, or point both at a TAK Server with `server=`.
  If the laptop has VPN or virtual adapters, set `iface=` to the address of
  the card the phones are on.

TLS TAK Servers (port 8089, client certificates) are not supported yet.

## Winlink

[Pat](https://getpat.io) is the Winlink client: it keeps the mailbox, knows
your callsign and Winlink password, and connects over telnet, packet, ARDOP
or VARA. Artair gives it a Mail tab through Pat's local web API.

```
pat http                                   leave this running
python3 artair.py --source pat
python3 artair.py --source pat,connect=telnet   preselect a connect alias
```

**Write** puts a message in the outbox. Nothing transmits until you press
**Connect**, which sends the outbox and picks up new mail through the alias
you picked. Sessions over HF can take minutes; the tab shows how long it has
been running and what came of the last one. New mail puts a count on the
tab. Attachments stay in Pat; open them there.

## Weather alerts

Every NOAA Weather Radio transmitter sends a short digital header before each
warning: what it is, which counties, and for how long. Artair decodes it
off the air with an RTL-SDR, so it works when the internet and the cell
network do not.

You need `rtl_fm` (from the rtl-sdr tools) and
[multimon-ng](https://github.com/EliasOenal/multimon-ng). Put them on your
PATH, in a `tools` folder next to Artair, or point at them with `bin=`.
Artair starts and stops them itself, hidden, and joins the two without a
shell in between, so there is no PowerShell pipe problem.

```
python3 artair.py --source noaa:162.550,same=048299|048053
python3 artair.py --source noaa:162.400,dev=1,gain=40,bin=C:\sdr
```

`same=` lists your counties as six digit SAME codes; find yours at
weather.gov/nwr/counties. Leave it off to see everything your transmitter
sends. While a warning is active for those counties a red strip runs across
the top (amber for a watch); click it for every active alert. Weekly tests
and statements are logged quietly in Packets, and every non-test alert goes
into the after action report.

**One dongle, one frequency.** An RTL-SDR listening to 144.39 for APRS
cannot also listen to 162.55. Give each SDR job its own dongle and pick it
with `dev=0`, `dev=1` and so on. If a dongle is busy, the port's chip says
so in those words.

## Sensors

Cheap weather stations, thermometers, rain gauges and soil probes broadcast
on 433 or 915 MHz, and [rtl_433](https://github.com/merbanan/rtl_433)
decodes hundreds of them.

```
python3 artair.py --source rtl433,dev=1
python3 artair.py --source rtl433:915M,dev=1
python3 artair.py --source rtl433,keep=Acurite-5n1:1234
```

You will hear the neighbors too. Sensors show at the bottom of Nodes: the
ones you have pinned as yours, then a folded "others nearby" list with a
**Pin** button on each. Only pinned sensors keep a reading history; the rest
keep their last reading and are forgotten after a week of silence. Tire
pressure sensors from passing cars are ignored unless you add `tpms=1`.
Click a sensor for its readings and a 24 hour graph, and to rename it.

## Notes

The Notes tab is a plain notebook that is always there. It saves as you type
and never leaves the laptop. **Insert time** starts a new line with the time,
which turns a note into a running log:

```
1402 lost contact with ridge relay
1410 swapped panel cable, back at 13.9 V
```

Notes edited during the report window are included in the after action
report.

## The RF side

Everything above the link is shared. APRS, plain packet, BBS traffic and
Winlink are all AX.25 with different things in the information field, so
they are decoded once and the panels filter what they want. The decoder
handles uncompressed and compressed positions, Mic-E, messages, status,
objects and weather.

**Packets** is the monitor: every frame the radio heard, decoded or not.
That last part matters, because an undecoded frame is usually the first
sign of what is actually wrong.

**APRS** lists stations with their last position and comment, and holds the
message log. APRS messages are acknowledged by number, so an outgoing one
shows whether it was answered. Messages addressed to your callsign are
acked automatically; messages addressed to anyone else are not, because
acking other people's traffic is how you become the station everyone
complains about.

APRS and Meshtastic stay separate on the map, drawn as diamonds and circles.
There is no bridge between them and that is deliberate. APRS on 144.39 is
licensed traffic with your callsign on it and Meshtastic is unlicensed ISM;
an accidental gateway puts unattended third party traffic out over your
call.

### The UV-Pro, honestly

Meshtastic publishes its Bluetooth interface. The UV-Pro does not.
Everything known about its protocol was worked out by watching the traffic,
and the two references worth reading are
[benlink](https://github.com/khusmann/benlink) and
[HTCommander](https://github.com/Ylianst/HTCommander).

Rather than hard-code UUIDs that cannot be verified, `artair/uvpro.py`
reads `data/uvpro.json` and ships a profile marked unverified. The workflow:

```
python3 artair.py --ble-scan               find the radio's address
python3 artair.py --ble-inspect ADDRESS    dump its GATT table
                                           edit data/uvpro.json
python3 artair.py --source uvpro:ADDRESS,call=N0CALL-7
```

Once the link is right, everything above it already works, because AX.25 is
a published standard and that part is not guesswork. If frames arrive but
nothing decodes, set `"framing": "raw-ax25"` in the profile: some bridges
hand over bare frames with no KISS wrapper.

Radio control, meaning VFO, channel and scan, is not implemented. It needs
the radio's command opcodes, which are the part of the protocol that is
least documented, and a control panel that silently does nothing is worse
than one that is absent. The GATT inspector is there so you can work them
out; benlink is where to look first.

Every source reconnects on its own. Unplugging the node, letting the battery
die, or driving out of wifi range does not need a restart.

## Maps

Artair draws from Esri by default, street and topo. Switch provider with
`--tiles`:

```
python3 artair.py --tiles esri        street and topo, the default
python3 artair.py --tiles satellite   aerial imagery
python3 artair.py --tiles carto       plainer street map
python3 artair.py --tiles osm         OpenStreetMap and OpenTopoMap
```

Every tile you look at is saved to disk, so the areas you actually use keep
working with the wifi off. Press **Offline** to prove it before you leave.

**Map terms are yours to follow.** Each provider has its own terms of use,
and using its tiles through Artair is between you and that provider. The
Esri presets use Esri's public tile services; Esri asks for attribution,
which Artair shows in the map's corner, and its terms anticipate an ArcGIS
account for ongoing use. Carto's free tiles are meant for non-commercial
use. For anything beyond personal use, or to be fully on your own terms,
use an .mbtiles file or your own tile server.

OpenStreetMap is a volunteer project whose policy forbids bulk downloading,
and it blocks addresses that pull too fast. That is why it is not the
default. If you get "Access blocked" tiles, switch providers and it clears
up right away.

### Maps with no network at all

The dependable answer is an `.mbtiles` file: a whole region packaged as one
SQLite database. Drop it next to Artair or name it:

```
python3 artair.py --mbtiles hill-country.mbtiles
```

After that the map never touches the network. The interface shows which
file it is drawing from.

Artair reads both kinds. Raster files hold finished images. Vector files
hold roads, water and buildings as geometry, and Artair draws them itself,
which needs `pip install pillow`. What matters more than the format is what
you asked for when you exported: an export of only building footprints
draws as scattered blocks on an empty background, because that is all that
is in the file.

`maptool.py` builds and inspects these files:

```
python3 maptool.py info yourfile.mbtiles

python3 maptool.py build llano.mbtiles \
    --bbox 30.45 -98.97 30.95 -98.35 --zoom 8 15 \
    --url "https://your-tile-source/{z}/{x}/{y}.png" --name "Llano County"

python3 maptool.py merge everything.mbtiles llano.mbtiles burnet.mbtiles
```

Only point `build` at a source you are allowed to pull in bulk: your own
server, or a provider you hold a key with.

### Caching a region from a live provider

None of the public providers allow bulk downloading, so **Cache this area**
stays off for them. Point Artair at a source you control and it turns on:

```
python3 artair.py --tiles-url "https://tiles.example.com/{z}/{x}/{y}.png" \
                 --tiles-label "my tile server"
```

That works with your own TileServer GL or static tile folder, or a provider
whose API key goes in the URL. Prefetch is rate limited and capped at
40,000 tiles per job on purpose. Broken tiles from an earlier run are
cleared at startup.

## Running and building

By default Artair opens in its own window using the webview built into the
operating system (WebView2 on Windows, WKWebView on macOS), so no browser
is launched and nothing extra is downloaded. If that is unavailable it says
why and opens a browser tab instead.

```
python3 artair.py                 own window
python3 artair.py --browser       a browser tab instead
python3 artair.py --headless      serve only, open nothing
python3 artair.py --list-ports    every comms port, including plugins
```

Other useful flags: `--offline` never touches the network, `--data DIR`
puts the database and tile cache somewhere else, `--port` changes the port,
and `--host 0.0.0.0` opens the interface to other machines on your LAN.
There is no login in front of it, so only do that on a network you control.

### Optional packages

Each one switches on one thing, and Artair tells you which to install when
you ask for something that needs it. `pip install -r requirements-optional.txt`
gets them all.

| Package | What it switches on |
|---|---|
| pywebview | its own window instead of a browser tab |
| pillow | vector .mbtiles maps |
| bleak | Bluetooth for Meshtastic, MeshCore and the UV-Pro |
| rns, lxmf | Reticulum |

On Linux the window also needs WebKitGTK:
`sudo apt install python3-gi gir1.2-webkit2-4.1`.

### Helper programs

Some features drive other programs, which you install yourself:

| Program | For |
|---|---|
| JS8Call | JS8 messaging |
| Pat | Winlink |
| rtl_fm and multimon-ng | weather alerts |
| rtl_433 | sensors |
| Direwolf | APRS from an SDR or sound card |
| dump1090 | aircraft |

Artair looks for them on PATH, in a `tools` folder next to itself, and in
the usual Windows spots like `C:\sdr`. `bin=FOLDER` on a port points it
somewhere else.

### A standalone program

Run `build.bat` on Windows or `./build.sh` on macOS and Linux. It produces a
single file in `dist/` that needs no Python. Pushing a tag that starts with
`v` makes the included GitHub workflow build Windows, macOS and Linux
versions and attach them to a release.

macOS refuses an unsigned program the first time: right click it, choose
Open, and confirm. Windows SmartScreen does the same with More info, then
Run anyway.

## Layout

```
artair.py              entry point, setup file, desktop icon
artair/proto.py        minimal protobuf reader, about 100 lines
artair/meshtastic.py   Meshtastic stream framing and decoding
artair/ax25.py         AX.25 and APRS decoding
artair/meshcore.py     MeshCore companion protocol, from the firmware source
artair/reticulum.py    Reticulum and LXMF, through the rns and lxmf packages
artair/js8.py          JS8Call's TCP API
artair/tak.py          Cursor on Target, XML and TAK protocol, chat relay
artair/winlink.py      Winlink through Pat's web API
artair/alerts.py       NOAA SAME decoding, county names in same_fips.csv
artair/sensors.py      rtl_433 sensors
artair/sdr.py          SDR ports: APRS through rtl_fm and Direwolf, ADS-B
artair/cat.py          HF rig control
artair/uvpro.py        UV-Pro over Bluetooth, profile driven
artair/proc.py         runs helper programs hidden and joins their pipes
artair/sources.py      serial, TCP and demo transports, plus ingest
artair/links.py        serial, TCP and Bluetooth links
artair/ports.py        the comms port registry and plugins
artair/store.py        SQLite schema and queries
artair/analysis.py     link grading, reachability, single points of failure
artair/reach.py        the chance a message gets through
artair/tiles.py        tile cache, providers and region prefetch
artair/mvt.py          draws vector .mbtiles into map images
artair/desktop.py      the app window
artair/server.py       HTTP API
artair/report.py       after action report
web/                   the interface, Leaflet vendored, no CDN
plugins/               drop-in comms ports
tests/                 python -m unittest discover -s tests
data/                  your database and tiles, created on first run
```

There is no protobuf dependency. Meshtastic and TAK messages are decoded by
field number, which keeps the whole thing installable by copying a folder.

## Contributing

Bug reports with a copy of what the Packets tab showed are the most useful
thing you can send. For code, run the tests before opening a pull request:

```
python -m unittest discover -s tests -v
```

New radios and networks are best added as a comms port. `plugins/` shows
the shape, and `artair/meshcore.py` is a complete example of a port with
its own protocol, demo mode and tests.

Two rules hold across the codebase, and pull requests that break them will
be turned down:

1. **Nothing transmits on amateur frequencies without a callsign.**
2. **Nothing bridges traffic onto amateur frequencies, and no bridge runs
   unless you ask for it.** APRS and Meshtastic share the map but never
   traffic. The one bridge Artair has, TAK chat to a mesh channel, is off
   until you add `relay=` to the tak line, and it only touches unlicensed
   mesh networks.

## License

MIT, see LICENSE. pySerial (BSD) is vendored in `vendor/serial` and Leaflet
(BSD) in `web/vendor`; their licenses are kept alongside them. County names
in `artair/same_fips.csv` come from public U.S. government data.

MeshCore, Meshtastic, Reticulum and TAK are their own projects and are not
affiliated with Artair. Artair talks to them through their published
interfaces and ships none of their code. Meshtastic® is a registered
trademark of Meshtastic LLC; Artair is not affiliated with or endorsed by
Meshtastic LLC.
