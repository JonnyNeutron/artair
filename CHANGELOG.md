# Changelog

## 0.1.0 (2026-12-15): first public release

### New
- **Quick start guide.** `QUICKSTART.md`, from download to a working map,
  with a fix for each of the usual problems. Release zips now include it
  and the example setup file.
- **Reach colours.** Pins, rows, links and signal bars are all coloured by
  the chance a message gets to that node right now, from your own delivery
  history, signal above the decode limit and relay paths. Network moved to
  pin shape. Click a node for the number and why.
- **New themes.** Dark is deep navy and dim; Day is built for sunlight with
  solid panels and heavy text; Night vision is red on black.
- **TAK bridge.** Every node from every radio goes to ATAK, WinTAK and iTAK
  over Cursor on Target, ATAK users show up in Artair, and All Chat can be
  mirrored to a mesh channel. `--source tak`.
- **MeshCore.** Companion nodes over USB, wifi or Bluetooth. Contacts show
  as nodes, repeater paths show as links read from every packet the radio
  hears, and channel and direct messages work with delivery state.
  `--source meshcore:COM4`, or `demo-meshcore` to try it with no hardware.
- **Reticulum.** Joins your existing Reticulum setup as an LXMF client, so
  you can message Sideband, NomadNet and MeshChat users. Peers come from
  announces; direct messages carry delivery receipts. `--source rns`.
- **JS8Call.** HF stations on the map at their grid square, @group channels
  and direct messages in Chat. `--source js8call`.
- **Winlink through Pat.** A Mail tab: inbox, write, reply, and a Connect
  button that sends the outbox and fetches new mail. `--source pat`.
- **NOAA Weather Radio alerts.** SAME headers decoded off the air with an
  RTL-SDR and multimon-ng; a red strip while a warning covers your
  counties. `--source noaa:162.550,same=048299`.
- **Wireless sensors through rtl_433.** Pin your own weather station or soil
  probe; the neighbours' stay folded away. `--source rtl433`.
- **Notes.** A notebook tab that saves as you type, with timestamped log
  lines, included in the after action report.
- **One icon on Windows.** `Install-Artair.bat` makes a desktop icon that
  starts everything in `my-setup.txt` with no console windows.
- **`aprs-sdr` port.** Artair runs rtl_fm and Direwolf itself, hidden, and
  stops them on exit; leftovers from a crash are cleaned up on next start.
- **`usb` port.** A Meshtastic node on whatever COM port Windows assigns,
  ignoring Bluetooth serial ports.
- A second launch opens the running copy instead of fighting it for radios.
- **Quick reference.** The ? button opens a guide to the screen, the map
  symbols, the line for each piece of gear, and common fixes.
- Tabs appear only when something that feeds them is attached.
- Several networks at once. Each keeps its own map shape, its own chat
  channel and its own failure analysis, and nothing crosses between them.
- Tests, and a GitHub workflow that runs them on every push and builds
  Windows, macOS and Linux releases from a tag.

### Fixed
- **Transmit safety.** A status reply already on its way from the rig
  could undo a tune command in Artair's view of the radio, so PTT could key
  up on a frequency outside the ham bands. Artair now ignores replies that
  predate a command, and checks both the commanded and the reported
  frequency before keying.
- Transmit now requires `--callsign`, as the README always said it did.
  Tuning and mode changes still work without one.
- The map credits whichever provider is drawing it (Esri by default)
  instead of always crediting OpenStreetMap. `--tiles-credit` sets the
  line for your own tile server.
- Port chips are named for what they are (usdx, rigctl, meshcore) rather
  than a fragment of the device path.
- Demo data and examples use callsigns that cannot be issued, so no real
  operator's call shows up in a demo.
- Plugging in a Meshtastic node no longer marks every node in its stored
  list as just heard. Each keeps the age the radio reports.
- The standalone build keeps its data next to the program instead of in a
  temporary folder that is deleted on exit.
- A desktop icon made from the standalone build now has the Artair icon.
- Auto-detect could pick a Bluetooth serial port as a Meshtastic node.
- A port whose device was missing could retry every couple of seconds
  forever and log each attempt; it now backs off and logs once.
- Stopping a port could crash Python 3.9 to 3.12's thread bookkeeping,
  because the stop flag reused a name the threading module relies on.

### Changed
- A new look: night, day and red-light themes from one set of design
  tokens; live stat tiles; network colours on rows and pins; signal bars;
  pins that pulse when a node speaks; glass panels over a dark map.
- The demo mesh moved to the hill country around Enchanted Rock.
- Launchers no longer contain machine-specific paths. `Artair.bat` starts
  the dashboard alone when there is no SDR receiver script.
- A port name followed by options, like `rns,name=Base`, is no longer
  mistaken for a serial device.
