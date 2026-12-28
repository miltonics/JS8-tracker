"""MCForms decoding. Uses a small form written here, not the operator's files."""

import sqlite3
from datetime import datetime, timezone

import mcforms

FORM = """Test Check-in|F!104

# a comment
! Heading
? Current status
@1 *All normal - Green
@2 Degraded - Yellow
@3 Problems - Red
.
? Second question
@0 *Nothing
@E Something

? Third question
@0 *Nothing
@E Something

[ST] State (2-letter code):
[GR] Maidenhead Grid Square:
"""
HEARD = datetime(2026, 11, 11, 4, 7, tzinfo=timezone.utc)


def forms(tmp_path):
    (tmp_path / "MCF104.txt").write_text(FORM)
    return mcforms.load_forms(tmp_path)


def test_parse_form(tmp_path):
    f = forms(tmp_path)["104"]
    assert f["title"] == "Test Check-in" and len(f["questions"]) == 3
    assert f["questions"][0]["options"] == {"1": "All normal - Green", "2": "Degraded - Yellow", "3": "Problems - Red"}
    assert f["questions"][0]["default"] == "1"
    assert f["fields"] == {"ST": "State (2-letter code)", "GR": "Maidenhead Grid Square"}


def test_find_and_decode(tmp_path):
    found = mcforms.find_form("KF5NRU: @SITREP  F!104 3E0 ST[TX] GR[EM23GQ] #KISE ♢ ")
    assert found["form_id"] == "104" and found["answers"] == "3E0" and found["to"] == "@SITREP"
    assert found["fields"] == {"ST": "TX", "GR": "EM23GQ"} and found["datecode"] == "#KISE" and found["text"] == ""
    d = mcforms.decode(found, forms(tmp_path))
    assert d["status"] == "red" and [x["a"] for x in d["qa"]] == ["Problems - Red", "Something", "Nothing"]
    assert d["fields"][1] == {"tag": "GR", "label": "Maidenhead Grid Square", "value": "EM23GQ"}


def test_not_forms():
    assert mcforms.find_form("AD0RS/CO: KB8JEP  E? F!104 ♢") is None       # a request for the form
    assert mcforms.find_form("W9BVM: KC0UWF  INFO, F!701C, COND ♢") is None
    assert mcforms.find_form("N0X: hello") is None


def test_free_text_relay_and_no_datecode():
    f = mcforms.find_form("WA9GMW: N0YJ MSG F!700 22525 ANY ONE AROUND? ♢")
    assert (f["to"], f["text"], f["datecode"]) == ("N0YJ", "ANY ONE AROUND?", None)
    f = mcforms.find_form("N0X: @MAGNET F!304 12 NA[ROADS OUT] #KISE *DE* W1AW")
    assert f["origin"] == "W1AW" and f["fields"] == {"NA": "ROADS OUT"}


def test_mismatch_and_unknown(tmp_path):
    fs = forms(tmp_path)
    d = mcforms.decode(mcforms.find_form("A1B: @X F!104 10 #KISE"), fs)
    assert d["qa"] == [] and "different revision" in d["note"]
    d = mcforms.decode(mcforms.find_form("A1B: @X F!104C 100 #KISE"), fs)
    assert len(d["qa"]) == 3 and "variant" in d["note"]
    d = mcforms.decode(mcforms.find_form("A1B: @X F!999 1"), fs)
    assert not d["known"] and "not in your forms folder" in d["note"]


def test_datecode():
    assert mcforms.decode_datecode("#KISE", HEARD) == "2026-11-09T18:08:00+00:00"
    assert mcforms.decode_datecode("#L4X3", datetime(2027, 1, 2, tzinfo=timezone.utc)) == "2026-12-31T23:58:00+00:00"
    assert mcforms.decode_datecode("#ZZZZ", HEARD) is None


def test_sync_directed_incremental_and_resends(tmp_path):
    p = tmp_path / "DIRECTED.TXT"
    line = "{}\t7.107000\t1048\t-03\tKF5NRU: @SITREP  F!104 100 ST[TX] GR[EM23GQ] #KISE ♢ \n"
    p.write_text(line.format("2026-11-11 04:01:42") + "2026-11-11 04:02:00\t7.107000\t1\t-03\tW1AW: @HB HEARTBEAT ♢\n")
    con = sqlite3.connect(":memory:")
    mcforms.init_schema(con.cursor())
    assert mcforms.sync(con, p) == 1 and mcforms.sync(con, p) == 0
    with open(p, "a") as f:
        f.write(line.format("2026-11-11 04:02:30"))          # same transmission seen twice: not a resend
        f.write(line.format("2026-11-11 09:00:00"))          # resent later
        f.write("2026-11-11 09:01:00\t7.107000\t1\t-03\tKF5NRU: @SITREP  F!104 3")   # half written
    assert mcforms.sync(con, p) == 0
    rows = mcforms.listing(con.cursor(), forms(tmp_path), days=3650, now=HEARD)
    assert len(rows) == 1 and rows[0]["heard"] == 2 and rows[0]["band"] == "40m" and rows[0]["snr"] == -3
    assert rows[0]["decoded"]["status"] == "green" and rows[0]["filled_at"].startswith("2026-11-09T18:08")


def test_forms_folder_is_found_for_any_js8spotter_version(tmp_path, monkeypatch):
    import os
    monkeypatch.delenv("JS8T_FORMS_DIR", raising=False)
    monkeypatch.setattr(mcforms, "RADIO_DIR", tmp_path)
    assert mcforms.load_forms() == {}                  # no JS8Spotter yet
    old = tmp_path / "js8spotter-117" / "forms"
    new = tmp_path / "js8spotter-1.21.0" / "js8spotter" / "forms"
    for age, d in ((2000, old), (1000, new)):
        d.mkdir(parents=True)
        (d / "MCF104.txt").write_text(FORM)
        os.utime(d / "MCF104.txt", (1e9 - age, 1e9 - age))
    assert mcforms.forms_dir() == new
    assert "104" in mcforms.load_forms()
