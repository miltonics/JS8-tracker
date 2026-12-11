"""HF predictions with voacapl (the engine behind et-voacap), offline.

Two kinds of run:
  area(): reliability from your station to every point on a 1° x 2° grid
          (one Maidenhead grid square per cell), one band and one UTC hour.
          About 8 s each, so they run one at a time in a background thread,
          the hour being looked at first, and are cached on disk for the month.
  path(): reliability from you to one station, 24 hours x 7 bands, 0.02 s.

Inputs follow et-voacap (ETC): isotropic antennas, required SNR by JS8 speed,
residential man-made noise, transmitter power less 20% for feed line, and the
predicted monthly sunspot number from et-voacap's ssn.txt (SIDC forecast).

voacapl runs in a private copy of the itshfbc tree (default ~/.cache/js8t-voa),
so it never touches the files et-voacap uses in ~/itshfbc/run.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).parent
CONFIG_PATH = HERE / "voacap_config.json"
CACHE_DIR = HERE / "voacap_cache"
TREE = Path(os.environ.get("JS8T_VOA_TREE", str(Path.home() / ".cache" / "js8t-voa")))
PATH_TREE = TREE.with_name(TREE.name + "-p")      # path runs: own tree, never wait for an area run
SSN_FILE = Path(os.environ.get("JS8T_SSN_FILE",
                               str(Path.home() / ".local/share/emcomm-tools/voacap/ssn.txt")))
DATA_CANDIDATES = [os.environ.get("JS8T_ITSHFBC", ""), "/usr/local/share/voacapl/itshfbc",
                   "/usr/share/voacapl/itshfbc", str(Path.home() / "itshfbc")]

# JS8 frequencies (MHz)
BANDS = [("80m", 3.578), ("40m", 7.078), ("30m", 10.130), ("20m", 14.078),
         ("17m", 18.104), ("15m", 21.078), ("10m", 28.078)]
BAND_MHZ = dict(BANDS)
# Required SNR (dB in 1 Hz) per JS8 speed, as et-voacap uses
REQ_SNR = {"slow": 10.0, "normal": 14.0, "fast": 19.0, "turbo": 24.0}
SPEED_CODE = {4: "slow", 0: "normal", 1: "fast", 2: "turbo"}     # JS8Call's SPEED values
NOISE = {"remote": 163, "rural": 150, "residential": 144, "industrial": 140}
DEFAULTS = {"power_w": 5, "noise": "residential", "mode": "auto"}
FEEDLINE = 0.8                 # et-voacap: power x 0.8
GRID_N = 181                   # 181 x 181 points: 1° latitude x 2° longitude
RUN_TIMEOUT_S = 120
CACHE_KEEP_DAYS = 62


# ---- settings ----

def load_config(path: Path = None) -> dict:
    path = path or CONFIG_PATH
    cfg = dict(DEFAULTS)
    try:
        cfg.update({k: v for k, v in json.loads(path.read_text()).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return validate_config(cfg)


def validate_config(cfg: dict) -> dict:
    out = dict(DEFAULTS)
    try:
        p = float(cfg.get("power_w", DEFAULTS["power_w"]))
    except (TypeError, ValueError):
        raise ValueError("power must be a number of watts")
    if not 0.1 <= p <= 1500:
        raise ValueError("power must be 0.1 to 1500 W")
    out["power_w"] = round(p, 1) if p < 10 else round(p)
    if cfg.get("noise", "residential") not in NOISE:
        raise ValueError(f"noise must be one of {', '.join(NOISE)}")
    out["noise"] = cfg.get("noise", "residential")
    if cfg.get("mode", "auto") not in ("auto", *REQ_SNR):
        raise ValueError("mode must be auto, slow, normal, fast or turbo")
    out["mode"] = cfg.get("mode", "auto")
    return out


def save_config(cfg: dict, path: Path = None) -> dict:
    cfg = validate_config(cfg)
    (path or CONFIG_PATH).write_text(json.dumps(cfg, indent=2) + "\n")
    return cfg


def effective_mode(cfg: dict, js8_speed: Optional[int]) -> str:
    if cfg["mode"] != "auto":
        return cfg["mode"]
    return SPEED_CODE.get(js8_speed, "normal")


# ---- sunspot number ----

def ssn_for(year: int, month: int, path: Path = None, fallback: Optional[float] = None) -> tuple[Optional[float], str]:
    """Predicted smoothed sunspot number for the month (et-voacap's ssn.txt), else
    the estimate from today's solar flux."""
    path = path or SSN_FILE
    try:
        for line in path.read_text().splitlines():
            f = line.split()
            if len(f) >= 5 and f[0] == str(year) and f[1] == f"{month:02d}":
                return float(f[4]), "SIDC forecast (et-voacap ssn.txt)"
    except OSError:
        pass
    if fallback is not None:
        return float(fallback), "estimated from today's solar flux"
    return None, "none"


# ---- engine and private tree ----

def data_dir() -> Optional[Path]:
    for c in DATA_CANDIDATES:
        if c and (Path(c) / "coeffs").is_dir():
            return Path(c).resolve()
    return None


def availability() -> tuple[bool, str]:
    if not shutil.which("voacapl"):
        return False, "voacapl is not installed (the voacap role in emcommtools-mint installs it)"
    if not data_dir():
        return False, "voacapl data (itshfbc/coeffs) not found"
    if len(str(PATH_TREE)) > 50:
        return False, f"working folder path too long for voacapl: {TREE}"
    return True, ""


def ensure_tree(tree: Path = None) -> Path:
    """Private itshfbc tree: links to the read-only data, own run/ and areadata/."""
    tree = tree or TREE
    src = data_dir()
    if src is None:
        raise RuntimeError("voacapl data not found")
    tree.mkdir(parents=True, exist_ok=True)
    for d in ("coeffs", "geocity", "geonatio", "geostate"):
        link = tree / d
        if not link.exists() and (src / d).exists():
            link.symlink_to((src / d).resolve())
    for d in ("antennas", "database", "area_inv"):
        if not (tree / d).exists() and (src / d).exists():
            shutil.copytree(src / d, tree / d)
    (tree / "run").mkdir(exist_ok=True)
    (tree / "areadata" / "js8t").mkdir(parents=True, exist_ok=True)
    return tree


def _nice():
    try:
        os.nice(10)
    except OSError:
        pass


def _run(tree: Path, args: list[str]) -> None:
    r = subprocess.run(["voacapl", "-s", str(tree), *args], cwd=tree, capture_output=True,
                       text=True, timeout=RUN_TIMEOUT_S, preexec_fn=_nice)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise RuntimeError("voacapl failed: " + " | ".join(tail))


# ---- input decks (fixed-column formats) ----

def _ll(lat: float, lon: float) -> tuple[str, str]:
    return (f"{abs(lat):.2f}{'N' if lat >= 0 else 'S'}", f"{abs(lon):.2f}{'W' if lon < 0 else 'E'}")


def _kw(power_w: float) -> float:
    return power_w * FEEDLINE / 1000.0


def _ut(hour: int) -> int:
    """VOACAP hours are 1..24; 24 is midnight."""
    return 24 if hour % 24 == 0 else hour % 24


def path_deck(tx: tuple, rx: tuple, p: dict) -> str:
    tla, tlo = _ll(*tx)
    rla, rlo = _ll(*rx)
    freqs = "".join(f"{f:5.2f}" for _, f in BANDS) + " 0.00" * (11 - len(BANDS))
    return "\n".join([
        "LINEMAX     999       number of lines-per-page",
        "COEFFS    CCIR",
        "TIME          1   24    1    1",
        f"MONTH      {p['year']} {p['month']}.00",
        f"SUNSPOT    {p['ssn']:.0f}.",
        "LABEL     JS8-tracker         path",
        f"CIRCUIT{tla:>9}{tlo:>10}{rla:>10}{rlo:>10}  S     0",
        f"SYSTEM       1. {p['noise']:3d}. 3.00  90. {p['snr']:4.1f} 3.00 0.10",
        "FPROB      1.00 1.00 1.00 0.00",
        f"ANTENNA       1    1    2   30     0.000[samples/sample.00    ]  0.0    {_kw(p['power_w']):6.4f}",
        "ANTENNA       2    2    2   30     0.000[samples/sample.00    ]  0.0    0.0000",
        f"FREQUENCY {freqs}",
        "METHOD       30    0",
        "EXECUTE",
        "QUIT",
        "",
    ])


def area_deck(tx: tuple, label: str, p: dict, mhz: float, hour: int) -> str:
    tla, tlo = _ll(*tx)
    zeros = lambda fmt, n: "".join(fmt.format(0) for _ in range(n))
    return "\n".join([
        "Model    :VOACAP",
        "Colors   :Black    :Blue     :Ignore   :Ignore   :Red      :Black with shading",
        "Cities   :Receive.cty",
        "Nparms   :    1",
        "Parameter:REL      0",
        f"Transmit :{tla:>7}{tlo:>10}   {label[:20]:<20} Short",
        f"Pcenter  :{tla:>7}{tlo:>10}   {label[:20]:<20}",
        "Area     :    -180.0     180.0     -90.0      90.0",
        f"Gridsize :  {GRID_N:3d}    1",
        "Method   :   30",
        "Coeffs   :CCIR",
        f"Months   :{p['month']:7.2f}" + zeros("{:7.2f}", 8),
        f"Ssns     :{round(p['ssn']):7d}" + zeros("{:7d}", 8),
        f"Hours    :{_ut(hour):7d}" + zeros("{:7d}", 8),
        f"Freqs    :{mhz:7.3f}" + zeros("{:7.3f}", 8),
        f"System   :  {p['noise']:3d}     0.100   90   {round(p['snr']):2d}     3.000     0.100",
        "Fprob    : 1.00 1.00 1.00 0.00",
        "Rec Ants :[samples/sample.00    ]  gain=   0.0   0.0",
        f"Tx Ants  :[samples/sample.00    ]  0.000   0.0{_kw(p['power_w']):11.4f}",
        "",
    ])


# ---- output parsers ----

def parse_path(text: str) -> dict:
    """voacapx.out (METHOD 30) -> {band: [rel 0..100 for UTC hour 0..23]}, muf per hour."""
    rel = {b: [None] * 24 for b, _ in BANDS}
    muf = [None] * 24
    hour = None
    for line in text.splitlines():
        s = line.rstrip()
        if s.endswith("FREQ"):
            try:
                hour = int(float(s[0:6])) % 24
                muf[hour] = float(s[6:11])
            except ValueError:
                hour = None
        elif s.endswith("REL") and hour is not None:
            vals = [s[6 + 5 * k: 11 + 5 * k].strip() for k in range(1 + len(BANDS))]
            for k, (b, _) in enumerate(BANDS):
                v = vals[k + 1]                 # vals[0] is the MUF column
                rel[b][hour] = round(float(v) * 100) if v not in ("", "-") else None
            hour = None
    return {"rel": rel, "muf": muf}


def parse_area(text: str) -> list[int]:
    """.vg1 file -> REL 0..100, row-major, latitude -90..90 then longitude -180..180."""
    lines = text.splitlines()
    n = int(lines[2][0:3])               # fixed width: "181181" is 181 x 181
    out = [0] * (n * n)
    for ln in lines[3:]:
        if len(ln) < 105:
            continue
        i, j = int(ln[0:3]), int(ln[3:6])    # i = longitude index, j = latitude index
        out[(j - 1) * n + (i - 1)] = round(float(ln[99:105]) * 100)
    return out


# ---- params, cache, runs ----

def params(cfg: dict, js8_speed: Optional[int], now: datetime, ssn_fallback: Optional[float]) -> dict:
    mode = effective_mode(cfg, js8_speed)
    ssn, ssn_src = ssn_for(now.year, now.month, fallback=ssn_fallback)
    return {"year": now.year, "month": now.month, "ssn": ssn, "ssn_source": ssn_src,
            "power_w": cfg["power_w"], "noise_name": cfg["noise"], "noise": NOISE[cfg["noise"]],
            "mode": mode, "snr": REQ_SNR[mode]}


def area_key(tx: tuple, p: dict, band: str, hour: int) -> str:
    parts = [p["year"], p["month"], round(p["ssn"]), p["power_w"], p["noise"], p["snr"],
             round(tx[0], 1), round(tx[1], 1), band, hour % 24, GRID_N]
    return hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:20]


