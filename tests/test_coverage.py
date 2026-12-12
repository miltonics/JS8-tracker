"""Reply tracking and coverage from a synthetic ALL.TXT in JS8Call's format."""

import sqlite3
from datetime import datetime, timezone

import pytest

import coverage

ME = "KE8SWO"


def rx(stamp, snr, text, flags=3, off=1500):
    snr_txt = str(snr) if snr < 0 else f"  {snr}"        # ALL.TXT glues a negative SNR to the time
    return f"{stamp}{snr_txt}  0.1 {off} A  XXXXXXXXXXXX         {flags}    {text} "


def txl(stamp, text):
    return f"{stamp}  Transmitting 7.107 MHz  JS8:  {text}"


LOG = [
    "2026-12-10 21:00:00  7.107 MHz  JS8",
    rx("2026-12-10 21:00:30", -12, "N4WDE: @GHOSTNET HEARTBEAT EM71"),
    # our @GHOSTNET SNR?, sent as two frames
    txl("2026-12-10 21:05:45", "KE8SWO: "),
    txl("2026-12-10 21:06:00", "@GHOSTNET SNR? "),
    rx("2026-12-10 21:06:35", -16, "N4WDE: KE8SWO SNR -06"),
    rx("2026-12-10 21:06:42", -4, "KD9KUA: KE8SWO SNR +25"),
    rx("2026-12-10 21:30:00", 3, "AD8IM: KE8SWO SNR -07"),           # outside the 10-minute window
    # a heartbeat and its acknowledgement
    txl("2026-12-10 22:00:00", "KE8SWO: @HB HEARTBEAT EN82 "),
    rx("2026-12-10 22:00:30", -9, "K5AHS: KE8SWO HEARTBEAT SNR -21"),
    # a multi-frame HEARING list (auto) and our answer to someone else's SNR? (no reply expected)
    txl("2026-12-10 22:03:00", "KE8SWO: KJ4UYO HEARING "),
    txl("2026-12-10 22:03:15", "AD8IM KD9NJ"),
    txl("2026-12-10 22:03:30", "J K5AH"),
    txl("2026-12-10 22:03:45", "S"),
    txl("2026-12-10 22:22:30", "KE8SWO: WR4ITH SNR -11 "),
    # a query to one station and its answer
    txl("2026-12-10 22:30:00", "KE8SWO: "),
    txl("2026-12-10 22:30:15", "WR4ITH QUERY MSGS "),
    rx("2026-12-10 22:31:00", 2, "WR4ITH: KE8SWO YES MSG ID 725"),
    rx("2026-12-10 22:31:30", 1, "KD9KUA: KE8SWO HELLO"),             # other station: not an answer to WR4ITH
]
NOW = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)


@pytest.fixture
def con(tmp_path):
    p = tmp_path / "ALL.TXT"
    p.write_text("\n".join(LOG) + "\n")
    c = sqlite3.connect(":memory:")
    cur = c.cursor()
    coverage.init_schema(cur)
    cur.execute("CREATE TABLE stations (callsign TEXT PRIMARY KEY, best_grid TEXT)")
    cur.executemany("INSERT INTO stations VALUES (?, ?)", [("N4WDE", "EM71"), ("KD9KUA", "EN53"), ("K5AHS", "EM42")])
    r = coverage.sync(c, p, ME, now=NOW)
    assert r["ok"] and r["full"]
    return c, p


def test_classify_sent():
    c = lambda t: coverage.classify_sent(t, ME)[:2]
    assert c("KE8SWO: @GHOSTNET SNR?") == ("snr?", "@GHOSTNET")
    assert c("KE8SWO: WR4ITH SNR -11") == ("snr", "WR4ITH")
    assert c("KE8SWO: @HB HEARTBEAT EN82") == ("hb", "@HB")
    assert c("KE8SWO: WR4ITH QUERY MSG 725") == ("query", "WR4ITH")
    assert c("KE8SWO: AG4KN AGN?") == ("agn", "AG4KN")
    assert c("KE8SWO: @GHOSTNET #SITREP S:GREEN") == ("report", "@GHOSTNET")
    assert c("KE8SWO: KJ4UYO HEARING AD8IM") == ("auto", "KJ4UYO")
    assert c("KE8SWO: K9DGY SEE YOU AT 18Z") == ("msg", "K9DGY")


