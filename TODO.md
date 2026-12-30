# js8-tracker TODO

Concepts adapted from S2 Underground's JS8-Tactical (Android, GPL-3.0):
https://github.com/s2underground/JS8-Tactical
Match their on-air formats for compatibility; write our own code.

## Now: receive-only

- [x] 1. Incomplete-message flag: frame-flag reassembly per audio offset, missing_parts column, "partial" badge and filter (v0.5.6; lost-middle detection dropped in v0.6.1, timing is too noisy)
- [x] 2. Digest export: Copy / Save .txt, Reports or Full log, "No callsigns" swaps calls for STN-n and cuts grids to 4 chars (v0.5.7)
- [x] 3. Team roster: Tactical > Team tab and "+ Team" on station detail; last heard, latest check-in/SITREP, per-band two-way / one-way with decode and report SNR (v0.5.9)
- [x] 4. Relay finder: "Relay paths" on station detail, "via" on Team cards; per band, each direction confirmed or assumed, R>X address (v0.6.0)

## Later: receive-only

- [x] 5. Holding-traffic view: Tactical > Held; stored -> announced -> requested -> delivered/cleared per (holder, recipient, msg id), QUERY MSGS checks, backfilled from ALL.TXT (v0.6.1)
- [x] 6. Located reports on the map: ⚑ toggle on the map; grid / MGRS / lat-lon; JS8-Tactical `#TAG K:value` reports parsed; follows replay; 6-char grid placement fixed (v0.6.2)
- [x] 7. Propagation panel: NOAA SFI/K/A with offline fallbacks (#SWX relay, manual, saved 27-day outlook), sun times, band guide, heard-here per band (v0.6.3). VOACAP overlay still to do, via et-voacap
- [x] 8. CoT output to ATAK over UDP: spot-map points for located reports (+ optional stations), mesh multicast / local 4242 / host:port, off by default, test button (v0.6.4)

## Later: transmit, through the JS8Call API

- [x] 9. Report composer: forms, preview, confirm-every-TX (server-side single-use token for the exact text), schedules that ask when due, TX log with keyed, link test (v0.7.0)
- [x] 10. One-click resend request: AGN? on partial events, likely sender by audio offset, warnings for newer traffic / already asked (v0.7.1)
- [x] 11. Net switcher: QSY tab, plans with UTC schedule / speed / offset / heartbeat, confirm-every-change, return at net end, read rig (v0.7.2)
- [x] 12. Store-and-forward inbox: Mail tab over JS8Call's inbox.db3 (read-only), offers with QUERY MSG, QUERY MSGS, post for pickup via INBOX.STORE_MESSAGE, all confirmed (v0.8.0)

## Done

- [x] Junk stations: strict callsign check in the parser, tools/clean_stations.py removed 1290 and merged 17 (v0.5.8)

- [x] Graph view, POST /api/config, offline FCC/Canada lookups, start_radio.sh startup fix
- [x] Replay flicker (confirmed gone 2026-12-10)
- [x] v0.5.5 callsign/grid from the Settings panel

## Next

Rule still applies: nothing is transmitted, no frequency changed and nothing posted without a confirm dialog showing the exact text or change first.

- [x] 13. Reply tracking (v0.9.0, from ALL.TXT so JS8Call's own sends count): link answers to the message that caused them (SNR?, QUERY MSGS, AGN?, report sends from the "Sent from here" log); "waiting / answered by N stations" per sent message with their SNR; receive-only logic on top of the existing TX log
- [x] 14. Coverage view (v0.9.0, Tactical > Coverage): per grid, band and hour of day, both directions: heard here (decoded SNR) and heard you (SNR reported back, from reply tracking and "SNR +NN" reports); extends the Team tab's two-way / one-way idea to every station. Depends on 13
- [x] 15. Watchlist and alerts (v0.9.6, Tactical > Watch): named callsigns, groups and keywords (e.g. KJ4MZ, EMERGENCY); flag in the header and Events list, optional sound, quiet by default
- [x] 16. MCForms / StatRep decoding, receive-only (v0.9.7, Tactical > Forms): read form definitions at runtime from the local js8spotter copy at /home/milton/radio/js8spotter-117/forms/ (MCF*.txt); do not copy or bundle GPL code. First step: look at MCF104.txt
- [x] 17. Net logging (v0.9.8, Tactical > Net log): one-button check-in log (who, when, report), export as text; reuse the digest export code
- [x] 17b. Quiet mode during a net (v0.9.9): auto reply, HB networking, HB acks and HB timer off via JS8Call's API, restore afterwards; net plan hook (per-plan quiet box, with the switch and the Return) v0.9.10
- [x] 18. Local OSM tile cache (v0.9.11): save tiles already viewed so the real map works offline; the vector offline map stays the fallback
- [x] 19. Health check page (v0.9.13, My station > Health): JS8Call connected, decodes arriving, last decode time, rig frequency matches the active net plan
- [x] 20. Backup and restore (v0.9.14, ./js8t-backup): one command to save and restore the database and station_config.json (database is about 160 MB)
- [x] 21. Code split: UI into separate JS and CSS files, backend ingest and API into separate modules, keeping all tests passing (v0.9.15)
- [x] 22. VOACAP overlay via et-voacap (carried over from item 7) (v0.9.16: map layer + station card path chart; v0.9.17: Prop tab table)
- [x] 23. One-off net dates (v0.9.18, QSY: "Or once" date instead of weekdays)
- [x] 24. DOCTYPE: the page runs in standards mode (v0.9.19; checked tab by tab against quirks mode, only a few px of extra height on small-text lines)
- [x] 25. JS8Call queue safety (v0.9.20): box check before every confirm, no stacking, Auto reply warning, waiting/went-out log, keyed matched by text (after 4 heartbeats queued overnight went out in a burst on 2026-12-11)

From a look at other JS8 projects on GitHub (2026-12-11; ideas only, our own code):

- [x] 26. CommStat StatReps, alerts and RRSR acks, receive only (v0.9.21, Traffic > StatRep and the map's ⚑ layer; 329 StatReps were already in DIRECTED.TXT)
- [x] 27. JS8Call 3.0.3's newer API calls (v0.9.22): TX.GET_QUEUE_DEPTH settles the waiting list (3.0.3's Halt keeps the queue, so "I pressed Halt" clearing everything was wrong there), RIG.TX_HALT as a confirmed Halt JS8Call… button, RX.GET_FREE_OFFSETS warning in the confirm dialog. RIG.GET_PTT read too, but its MESSAGE is the 12-character encoded frame, not readable text, so key-up matching stays on the box text
- [x] 28. Net control (v0.9.23): "Ack N check-ins…" on a running Net log sends @GROUP QSL CALL1 CALL2 … (up to 10, first come first) for the check-ins not acked yet, through the confirm dialog; ✓ marks acked calls; a halted ack doesn't count
- [x] 29. Clock drift check: already on the Health page since v0.9.13 (median DT of the last 20 min of decodes in ALL.TXT, warn at 0.8 s, error at 1.5 s, plus NTP); nothing to add
- [x] 30. Speed advice (v0.9.24), instead of "normalising" SNR: JS8's SNR is measured against the same 2500 Hz noise at every speed, so readings already compare across speeds; only the decode floor differs (3.0.3 source: Turbo -20, Fast -22, Normal -24, Slow -28, Ultra -18). Team band chips now say the fastest speed the weaker direction clears with 3 dB to spare
- [x] 31. Fill a net plan from a list (v0.9.25): QSY > Add a net > "Fill from a net list (CSV)…" reads a CSV you pick (e.g. Flrig-EMCOMM's HF_Digital_Nets.csv, GPL, not bundled), lists the JS8 nets, and fills name, dial, group, JS8 offset, and UTC day/time/length when the list gives them in UTC; nothing is stored until Save net
- [x] 32. Desktop notifications for Watch hits (v0.9.26): "desktop notifications" box on the Watch tab; the browser's own notifications (offline), each new hit once, only while the page is in the background, more than 3 at once as one summary; click opens the Watch tab


From a check of JS8-Tactical upstream (2026-12-13, 1.2.0-alpha.8; changes since 2026-12-09):

- [x] 33. MGRS squares that aren't in their zone or band (v0.9.30): "3XSU" used to land at longitude -896; now a result outside its latitude band (half a cell of slack) or more than 6.5 degrees from its zone's centre line is not a location, and longitudes wrap into -180..180. Round trip now covers Svalbard, the far north, Antarctica and the date line
- [x] 34. Portable callsigns, /P and /M as their own stations, as desktop JS8Call (v0.9.32): parsing.same_station (whole callsign) and parsing.is_me (our call, or the base of our call: a /P station still answers to the base, home does not answer to /P), used for own traffic in Watch, Net log, Mail, Held and the TX checks. Your /P station heard at home now raises Watch hits and counts as a net check-in (shown as heard, KE8SWO/P). Stations, the map and events stay keyed by the base call
- [ ] 35. Read-only view for the local network (their "mesh dashboard"): optional, off by default; serve a read-only Traffic / Digest / Map page on the Wi-Fi or LAN address so others on a mesh can follow; no route that sends, queues or changes settings; Host header must match the bound address
- [ ] 36. Live lists keep your place: a mouse-wheel or touchpad scroll up stops following the newest row, reaching the bottom follows again (their issue #132); check the Events list and the Tactical lists
- [x] 37. Automatic quiet at net time and skip the transmit confirm (v0.9.31): per-plan "automatically, without asking" quiet (autoquiet.py, background thread, start time to start + length); "Don't ask again" on the transmit dialog, back on in Settings

From a check of JS8-Tactical upstream (2026-12-19, master after 1.2.0-alpha.8; changes since 2026-12-13):

- [x] 38. Check the radio moved after a QSY (v0.9.35, dialcheck.py): after every RIG.SET_FREQ (net switch, Return, by hand) the dial is read back with RIG.GET_FREQ, for up to 4 s and then every 2 s for 20 s, because JS8Call repeats the asked frequency until its own polls of the radio (Poll Interval) show the real one. If the radio isn't there, a red bar says where it is and the TX log says "error: dial reads ..." instead of "sent"; a slow radio that arrives late clears both. Tested against a simulated JS8Call only, not yet on a radio
- [ ] 39. Screenshot mode, display only: a Settings switch that shows a made-up callsign for every station (same station, same alias, keyed on this machine) and hides grids, MGRS and lat/lon in the page and on the map; nothing sent, stored or exported changes (the digest export's "No callsigns" stays as it is)

From a look at JS8-Tactical's layout, security and stability fixes (2026-12-23, master 73994684):

- [x] 40. Only the tracker's own page may use the API (v0.9.33, localguard.py): the server sent CORS "*", so any web site open in the browser could fetch a transmit confirm token and redeem it (send on air), switch the rig or change JS8Call's settings. Now: no CORS headers; Host must be this machine (127.0.0.1, localhost, ::1, or JS8T_ALLOWED_HOSTS), no Host refused (stops DNS rebinding, as their e09c0154); POST/PUT/DELETE refused when Origin is another site or "null", or Sec-Fetch-Site is cross-site. The page calls its own origin, so localhost and 127.0.0.1 both work; curl and scripts on this machine are unaffected
- [x] 41. Map: stations in the same grid square share one dot with a count (v0.9.34); clicking it lists them, newest first, and a name in the list opens that station. A dot in our own square sits just below the ★ pin
- [ ] 42. Rest of the map idea in their fb8e250d: callsigns only where they fit (labels of neighbouring squares can still overlap); contact lines between other stations off until asked for. For item 35, when it comes back: phone-width layout (their 5639312c) and the same Host check

From the plan to bring all the networks into one picture (2026-12-23):

- [x] 43. Meshtastic in, receive only (v0.9.36, mesh.py): one board on USB, positions and texts on the map and in Traffic > Mesh; own tables, nothing goes to the mesh, JS8 or ATAK. Tested against a simulated board only
- [x] 44. Online SDRs in, receive only (v0.9.37, sdr.py, js8frames.py): KiwiSDRs through kiwirecorder, decoded by JS8Call 2.2.0's stand-alone js8 program, up to 4 SDRs on up to 4 frequencies; own table, map rings, Traffic > SDR with "your radio" beside it. Tested against a pretend KiwiSDR only (tests/fake_kiwi.py)
- [x] 46. Online SDRs, after the first real ones answered (v0.9.38): frequencies per SDR, up to 6 SDRs, a suggested set with two receivers per coast, the owner's limits named and respected, an SDR panel of its own, and a line on the map to each SDR that heard you
- [ ] 45. Online SDRs, later: OpenWebRX and WebSDR receivers; a USB SDR at home, which also works without internet
- [x] 47. Nothing tied to one person (v0.9.39): the default callsign is N0CALL, or the one from et-user (/etc/hamradio/state) until one is saved in Settings; the forms folder is found in whichever JS8Spotter version is under ~/radio
- [x] 48. SDR hits stay on the map no longer than local ones (v0.9.40): dashed lines follow Line fade, a new Window applies at once, an open popup no longer holds old rings; the Window box shows the 6 h it starts with
- [x] 49. Old or live? (v0.9.41): a red bar and a grey page when the tracker stops, by itself back to normal when it returns; SDR in the header says Live only while sound is being decoded
- [x] 50. Transmit confirm on one click (v0.9.42): the TX tag in the panel bar switches it on and off, amber when off, in step with Settings

## Still to do on the air

- [ ] Online SDRs with a real KiwiSDR: decodes on 7.078 within a few minutes, none skipped, and the same with three SDRs
- [ ] Meshtastic in with a real T114: found by itself, a friend's position and text show up, unplug and replug

- [x] @GHOSTNET SNR? (2026-12-10)
- [ ] AGN? on a partial message
- [ ] QSY to 7.108 and Return
- [ ] Post for pickup to own call (check JS8Call accepts INBOX.STORE_MESSAGE)
- [ ] Report trial, JS8Call box half: compose, Put in JS8Call box, check the text appears in JS8Call
- [ ] Report trial, Transmit half: compose, Review and transmit, confirm