def cached_area(key: str) -> Optional[list]:
    try:
        return json.loads((CACHE_DIR / f"{key}.json").read_text())
    except (OSError, ValueError):
        return None


def run_area(tx: tuple, label: str, p: dict, band: str, hour: int) -> list[int]:
    ensure_tree()
    name = f"a{os.getpid()}"
    deck = TREE / "areadata" / "js8t" / f"{name}.voa"
    deck.write_text(area_deck(tx, label, p, BAND_MHZ[band], hour))
    out = deck.with_suffix(".vg1")
    out.unlink(missing_ok=True)
    _run(TREE, ["area", "calc", f"js8t/{name}.voa"])
    rel = parse_area(out.read_text())
    out.unlink(missing_ok=True)
    return rel


_path_cache: dict = {}
_run_lock = threading.Lock()           # one area run at a time in TREE
_path_lock = threading.Lock()          # one path run at a time in PATH_TREE


def run_path(tx: tuple, rx: tuple, p: dict) -> dict:
    key = (round(tx[0], 2), round(tx[1], 2), round(rx[0], 2), round(rx[1], 2),
           p["year"], p["month"], round(p["ssn"]), p["power_w"], p["noise"], p["snr"])
    if key in _path_cache:
        return _path_cache[key]
    ensure_tree(PATH_TREE)
    with _path_lock:
        (PATH_TREE / "run" / "js8tp.dat").write_text(path_deck(tx, rx, p))
        _run(PATH_TREE, ["js8tp.dat", "js8tp.out"])
        res = parse_path((PATH_TREE / "run" / "js8tp.out").read_text())
    if len(_path_cache) > 500:
        _path_cache.clear()
    _path_cache[key] = res
    return res


