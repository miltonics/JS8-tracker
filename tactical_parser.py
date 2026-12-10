"""Tactical message, report, and store-and-forward parser for JS8-tracker.

Extracts structured JS8-Tactical-style intelligence from decoded JS8 lines
without modifying existing Phase 1/2 event classification compatibility.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

GRID_TOKEN_RE = re.compile(r"\b([A-R]{2}\d{2}(?:[A-X]{2})?)\b", re.I)
CALLSIGN_TOKEN_RE = re.compile(r"\b([A-Z0-9]{1,3}\d[A-Z0-9]{1,4}(?:/[A-Z0-9]+)?)\b", re.I)

EMERGENCY_RE = re.compile(r"\b(EMERGENCY|MAYDAY|SOS|MEDEVAC|DISTRESS)\b", re.I)
URGENT_RE = re.compile(r"\b(URGENT|PRIORITY)\b|\bNEED(?:S)?\s*[:\-]", re.I)

# Store-and-forward / bulletin patterns
MSG_TO_RE = re.compile(r"\bMSG\s+TO\s*[:\s]\s*([A-Z0-9/]{3,12})(?:\s+(.*))?$", re.I)
QUERY_MSG_ID_RE = re.compile(r"\b(?:QUERY\s+MSG\s+(\d+)\??|MSG\s+(\d+)\??\s*$)", re.I)
QUERY_MSGS_RE = re.compile(r"\b(?:QUERY\s+MSGS\??|MSGS\?)\b", re.I)
NO_MSGS_RE = re.compile(r"\bNO\s+MSGS\b", re.I)
YES_MSG_RE = re.compile(r"\bYES\s+MSG(?:\s+(\d+))?\b", re.I)
DIRECTED_MSG_BODY_RE = re.compile(r"\bMSG\s+(.+)$", re.I)
BULLETIN_RE = re.compile(r"\b(BULLETIN|ALLCALL\s+INFO|NET\s+NOTICE|ADVISORY|ROLLUP)\b", re.I)

# Structured report headers
REPORT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("SITREP", re.compile(r"\bSITREP\b", re.I)),
    ("SALUTE", re.compile(r"\bSALUTE\b", re.I)),
    ("POSREP", re.compile(r"\bPOSREP\b", re.I)),
    ("SPOT", re.compile(r"\b(?:SPOTREP|SPOT\s+REPORT|SPOT\s*:)\b", re.I)),
    ("CHECK-IN", re.compile(r"\b(?:CHECK-IN|CHECKIN|CKIN)\b", re.I)),
    ("WX", re.compile(r"\b(?:WX|WEATHER)\b", re.I)),
]

# JS8-Tactical structured reports: "#SALUTE S:4 A:DIGGING L:18S UJ 1234 5678 T:181320Z".
# The one- or two-letter keys differ per type; we store them under readable names.
JS8T_TAG_RE = re.compile(r"(?:^|\s)#([A-Z]+)\b", re.I)
JS8T_TYPES: dict[str, tuple[str, dict[str, str]]] = {
    "CHECKIN": ("CHECK-IN", {"S": "STATUS", "L": "LOC", "N": "NOTE"}),
    "SPOT":    ("SPOT",     {"S": "SIZE", "A": "ACTIVITY", "L": "LOC", "T": "TIME"}),
    "SALUTE":  ("SALUTE",   {"S": "SIZE", "A": "ACTIVITY", "L": "LOC", "U": "UNIT", "T": "TIME", "E": "EQUIP"}),
    "SITREP":  ("SITREP",   {"S": "STATUS", "L": "LOC", "R": "NEEDS", "N": "NOTES"}),
    "POSREP":  ("POSREP",   {"L": "LOC", "S": "STATUS", "T": "TIME"}),
    "JAM":     ("JAM",      {"F": "FREQ", "Y": "TYPE", "S": "STRENGTH", "E": "EFFECT", "L": "LOC", "T": "TIME", "N": "NOTE"}),
    "WX":      ("WX",       {"L": "LOC", "T": "TIME", "C": "SKY", "TEMP": "TEMP", "W": "WIND",
                             "P": "PRESSURE", "R": "PRECIP", "V": "VIS"}),
    "SWX":     ("SWX",      {"F": "SFI", "K": "K", "T": "TIME"}),
}


def parse_js8t_report(text: str) -> Optional[tuple[str, dict[str, str]]]:
    """(report_type, fields) for a JS8-Tactical '#TAG K:value' line, else None."""
    upper = (text or "").upper()
    m = JS8T_TAG_RE.search(upper)
    if not m or m.group(1) not in JS8T_TYPES:
        return None
    rtype, keymap = JS8T_TYPES[m.group(1)]
    rest = upper[m.end():]
    keys = sorted(keymap, key=len, reverse=True)
    key_re = re.compile(r"(?:^|\s)(" + "|".join(keys) + r"):")
    hits = list(key_re.finditer(rest))
    fields: dict[str, str] = {}
    for i, hit in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(rest)
        val = rest[hit.end():end].strip(" ,;")
        if val:
            fields[keymap[hit.group(1)]] = val
    return rtype, fields


# Key-value tactical fields: e.g. LOC:EM96, PWR=SOLAR, TEMP:72F
KNOWN_FIELD_KEYS = (
    "LOC", "LOCATION", "GRID", "LAT", "LON", "ALT",
    "STAT", "STATUS", "TFC", "TRAFFIC", "PWR", "POWER", "BATT", "BATTERY",
    "WATER", "FOOD", "FUEL", "COMMS", "MED", "MEDICAL", "NEEDS", "NEED",
    "SIZE", "ACT", "ACTIVITY", "UNIT", "TIME", "EQUIP", "SUBJ", "SUBJECT",
    "TEMP", "WIND", "BARO", "PRESSURE", "SKY", "PRECIP", "WX",
    "RMK", "REMARKS", "NOTE", "NOTES", "OP", "OPS", "RIG", "ANT", "SNR",
)
KV_FIELD_RE = re.compile(
    r"\b(" + "|".join(KNOWN_FIELD_KEYS) + r")\s*[:=]\s*(.+?)(?=\s+\b(?:"
    + "|".join(KNOWN_FIELD_KEYS) + r")\s*[:=]|$)",
    re.I,
)

# Standalone tactical tokens useful when KV separators are omitted
CHECKIN_STATUS_RE = re.compile(r"\b(QRU|QRV|QTC(?:\s+\d+)?|NO\s+TFC|NO\s+TRAFFIC)\b", re.I)
LATLON_RE = re.compile(r"\b(\d{1,2}\.\d+[NS])\s+(\d{1,3}\.\d+[EW])\b", re.I)


@dataclass
class TacticalExtraction:
    tactical_type: Optional[str] = None      # e.g. SITREP, CHECK-IN, MSG_TO, BULLETIN, EMERGENCY
    priority: str = "normal"                 # normal | urgent | emergency
    report_type: Optional[str] = None        # SITREP | SALUTE | POSREP | SPOT | CHECK-IN | WX
    report_fields: dict[str, str] = field(default_factory=dict)
    report_summary: Optional[str] = None
    sf_kind: Optional[str] = None            # msg_to | directed_msg | bulletin | query_msgs | query_msg_id | no_msgs | yes_msg
    sf_to_call: Optional[str] = None
    sf_msg_ref: Optional[str] = None
    sf_body: Optional[str] = None


def _strip_routing_prefix(raw_text: str) -> str:
    """Return the payload portion after 'SRC: DST' or 'SRC: @GRP' if present."""
    text = raw_text.strip()
    if ":" in text:
        _, right = text.split(":", 1)
        text = right.strip()
    # Strip leading @GROUP or destination callsign tokens
    tokens = text.split()
    while tokens:
        head = tokens[0].strip(",:;")
        if head.startswith("@") or (
            CALLSIGN_TOKEN_RE.fullmatch(head) and any(c.isdigit() for c in head)
        ):
            tokens.pop(0)
        else:
            break
    return " ".join(tokens).strip()


def detect_priority(text: str) -> str:
    """Classify tactical urgency from decoded text."""
    if EMERGENCY_RE.search(text):
        return "emergency"
    if URGENT_RE.search(text):
        return "urgent"
    return "normal"


def parse_kv_fields(payload: str) -> dict[str, str]:
    """Extract tactical KEY:VAL or KEY=VAL fields from payload text."""
    fields: dict[str, str] = {}
    for m in KV_FIELD_RE.finditer(payload):
        key = m.group(1).upper()
        val = m.group(2).strip(" ,;")
        if val:
            fields[key] = val
    return fields


def _detect_report_type(payload: str, raw_text: str) -> Optional[str]:
    for rtype, pattern in REPORT_PATTERNS:
        if pattern.search(payload):
            if rtype == "WX":
                # Avoid false positives on casual mentions unless structured/header
                has_wx_fields = bool(
                    re.search(r"\b(TEMP|WIND|BARO|PRESSURE|SKY|PRECIP|RAIN|SNOW|STORM)\b", payload, re.I)
                    or re.match(r"^(?:WX|WEATHER)\b\s*[:=]?", payload, re.I)
                )
                if not has_wx_fields:
                    continue
            return rtype
    # Also recognize implicit SPOT when "SPOT" appears with tactical fields
    if re.search(r"\bSPOT\b", payload, re.I) and (
        KV_FIELD_RE.search(payload) or GRID_TOKEN_RE.search(payload)
    ):
        return "SPOT"
    return None


def _summarize_report(report_type: str, fields: dict[str, str], payload: str) -> str:
    if fields:
        parts = [f"{k}={v}" for k, v in list(fields.items())[:6]]
        return " · ".join(parts)
    # Strip leading report keyword for cleaner summary
    cleaned = re.sub(
        r"^(?:SITREP|SALUTE|POSREP|SPOTREP|SPOT\s+REPORT|SPOT|CHECK-IN|CHECKIN|CKIN|WX|WEATHER)\b\s*[:\-]?\s*",
        "",
        payload,
        flags=re.I,
    ).strip()
    return cleaned[:140] if cleaned else report_type


def extract_tactical(
    raw_text: str,
    source_station: Optional[str] = None,
    target_station: Optional[str] = None,
    group_name: Optional[str] = None,
) -> TacticalExtraction:
    """Inspect a decoded JS8 message for tactical reports, S&F traffic, and alerts."""
    text = (raw_text or "").strip()
    if not text:
        return TacticalExtraction()

    upper = text.upper()
    payload = _strip_routing_prefix(text)
    priority = detect_priority(upper)

    res = TacticalExtraction(priority=priority)

    # 1. Structured tactical report detection
    js8t = parse_js8t_report(text)
    report_type = None
    if js8t:
        report_type, fields = js8t
        if report_type == "CHECK-IN" and fields.get("STATUS", "").startswith("EMERG"):
            res.priority = "emergency"
        res.report_type = report_type
        res.report_fields = fields
        res.report_summary = ", ".join(
            v for k, v in fields.items() if k not in ("LOC", "TIME")
        )[:140] or report_type
        res.tactical_type = report_type
    else:
        report_type = _detect_report_type(payload or upper, upper)
    if report_type and not js8t:
        fields = parse_kv_fields(payload or upper)
        grid_m = next(
            (g for g in GRID_TOKEN_RE.finditer(payload or upper) if g.group(1).upper() != "RR73"),
            None,
        )
        if grid_m and "LOC" not in fields and "GRID" not in fields:
            fields["GRID"] = grid_m.group(1).upper()
        latlon_m = LATLON_RE.search(payload or upper)
        if latlon_m and "LATLON" not in fields:
            fields["LATLON"] = f"{latlon_m.group(1)} {latlon_m.group(2)}"
        if report_type == "CHECK-IN" and "STAT" not in fields and "STATUS" not in fields:
            ck_m = CHECKIN_STATUS_RE.search(payload or upper)
            if ck_m:
                fields["STATUS"] = ck_m.group(1).upper()

        res.report_type = report_type
        res.report_fields = fields
        res.report_summary = _summarize_report(report_type, fields, payload or text)
        res.tactical_type = report_type

    # 2. Store-and-forward / Inbox / Bulletin detection
    msg_to_m = MSG_TO_RE.search(upper)
    if msg_to_m:
        res.sf_kind = "msg_to"
        res.sf_to_call = msg_to_m.group(1).strip().upper()
        body_raw = (msg_to_m.group(2) or "").strip()
        # Preserve original case from text if possible
        orig_m = MSG_TO_RE.search(text)
        res.sf_body = (orig_m.group(2) or "").strip() if orig_m else body_raw
        res.tactical_type = res.tactical_type or "MSG_TO"
    elif QUERY_MSGS_RE.search(upper):
        res.sf_kind = "query_msgs"
        res.sf_to_call = target_station
        res.sf_body = payload or text
        res.tactical_type = res.tactical_type or "QUERY_MSGS"
    elif NO_MSGS_RE.search(upper):
        res.sf_kind = "no_msgs"
        res.sf_to_call = target_station
        res.sf_body = payload or text
        res.tactical_type = res.tactical_type or "NO_MSGS"
    elif YES_MSG_RE.search(upper):
        ym = YES_MSG_RE.search(upper)
        res.sf_kind = "yes_msg"
        res.sf_to_call = target_station
        res.sf_msg_ref = ym.group(1) if ym else None
        res.sf_body = payload or text
        res.tactical_type = res.tactical_type or "YES_MSG"
    elif QUERY_MSG_ID_RE.search(upper):
        qm = QUERY_MSG_ID_RE.search(upper)
        res.sf_kind = "query_msg_id"
        res.sf_to_call = target_station
        res.sf_msg_ref = (qm.group(1) or qm.group(2)) if qm else None
        res.sf_body = payload or text
        res.tactical_type = res.tactical_type or "QUERY_MSG"
    elif target_station and DIRECTED_MSG_BODY_RE.search(payload):
        dm = DIRECTED_MSG_BODY_RE.search(payload)
        body = (dm.group(1) if dm else "").strip()
        if body and body not in ("?", "ACK"):
            res.sf_kind = "directed_msg"
            res.sf_to_call = target_station
            res.sf_body = body
            res.tactical_type = res.tactical_type or "MSG"
    elif BULLETIN_RE.search(upper) or (
        group_name and group_name.upper() in ("@ALLCALL", "@EMCOMM", "@GHOSTNET")
        and len(payload) >= 12
        and not report_type
        and priority == "normal"
        and not re.search(r"\bHEARTBEAT\b", upper)
        and len(payload.split()) >= 3
    ):
        res.sf_kind = "bulletin"
        res.sf_body = payload or text
        res.tactical_type = res.tactical_type or "BULLETIN"

    if not res.tactical_type and priority != "normal":
        res.tactical_type = priority.upper()

    return res
