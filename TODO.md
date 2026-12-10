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
