# JS8-tracker

A local situational awareness tool for JS8Call. Listens to the JS8Call decode stream, classifies traffic, looks up station grids, and serves a live browser UI showing who is on the air, who is connected to whom, and where they are on a map.

**This is not a logging tool or award tracker.** It is a real-time operator display — think SDR waterfall, not logbook.

---

## What it does

- Receives decoded JS8 messages from JS8Call over UDP (port 2237 — WSJT-X format)
- Connects to the JS8Call JSON API (port 2239) for richer data: spot grids, your own TX, band/frequency tracking
- Classifies each decode: heartbeat, SNR report, directed message, group broadcast, HEARING, relay, etc.
- Looks up station grid squares via HamQTH → callook.info → offline FCC database → offline Canadian database (fallback chain)
- Reassembles long messages from their JS8 frames (using the frame flags JS8Call sends on its API) and marks messages that arrived with the start or end missing
- Stores station state, connections, groups, and events in a local SQLite database
- Automatically prunes old data (configurable retention)
- Serves a browser UI at `http://127.0.0.1:5000` with:
  - Station list with hearing layer, grid source, SNR, age, and band
  - Leaflet map with station dots, your own position, and animated directional connection lines
  - Live event stream with type filtering and click-to-highlight
  - Group activity display with member lists and map highlighting
  - Station detail panel with SNR sparkline, connection history, and grid records
  - Band filter with auto-follow (switches automatically when you QSY)
  - Adjustable time window
  - Drag-to-resize panels, collapsible panels, two-row header
  - Settings panel with font size, compact mode, connection fade
  - Team roster: follow chosen stations, with last heard, latest check-in/SITREP and per-band reachability (two-way or one-way, with SNR); each band chip also says the fastest speed that path can carry (the weaker direction's SNR with 3 dB above that speed's decode floor: Turbo -20, Fast -22, Normal -24, Slow -28 dB)
  - Held traffic: overheard store-and-forward messages (MSG TO:, YES MSG ID, QUERY MSG, delivery, NO MSGS) tracked from stored to delivered, plus who is checking for mail; backfilled from JS8Call's ALL.TXT on first run
  - Reports on the map (⚑ button under the fit button, on/off, remembered): SPOT, SALUTE, POSREP, SITREP, CHECK-IN, WX and JAM reports drawn at the place they give, as a grid, MGRS or lat/lon; reads JS8-Tactical's `#TAG K:value` format as well as free text; follows replay; a JAM report with no place sits at the sender's grid (hollow marker)
  - Propagation (Tactical > Prop, and the Solar chip in the header): SFI, K, A from NOAA every 30 min; when offline, a #SWX report heard on air, numbers set by hand, or NOAA's saved 27-day outlook; sunrise/sunset at your grid; a rule-of-thumb day/night band guide; and what you actually decoded per band in the last hour (stations, best SNR, farthest)
  - ATAK / WinTAK / iTAK output (Settings > ATAK (CoT) out, off by default): located reports sent as Cursor-on-Target spot-map points, coloured by status, marked "(JS8)" and unverified, with the location's precision as circular error; to the TAK mesh multicast on this network, a TAK client on this computer (UDP 4242), or any host:port; optional heard stations; resent every 10 min until stale; "Send test" button
  - Report composer (Tactical > Send): CHECKIN, SITREP, SPOT, SALUTE, POSREP, WX, JAM and SWX forms in JS8-Tactical's #TAG format, live preview with airtime estimate; every transmission goes through a confirm dialog showing the exact on-air text (Transmit now, or Put in JS8Call box); the dialog first reads JS8Call's message box (TX.GET_TEXT) and Auto reply: text in the box means JS8Call would hold the message in its queue until the box is cleared, so sending needs Send anyway; with Auto reply off it says JS8Call will wait for you to press Send; while an earlier send is still waiting in JS8Call's queue a new one is refused (no stacking) until it goes out or is halted; with JS8Call 3.0.3+ the tracker reads JS8Call's real queue (TX.GET_QUEUE_DEPTH) and settles its waiting list against it, offers Halt JS8Call… (RIG.TX_HALT, asks first; like JS8Call's Halt it drops the message in the box and JS8Call then loads the next one from its queue), says when JS8Call has other messages queued, and warns when your offset is close to a station heard in the last 30 s, listing the clear offsets (RX.GET_FREE_OFFSETS; nothing is moved); with an older JS8Call you press Halt there and then I pressed Halt; the Sent log shows waiting in JS8Call / went out, matched on key-up by the text in JS8Call's box, so an auto reply or HB ack isn't counted as ours; schedules (once or repeating) make a report due and ask for confirmation, nothing is sent while the page is closed; TX log marks when JS8Call keyed the radio; Test link button (read-only)
  - Resend request: an AGN? button on partial messages in the event list asks the sender to repeat, through the same confirm dialog; when the sender was in the lost first frame, the station heard on the same audio offset is offered as the likely sender; warns if they have transmitted since (AGN? repeats their latest) or you already asked
  - Net log (Tactical > Net log): one button starts a log for a group (default: the active net plan's group, else the last one used), can be backdated up to 3 h; everyone heard on the group is a check-in with first time, grid, best SNR and their latest report; add stations by hand, strike ones that don't belong, list of messages without a readable sender; your own transmissions don't count; Stop keeps it under Logs; Copy text / Save .txt (optionally anonymized, same style as the digest export); nothing is sent; Ack N check-ins… on a running log sends "@GROUP QSL CALL CALL …" for the check-ins not acknowledged yet (up to 10 at a time) through the transmit confirm, and marks acked calls with ✓ (a halted ack doesn't count)
  - Backup and restore: `./js8t-backup` makes a backup (database copied with SQLite's online backup, so it is safe while the tracker runs, plus station_config.json and cot_config.json and a manifest with row counts and a checksum) as one .tar.gz in backups/, newest 10 kept (163 MB database -> about 10 MB, 8 s); `./js8t-backup list`, `verify FILE`; `restore FILE` checks the backup first, refuses while the tracker runs, and backs up the current data before replacing it. Settings has Back up now; restore is command-line only. Tile cache not included (it refills itself)
  - Health check (header Health chip, My station > Health): JS8Call connected, decodes arriving (10 min / hour, last decode), rig frequency vs the active net plan, clock (NTP and the median DT of recent decodes in ALL.TXT), ALL.TXT and DIRECTED.TXT being written, coverage reader errors, solar data, grid lookups, map tiles, disk space and database size, plus quiet mode and a running net log; each problem says what to do; the header chip turns yellow or red and its tooltip lists what is wrong; read only
  - Tactical panels: the tabs live in five panels, each with its own button in the Panels row: Traffic (Digest, Inbox, Reports, Forms, StatRep, Held, Mesh), SDR (Heard, Stations and frequencies), Nets (Nets, Net log, QSY, Team), My station (Send, Mail, Watch, Health) and Propagation (Prop, Coverage). Open any of them together, side by side; each can be resized by its left edge, closed with ✕, and remembers its tab. A panel button adds up its tabs' badges (red if any is red); Traffic's shows the digest count. Anything that jumps to a tab (Watch chip, Health chip, a net) opens that panel
  - Network graph (Graph panel): you in the centre; ring 1 = stations with a direct path (you hear them or they hear you), ring 2 = linked to someone on ring 1, ring 3 = further out. Only stations with a link in the time window show ("all heard" adds the rest on an outer ring). A line is one pair: arrowhead at each station that is heard, colour by the weaker direction (green −10 dB or better, amber to −18, red weaker), thicker = heard more often, faded = longer ago; dashed blue = a message sent. Groups are diamond hubs outside the rings, joined to the stations that sent to them. Hover a station to dim the rest and see who it hears and who hears it, with SNRs; click opens its card. Updates live without moving what is already placed (Re-layout starts over); follows the Window, Band and Layers settings; legend in the corner
  - HF predictions (VOACAP, offline, using voacapl from et-voacap): the VOA map button shades where a JS8 signal from your grid should be decodable, one cell per grid square, by band (80–10 m chips) and UTC hour (slider, now to +23 h); violet = predicted, the propagation cloud's dots = heard. Each band-hour takes about 9 s, the hour you look at first and the rest of the day in the background, cached in voacap_cache/ for the month. Station cards show a 24-hour x band chart of the predicted path to that station. The Prop tab lists your team (or stations heard in the last 6 h) with the best band now, how long it stays good, and the next window of 50% or better on any band. Settings > Predictions: power (default 5 W, 20% taken off for feed line as et-voacap does), man-made noise, and JS8 speed (follows JS8Call by default). Sunspot number from et-voacap's ssn.txt (SIDC forecast), else estimated from today's solar flux. voacapl runs in its own folders (~/.cache/js8t-voa*), never in ~/itshfbc
  - Map tile cache: the map's OpenStreetMap tiles come through the tracker (/tiles/z/x/y.png), which keeps every tile viewed in tile_cache/ so the real map works offline afterwards; only tiles the map shows are fetched (no bulk download), refreshed after 30 days when online, an old copy is used when offline, trimmed to 1 GB least recently used first; a missing tile while offline falls back to the bundled vector map underneath; size and Clear in Settings
  - Quiet mode (Tactical > Net log): shows JS8Call's Auto reply, HB networking, HB acknowledgements and Heartbeat timer (STATION.GET_CONFIG, JS8Call 3.x); 🔇 Quiet mode turns them off after a confirm listing each change, saving what was on; 🔊 Restore puts back exactly that (also offered when you Stop a net log); 'go quiet' box on Start net log; net plans have a 'Quiet during the net' box that adds these changes to the plan's switch confirm, and the Return confirm puts them back; the tracker's heartbeat prompts pause while quiet; both logged in the TX log
  - Automatic quiet at net time (v0.9.31): a net plan's "Automatically at the start time, without asking" box (needs Start UTC and Length) turns those four off by itself at the start time and puts back what was on when the length is up; only the clock starts it, never traffic; the frequency switch still asks; one try per net, logged in the TX log
  - Transmit without the confirm (v0.9.31): "Don't ask again before transmitting" on the transmit dialog, or click TX: CONFIRM in the panel bar (v0.9.42; it turns amber and says TX: NO CONFIRM, click again to be asked), or Settings > Confirm before transmitting (saved in this browser); sends go out once JS8Call is checked, and the dialog still shows when JS8Call's box is busy or something of ours is waiting; frequency and quiet-mode changes always ask
  - Forms (Tactical > Forms): MCForms heard on the air (e.g. @SITREP F!104 check-ins) found in JS8Call's DIRECTED.TXT (read only, incrementally) and decoded with the form files in the newest ~/radio/js8spotter*/forms (read at run time, nothing copied; JS8T_FORMS_DIR to change); Green/Yellow/Red status dot and a latest-status tally by station; click a form for every question and answer, text fields, datecode (when it was filled in) and the raw text; resends counted; forms from a different revision of the form are listed but not decoded
  - StatRep (Tactical > StatRep): CommStat StatReps, alerts and RRSR acks heard on the air, from DIRECTED.TXT (read only, incrementally); a dot for each report's worst item, the items that are not green, remarks, and who acknowledged it (RRSR); click for all 12 items (Overall, Power, Water, Medical, Comms, Travel, Internet, Fuel, Food, Crime, Civil, Weather) and the raw text; alerts in a coloured box at the top; reports that lost frames keep the fields that arrived and are marked partial; latest status by station; filter by group. StatReps with a grid also show on the map's ⚑ layer. Receive only: nothing is sent, no automatic acks
  - Watchlist (Tactical > Watch, header Watch chip): callsigns (as sender, recipient or in the text, /P-style suffixes included), groups and whole-word keywords or phrases; live decodes raise hits (not your own, not backfills); header chip and tab badge count new hits; matching rows highlighted in Events, plus a Watch filter; per-item beep, off unless turned on; pause or remove items; Mark all seen; optional desktop notifications (the browser's own, so they work offline): each new hit once while the page is in the background, clicking one opens the Watch tab
  - Heartbeat heart next to your callsign: red when you have sent one lately with a count of acknowledgements, pulses on new acks, beats when a repeat is due; click for Send heartbeat (confirmed), Repeat off/10/15/30/60 min (asks each time, Skip waits a slot), 4- or 6-char grid, and your last heartbeats with who acknowledged at what SNR. Heartbeats from JS8Call's own HB timer count and reset the repeat
  - Frequency change: click the frequency under your callsign in the Stations list; type 7.108 / 7108 / 7108000 or click a remembered frequency (× removes it); dial only, offset and speed stay; confirmed and logged like a net switch
  - Dial check (v0.9.35): after every frequency change (net switch, Return, by hand) the tracker reads the dial back through JS8Call for about 20 s; if the radio is not where you asked, or JS8Call can't say, a red bar under the header tells you and the TX log shows it; it never retries by itself. Keep JS8Call's Poll Interval (Settings > Radio) at 5 s or less, or a radio that ignored the change can go unnoticed
  - Net switcher (Tactical > QSY): nets with dial, offset, speed, UTC start and weekdays (or one date for a one-off net, greyed out once it is over), length and heartbeat; when a net starts the page asks before changing frequency (RIG.SET_FREQ / MODE.SET_SPEED), and at its end asks to return to where you were; per-net heartbeat prompts go through the transmit confirm; Read rig shows what JS8Call is on; nothing changes while the page is closed; "Fill from a net list (CSV)…" in the form reads a net list you pick (for example Flrig-EMCOMM's HF_Digital_Nets.csv from its releases; not bundled), lists the nets that mention JS8 and fills name, dial, group, JS8 offset and, only when the list gives them in UTC, the day, start and length; nothing is saved until Save net
  - SNR on the Send tab: pick a group (remembers your last, @GHOSTNET by default) and SNR? sends @GROUP SNR?; or pick Callsign… to type one or click a station heard in the last hour, with SNR? or Send their SNR (CALL SNR +04 from your latest decode); every send confirmed
  - Replies (Send tab): every transmission read back from JS8Call's ALL.TXT (sent from here or from JS8Call), frames stitched; SNR?, heartbeats, QUERY, AGN?, reports and messages show waiting / answered by N / no answer, with each answer's SNR both ways
  - Coverage (Tactical > Coverage): per station, grid and UTC hour of day, both directions: you hear them (your decodes) and they hear you (SNR replies and heartbeat acks); two-way / hear you only / you hear only; 24h, 7d, 30d, 1y, per band; built from all of ALL.TXT
  - Propagation cloud (switch on the Prop tab): You hear can be raw SNR or "vs usual" (each station against its own median here over the last 90 days on the same band, so its power and antenna cancel out: blue worse, grey usual, green better; new stations hollow until 10 readings on 3 days); one continuous colour-coded field filled in between stations (distance-weighted, fading 600 km past the last station), real stations as dots with SNR on hover; You hear (your decode SNR), Hear you (their reports) or Two-way status; 1h, 6h, 24h, 7d, per band; legend on the map with × to turn it off; refreshes every minute
  - Mail (Tactical > Mail): JS8Call's own inbox, read-only: For me (to you, or your groups), Holding (left with you for others, waiting or delivered), Posted (yours, with who picked up group posts); stations heard holding messages for you, with Ask for it (QUERY MSG n); QUERY MSGS to any station or group; Post for pickup (INBOX.STORE_MESSAGE), also from the Send tab; every send or post confirmed
  - Relay finder: for any station, which stations have been heard with both of you on the same band, ranked, with the JS8 relay address (R>X)
  - Meshtastic in (v0.9.36, Settings > Meshtastic in, off by default): stations and texts heard by a Meshtastic board on USB, as pink hexagons on the map (⬡ button, on/off) and in Traffic > Mesh. Receive only; see "Meshtastic board" below
  - Online SDRs in (v0.9.37, SDR panel, off by default): JS8 decoded from KiwiSDR receivers over the internet, on several frequencies at once, with or without a radio. Purple rings on the map (◎ button, on/off) and the SDR panel, next to what your own radio heard; a dashed purple line runs from your station to each SDR that heard you. They stay no longer than local ones: rings for the Window at the top, lines for the Line fade in Settings. Receive only, see "Online SDRs" below
  - Tactical digest export: copy to clipboard or save as .txt, reports only or the full log, with an option to replace callsigns with STN-n aliases

---

## Requirements

- Linux (made and tested on Linux Mint; Ubuntu and Debian work the same way). Windows and macOS: see "Manual install" below
- Python 3.11 or newer (Linux Mint 22 has 3.12)
- JS8Call running and configured to send UDP decodes
- A modern browser (Firefox, Chrome, Edge)
- A HamQTH account: free, optional, recommended for non-US callsign grid lookups

---

## Install on Linux Mint (quick)

Open a terminal and run these three lines. The first one may ask for your password once, to install git and Python's venv module.

```bash
sudo apt install -y git python3-venv
git clone https://github.com/miltonics/JS8-tracker.git ~/radio/js8-tracker
~/radio/js8-tracker/install.sh
```

`install.sh` checks Python, creates the virtual environment in `venv/`, installs the Python packages, and asks for your callsign and grid (press Enter to skip and set them later in the web page under ⚙ Settings). It finishes by printing what is left to do.

`~/radio/js8-tracker` is only a suggestion. Any folder works; the installer uses whatever folder it is in.

Options, all optional and combinable:

| Command | What it adds |
|---|---|
| `./install.sh --fcc` | Offline US callsign database (about 35 MB download, 1 to 2 minutes) |
| `./install.sh --canada` | Offline Canadian callsign database |
| `./install.sh --service` | Start JS8-tracker automatically at login (systemd user service, paths filled in for you) |
| `./install.sh --call W1AW --grid FN31` | Set your station without being asked |
| `./install.sh --dev` | Test tools, so you can run `venv/bin/python -m pytest -q` |

**Updating later:** in the folder, run `git pull` and then `./install.sh` again. Running the installer again is safe: it keeps your database, your settings and `station_config.json`, and only brings the Python packages up to date.

**Already run it from `start_radio.sh`?** Then skip `--service`, so the tracker is not started twice (the second copy would find port 5000 taken).

Then do these two by hand:

1. Configure JS8Call (next section).
2. Optional: add your HamQTH login (see "HamQTH credentials" below).

---

## Configure JS8Call

In JS8Call: **File → Settings → Reporting**

- Enable **UDP Server**, host `127.0.0.1`, port `2237`

In JS8Call: **File → Settings → (API section)**

- Enable **UDP Server API**, host `127.0.0.1`, port `2239`
- Check **Enable UDP Server API**

**If you were using GridTracker:** it listens on port 2237. You cannot run both at the same time. Stop GridTracker before starting JS8-tracker.

---

## Run

```bash
cd ~/radio/js8-tracker
venv/bin/python js8_tracker_backend.py
```

There is no need to activate the venv when you run it this way. Expected startup output:
```
[js8-tracker] local callsign: YOUR_CALL
[js8-tracker] FCC offline database: fcc_offline.db
[js8-tracker] JS8Call API listening on 127.0.0.1:2239
[js8-tracker] UDP listening on 127.0.0.1:2237
INFO:     Uvicorn running on socket ('127.0.0.1', 5000)
```

Open your browser to: **http://127.0.0.1:5000**

Only this page can use the tracker's API. Other web sites open in the same browser are refused, so they can't make the tracker transmit or change your rig. If you reach the tracker under another name (for example over a LAN, after changing `HTTP_HOST`), add that name to `JS8T_ALLOWED_HOSTS` (comma-separated) before starting it.

To stop: `Ctrl+C`

### Daily use

1. Start JS8Call
2. Start the tracker (the command above, your `start_radio.sh`, or automatically with `--service`)
3. Open http://127.0.0.1:5000

The database keeps history between sessions and prunes automatically.

---

## Online SDRs (optional, receive only)

Other people's KiwiSDR receivers, heard over the internet and decoded on this computer. It works without a radio and without JS8Call running. With a radio, it shows side by side what you and the SDRs hear, and whether an SDR hears you.

1. Once per computer, in the js8-tracker folder: `./install.sh --sdr` (about 11 MB; may ask for your password for system libraries). Then restart the tracker.
2. Press **SDR** in the Panels row and open **Stations and frequencies**. Press **Suggested SDRs** or fill in your own, tick the ones to listen to, check the frequencies (7.078, 7.107 and 7.115 to begin with), press **Save SDRs**, and switch it on.
3. **SDR** in the header says **Live** while sound from an SDR is really being decoded, also when nobody transmits. The panel's **Heard** tab shows each stream. The first decodes can take a minute or two.

To use another receiver, find a KiwiSDR on [this map](https://rx-tx.info/map-sdr-points) and copy its address from the browser. WebSDR and OpenWebRX receivers don't work here.

Good to know:

- **These are hobbyists' receivers with few listener slots.** Three frequencies take two slots (7.107 and 7.115 share one), and many owners allow one connection per person. So each SDR can have its own frequencies: 7.078 on one, 7.107 and 7.115 on another nearby. Listening stops by itself after 3 hours; ask the owner before you set that to "never". A busy SDR is tried again after 15 seconds, then ever more slowly.
- **The owner's limits are respected.** One connection per person, daily minutes or minutes unattended: the SDR panel says which, and that stream stays off until you save the settings or switch it on again.
- **Data use:** about 175 MB an hour for each stream (350 MB for an SDR on all three frequencies).
- The SDR's owner sees your internet address and the name in "Shown to the SDR as".
- What SDRs hear stays apart: it is not in Stations, Events, relays, coverage or Watch, and does not go to ATAK. It is kept 7 days, and not drawn during Replay.
- Newer JS8Call versions have no separate decoder, so `--sdr` takes the one from Ubuntu's js8call 2.2.0 package.

To try it without the internet: `venv/bin/python tests/fake_kiwi.py 8073` is a pretend KiwiSDR with made-up stations, at `127.0.0.1:8073`.

---

## Meshtastic board (optional, receive only)

A Meshtastic board such as a Heltec T114, plugged in by USB, puts the stations and texts it hears on the tracker's map.

1. The board needs Meshtastic on it, with the region set, and the same channel as your friends. Use the Meshtastic phone app for that.
2. Once per computer, allow yourself to use USB serial ports, then restart the computer: `sudo usermod -aG dialout $USER`
3. Plug the board in with a data cable and switch on ⚙ Settings > **Meshtastic in**. "Find the board by itself" works when one board is plugged in; with more, choose it from the list.

Good to know:

- **Nothing is sent.** The tracker only asks the board for its node list and keeps the USB link alive; every other write to the board is blocked in `mesh.py`. The board itself still announces itself and relays for others, as every Meshtastic board does.
- Mesh traffic stays apart: it is not mixed into the JS8 stations and does not go out by JS8 or to ATAK.
- One program at a time can use the board over USB. A board running Reticulum (RNode) looks the same from outside, so with one of each plugged in, choose the Meshtastic one yourself.
- "Find the board by itself" never opens a port that could belong to a radio. Choose such a port by hand only if you know it is the board: opening a radio's port can key it.
- Many senders blur their position (the popup says by how much), so several stations can share one hexagon with a count.
- Only the latest position is kept, so mesh stations are not drawn during Replay. Texts are kept 7 days, stations 30.

---

## HamQTH credentials (optional but recommended)

Grid lookups use HamQTH first, then callook.info (US, no account), then the offline FCC and Canadian databases. For non-US callsigns, HamQTH is the primary source.

Register free at https://www.hamqth.com, then:

```bash
mkdir -p ~/.config/js8_gt_bridge
nano ~/.config/js8_gt_bridge/hamqth.json
```

(Windows: `C:\Users\YOUR_USERNAME\.config\js8_gt_bridge\hamqth.json`)

Contents:
```json
{
  "user": "YOUR_HAMQTH_USERNAME",
  "password": "YOUR_HAMQTH_PASSWORD"
}
```

Or use environment variables: `HAMQTH_USER` and `HAMQTH_PASS`

---

## Offline callsign databases (optional)

`./install.sh --fcc` and `./install.sh --canada` do this for you. To run them by hand or refresh them:

```bash
venv/bin/python setup_fcc_db.py            # US: downloads ~35 MB from the FCC, builds fcc_offline.db
venv/bin/python setup_fcc_db.py --check    # show stats
venv/bin/python setup_fcc_db.py --update   # re-download fresh data (the FCC updates weekly)

venv/bin/python setup_canada_db.py         # Canada: builds ca_offline.db
venv/bin/python setup_canada_db.py --check
```

The Canadian database is built from the ISED amateur callsign list and GeoNames postal-code centroids. Each callsign gets a 4-character grid from the first three characters of its postal code (roughly neighbourhood to regional precision). Only callsign, postal prefix and grid are stored; names and street addresses are discarded. If the downloads fail, fetch the two files by hand and point the script at them:

```bash
venv/bin/python setup_canada_db.py --ised-file amateur_delim.zip --geonames-file CA.zip
```

Postal code centroids are from GeoNames (geonames.org), licensed CC BY 4.0.

---

## Manual install (Windows, macOS, or without install.sh)

1. Install Python 3.11+ (Windows: https://www.python.org/downloads/, tick **"Add Python to PATH"**, and use `python` instead of `python3` below. macOS: `brew install python3`).
2. Get the code: `git clone https://github.com/miltonics/JS8-tracker.git`, or on GitHub click **Code → Download ZIP** and extract it. Open a terminal in that folder.
3. Create the virtual environment, once: `python3 -m venv venv`
4. Install the packages:
   - Linux / macOS: `venv/bin/pip install -r requirements.txt`
   - Windows: `venv\Scripts\pip install -r requirements.txt`
5. Set your callsign in the web page (⚙ Settings → Station) once it is running.
6. Run it:
   - Linux / macOS: `venv/bin/python js8_tracker_backend.py`
   - Windows: `venv\Scripts\python js8_tracker_backend.py`

---

## UI overview

### Header
| Element | Description |
|---|---|
| Row 1 | Logo, stats, layer toggles, window, band filter, settings ⚙, collapse ▲ |
| Row 2 | Panel toggles: Stations / Map / Events + Compact button |
| ▲ / ▼ | Collapse/expand header row 2 |
| ⚙ | Settings: font size, compact mode, connection fade |

### Panels
| Panel | Description |
|---|---|
| Stations (left) | All heard stations with grid, SNR, age, band badge |
| Map (center) | Station dots (stations in the same grid square share one dot with a count; click it for the list), animated directional connection lines, fit-all button |
| Events (right) | Live decoded traffic; click a row to highlight stations on map |

Panels can be shown/hidden using Row 2 toggle buttons. Drag the handles between panels to resize. Settings and panel layout persist across sessions.

### Station colors
| Color | Meaning |
|---|---|
| Green | Directly decoded |
| Amber | Reported (another station reported hearing this call) |
| Purple | Inferred |
| Cyan ★ | Your own station |

### Grid status
| Label | Meaning |
|---|---|
| `EM96 TX` | Transmitted in JS8 message |
| `EM96 LKP` | From HamQTH, callook, or FCC offline lookup |
| `grid pending 4s` | Lookup in progress |
| `no grid` | Not found in any source |

### Map lines
Animated dashed lines show connections. Direction of animation = direction of transmission. Color matches hearing layer. Lines fade after 5 minutes (configurable in settings).

### Station detail panel
Click any station (in list, on map, or in group member list) to open a detail panel showing: grid history, SNR sparkline, connections, and recent events. Click again or ✕ to close and restore the previous map view.

### Group panel
Click a group pill (e.g. `@HB`, `@MAGNET`) to highlight all members on the map and fly to fit them. Click again or ✕ to restore the previous map view.

---

## Troubleshooting

**"No module named fastapi"**
The packages are not installed, or the tracker was started with the system Python instead of `venv/bin/python`. Run `./install.sh` again, then start it with `venv/bin/python js8_tracker_backend.py`.

**install.sh says python3-venv is missing, or "ensurepip is not available"**
Run `sudo apt install python3-venv`, then `./install.sh` again. (The installer tries this itself when `apt` is available.)

**Port 5000 already in use**
```bash
fuser -k 5000/tcp
```
Usually another copy of the tracker is still running (for example from `start_radio.sh` or the systemd service). Or change `HTTP_PORT` in `core.py`.

**Port 2237 already in use**
GridTracker or another listener is running. Find it:
- Linux: `ss -ulnp | grep 2237`
- macOS: `lsof -iUDP:2237`
- Windows: `netstat -ano | findstr 2237`

**UI shows nothing / waiting for stations**
- Check terminal for `[js8-tracker] decode text=...` lines
- If none appear, JS8Call UDP is not configured (see "Configure JS8Call")
- If decodes appear but not in browser, press F12 → Console for errors

**Stations show "grid pending" for a long time**
- Check `/api/status` for `hamqth_configured` and `lookup_errors`
- US callsigns: run `./install.sh --fcc` for offline fallback
- Non-US without HamQTH: stays pending until station transmits a grid

---

## File structure

```
JS8-tracker/
├── js8_tracker_backend.py   # Start here: venv/bin/python js8_tracker_backend.py
├── core.py                  # Shared state and services (default MYCALL; Settings overrides it)
├── ingest.py                # JS8Call API (2239) and decode stream (2237) listeners
├── workers.py               # Background threads (lookups, pruning, coverage, CoT, solar)
├── routes/                  # HTTP API, one module per area
│   ├── stations.py          #   status, events, stations, groups, replay, relays, team
│   ├── tactical.py          #   digest, inbox, reports, nets, held, forms, watch
│   ├── transmit.py          #   transmit (confirmed), mail, heartbeat
│   ├── rig.py               #   net switcher, QSY, quiet mode, net log
│   ├── predict.py           #   HF predictions (voacapl): map layer, path chart, Prop tab table
│   └── system.py            #   CoT, propagation, coverage, health, backups, tiles, config, UI
├── js8_tracker_ui.html      # Browser UI page — served at http://127.0.0.1:5000
├── static/ui/app.css        # UI styles
├── static/ui/js/            # UI scripts, loaded in number order (01-core.js … 11-voacap.js)
├── *.py                     # Feature modules (db, parsing, tx, nets, netlog, quiet, watch, …)
├── tests/                   # pytest suite: venv/bin/python -m pytest -q
├── setup_fcc_db.py          # One-time FCC offline database setup
├── setup_canada_db.py       # Optional Canadian offline database setup
├── install.sh               # Installer for Linux Mint / Ubuntu / Debian (safe to re-run)
├── requirements.txt         # Python dependencies
├── requirements-dev.txt     # Test tools (pytest, httpx), installed by ./install.sh --dev
├── setup/
│   └── js8tracker.service   # systemd user service template
├── README.md                # This file
├── fcc_offline.db           # FCC database (created by setup_fcc_db.py, not in git)
└── ca_offline.db            # Canadian database (created by setup_canada_db.py, not in git)
```

---

## Automatic startup (Linux — systemd)

To start JS8-tracker automatically at login, run `./install.sh --service`. It copies `setup/js8tracker.service` to `~/.config/systemd/user/` with this folder's paths filled in, then enables and starts it. Skip this if your `start_radio.sh` already starts the tracker.

To turn it off again: `systemctl --user disable --now js8tracker`

Check status: `systemctl --user status js8tracker`
View logs: `journalctl --user -u js8tracker -f`

---

## Configuration

Tunable constants are near the top of `core.py` (pruning windows are in `db.py`):

| Setting | Default | Description |
|---|---|---|
| `MYCALL` | `N0CALL` | Used until you set yours with `./install.sh` or in ⚙ Settings (saved in `station_config.json`, which wins). On an emcommtools laptop, the callsign and grid from `et-user` are used if you have not |
| `HTTP_PORT` | `5000` | Web UI port |
| `UDP_PORT` | `2237` | JS8Call WSJT-X UDP port |
| `JS8CALL_API_PORT` | `2239` | JS8Call JSON API port |
| `DB_PRUNE_EVENTS_DAYS` | `7` | Keep events for this many days |
| `DB_PRUNE_STATIONS_DAYS` | `30` | Keep stations for this many days |
| `DB_PRUNE_INTERVAL_HOURS` | `1` | How often to prune |
| `HAMQTH_CACHE_TTL` | `7 days` | Grid lookup cache lifetime |

---

## Versioning

Versions follow `0.phase.feature.patch`:
- `0` — pre-release / beta
- `phase` — major development phase
- `feature` — significant addition
- `patch` — bug fix

`1.0.0` = first stable non-beta release.

---

## Known limitations

- callook.info covers US callsigns only. Non-US stations without HamQTH or a transmitted grid stay pending.
- The JS8Call API (port 2239) must have "Enable UDP Server API" checked in JS8Call settings.
- Only one process can bind UDP port 2237 at a time — stop GridTracker before running.
- Windows support is functional but less tested than Linux.
- Long JS8Call messages (e.g. HEARING with many callsigns) are reassembled from fragments — the full station list may not always be recovered depending on how JS8Call splits the packet.

---

## License

MIT — do what you like, attribution appreciated.
