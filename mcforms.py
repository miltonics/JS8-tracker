"""MCForms (multiple-choice forms, e.g. @SITREP F!104): receive-only decoding.

On the air a filled form looks like

    KF5NRU: @SITREP  F!104 100 ST[TX] GR[EM23GQ] #KISE

F!<form id>, one answer code per multiple-choice question in order,
then TAG[value] text fields and free text, then an optional datecode
(#MDHM: month A-L, day A-Z then 0-4, hour A-X, minute in 2-minute
steps A-Z then 0-3).

The form definitions are read at run time from the operator's local
forms folder (MCF*.txt, as JS8Spotter ships them); nothing from them is
copied into this repo. The forms are found in JS8Call's DIRECTED.TXT,
read only and incrementally, so history and new traffic both show up.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

RADIO_DIR = Path.home() / "radio"
DIRECTED_PATH = Path(os.environ.get("JS8T_DIRECTED_TXT", str(Path.home() / ".local/share/JS8Call/DIRECTED.TXT")))
REPEAT_GAP = timedelta(minutes=2)       # the same form heard again after this counts as a resend

_FORM_RE = re.compile(r"(?<![A-Z0-9!])F!(?P<id>[A-Z0-9]{2,6})\s+(?P<ans>[A-Z0-9]{1,64})(?![A-Z0-9\[])(?P<rest>.*)$")
_TAIL_RE = re.compile(r"(?:^|\s)(?P<dc>#[A-Z0-9]{3,4})(?:\s+(?:\*DE\*|FROM)\s+(?P<origin>[A-Z0-9/]+))?\s*$")
_FIELD_RE = re.compile(r"\b([A-Z]{2})\[([^\]]*)\]")
_STATUS_RE = re.compile(r"\b(Green|Yellow|Red)\s*$", re.I)


# ---- form definitions -------------------------------------------------------

def forms_dir() -> Path:
    """The forms folder: $JS8T_FORMS_DIR, or the one in the newest JS8Spotter under ~/radio."""
    if os.environ.get("JS8T_FORMS_DIR"):
        return Path(os.environ["JS8T_FORMS_DIR"])
    found = []
    for depth in ("*", "*/*", "*/*/*"):
        for d in RADIO_DIR.glob(f"{depth}/forms"):
            mtimes = [f.stat().st_mtime for f in d.glob("MCF*.txt")]
            if mtimes:
                found.append((max(mtimes), str(d)))
    return Path(max(found)[1]) if found else RADIO_DIR / "js8spotter" / "forms"


_cache: dict = {"key": None, "forms": {}}
_cache_lock = threading.Lock()


def parse_form(text: str) -> Optional[dict]:
    """One MCF*.txt file -> {id, title, questions: [{text, options {code: text}, default}], fields {TAG: label}}."""
    lines = text.splitlines()
    if not lines or "|F!" not in lines[0]:
        return None
    title, fid = lines[0].rsplit("|F!", 1)
    form = {"id": fid.strip().upper(), "title": title.strip(), "questions": [], "fields": {}}
    q = None
    for line in lines[1:]:
        if line.startswith("? "):
            q = {"text": line[2:].strip(), "options": {}, "default": None}
            form["questions"].append(q)
        elif line.startswith("@") and q is not None and len(line) > 1:
            code, opt = line[1], line[2:].strip()
            if opt.startswith("*"):
                opt = opt[1:].strip()
                q["default"] = code.upper()
            q["options"][code.upper()] = opt
        elif re.match(r"\[[A-Z0-9]{2}\]", line):
            form["fields"][line[1:3]] = line[4:].strip().rstrip(":").strip()
        elif not line.startswith("@"):
            q = None if line.startswith(("!", "[")) else q
    return form


def load_forms(folder: Path = None) -> dict:
    """All forms in the folder by id, re-read only when a file changes."""
    folder = Path(folder or forms_dir())
    try:
        files = sorted(folder.glob("MCF*.txt"))
        key = (str(folder), tuple((f.name, f.stat().st_mtime_ns) for f in files))
    except OSError:
        return {}
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["forms"]
        forms = {}
        for f in files:
            try:
                form = parse_form(f.read_text(errors="replace"))
            except OSError:
                continue
            if form:
                forms[form["id"]] = form
        _cache.update(key=key, forms=forms)
        return forms


# ---- on-air text ------------------------------------------------------------

def decode_datecode(dc: Optional[str], heard: datetime) -> Optional[str]:
    """#KISE -> ISO time, in the year that puts it closest before when it was heard."""
    if not dc or len(dc) < 4:
        return None
    s = dc.lstrip("#").upper()

    def val(ch, letters, digits_from):
        if "A" <= ch <= "Z" and ord(ch) - 65 < letters:
            return ord(ch) - 65
        if "0" <= ch <= "9" and digits_from is not None:
            return digits_from + int(ch)
        return None

    month = val(s[0], 12, None)
    day = val(s[1], 26, 26)
    hour = val(s[2], 24, None)
    minute = val(s[3], 26, 26) if len(s) > 3 else 0
    if None in (month, day, hour, minute):
        return None
    for year in (heard.year, heard.year - 1):
        try:
            t = datetime(year, month + 1, day + 1, hour, minute * 2, tzinfo=timezone.utc)
        except ValueError:
            return None
        if t <= heard + timedelta(hours=1):
            return t.isoformat()
    return None