def test_frames_stitched_and_readings_stored(con):
    con, _ = con
    cur = con.cursor()
    sent = dict(cur.execute("SELECT text, kind FROM tx_sent").fetchall())
    assert sent == {"KE8SWO: @GHOSTNET SNR?": "snr?", "KE8SWO: @HB HEARTBEAT EN82": "hb",
                    "KE8SWO: KJ4UYO HEARING AD8IM KD9NJJ K5AHS": "auto", "KE8SWO: WR4ITH SNR -11": "snr",
                    "KE8SWO: WR4ITH QUERY MSGS": "query"}
    out = cur.execute("SELECT call, snr, kind FROM rf_obs WHERE dir='out' ORDER BY ts").fetchall()
    assert out == [("N4WDE", -6, "snr"), ("KD9KUA", 25, "snr"), ("AD8IM", -7, "snr"), ("K5AHS", -21, "hb")]
    assert cur.execute("SELECT COUNT(*) FROM rf_obs WHERE dir='in'").fetchone()[0] == 7


def test_incremental_pass_adds_nothing_twice(con):
    con, path = con
    r = coverage.sync(con, path, ME, now=NOW)
    assert r["ok"] and not r["full"] and r["new_obs"] == 0 and r["new_sent"] == 0
    with open(path, "a") as f:
        f.write(rx("2026-12-10 22:50:00", -3, "N0DDK: KE8SWO SNR -08") + "\n")
    assert coverage.sync(con, path, ME, now=NOW)["new_obs"] == 2      # heard here + heard you


def test_unfinished_transmission_waits(tmp_path):
    p = tmp_path / "ALL.TXT"
    p.write_text(txl("2026-12-10 22:59:45", "KE8SWO: ") + "\n")
    c = sqlite3.connect(":memory:")
    coverage.init_schema(c.cursor())
    coverage.sync(c, p, ME, now=NOW)
    assert c.execute("SELECT COUNT(*) FROM tx_sent").fetchone()[0] == 0     # may still be sending
    with open(p, "a") as f:
        f.write(txl("2026-12-10 23:00:00", "@GHOSTNET SNR? ") + "\n")
    coverage.sync(c, p, ME, now=datetime(2026, 12, 10, 23, 5, tzinfo=timezone.utc))
    assert [r[0] for r in c.execute("SELECT text FROM tx_sent")] == ["KE8SWO: @GHOSTNET SNR?"]


def test_replies_linked(con):
    con, _ = con
    items = {i["text"]: i for i in coverage.replies(con.cursor(), ME, NOW)}
    snr = items["KE8SWO: @GHOSTNET SNR?"]
    assert snr["status"] == "answered" and snr["answered_by"] == 2
    assert [(r["call"], r["they_hear_you"], r["you_hear_them"]) for r in snr["replies"]] == [("N4WDE", -6, -16), ("KD9KUA", 25, -4)]
    hb = items["KE8SWO: @HB HEARTBEAT EN82"]
    assert [(r["call"], r["they_hear_you"]) for r in hb["replies"]] == [("K5AHS", -21)]
    q = items["KE8SWO: WR4ITH QUERY MSGS"]
    assert [r["text"] for r in q["replies"]] == ["KE8SWO YES MSG ID 725"]
    assert "KE8SWO WR4ITH SNR -11" not in items and "KE8SWO: WR4ITH SNR -11" not in items   # expects no reply
    every = coverage.replies(con.cursor(), ME, NOW, include_all=True)
    assert len(every) == 5


def test_waiting_and_no_answer(con):
    con, _ = con
    cur = con.cursor()
    cur.execute("INSERT INTO tx_sent VALUES ('2026-12-10T22:58:00+00:00', '40m', 'KE8SWO: @MAGNET SNR?', 'snr?', '@MAGNET')")
    items = {i["text"]: i["status"] for i in coverage.replies(cur, ME, NOW)}
    assert items["KE8SWO: @MAGNET SNR?"] == "waiting"
    later = datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc)
    assert {i["text"]: i["status"] for i in coverage.replies(cur, ME, later)}["KE8SWO: @MAGNET SNR?"] == "no answer"


