"""Plain-text digest export (file and clipboard share this endpoint)."""

import pytest

from digest_export import Anonymizer, format_digest
from models import ParsedEvent, utc_now

DIGEST = {
    "window_minutes": 360,
    "band": "40m",
    "generated_at": "2026-12-10T14:00:00+00:00",
    "summary": {"total_events": 3, "active_stations": 2, "active_nets": 1, "emergency_count": 0,
                "report_count": 1, "msg_count": 1, "bulletin_count": 0},
    "emergencies": [],
    "reports": [{"timestamp": "2026-12-10T13:30:00+00:00", "report_type": "SITREP", "from_call": "K9DGY",
                 "to_call": None, "group_name": "@GHOSTNET", "grid": "EN52ab", "priority": "normal",
                 "fields": {"STATUS": "ALL OK"}, "summary": "", "raw_text": "K9DGY: @GHOSTNET SITREP STATUS: ALL OK"}],
    "messages": [{"timestamp": "2026-12-10T13:16:00+00:00", "kind": "msg_to", "from_call": "K9DGY",
                  "to_call": "KF5HCR", "status": "stored",
                  "body": "KF5HCR GLAD TO HELP WITH RELAYS, IM SMACK DAB IN MID-USA"}],
    "bulletins": [],
    "mailbox_summary": [{"to_call": "KF5HCR", "total_count": 1, "pending_count": 1,
                         "latest_at": "2026-12-10T13:16:00+00:00", "from_calls": ["K9DGY"]}],
    "nets": [{"name": "@GHOSTNET", "net_control": "WR4ITH", "active_station_count": 5, "checkin_count": 2,
              "report_count": 1, "last_activity_at": "2026-12-10T13:47:00+00:00"}],
}
EVENTS = [
    {"timestamp": "2026-12-10T13:17:13+00:00", "band": "40m", "missing_parts": "",
     "raw_text": "K9DGY: @GHOSTNET MSG TO: KF5HCR GLAD TO HELP"},
    {"timestamp": "2026-12-10T13:16:00+00:00", "band": "40m", "missing_parts": "start",
     "raw_text": "QUIET HR NTR"},
]


def test_reports_scope_has_sections_but_no_log():
    text = format_digest(DIGEST, EVENTS, scope="reports", my_call="KE8SWO")
    assert text.startswith("JS8-TRACKER DIGEST\nWindow: last 6 hours, 40m\n")
    assert "Generated: 2026-12-10 14:00Z by KE8SWO" in text
    for title in ("== REPORTS (1) ==", "== MESSAGES (1) ==", "== HELD TRAFFIC (1) ==", "== NETS (1) =="):
        assert title in text
    assert "13:30Z  SITREP  from K9DGY to @GHOSTNET  [EN52ab]" in text
    assert "    STATUS: ALL OK" in text
    assert "FULL LOG" not in text


def test_full_scope_appends_log_oldest_first():
    text = format_digest(DIGEST, EVENTS, scope="full")
    log = text.split("== FULL LOG (2) ==")[1].strip().splitlines()
    assert log[0] == "13:16:00Z  40m [partial: start] QUIET HR NTR"
    assert log[1].startswith("13:17:13Z  40m K9DGY: @GHOSTNET")


def test_anonymized_has_no_callsigns_and_stable_aliases():
    text = format_digest(DIGEST, EVENTS, scope="full", anonymize=True, my_call="KE8SWO")
    for call in ("K9DGY", "KF5HCR", "WR4ITH", "KE8SWO"):
        assert call not in text
    assert "@GHOSTNET" in text                      # nets stay
    assert "[EN52]" in text and "EN52ab" not in text
    # K9DGY is the first callsign seen, so STN-1 everywhere, in fields and in free text
    assert "from STN-1 to @GHOSTNET" in text
    assert "STN-1: @GHOSTNET MSG TO: STN-2 GLAD TO HELP" in text
    assert "for STN-2: 1 waiting of 1, from STN-1" in text


@pytest.mark.parametrize("text,expected", [
    ("KE8SWO/P DE VE3ABC", "STN-1 DE STN-2"),
    ("SEE EFF.ORG/DEEPLINKS/2026/12/K9DGY-STORY FBK", "SEE EFF.ORG/DEEPLINKS/2026/12/K9DGY-STORY FBK"),
    ("GRID EN82PI SNR -10", "GRID EN82 SNR -10"),
    ("2E0ABC AND 9A1A", "STN-1 AND STN-2"),
    ("HEARTBEAT 73 QSL", "HEARTBEAT 73 QSL"),
    ("@KM4IXO SNR? @GHOSTNET", "@STN-1 SNR? @GHOSTNET"),
])
def test_anonymizer_text(text, expected):
    assert Anonymizer(True).text(text) == expected


def test_known_callsign_glued_to_text_is_removed():
    # old doubled decodes like "KF5HCR GLAD TKF5HCR GLAD T"
    events = [{"timestamp": "2026-12-10T13:16:41+00:00", "band": "40m", "missing_parts": None,
               "raw_text": "KF5HCR GLAD TKF5HCR GLAD T", "source_station": "KF5HCR", "target_station": None}]
    text = format_digest({"window_minutes": 60}, events, scope="full", anonymize=True)
    assert "KF5HCR" not in text
    assert "STN-1 GLAD TSTN-1 GLAD T" in text


def test_net_named_after_a_callsign_is_swapped():
    a = Anonymizer(True)
    assert a.call("@GHOSTNET") == "@GHOSTNET"
    assert a.call("@KM4IXO") == "@STN-1"
    assert a.call("KM4IXO") == "STN-1"


def test_anonymizer_off_is_identity():
    a = Anonymizer(False)
    assert a.text("K9DGY: EN52ab") == "K9DGY: EN52ab"
    assert a.call("K9DGY") == "K9DGY"


# ---- endpoint ----

httpx = pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402


def _event(raw, src, missing=""):
    return ParsedEvent(id=raw[:20] + src, timestamp=utc_now(), raw_text=raw, event_type="heartbeat_report",
                       source_station=src, target_station="KE5LYN", group_name=None, snr=-5,
                       hearing_layer="reported", confidence="high", grid_in_text=None, parser_note=None,
                       band="40m", missing_parts=missing)


def test_export_endpoint(backend_module, temp_db, monkeypatch):
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)
    backend_module.store_event(_event("K9DGY: KE5LYN HEARTBEAT SNR +04", "K9DGY"))
    client = TestClient(backend_module.app)

    r = client.get("/api/tactical/digest/export?minutes=60&scope=full")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert "K9DGY: KE5LYN HEARTBEAT SNR +04" in r.text

    r = client.get("/api/tactical/digest/export?minutes=60&scope=full&anonymize=true")
    assert "K9DGY" not in r.text and "KE5LYN" not in r.text
    assert "STN-1: STN-2 HEARTBEAT SNR +04" in r.text

    r = client.get("/api/tactical/digest/export?minutes=60")
    assert "FULL LOG" not in r.text

    assert client.get("/api/tactical/digest/export?scope=everything").status_code == 422