def find_form(text: str) -> Optional[dict]:
    """The form in one message, or None. The answers must be present (E? F!104 is a request, not a form)."""
    t = (text or "").upper().replace("♢", " ").strip()
    m = _FORM_RE.search(t)
    if not m:
        return None
    rest = m.group("rest") or ""
    tail = _TAIL_RE.search(rest)
    if tail:
        rest = rest[: tail.start()]
    fields = {k: v.strip() for k, v in _FIELD_RE.findall(rest)}
    free = re.sub(r"\s+", " ", _FIELD_RE.sub(" ", rest)).strip()
    before = t[: m.start()]
    sender = before.split(":", 1)[0].strip() if ":" in before else None
    head = before.split(":", 1)[1].split() if sender else []
    to = head[0] if head and head[0] not in ("MSG", "E?") else None
    return {"form_id": m.group("id"), "answers": m.group("ans"), "fields": fields, "text": free,
            "datecode": tail.group("dc") if tail else None, "sender": sender, "to": to,
            "origin": tail.group("origin") if tail else None, "partial": "…" in t}


def decode(found: dict, forms: dict) -> dict:
    """Answer codes -> question/answer text, using the local form definition when it fits."""
    fid, ans = found["form_id"], found["answers"]
    form, note = forms.get(fid), None
    if form is None:
        base = re.match(r"(\d+)[A-Z]$", fid)
        if base and base.group(1) in forms:
            form, note = forms[base.group(1)], f"variant {fid} of F!{base.group(1)}; answers read with your copy of F!{base.group(1)}"
    out = {"title": form["title"] if form else None, "known": form is not None, "note": note,
           "qa": [], "fields": [], "status": None}
    if form is None:
        out["note"] = f"F!{fid} is not in your forms folder"
    elif len(ans) != len(form["questions"]):
        out["note"] = (f"{len(ans)} answers but your copy of F!{form['id']} has {len(form['questions'])} questions: "
                       "a different revision, so the answers are not decoded")
        form_q = []
    else:
        form_q = form["questions"]
    if form is not None:
        for q, code in zip(form_q, ans):
            a = q["options"].get(code)
            out["qa"].append({"q": q["text"], "code": code, "a": a if a is not None else f"(code {code} not in the form)",
                              "default": code == q["default"]})
            st = _STATUS_RE.search(a or "")
            if st and out["status"] is None:
                out["status"] = st.group(1).lower()
    labels = form["fields"] if form else {}
    for tag, val in found["fields"].items():
        out["fields"].append({"tag": tag, "label": labels.get(tag, tag), "value": val})
    return out


# ---- storage and DIRECTED.TXT -----------------------------------------------

