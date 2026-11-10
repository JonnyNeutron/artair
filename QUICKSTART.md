# Artair quick start

From download to a working map in about ten minutes. This walks through
Windows, since that's where most people run it. macOS and Linux are at the
bottom.

You need a Windows 10 or 11 laptop and a Meshtastic node with a USB **data**
cable. Everything else (MeshCore, an SDR, JS8Call, ATAK phones) is optional
and can be added later, one line at a time.

## 1. Install Python

Get Python 3 from [python.org](https://www.python.org/downloads/). On the
first screen of the installer, tick **Add python.exe to PATH**. That one box
is the most common reason the next step fails.

Don't want Python? Grab the ready-made Windows build from the Releases page
instead, unzip it, rename `my-setup.example.txt` to `my-setup.txt`, and skip
to step 3.

## 2. Install Artair

1. Download Artair (on GitHub: **Code**, then **Download ZIP**).
2. Unzip it somewhere it can stay, like `Documents\Artair`. The desktop icon
   points at this folder, so don't run it from inside the zip or from a temp
   folder.
3. Double-click **Install-Artair.bat**. If Windows shows "Windows protected
   your PC," click **More info**, then **Run anyway**.

When it finishes you have an **Artair** icon on the desktop and a
`my-setup.txt` file in the Artair folder. The icon is all you use from now
on.

## 3. Look around first (optional)

Double-click **Artair-Demo.bat** to see Artair full of fake traffic: a
Meshtastic mesh, MeshCore repeaters, HF stations, two ATAK phones, a
weather warning and some sensors. Click things. Nothing you do here touches
your real history, because the demo keeps its own database.

Close the Artair window when you're done.

## 4. Plug in your node

Plug the Meshtastic node into the laptop and double-click the **Artair**
icon.

`my-setup.txt` already has a `usb` line, which finds a Meshtastic node on
whatever COM port Windows gives it. Within a few seconds the **usb** chip
under the header gets a cyan dot and your node shows up in the list as
**this laptop**.

Other nodes appear the first time they transmit anything, including routine
telemetry. On a quiet mesh that can take a few minutes. Nodes your radio
already knew about show up right away with their last-heard time.

If the chip says **No Meshtastic node on USB yet**, see
[If something's wrong](#if-somethings-wrong).

## 5. Read the screen

| What | What it means |
|---|---|
| Tiles, top left | Nodes you have a path to, nodes with none, live links, nodes at risk |
| Sentence at the top | Who you heard last. Red when one node is the only path to others |
| Chips under it | One per radio or program. Cyan dot is up, amber is connecting, red is down and says why |
| Pin color | Chance a message from you gets there now: cyan likely, blue probable, amber doubtful, orange unlikely, grey no current data |
| Pin shape | Which network: circle Meshtastic, square MeshCore, circle with one square corner Reticulum, double ring ATAK, diamond APRS |
| Dashed pin | Not heard in over an hour |
| Lines | Links between nodes, same colors. Dashed means learned secondhand |
| Panel on the right | Click any node or link for details, history, and why it got its color |
| **?** at the bottom | The full quick reference, offline |

The percentage on each row is that same chance of getting a message
through. It's an estimate from what Artair can hear, so treat it as a guide.
It can't see terrain or the other station's antenna.

## 6. Send a message

Open **Chat**. Pick the channel or a person from the list, type, and press
Enter.

Direct messages show **sending**, then **delivered** or **failed**, from the
radio's own acknowledgement. JS8 and TAK messages only ever say **sent**,
because those networks don't confirm delivery.

## 7. Add more gear

Open `my-setup.txt` in Notepad. Every kind of gear already has a line with a
`#` in front of it. Delete the `#`, adjust the details, save, then close
Artair and open it again from the icon.

| Gear | Line | Also needs |
|---|---|---|
| MeshCore node | `meshcore:COM4` | companion firmware; close the MeshCore app first |
| Reticulum | `rns,name=Base Laptop` | nothing extra if you used Install-Artair.bat |
| APRS with an RTL-SDR | `aprs-sdr:144.39,gain=40,dev=0` | rtl_fm and Direwolf in `C:\sdr` or a `tools` folder |
| ATAK, WinTAK, iTAK | `tak,relay=meshtastic` | phones on the same network as the laptop |
| JS8Call | `js8call,group=@YOURGROUP` | JS8Call running with its TCP API turned on |
| Winlink | `pat` | Pat installed and `pat http` running |
| NOAA weather alerts | `noaa:162.550,same=048299,dev=1` | a second SDR, rtl_fm, multimon-ng, your county codes |
| Weather station, sensors | `rtl433,dev=1` | an SDR and rtl_433 |
| uSDX or Kenwood rig | `usdx:COM7@38400` | the rig's COM port |
| Your callsign | `--callsign N0CALL-9` | a license; nothing transmits on ham bands without it |

Find a COM port in Device Manager, under **Ports (COM & LPT)**. Unplug and
replug the device and watch which one appears.

Each SDR dongle can only listen to one frequency, so every SDR line gets its
own `dev=0`, `dev=1` and so on.

## 8. Before you head out

- **Maps.** Pan over the area you'll be in, at the zoom levels you'll use.
  Every tile you look at is saved. For a whole region, put an `.mbtiles`
  file next to Artair (see Maps in the README).
- **Prove it.** Press **Offline** at the bottom and check the map still
  shows where you're going.
- **Pick the theme.** The first button at the bottom cycles **Dark**,
  **Day** for direct sun, and red **Night vision** for after dark.
- **Start a log.** In **Notes**, **Insert time** starts each line with the
  time, so your notes double as a log.
- **Afterward.** **Report** saves one HTML file with the whole picture:
  nodes, links, alerts, notes and messages. It opens on any computer.

## If something's wrong

**The icon does nothing.** Open `artair.log` in the `data` folder inside
Artair. It holds what the last start said, and a typo in `my-setup.txt`
shows up there.

**"No Meshtastic node on USB yet."** Watch Device Manager while you plug the
node in. If no new COM port appears, the cable is charge-only or the
board's USB driver (CP210x or CH340, depending on the board) is missing.
If a port does appear, close anything else that might have it open, like
the Meshtastic web client or CLI. Artair keeps looking, so there's no need
to restart.

**"No SDR dongle found."** Plug it in. Artair starts it on its own when it
shows up.

**"In use by another program."** Another SDR program, or another line in
`my-setup.txt`, has that dongle. Close the other program, or give each SDR
line its own `dev=`.

**A chip is red.** Its text says why. Artair retries every port on its own,
so unplugging and replugging is fine.

**The map is blank.** You're offline with nothing cached for that area. Go
online and pan over it, or use an `.mbtiles` file.

**ATAK phones don't see anything.** Allow Python through the Windows
firewall on private networks; the prompt appears the first time the tak
line runs. The phones have to be on the same network as the laptop. If
they still see nothing, the Wi-Fi access point is probably dropping
multicast: turn on the laptop's Mobile hotspot and connect the phones to
that instead.

Everything else is under **?** in Artair, in the section called "When
something is wrong."

## macOS and Linux

There's no installer or desktop icon. From the Artair folder:

```
pip3 install -r requirements-optional.txt
python3 artair.py
```

`my-setup.txt` works the same way. Copy `my-setup.example.txt`, edit it,
and Artair reads it every time it starts. Serial devices are named like
`/dev/ttyUSB0` on Linux and `/dev/cu.usbserial-0001` on macOS. `usb` finds a
Meshtastic node either way.

On Linux, your user needs to be in the `dialout` group to open serial
ports: `sudo usermod -aG dialout $USER`, then log out and back in.

## Next

The [README](README.md) covers every network in depth, how the color
estimate works, offline maps, and building a standalone program.
