"""Joining JS8Call API frames (RX.ACTIVITY + BITS) into whole messages.

The frame sequence below is real traffic from 7.107 MHz, 2026-12-10 13:15 UTC,
copied from JS8Call's ALL.TXT. BITS: 1 = first frame, 0 = middle, 2 = last.
"""

import pytest

from parsing import FrameAssembler

GHOSTNET = [
    (1, "K9DGY: "),
    (0, "@GHOSTNET MSG TO: "),
    (0, "KF5HCR GLAD T"),
    (0, "O HELP WITH RELAYS, I"),
    (0, "M SMACK DAB IN "),
    (2, "MID-USA AT7"),
]
WHOLE = "K9DGY: @GHOSTNET MSG TO: KF5HCR GLAD TO HELP WITH RELAYS, IM SMACK DAB IN MID-USA AT7"


def feed(asm, frames, offset=1193, start=0.0, step=15.0, speed=0):
    out = []
    for i, (bits, text) in enumerate(frames):
        out += asm.push(text, bits, offset, speed, now=start + i * step)
    return out


def test_whole_message():
    out = feed(FrameAssembler(), GHOSTNET)
    assert len(out) == 1
    assert out[0].text == WHOLE
    assert out[0].complete and out[0].missing_parts == ""
    assert out[0].frames == 6


def test_single_frame_message():
    out = FrameAssembler().push("KM4IXO: KD9KUA HEARTBEAT SNR +08 ", 3, 2050, now=0)
    assert [m.text for m in out] == ["KM4IXO: KD9KUA HEARTBEAT SNR +08"]
    assert out[0].complete


def test_eot_diamond_is_dropped():
    out = FrameAssembler().push("W4CAT: @GHOSTNET SNR? ♢ ", 3, 970, now=0)
    assert out[0].text == "W4CAT: @GHOSTNET SNR?"


def test_missing_start():
    out = feed(FrameAssembler(), GHOSTNET[2:])
    assert len(out) == 1
    assert out[0].missing == ["start"]
    assert out[0].text.startswith("KF5HCR GLAD TO HELP")


def test_missing_end_flushed_by_timeout():
    asm = FrameAssembler()
    assert feed(asm, GHOSTNET[:3]) == []          # last frame at t=30
    assert asm.expire(now=30 + 15 * 15) == []     # still within 15 frames + 5 s
    out = asm.expire(now=30 + 15 * 15 + 6)
    assert len(out) == 1 and out[0].missing == ["end"]
    assert out[0].text == "K9DGY: @GHOSTNET MSG TO: KF5HCR GLAD T"


def test_new_first_frame_closes_unfinished_message():
    asm = FrameAssembler()
    feed(asm, GHOSTNET[:2])
    out = asm.push("KB1IQS: @GHOSTNET SNR? ", 3, 1195, now=30)
    assert [m.missing for m in out] == [["end"], []]
    assert out[1].text == "KB1IQS: @GHOSTNET SNR?"


def test_late_frames_still_join():
    # JS8Call decodes in passes; frames of one message can arrive minutes apart
    # (the KB1IQS QUERY MSG 276 frames came 2 fast periods apart).
    times = [0, 15, 30, 120, 135, 200]
    asm = FrameAssembler()
    out = []
    for (bits, text), t in zip(GHOSTNET, times):
        out += asm.push(text, bits, 1193, 0, now=t)
    assert [m.text for m in out] == [WHOLE]
    assert out[0].complete


def test_stations_on_different_offsets_do_not_mix():
    asm = FrameAssembler()
    out = []
    other = [(1, "KF5YWQ: "), (2, "K5AHS HEARTBEAT SNR +04 ")]
    for i in range(6):
        out += asm.push(GHOSTNET[i][1], GHOSTNET[i][0], 1193, 0, now=i * 15)
        if i < 2:
            out += asm.push(other[i][1], other[i][0], 792, 0, now=i * 15 + 0.1)
    texts = sorted(m.text for m in out)
    assert texts == sorted([WHOLE, "KF5YWQ: K5AHS HEARTBEAT SNR +04"])
    assert all(m.complete for m in out)


