"""Find stations that could relay between us and a station we can't reach.

Evidence of who hears whom comes from decoded traffic, per band:
  - "A: B SNR -10", "A: B HEARTBEAT SNR -10", "A: B HEARING C D", "A: B ACK"
    mean A heard B (reported, with A's SNR for B where given)
  - anything we decoded from A means we heard A (with our decode SNR)

A relay R needs a link to us and a link to the target on the same band.
Each of the four directions is "confirmed" (seen) or "assumed" (only the
reverse direction was seen; power and antennas differ, so it is weaker).

To send through R: R must hear us, and the target must hear R.
To receive through R: R must hear the target, and we must hear R.

Pure functions over Hear records, so it can be tested without a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

UNKNOWN_SNR = -20      # stand-in when a link is seen but carries no SNR
TWO_WAY_MINUTES = 60   # what counts as "now" for a direct path


@dataclass(frozen=True)
class Hear:
    """`hearer` decoded or reported hearing `heard` on `band`."""
    hearer: str
    heard: str
    band: str
    last_at: str
    snr: Optional[int]


class HearingGraph:
    """Latest evidence per (hearer, heard, band)."""

    def __init__(self, records: Iterable[Hear]) -> None:
        self._edges: dict[tuple[str, str, str], Hear] = {}
        self._by_band_neighbors: dict[tuple[str, str], set[str]] = {}
        for r in records:
            if not r.hearer or not r.heard or r.hearer == r.heard:
                continue
            key = (r.hearer, r.heard, r.band)
            old = self._edges.get(key)
            if old is None or r.last_at > old.last_at or (r.last_at == old.last_at and old.snr is None):
                # keep the latest; if the latest has no SNR, keep the last known SNR
                snr = r.snr if r.snr is not None else (old.snr if old else None)
                self._edges[key] = Hear(r.hearer, r.heard, r.band, r.last_at, snr)
            elif old.snr is None and r.snr is not None:
                self._edges[key] = Hear(old.hearer, old.heard, old.band, old.last_at, r.snr)
            for a, b in ((r.hearer, r.heard), (r.heard, r.hearer)):
                self._by_band_neighbors.setdefault((a, r.band), set()).add(b)

    def get(self, hearer: str, heard: str, band: str) -> Optional[Hear]:
        return self._edges.get((hearer, heard, band))

    def neighbors(self, call: str, band: str) -> set[str]:
        return self._by_band_neighbors.get((call, band), set())

    def bands(self) -> set[str]:
        return {k[2] for k in self._edges}


def _dir(edge: Optional[Hear], reverse: Optional[Hear]) -> Optional[dict]:
    """One direction of a link: confirmed by its own edge, or assumed from the reverse."""
    if edge:
        return {"status": "confirmed", "snr": edge.snr, "last_at": edge.last_at}
    if reverse:
        return {"status": "assumed", "snr": None, "last_at": reverse.last_at}
    return None


def _link(graph: HearingGraph, a: str, b: str, band: str) -> Optional[dict]:
    """Both directions between a and b: 'a_hears_b' and 'b_hears_a'."""
    ab, ba = graph.get(a, b, band), graph.get(b, a, band)
    if not ab and not ba:
        return None
    return {"a_hears_b": _dir(ab, ba), "b_hears_a": _dir(ba, ab)}


def _confirmed(d: Optional[dict]) -> int:
    return 1 if d and d["status"] == "confirmed" else 0


def _snr(d: Optional[dict]) -> int:
    return d["snr"] if d and d.get("snr") is not None else UNKNOWN_SNR


def find_relays(graph: HearingGraph, my_call: str, target: str,
                band: Optional[str] = None, limit: int = 10) -> dict:
    """Direct path status and ranked relay candidates for reaching `target`."""
    bands = [band] if band else sorted(graph.bands(), key=lambda b: (b == "?", b))

    direct = []
    for b in bands:
        link = _link(graph, my_call, target, b)
        if link:
            direct.append({
                "band": b,
                "i_hear": link["a_hears_b"],
                "hears_me": link["b_hears_a"],
            })

    relays = []
    for b in bands:
        candidates = (graph.neighbors(my_call, b) & graph.neighbors(target, b)) - {my_call, target}
        for r in candidates:
            me_r = _link(graph, my_call, r, b)
            r_t = _link(graph, r, target, b)
            if not me_r or not r_t:
                continue
            relay_hears_me = me_r["b_hears_a"]
            i_hear_relay = me_r["a_hears_b"]
            relay_hears_target = r_t["a_hears_b"]
            target_hears_relay = r_t["b_hears_a"]
            confirmed = (_confirmed(relay_hears_me) + _confirmed(i_hear_relay)
                         + _confirmed(relay_hears_target) + _confirmed(target_hears_relay))
            send_snr = min(_snr(relay_hears_me), _snr(target_hears_relay))
            recv_snr = min(_snr(relay_hears_target), _snr(i_hear_relay))
            latest = max(d["last_at"] for d in (relay_hears_me, i_hear_relay, relay_hears_target,
                                                target_hears_relay) if d)
            relays.append({
                "relay": r,
                "band": b,
                "address": f"{r}>{target}",
                "confirmed": confirmed,
                "send": {"relay_hears_me": relay_hears_me, "target_hears_relay": target_hears_relay,
                         "worst_snr": send_snr},
                "receive": {"relay_hears_target": relay_hears_target, "i_hear_relay": i_hear_relay,
                            "worst_snr": recv_snr},
                "last_at": latest,
            })

    # Rows with no band come from the old 2237-only path: drop them where the
    # same path is known on a real band.
    real_direct = any(d["band"] != "?" for d in direct)
    direct = [d for d in direct if d["band"] != "?" or not real_direct]
    real_relays = {x["relay"] for x in relays if x["band"] != "?"}
    relays = [x for x in relays if x["band"] != "?" or x["relay"] not in real_relays]

    # Most confirmed directions, then best weakest-link SNR, then newest
    # (stable sorts: the last one is the primary key).
    relays.sort(key=lambda x: x["last_at"], reverse=True)
    relays.sort(key=lambda x: (-x["confirmed"], -min(x["send"]["worst_snr"], x["receive"]["worst_snr"])))
    return {"target": target, "direct": direct, "relays": relays[:limit]}
