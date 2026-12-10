"""Shared event types and the ParsedEvent record for JS8-tracker."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Literal, Optional

CONF_NONE = "none"


CONF_LOW = "low"


CONF_MED = "medium"


CONF_HIGH = "high"


class EventType(str, Enum):
    HEARTBEAT_DIRECT = "heartbeat_direct"
    HEARTBEAT_REPORT = "heartbeat_report"
    SNR_REPORT = "snr_report"
    DIRECTED_MESSAGE = "directed_message"
    DIRECTED_ACK = "directed_ack"
    DIRECTED_QUERY = "directed_query"
    DIRECTED_INFO = "directed_info"
    DIRECTED_GRID = "directed_grid"
    DIRECTED_STATUS = "directed_status"
    DIRECTED_RELAY  = "directed_relay"
    DIRECTED_HEARING       = "directed_hearing"
    DIRECTED_HEARING_QUERY = "directed_hearing_query"
    DIRECTED_CALL           = "directed_call"
    BROADCAST_GROUP = "broadcast_group"
    BROADCAST_CQ = "broadcast_cq"
    ACTIVITY_DIRECT = "activity_direct"
    ACTIVITY_INFERRED = "activity_inferred"
    UNKNOWN = "unknown"


HearingLayer = Literal["direct", "reported", "inferred"]


Confidence = Literal["none", "low", "medium", "high"]


GridSource = Literal["transmitted", "reported", "lookup", "inferred", "unknown"]


@dataclass
class ParsedEvent:
    id: str
    timestamp: str
    raw_text: str
    event_type: str
    source_station: Optional[str]
    target_station: Optional[str]
    group_name: Optional[str]
    snr: Optional[int]
    hearing_layer: HearingLayer
    confidence: Confidence
    grid_in_text: Optional[str]
    parser_note: Optional[str]
    tactical_type: Optional[str] = None
    priority: str = "normal"
    dial_freq_hz: Optional[int] = None
    band: Optional[str] = None
    # "" = whole message seen; otherwise "start", "end" or "start,end".
    # None = not known (old rows, or the fallback path without frame flags).
    missing_parts: Optional[str] = None
    # SNR at which this station decoded the message (JS8Call API), not a
    # reported SNR from the text. None on older rows and the 2237 path.
    rx_snr: Optional[int] = None
    # Audio offset (Hz) the message was decoded at; reassembled API messages only
    offset_hz: Optional[int] = None
    tactical_type: Optional[str] = None
    priority: str = "normal"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