def test_small_offset_drift_is_same_message():
    out = []
    asm = FrameAssembler()
    for i, (bits, text) in enumerate(GHOSTNET):
        out += asm.push(text, bits, 1193 + (i % 3) - 1, 0, now=i * 15)
    assert [m.text for m in out] == [WHOLE]


@pytest.mark.parametrize("speed,wait,flushed", [(2, 6 * 15 + 4, False), (2, 6 * 15 + 6, True),
                                                 (4, 30 * 15 + 4, False), (4, 30 * 15 + 6, True)])
def test_timeout_follows_speed(speed, wait, flushed):
    asm = FrameAssembler()
    feed(asm, GHOSTNET[:2], speed=speed, step=1)     # last frame at t=1
    assert bool(asm.expire(now=1 + wait)) is flushed


# ---- through the backend: RX.ACTIVITY packets to stored events ----

def activity(bits, text, utc_s, offset=1193):
    return {"type": "RX.ACTIVITY", "value": text,
            "params": {"BITS": bits, "DIAL": 7107000, "FREQ": 7107000 + offset,
                       "OFFSET": offset, "SNR": -5, "SPEED": 0, "UTC": int(utc_s * 1000)}}


@pytest.fixture
def fresh_assembler(backend_module, monkeypatch):
    monkeypatch.setattr(backend_module, "_frame_assembler", backend_module.FrameAssembler())
    monkeypatch.setattr(backend_module, "_assembler_last_frame_at", 0.0)
    monkeypatch.setattr(backend_module, "enqueue_lookup", lambda call: None)


def test_backend_stores_one_event_with_sender(backend_module, temp_db, db_rows, fresh_assembler):
    for i, (bits, text) in enumerate(GHOSTNET):
        backend_module._handle_js8call_api_packet(activity(bits, text, 1_796_910_000 + i * 15))
    rows = db_rows("SELECT raw_text, source_station, group_name, missing_parts, band FROM events")
    assert len(rows) == 1
    assert rows[0]["raw_text"] == WHOLE
    assert rows[0]["source_station"] == "K9DGY"
    assert rows[0]["missing_parts"] == ""
    assert rows[0]["band"] == "40m"


def test_backend_partial_has_no_guessed_sender(backend_module, temp_db, db_rows, fresh_assembler):
    for i, (bits, text) in enumerate(GHOSTNET[2:]):
        backend_module._handle_js8call_api_packet(activity(bits, text, 1_796_910_000 + i * 15))
    rows = db_rows("SELECT source_station, target_station, missing_parts, parser_note, confidence FROM events")
    assert len(rows) == 1
    assert rows[0]["missing_parts"] == "start"
    assert rows[0]["source_station"] is None and rows[0]["target_station"] is None
    assert rows[0]["confidence"] == "low"
    assert "incomplete: missing start" in rows[0]["parser_note"]


def test_backend_directed_skipped_while_frames_flow(backend_module, temp_db, db_rows, fresh_assembler):
    backend_module._handle_js8call_api_packet(activity(3, "KF5YWQ: K5AHS HEARTBEAT SNR +04 ", 1_796_910_000))
    backend_module._handle_js8call_api_packet({
        "type": "RX.DIRECTED", "value": "K5AHS HEARTBEAT SNR +04 ♢ ",
        "params": {"FROM": "KF5YWQ", "TO": "K5AHS", "GRID": "", "DIAL": 7107000, "OFFSET": 943}})
    assert len(db_rows("SELECT id FROM events")) == 1


def test_backend_directed_without_frames_keeps_sender(backend_module, temp_db, db_rows, fresh_assembler):
    backend_module._handle_js8call_api_packet({
        "type": "RX.DIRECTED", "value": "K5AHS HEARTBEAT SNR +04 ♢ ",
        "params": {"FROM": "KF5YWQ", "TO": "K5AHS", "GRID": "", "DIAL": 7107000, "OFFSET": 943}})
    rows = db_rows("SELECT source_station, missing_parts FROM events")
    assert rows == [{"source_station": "KF5YWQ", "missing_parts": None}]
