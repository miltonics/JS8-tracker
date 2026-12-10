"""Line classification, WSJT-X packet decoding and fragment reassembly."""

import pytest

import parsing
from models import EventType


@pytest.mark.parametrize("text,expected", [
    ("KM4JRD: KC1WDO HEARTBEAT SNR +10", "HEARTBEAT_REPORT"),
    ("KN4YAV: KF0DCV SNR +05", "SNR_REPORT"),
    ("K4FMM: @HB HEARTBEAT EM96", "BROADCAST_GROUP"),
    ("N3CHX/P1 HEARTBEAT SNR -07", "HEARTBEAT_DIRECT"),
])
def test_classify_event_types(text, expected):
    ev = parsing.classify_line(text)
    assert ev is not None
    assert ev.event_type == getattr(EventType, expected).value


def test_directed_message_or_ack():
    ev = parsing.classify_line("NC4BD: K4KUS MSG")
    assert ev.event_type in (
        EventType.DIRECTED_MESSAGE.value,
        EventType.DIRECTED_ACK.value,
    )


def test_source_and_target_extracted():
    ev = parsing.classify_line("KC7OU: NC4BD SNR -02")
    assert ev.source_station == "KC7OU"
    assert ev.target_station == "NC4BD"


@pytest.mark.parametrize("text", ["", "   ", "K0EMP:"])
def test_empty_and_bare_headers_are_dropped(text):
    assert parsing.classify_line(text) is None


def test_hearing_is_high_confidence():
    ev = parsing.classify_line("W4CAT: KE8SWO HEARING")
    assert ev.event_type == EventType.DIRECTED_HEARING.value
    assert ev.confidence == "high"


def test_hearing_query():
    ev = parsing.classify_line("VE3ICH: KC1NNR HEARING?")
    assert ev.event_type == EventType.DIRECTED_HEARING_QUERY.value


def test_hearing_extras_noted():
    ev = parsing.classify_line("W4CAT: KE8SWO HEARING KU4B W0MQD")
    assert ev.event_type == EventType.DIRECTED_HEARING.value
    assert "KU4B" in ev.parser_note


def test_wsjtx_decode_packet_round_trip():
    text = "KM4JRD: KC1WDO HEARTBEAT SNR +10"
    parsed = parsing.parse_wsjtx_packet(parsing.build_sample_decode_packet(text))
    assert parsed.text == text
    assert parsed.packet_type == parsing.TYPE_DECODE
    assert parsed.parse_error is False


def test_garbage_packet_does_not_crash():
    parsed = parsing.parse_wsjtx_packet(b"\x00\x01garbage")
    assert parsed.parse_error is True


class TestFragmentBuffer:
    def test_reassembles_until_next_header(self):
        fb = parsing.FragmentBuffer()
        assert fb.push("W4CAT: KE8SWO HEARING ") is None
        assert fb.push("K9BTR KU4B ") is None
        assert fb.push("KB1MCT KD8G") is None
        done = fb.push("KD8GIJ: KE8SWO HEARING ")
        assert done == "W4CAT: KE8SWO HEARING K9BTR KU4B KB1MCT KD8G"
        fb.flush()

    def test_flush_returns_remainder_then_empty(self):
        fb = parsing.FragmentBuffer()
        fb.push("K1ABC: K2DEF HELLO")
        assert fb.flush() == "K1ABC: K2DEF HELLO"
        assert fb.flush() is None

    def test_timeout_flushes_stale_buffer(self, monkeypatch):
        fb = parsing.FragmentBuffer()
        fb.push("K1ABC: K2DEF HELLO")
        monkeypatch.setattr(parsing, "FRAG_TIMEOUT_SECS", -1)
        assert fb.push("more") == "K1ABC: K2DEF HELLO"
