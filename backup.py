"""Backup and restore of the tracker's data: the database and its config files.

    ./js8t-backup                 make a backup now (safe while the tracker runs)
    ./js8t-backup list            list backups
    ./js8t-backup verify FILE     check a backup without restoring it
    ./js8t-backup restore FILE    put a backup back (stop the tracker first)

A backup is one .tar.gz in backups/ holding a consistent copy of the
database (SQLite's online backup, so decodes can keep arriving), the
config files and a manifest (time, build, row counts, sha256). The
newest KEEP backups are kept. The map tile cache is left out: it fills
itself again from the map.

Restore checks the backup first (checksum, SQLite integrity check),
refuses while the tracker is running, and backs up the current data
before replacing it, so a restore can itself be undone.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
DB_NAME = "js8_tracker_phase2.db"
CONFIG_FILES = ("station_config.json", "cot_config.json", "voacap_config.json", "mesh_config.json")
BACKUP_DIR = Path(os.environ.get("JS8T_BACKUP_DIR", str(HERE / "backups")))
PID_FILE = HERE.parent / "logs" / "js8tracker.pid"
KEEP = 10
PREFIX = "js8-tracker-backup-"
COUNT_TABLES = ("events", "stations", "rf_obs", "tx_log", "mc_forms", "net_logs", "watch_items", "tactical_reports",
                "mesh_messages")


class BackupError(Exception):
    pass


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in COUNT_TABLES if t in have}
    finally:
        con.close()


def create(home: Path = HERE, dest: Path = None, keep: int = KEEP, build: str = "", now: datetime = None) -> Path:
    """Make a backup; returns its path."""
    now = now or datetime.now(timezone.utc)
    dest = Path(dest or BACKUP_DIR)
    dest.mkdir(parents=True, exist_ok=True)
    src_db = Path(home) / DB_NAME
    if not src_db.exists():
        raise BackupError(f"no database at {src_db}")
    out = dest / f"{PREFIX}{now.strftime('%Y%m%d-%H%M%S')}Z.tar.gz"
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        snap = Path(tmp) / DB_NAME
        src = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)                      # consistent copy while the tracker keeps writing
        finally:
            dst.close()
            src.close()
        manifest = {"created_at": now.isoformat(), "build": build, "db": DB_NAME,
                    "db_sha256": _sha256(snap), "db_bytes": snap.stat().st_size, "counts": _counts(snap),
                    "configs": [c for c in CONFIG_FILES if (Path(home) / c).exists()]}
        part = out.with_suffix(".part")
        with tarfile.open(part, "w:gz", compresslevel=6) as tar:
            data = json.dumps(manifest, indent=2).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size, info.mtime = len(data), int(now.timestamp())
            tar.addfile(info, io.BytesIO(data))
            tar.add(snap, arcname=DB_NAME)
            for c in manifest["configs"]:
                tar.add(Path(home) / c, arcname=c)
        part.replace(out)
    prune(dest, keep)
    return out


def listing(dest: Path = None) -> list[dict]:
    dest = Path(dest or BACKUP_DIR)
    out = []
    for p in sorted(dest.glob(f"{PREFIX}*.tar.gz"), reverse=True):
        out.append({"name": p.name, "path": str(p), "bytes": p.stat().st_size,
                    "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()})
    return out


def prune(dest: Path = None, keep: int = KEEP) -> int:
    old = listing(dest)[keep:]
    for b in old:
        Path(b["path"]).unlink(missing_ok=True)
    return len(old)


def _safe_members(tar: tarfile.TarFile) -> list:
    allowed = {"manifest.json", DB_NAME, *CONFIG_FILES}
    members = tar.getmembers()
    for m in members:
        if m.name not in allowed or not m.isfile():
            raise BackupError(f"unexpected entry in backup: {m.name}")
    return members


def verify(path: Path, workdir: Path = None) -> dict:
    """Unpack into workdir (a temp dir if none) and check it. Returns the manifest."""
    path = Path(path)
    if not path.exists():
        raise BackupError(f"no such file: {path}")
    own = workdir is None
    work = Path(workdir or tempfile.mkdtemp(prefix="js8t-verify-"))
    try:
        try:
            with tarfile.open(path, "r:gz") as tar:
                _safe_members(tar)
                tar.extractall(work, filter="data")
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise BackupError(f"cannot read {path.name}: {exc}")
        mf = work / "manifest.json"
        if not mf.exists() or not (work / DB_NAME).exists():
            raise BackupError("backup is missing the manifest or the database")
        manifest = json.loads(mf.read_text())
        if _sha256(work / DB_NAME) != manifest.get("db_sha256"):
            raise BackupError("database checksum does not match the manifest: the backup is damaged")
        con = sqlite3.connect(f"file:{work / DB_NAME}?mode=ro", uri=True)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        if ok != "ok":
            raise BackupError(f"SQLite integrity check failed: {ok}")
        return manifest
    finally:
        if own:
            shutil.rmtree(work, ignore_errors=True)


def tracker_running(pid_file: Path = PID_FILE) -> Optional[int]:
    try:
        pid = int(Path(pid_file).read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except OSError:
        cmd = ""
    return pid if "js8_tracker_backend" in cmd or not cmd else None


def restore(path: Path, home: Path = HERE, dest: Path = None, pid_file: Path = PID_FILE) -> dict:
    """Put a backup back. Returns {manifest, safety}: safety is the backup made of the data it replaced."""
    home = Path(home)
    pid = tracker_running(pid_file)
    if pid:
        raise BackupError(f"the tracker is running (PID {pid}): stop it first, then restore")
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        manifest = verify(path, Path(tmp))
        safety = None
        if (home / DB_NAME).exists():
            safety = create(home, dest, keep=KEEP + 1, build="before restore")
        for suffix in ("-wal", "-shm"):
            (home / (DB_NAME + suffix)).unlink(missing_ok=True)
        os.replace(Path(tmp) / DB_NAME, home / DB_NAME)
        for c in CONFIG_FILES:
            if (Path(tmp) / c).exists():
                os.replace(Path(tmp) / c, home / c)
    return {"manifest": manifest, "safety": str(safety) if safety else None}


def _mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="js8t-backup", description="Back up or restore js8-tracker's data.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("backup", help="make a backup now (default)")
    sub.add_parser("list", help="list backups")
    v = sub.add_parser("verify", help="check a backup")
    v.add_argument("file")
    r = sub.add_parser("restore", help="restore a backup (tracker must be stopped)")
    r.add_argument("file")
    r.add_argument("--yes", action="store_true", help="don't ask")
    a = ap.parse_args(argv)
    try:
        if a.cmd in (None, "backup"):
            p = create()
            print(f"Backup made: {p} ({_mb(p.stat().st_size)})")
        elif a.cmd == "list":
            items = listing()
            if not items:
                print(f"No backups in {BACKUP_DIR}")
            for b in items:
                print(f"{b['name']}  {_mb(b['bytes'])}")
        elif a.cmd == "verify":
            m = verify(Path(a.file))
            print(f"OK: made {m['created_at'][:16]}Z, database {_mb(m['db_bytes'])}, "
                  + ", ".join(f"{k} {v}" for k, v in m["counts"].items()))
        elif a.cmd == "restore":
            m = verify(Path(a.file))
            print(f"Backup made {m['created_at'][:16]}Z: " + ", ".join(f"{k} {v}" for k, v in m["counts"].items()))
            if not a.yes and input("Replace the current database and config with this backup? [y/N] ").strip().lower() != "y":
                print("Nothing changed.")
                return 1
            res = restore(Path(a.file))
            print("Restored." + (f" The data it replaced is saved in {res['safety']}" if res["safety"] else ""))
            print("Start the tracker again.")
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