def test_coverage_both_directions(con):
    con, _ = con
    d = coverage.coverage(con.cursor(), ME, "EN82", NOW, days=1)
    st = {s["call"]: s for s in d["stations"]}
    assert st["N4WDE"]["status"] == "two-way" and st["N4WDE"]["heard_here"]["n"] == 2 and st["N4WDE"]["heard_you"]["median"] == -6
    assert st["N4WDE"]["km"] and st["N4WDE"]["grid"] == "EM71"
    assert st["WR4ITH"]["status"] == "you hear them"
    assert d["totals"]["two-way"] == 4          # N4WDE, KD9KUA, AD8IM, K5AHS
    h21 = d["hours"][21]
    assert h21["heard_here"] == 3 and h21["heard_you"] == 3      # N4WDE, KD9KUA, AD8IM (21:30)
    assert {g["grid"] for g in d["grids"]} == {"EM71", "EN53", "EM42"}
    assert d["bands"] == ["40m"]
    assert coverage.coverage(con.cursor(), ME, "EN82", NOW, days=1, band="20m")["stations"] == []


def test_long_read_commits_in_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(coverage, "COMMIT_EVERY", 3)
    p = tmp_path / "ALL.TXT"
    p.write_text("\n".join(LOG) + "\n")
    c = sqlite3.connect(":memory:")
    coverage.init_schema(c.cursor())
    calls = []

    class Spy:
        def __init__(self, con): self.con = con
        def cursor(self): return self.con.cursor()
        def commit(self): calls.append(1); self.con.commit()
    coverage.sync(Spy(c), p, ME, now=NOW)
    assert len(calls) >= 3


def _obs(cur, rows):
    cur.executemany("INSERT OR IGNORE INTO rf_obs (ts, call, dir, band, snr, kind) VALUES (?, ?, 'in', ?, ?, 'msg')", rows)


def test_vs_usual_cancels_station_strength():
    from datetime import timedelta
    c = sqlite3.connect(":memory:")
    cur = c.cursor()
    coverage.init_schema(cur)
    cur.execute("CREATE TABLE stations (callsign TEXT PRIMARY KEY, best_grid TEXT)")
    # LOUD runs big power: usually +5 here; QRP is usually -18. History: 12 readings over 4 days each
    hist = []
    for i in range(12):
        t = (NOW - timedelta(days=2 + i % 4, minutes=i)).isoformat()
        hist += [(t, "LOUD1", "40m", 5), (t, "QRP1", "40m", -18), (t, "NEW1" if i < 3 else "NEW2", "40m", -10)]
    _obs(cur, hist)
    # last hour: LOUD is +1 (raw: strong, but 4 dB under its usual); QRP is -14 (raw: weak, but 4 dB better)
    now_rows = [((NOW - timedelta(minutes=m)).isoformat(), call, "40m", v)
                for m, call, v in ((5, "LOUD1", 1), (6, "QRP1", -14), (7, "NEW1", -9), (8, "LOUD1", 1))]
    _obs(cur, now_rows)
    d = coverage.coverage(cur, ME, "EN82", NOW, days=1 / 24, vs_usual=True)
    st = {s["call"]: s["heard_here"] for s in d["stations"]}
    assert st["LOUD1"]["median"] == 1 and st["LOUD1"]["vs_usual"] == -4
    assert st["QRP1"]["median"] == -14 and st["QRP1"]["vs_usual"] == 4
    assert st["LOUD1"]["usual"] == [{"band": "40m", "median": 5, "n": 12, "days": 4}]
    assert st["NEW1"]["vs_usual"] is None            # 3 readings: no usual yet
    assert d["baseline"]["min_n"] == coverage.BASELINE_MIN_N
    # a band with no history of its own is not compared with the 40m usual
    _obs(cur, [((NOW - timedelta(minutes=3)).isoformat(), "QRP1", "20m", 10)])
    q = {s["call"]: s["heard_here"] for s in coverage.coverage(cur, ME, "EN82", NOW, days=1 / 24, vs_usual=True)["stations"]}
    assert q["QRP1"]["vs_usual"] == 4 and [u["band"] for u in q["QRP1"]["usual"]] == ["40m"]
    assert "vs_usual" not in coverage.coverage(cur, ME, "EN82", NOW, days=1 / 24)["stations"][0]["heard_here"]


