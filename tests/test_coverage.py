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
