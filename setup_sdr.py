#!/usr/bin/env python3
"""Get the three tools the online SDR feeds need, into sdr_tools/ (not in git).

    venv/bin/python setup_sdr.py          (or ./install.sh --sdr)

- kiwirecorder, from jks-prv/kiwiclient (GPL-2+): listens to a KiwiSDR
- js8, the decoder program from Ubuntu's js8call 2.2.0 package (GPL-3): newer
  JS8Call versions have the decoder built in and no separate program. Only this
  one file is taken; your own JS8Call is not touched.
- JS8Call's word list, from jketterl/js8py (GPL-3), for compressed text

Each is pinned to one version. Safe to run again: what is there is kept.
"""
from __future__ import annotations

import hashlib
import io
import pickle
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import requests

import js8frames
import sdr

TOOLS = sdr.TOOLS

KIWI_COMMIT = "0ceb35e35dd58c23f866409e7e0e256cee25d851"
KIWI_URL = f"https://codeload.github.com/jks-prv/kiwiclient/tar.gz/{KIWI_COMMIT}"

JS8_URL = "http://archive.ubuntu.com/ubuntu/pool/universe/j/js8call/js8call_2.2.0%2Bds-5build2_amd64.deb"
JS8_SHA256 = "e097e5c8abd93d8309926bff6c6b326a3e9740a7eb1ac22f4bddb13b4235ee61"
JS8_LIBS = (("libqt5core5t64", "libqt5core5a"), ("libfftw3-single3",), ("libgfortran5",), ("libgomp1",))

WORDS_URL = ("https://raw.githubusercontent.com/jketterl/js8py/"
             "f7e394b7892d26cbdcce5d43c0b4081a2a6a48f6/js8py/jsc_map.pickle")
WORDS_SHA256 = "4dc4fe0d32dd1245453b6f99c4524cc43c1a59ba6a3a191348dda7a9a2d9f6bc"


def fetch(url: str, sha256: str = "") -> bytes:
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    if sha256 and hashlib.sha256(r.content).hexdigest() != sha256:
        sys.exit(f"ERROR: {url} is not the file we expect. Nothing was installed from it.")
    return r.content


def get_kiwiclient() -> None:
    if sdr.KIWIRECORDER.exists():
        return
    print("Downloading kiwirecorder...", flush=True)
    new = Path(tempfile.mkdtemp(dir=TOOLS))
    with tarfile.open(fileobj=io.BytesIO(fetch(KIWI_URL)), mode="r:gz") as tar:
        for m in tar.getmembers():
            name = m.name.partition("/")[2]
            if m.isfile() and name.endswith((".py", "LICENSE", "COPYRIGHT")) and ".." not in name.split("/"):
                dest = new / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(tar.extractfile(m).read())
    r = subprocess.run([sys.executable, str(new / "kiwirecorder.py"), "--help"], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"ERROR: kiwirecorder does not start here:\n{r.stderr[-800:]}")
    shutil.rmtree(sdr.KIWIRECORDER.parent, ignore_errors=True)
    new.rename(sdr.KIWIRECORDER.parent)


def get_words() -> None:
    if js8frames.WORDS_PATH.exists():
        return
    print("Downloading the JS8 word list...", flush=True)
    table = pickle.loads(fetch(WORDS_URL, WORDS_SHA256))      # safe: checked against the hash above
    tmp = js8frames.WORDS_PATH.with_suffix(".tmp")
    tmp.write_text("\n".join(table), encoding="latin-1")
    tmp.rename(js8frames.WORDS_PATH)


def missing_libs(js8: Path) -> bool:
    out = subprocess.run(["ldd", str(js8)], capture_output=True, text=True)
    return "not found" in out.stdout + out.stderr


def get_decoder() -> None:
    if not sdr.JS8.exists():
        if platform.machine() != "x86_64" or not shutil.which("dpkg-deb"):
            sys.exit("ERROR: the decoder is only available ready-made for 64-bit Intel/AMD Mint, Ubuntu and Debian.")
        print("Downloading the JS8 decoder (4 MB)...", flush=True)
        with tempfile.TemporaryDirectory() as d:
            deb = Path(d) / "js8call.deb"
            deb.write_bytes(fetch(JS8_URL, JS8_SHA256))
            subprocess.run(["dpkg-deb", "-x", str(deb), f"{d}/x"], check=True)
            shutil.copy2(f"{d}/x/usr/bin/js8", sdr.JS8)
    if missing_libs(sdr.JS8):
        packages = []
        for names in JS8_LIBS:
            known = [n for n in names if subprocess.run(["apt-cache", "show", n], capture_output=True).returncode == 0]
            packages.append((known or names)[0])
        print("The decoder needs some system libraries (asks for your password once)", flush=True)
        subprocess.run(["sudo", "apt-get", "install", "-y", *packages], check=True)
        if missing_libs(sdr.JS8):
            sys.exit("ERROR: the decoder still can't start. Send Claude the output of: ldd sdr_tools/js8")


def main() -> None:
    TOOLS.mkdir(exist_ok=True)
    get_kiwiclient()
    get_words()
    get_decoder()
    problem = sdr.missing_tools()
    if problem:
        sys.exit(f"ERROR: {problem}")
    print("SDR tools ready. Restart the tracker, then switch it on in Settings > Online SDRs.")


if __name__ == "__main__":
    main()
