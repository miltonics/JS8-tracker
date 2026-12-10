"""Plain-text export of the tactical digest.

Two scopes:
  reports - the digest: summary, priority traffic, reports, messages,
            bulletins, held traffic and nets
  full    - the same, followed by every event in the window, oldest first

With anonymize=True every callsign is swapped for a stable alias (STN-1,
STN-2, ...) so the conversation can still be followed, and grids are cut to
4 characters. Net names (@GROUP) are kept. Pure functions: no database or
network, so it can be tested with plain dicts.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable, Optional

# Amateur callsign, optionally with a /prefix or /suffix. The look-arounds
# keep it from matching inside URLs or longer tokens.
CALLSIGN_TOKEN_RE = re.compile(
    r"(?<![A-Z0-9/.])"
    r"(?:[A-Z0-9]{1,4}/)?"
    r"(?:[A-Z]{1,2}|[0-9][A-Z]{1,2}|[A-Z][0-9])[0-9][A-Z]{1,4}"
    r"(?:/[A-Z0-9]{1,4})?"
    r"(?![A-Z0-9/.])"
)
GRID6_RE = re.compile(r"^[A-R]{2}[0-9]{2}[A-X]{2}$", re.I)
GRID_IN_TEXT_RE = re.compile(r"(?<![A-Z0-9])([A-R]{2}[0-9]{2})[A-X]{2}(?:[0-9]{2})?(?![A-Z0-9])", re.I)


class Anonymizer:
    """Maps each callsign to STN-n, the same alias every time it appears."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self._aliases: dict[str, str] = {}
        self._known: list[str] = []

    def add_known(self, calls: Iterable[Optional[str]]) -> None:
        """Callsigns seen in this window. They are swapped even when glued to
        other text (garbled decodes), which the token match alone would miss."""
        seen = set(self._known)
        for c in calls:
            if c and not c.startswith("@") and len(c) >= 3:
                c = c.upper()
                if c not in seen:
                    seen.add(c)
                    self._known.append(c)
        self._known.sort(key=len, reverse=True)

    def call(self, callsign: Optional[str]) -> str:
        if not callsign:
            return ""
        if not self.enabled:
            return callsign
        if callsign.startswith("@"):
            # A net name is kept, unless it is really a callsign ("@KM4IXO").
            rest = callsign[1:].upper()
            return "@" + self.call(rest) if CALLSIGN_TOKEN_RE.fullmatch(rest) else callsign
        base = callsign.upper()
        if base not in self._aliases:
            self._aliases[base] = f"STN-{len(self._aliases) + 1}"
        return self._aliases[base]

    def grid(self, grid: Optional[str]) -> str:
        if not grid:
            return ""
        return grid[:4].upper() if self.enabled else grid

    def text(self, text: Optional[str]) -> str:
        if not text:
            return ""
        if not self.enabled:
            return text

        def swap(m: re.Match) -> str:
            token = m.group(0)
            if GRID6_RE.match(token):
                return token
            return self.call(token)

        out = CALLSIGN_TOKEN_RE.sub(swap, text.upper())
        for call in self._known:
            if call in out:
                out = out.replace(call, self.call(call))
        return GRID_IN_TEXT_RE.sub(lambda m: m.group(1).upper(), out)


def _hhmm(ts: Optional[str], seconds: bool = False) -> str:
    if not ts:
        return "--:--Z"
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    return dt.strftime("%H:%M:%SZ" if seconds else "%H:%MZ")


def _window_label(minutes: int) -> str:
    if minutes % 60 == 0:
        h = minutes // 60
        return f"last {h} hour{'s' if h != 1 else ''}"
    return f"last {minutes} min"


def _section(lines: list[str], title: str, count: int) -> None:
    lines.append("")
    lines.append(f"== {title} ({count}) ==")