def init_schema(cur) -> None:
    cur.execute("""CREATE TABLE IF NOT EXISTS mc_forms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        first_heard TEXT NOT NULL, last_heard TEXT NOT NULL, heard INTEGER NOT NULL DEFAULT 1,
        sender TEXT, origin TEXT, to_call TEXT, form_id TEXT NOT NULL, answers TEXT NOT NULL,
        fields TEXT, text TEXT, datecode TEXT, partial INTEGER NOT NULL DEFAULT 0,
        band TEXT, snr INTEGER, raw TEXT,
        UNIQUE (sender, form_id, answers, fields, text, datecode))""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_mc_forms_last ON mc_forms(last_heard)")
    cur.execute("CREATE TABLE IF NOT EXISTS mc_forms_meta (k TEXT PRIMARY KEY, v TEXT)")


def store(cur, found: dict, heard: datetime, band: Optional[str] = None, snr: Optional[int] = None,
          raw: str = "") -> bool:
    """Add a form or count a resend. Returns True when it is new."""
    key = (found["sender"], found["form_id"], found["answers"], json.dumps(found["fields"], sort_keys=True),
           found["text"], found["datecode"] or "")
    row = cur.execute("""SELECT id, last_heard FROM mc_forms WHERE sender IS ? AND form_id = ? AND answers = ?
                         AND fields = ? AND text = ? AND datecode = ?""", key).fetchone()
    ts = heard.isoformat()
    if row:
        if heard - datetime.fromisoformat(row[1]) > REPEAT_GAP:
            cur.execute("UPDATE mc_forms SET heard = heard + 1, last_heard = ? WHERE id = ?", (ts, row[0]))
        elif ts > row[1]:
            cur.execute("UPDATE mc_forms SET last_heard = ? WHERE id = ?", (ts, row[0]))
        return False
    cur.execute("""INSERT INTO mc_forms (first_heard, last_heard, sender, origin, to_call, form_id, answers, fields,
                   text, datecode, partial, band, snr, raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ts, ts, key[0], found["origin"], found["to"], key[1], key[2], key[3], key[4], key[5],
                 int(found["partial"]), band, snr, raw[:500]))
    return True


def _band(dial_mhz: float) -> Optional[str]:
    for lo, hi, name in ((1.8, 2.0, "160m"), (3.5, 4.0, "80m"), (5.3, 5.41, "60m"), (7.0, 7.3, "40m"),
                         (10.1, 10.15, "30m"), (14.0, 14.35, "20m"), (18.068, 18.168, "17m"), (21.0, 21.45, "15m"),
                         (24.89, 24.99, "12m"), (28.0, 29.7, "10m"), (50.0, 54.0, "6m"), (144.0, 148.0, "2m")):
        if lo <= dial_mhz <= hi:
            return name
    return None


def sync(con, path: Path = None) -> int:
    """Read new lines of DIRECTED.TXT (from where the last read stopped). Returns how many new forms."""
    path = Path(path or DIRECTED_PATH)
    try:
        st = path.stat()
    except OSError:
        return 0
    cur = con.cursor()
    row = cur.execute("SELECT v FROM mc_forms_meta WHERE k = 'directed'").fetchone()
    pos = json.loads(row[0]) if row else {"ino": None, "offset": 0}
    offset = pos["offset"] if pos["ino"] == st.st_ino and pos["offset"] <= st.st_size else 0
    new = 0
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break                        # still being written: next time
            offset += len(line)
            if b"F!" not in line:
                continue
            parts = line.decode("utf-8", "replace").rstrip("\n").split("\t")
            if len(parts) < 5:
                continue
            found = find_form(parts[4])
            if not found:
                continue
            try:
                heard = datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                band = _band(float(parts[1]))
                snr = int(parts[3])
            except ValueError:
                continue
            new += store(cur, found, heard, band, snr, parts[4].replace("♢", "").strip())
    cur.execute("INSERT OR REPLACE INTO mc_forms_meta (k, v) VALUES ('directed', ?)",
                (json.dumps({"ino": st.st_ino, "offset": offset}),))
    con.commit()
    return new


def listing(cur, forms: dict, days: float = 30, form_id: Optional[str] = None, limit: int = 300,
            now: Optional[datetime] = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    q = "SELECT * FROM mc_forms WHERE last_heard >= ?"
    args: list = [(now - timedelta(days=days)).isoformat()]
    if form_id:
        q += " AND form_id = ?"
        args.append(form_id.upper())
    cols = [d[0] for d in cur.execute(q + " LIMIT 0", args).description]
    rows = cur.execute(q + " ORDER BY last_heard DESC LIMIT ?", args + [limit]).fetchall()
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        found = {"form_id": d["form_id"], "answers": d["answers"], "fields": json.loads(d["fields"] or "{}")}
        d["fields"] = found["fields"]
        d["partial"] = bool(d["partial"])
        d["decoded"] = decode(found, forms)
        d["filled_at"] = decode_datecode(d["datecode"], datetime.fromisoformat(d["first_heard"]))
        out.append(d)
    return out