GOOD_REL = 50                  # "good" in the Prop tab table: decodable on at least half the days


def summarize(rel: dict, hour: int, good: int = GOOD_REL) -> dict:
    """One path's 24 h x band reliability -> what the Prop tab table shows.

    now:  the best band at this UTC hour, and until when it stays good
    next: the next good window that opens later (on any band), earliest first
    peak: the best band and hour of the next 24 h, for when nothing is good
    """
    def r(b, k):
        v = rel.get(b, [None] * 24)[(hour + k) % 24]
        return v if v is not None else -1

    bands = [b for b, _ in BANDS if b in rel]
    out = {"now": None, "next": None, "peak": None}
    if not bands:
        return out
    b0 = max(bands, key=lambda b: r(b, 0))
    if r(b0, 0) >= 0:
        k = 0
        while k < 24 and r(b0, k) >= good:
            k += 1
        out["now"] = {"band": b0, "rel": r(b0, 0), "good": r(b0, 0) >= good,
                      "until": (hour + k) % 24 if 0 < k < 24 else None}
    best = None                                   # (start offset, -peak, band, end offset)
    for b in bands:
        k = 1
        while k < 24:
            if r(b, k) >= good and r(b, k - 1) < good:
                e = k
                while e < 24 and r(b, e) >= good:
                    e += 1
                cand = (k, -max(r(b, x) for x in range(k, e)), b, e)
                if best is None or cand < best:
                    best = cand
                k = e
            else:
                k += 1
    if best:
        k, neg, b, e = best
        out["next"] = {"band": b, "start": (hour + k) % 24, "end": (hour + e) % 24, "rel": -neg}
    pk = max(((b, k) for b in bands for k in range(24)), key=lambda t: r(*t))
    if r(*pk) >= 0:
        out["peak"] = {"band": pk[0], "hour": (hour + pk[1]) % 24, "rel": r(*pk)}
    return out


