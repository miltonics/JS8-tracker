"""Backup / restore on a temp home: consistent copy, manifest, verify, restore with safety copy."""

import json
import os
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

import backup

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    con = sqlite3.connect(h / backup.DB_NAME)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE events (id TEXT, raw_text TEXT)")
    con.executemany("INSERT INTO events VALUES (?, ?)", [(str(i), f"K1ABC: msg {i}") for i in range(50)])
    con.commit()
    con.close()
    (h / "station_config.json").write_text('{"callsign": "KE8SWO", "grid": "EN82"}')
    return h


def rows(home):
    con = sqlite3.connect(home / backup.DB_NAME)
    try:
        return con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        con.close()


def test_create_verify_list_prune(home, tmp_path):
    dest = tmp_path / "bk"
    p = backup.create(home, dest, build="test", now=NOW)
    assert p.name == "js8-tracker-backup-20261211-030000Z.tar.gz"
    with tarfile.open(p) as t:
        assert sorted(t.getnames()) == ["js8_tracker_phase2.db", "manifest.json", "station_config.json"]
    m = backup.verify(p)
    assert m["counts"] == {"events": 50} and m["configs"] == ["station_config.json"] and m["build"] == "test"
    for i in range(1, 4):
        backup.create(home, dest, keep=3, now=NOW + timedelta(minutes=i))
    assert len(backup.listing(dest)) == 3


def test_verify_catches_damage(home, tmp_path):
    p = backup.create(home, tmp_path / "bk", now=NOW)
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(p) as src, tarfile.open(bad, "w:gz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read()
            if m.name == "manifest.json":
                mf = json.loads(data)
                mf["db_sha256"] = "0" * 64
                data = json.dumps(mf).encode()
                m.size = len(data)
            import io
            dst.addfile(m, io.BytesIO(data))
    with pytest.raises(backup.BackupError, match="checksum"):
        backup.verify(bad)
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(b"not a tar")
    with pytest.raises(backup.BackupError):
        backup.verify(junk)


def test_restore_with_safety_copy(home, tmp_path):
    dest = tmp_path / "bk"
    p = backup.create(home, dest, now=NOW)
    con = sqlite3.connect(home / backup.DB_NAME)
    con.execute("DELETE FROM events")
    con.commit()
    con.close()
    (home / "station_config.json").write_text('{"callsign": "N0CALL"}')
    res = backup.restore(p, home, dest, pid_file=tmp_path / "none.pid")
    assert rows(home) == 50 and "KE8SWO" in (home / "station_config.json").read_text()
    assert res["safety"] and backup.verify(res["safety"])["counts"] == {"events": 0}   # undo is possible


def test_restore_refused_while_running(home, tmp_path):
    import subprocess
    import sys
    p = backup.create(home, tmp_path / "bk", now=NOW)
    fake = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "js8_tracker_backend.py"])
    try:
        pid = tmp_path / "t.pid"
        pid.write_text(str(fake.pid))
        assert backup.tracker_running(pid) == fake.pid
        with pytest.raises(backup.BackupError, match="running"):
            backup.restore(p, home, tmp_path / "bk", pid_file=pid)
        assert rows(home) == 50
    finally:
        fake.kill()
        fake.wait()


def test_tracker_running_reads_pid(tmp_path):
    assert backup.tracker_running(tmp_path / "missing.pid") is None
    (tmp_path / "dead.pid").write_text("999999999")
    assert backup.tracker_running(tmp_path / "dead.pid") is None