def format_digest(
    digest: dict,
    events: Iterable[dict] = (),
    scope: str = "reports",
    anonymize: bool = False,
    my_call: str = "",
) -> str:
    events = list(events)
    anon = Anonymizer(anonymize)
    if anonymize:
        anon.add_known([my_call])
        for key in ("emergencies", "reports", "messages", "bulletins"):
            for row in digest.get(key, []):
                anon.add_known([row.get("from_call"), row.get("to_call"), row.get("relay_call"),
                                row.get("source_station"), row.get("target_station")])
        for h in digest.get("mailbox_summary", []):
            anon.add_known([h.get("to_call"), *h.get("from_calls", [])])
        anon.add_known(n.get("net_control") for n in digest.get("nets", []))
        for e in events:
            anon.add_known([e.get("source_station"), e.get("target_station")])
    s = digest.get("summary", {})
    lines: list[str] = []

    band = digest.get("band") or "all bands"
    lines.append("JS8-TRACKER DIGEST")
    lines.append(f"Window: {_window_label(digest.get('window_minutes', 0))}, {band}")
    gen = digest.get("generated_at", "")
    gen_line = f"Generated: {gen[:16].replace('T', ' ')}Z" if gen else "Generated: -"
    if my_call and not anonymize:
        gen_line += f" by {my_call}"
    lines.append(gen_line)
    if anonymize:
        lines.append("Callsigns replaced with STN-n aliases; grids cut to 4 characters.")
    lines.append(
        f"Summary: {s.get('total_events', 0)} events, {s.get('active_stations', 0)} stations, "
        f"{s.get('active_nets', 0)} nets, {s.get('emergency_count', 0)} priority, "
        f"{s.get('report_count', 0)} reports, {s.get('msg_count', 0)} messages, "
        f"{s.get('bulletin_count', 0)} bulletins"
    )

    emerg = digest.get("emergencies", [])
    _section(lines, "PRIORITY / EMERGENCY", len(emerg))
    for e in emerg:
        lines.append(f"{_hhmm(e.get('timestamp'))}  {(e.get('priority') or '').upper():9} "
                     f"{anon.text(e.get('raw_text'))}")

    reports = digest.get("reports", [])
    _section(lines, "REPORTS", len(reports))
    for r in reports:
        head = f"{_hhmm(r.get('timestamp'))}  {r.get('report_type') or 'REPORT'}  from {anon.call(r.get('from_call')) or '?'}"
        if r.get("to_call") or r.get("group_name"):
            head += f" to {anon.call(r.get('to_call') or r.get('group_name'))}"
        if r.get("grid"):
            head += f"  [{anon.grid(r.get('grid'))}]"
        if r.get("priority") and r["priority"] != "normal":
            head += f"  {r['priority'].upper()}"
        lines.append(head)
        fields = r.get("fields") or {}
        if fields:
            for k, v in fields.items():
                lines.append(f"    {k}: {anon.text(str(v))}")
        elif r.get("summary"):
            lines.append(f"    {anon.text(r['summary'])}")
        lines.append(f"    > {anon.text(r.get('raw_text'))}")

    msgs = digest.get("messages", [])
    _section(lines, "MESSAGES", len(msgs))
    for m in msgs:
        route = f"{anon.call(m.get('from_call')) or '?'} -> {anon.call(m.get('to_call') or m.get('group_name')) or '?'}"
        status = f" [{m['status']}]" if m.get("status") else ""
        lines.append(f"{_hhmm(m.get('timestamp'))}  {(m.get('kind') or '').upper():12} {route}{status}")
        if m.get("body"):
            lines.append(f"    {anon.text(m['body'])}")

    buls = digest.get("bulletins", [])
    _section(lines, "BULLETINS", len(buls))
    for b in buls:
        lines.append(f"{_hhmm(b.get('timestamp'))}  {anon.call(b.get('from_call')) or '?'}"
                     f" to {anon.call(b.get('group_name') or b.get('to_call')) or 'ALL'}")
        if b.get("body"):
            lines.append(f"    {anon.text(b['body'])}")

    held = digest.get("mailbox_summary", [])
    _section(lines, "HELD TRAFFIC", len(held))
    for h in held:
        froms = ", ".join(anon.call(c) for c in h.get("from_calls", []))
        lines.append(f"for {anon.call(h.get('to_call'))}: {h.get('pending_count', 0)} waiting "
                     f"of {h.get('total_count', 0)}, from {froms or '?'}, latest {_hhmm(h.get('latest_at'))}")

    nets = digest.get("nets", [])
    _section(lines, "NETS", len(nets))
    for n in nets:
        ncs = f", NCS {anon.call(n['net_control'])}" if n.get("net_control") else ""
        lines.append(f"{anon.call(n.get('name'))}: {n.get('active_station_count', 0)} stations, "
                     f"{n.get('checkin_count', 0)} check-ins, {n.get('report_count', 0)} reports{ncs}, "
                     f"last {_hhmm(n.get('last_activity_at'))}")

    if scope == "full":
        evs = sorted(events, key=lambda e: e.get("timestamp") or "")
        _section(lines, "FULL LOG", len(evs))
        for e in evs:
            band_tag = f"{e['band']:>4} " if e.get("band") else ""
            partial = f"[partial: {e['missing_parts']}] " if e.get("missing_parts") else ""
            lines.append(f"{_hhmm(e.get('timestamp'), seconds=True)} {band_tag}{partial}{anon.text(e.get('raw_text'))}")

    lines.append("")
    return "\n".join(lines)