class AreaQueue:
    """Background area runs, newest request first; results go to the disk cache."""

    def __init__(self):
        self._q: "queue.PriorityQueue" = queue.PriorityQueue()
        self._seq = 0
        self._pending: set = set()
        self._lock = threading.Lock()
        self.running: Optional[dict] = None
        self.last_error: Optional[str] = None
        self.last_run_s: Optional[float] = None
        self._thread: Optional[threading.Thread] = None

    def request(self, key: str, job: dict, urgent: bool) -> None:
        with self._lock:
            if key in self._pending:
                if not urgent:
                    return
            self._seq += 1
            # urgent jobs jump the queue (newest first); background fill keeps order
            prio = (0, -self._seq) if urgent else (1, self._seq)
            self._pending.add(key)
            self._q.put((prio, key, job))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, daemon=True, name="voacap")
                self._thread.start()

    def waiting(self) -> int:
        return len(self._pending)

    def _work(self) -> None:
        while True:
            _prio, key, job = self._q.get()
            if key not in self._pending or cached_area(key) is not None:
                self._pending.discard(key)
                continue
            self.running = {"band": job["band"], "hour": job["hour"]}
            t0 = time.monotonic()
            try:
                with _run_lock:
                    rel = run_area(job["tx"], job["label"], job["p"], job["band"], job["hour"])
                CACHE_DIR.mkdir(exist_ok=True)
                tmp = CACHE_DIR / f"{key}.tmp"
                tmp.write_text(json.dumps(rel, separators=(",", ":")))
                tmp.replace(CACHE_DIR / f"{key}.json")
                self.last_error = None
                self.last_run_s = round(time.monotonic() - t0, 1)
            except Exception as exc:          # noqa: BLE001  (shown in the UI)
                self.last_error = str(exc)
            finally:
                with self._lock:
                    self._pending.discard(key)
                self.running = None


def prune_cache(days: int = CACHE_KEEP_DAYS, now: Optional[float] = None) -> int:
    now = now or time.time()
    n = 0
    for f in CACHE_DIR.glob("*.json") if CACHE_DIR.exists() else []:
        if now - f.stat().st_mtime > days * 86400:
            f.unlink(missing_ok=True)
            n += 1
    return n


def grid_meta() -> dict:
    return {"n": GRID_N, "lat0": -90.0, "lon0": -180.0, "dlat": 180.0 / (GRID_N - 1), "dlon": 360.0 / (GRID_N - 1)}