def test_bad_snr_readings_dropped(tmp_path):
    p = tmp_path / "ALL.TXT"
    p.write_text("\n".join([rx("2026-12-10 21:00:30", -60, "KI4HDU: @HB HEARTBEAT EM85"),
                            rx("2026-12-10 21:01:00", -12, "KI4HDU: @HB HEARTBEAT EM85")]) + "\n")
    c = sqlite3.connect(":memory:")
    coverage.init_schema(c.cursor())
    coverage.sync(c, p, ME, now=NOW)
    assert [r[0] for r in c.execute("SELECT snr FROM rf_obs")] == [-12]
    c.execute("INSERT INTO rf_obs VALUES ('2026-12-01T00:00:00+00:00', 'OLD', 'in', '40m', -61, 'msg')")
    coverage.init_schema(c.cursor())                  # stored before the floor: removed at start
    assert c.execute("SELECT COUNT(*) FROM rf_obs WHERE snr < -30").fetchone()[0] == 0


MIDNIGHT = [
    "2026-12-11 23:58:12  7.107 MHz  JS8",
    rx("2026-12-11 23:58:30", -18, "KE5LYN: AL0A HEARTBEAT SNR -19"),
    # JS8Call wrote the last decodes before midnight with the next day's date
    rx("2026-12-12 23:59:45", -17, "K5AHS: KD9KUA HEARTBEAT SNR -11"),
    "2026-12-12 00:01:41  7.107 MHz  JS8",
    rx("2026-12-12 00:01:15", -15, "KF5JUQ: @HB HEARTBEAT EM12"),
    txl("2026-12-12 02:47:45", "KE8SWO: "),
    txl("2026-12-12 02:48:00", "@GHOSTNET SNR? "),
    rx("2026-12-12 02:48:15", -9, "K5AHS: KE8SWO SNR -14"),
    rx("2026-12-12 02:48:15", -8, "N4WDE: KE8SWO SNR +00"),
]


def test_misdated_midnight_lines_do_not_stop_reading(tmp_path):
    import alltxt
    p = tmp_path / "ALL.TXT"
    p.write_text("\n".join(MIDNIGHT) + "\n")
    stamps = [m.timestamp for m in alltxt.iter_messages(p)]
    assert "2026-12-11T23:59:45+00:00" in stamps and not any(s.startswith("2026-12-12T23") for s in stamps)
    now = datetime(2026, 12, 12, 2, 55, tzinfo=timezone.utc)
    c = sqlite3.connect(":memory:")
    coverage.init_schema(c.cursor())
    # a database already caught by it: bookmark and a reading dated a day ahead
    c.execute("INSERT INTO coverage_meta VALUES ('alltxt_since', '2026-12-12T23:56:45+00:00')")
    c.execute("INSERT INTO rf_obs VALUES ('2026-12-12T23:59:45+00:00', 'K5AHS', 'in', '40m', -17, 'msg')")
    c.execute("INSERT INTO rf_obs VALUES ('2026-12-11T23:58:30+00:00', 'KE5LYN', 'in', '40m', -18, 'msg')")
    coverage.sync(c, p, ME, now=now)
    assert c.execute("SELECT COUNT(*) FROM rf_obs WHERE ts > ?", (now.isoformat(),)).fetchone()[0] == 0
    snr = [i for i in coverage.replies(c.cursor(), ME, now) if i["text"] == "KE8SWO: @GHOSTNET SNR?"][0]
    assert [(r["call"], r["they_hear_you"]) for r in snr["replies"]] == [("K5AHS", -14), ("N4WDE", 0)]
    since = c.execute("SELECT value FROM coverage_meta WHERE key = 'alltxt_since'").fetchone()[0]
    assert datetime.fromisoformat(since) <= now
