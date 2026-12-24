"""JS8 frames to text: what the stand-alone `js8` decoder prints, as JS8Call shows it.

The decoder prints one line per frame, with the 72 bits as 12 characters:

    001500 -13  0.5 1500 A  1-ckNKyPOVwh         3
    time   dB   DT  Hz   speed  frame            flags

Flags: 1 = first frame of a message, 2 = last, 4 = compressed text using all 72
bits. Joining frames into messages is parsing.FrameAssembler's job.

The bit layouts follow JS8Call's varicode.cpp. Compressed text needs its word
list (262,144 entries), which setup_sdr.py downloads to sdr_tools/words.txt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

WORDS_PATH = Path(__file__).resolve().parent / "sdr_tools" / "words.txt"
WORDS_COUNT = 262144

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-+/?."
ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ /@"
SPEEDS = {"A": 0, "B": 1, "C": 2, "E": 4}         # decoder letter -> JS8Call SPEED
FLAG_DATA = 4

LINE_RE = re.compile(r"^(\d{6})\s+(-?\d+)\s+(-?\d+\.\d+)\s+(\d+)\s+([A-I])\s+(\S{12})\s+([0-7])\s*$")

COMMANDS = {
    0: " SNR?", 1: " DIT DIT", 2: " NACK", 3: " HEARING?", 4: " GRID?", 5: ">", 6: " STATUS?", 7: " STATUS",
    8: " HEARING", 9: " MSG", 10: " MSG TO:", 11: " QUERY", 12: " QUERY MSGS", 13: " QUERY CALL", 14: " ACK",
    15: " GRID", 16: " INFO?", 17: " INFO", 18: " FB", 19: " HW CPY?", 20: " SK", 21: " RR", 22: " QSL?",
    23: " QSL", 24: " CMD", 25: " SNR", 26: " NO", 27: " YES", 28: " 73", 29: " HEARTBEAT SNR", 30: " AGN?",
    31: " ",
}
SNR_COMMANDS = (25, 29)
CQS = ("CQ CQ CQ", "CQ DX", "CQ QRP", "CQ CONTEST", "CQ FIELD", "CQ FD", "CQ CQ", "CQ")

NBASECALL = 37 * 36 * 10 * 27 * 27 * 27
GROUPS = [
    "<....>", "@ALLCALL", "@JS8NET", "@DX/NA", "@DX/SA", "@DX/EU", "@DX/AS", "@DX/AF", "@DX/OC", "@DX/AN",
    "@REGION/1", "@REGION/2", "@REGION/3", *(f"@GROUP/{i}" for i in range(10)), "@COMMAND", "@CONTROL", "@NET",
    "@NTS", *(f"@RESERVE/{i}" for i in range(5)), "@APRSIS", "@RAGCHEW", "@JS8", "@EMCOMM", "@ARES", "@MARS",
    "@AMRRON", "@RACES", "@RAYNET", "@RADAR", "@SKYWARN", "@CQ", "@HB", "@QSO", "@QSOPARTY", "@CONTEST",
    "@FIELDDAY", "@SOTA",
]
NBASEGRID = 180 * 180
NUSERGRID = NBASEGRID + 10
NMAXGRID = (1 << 15) - 1

HUFFMAN = {
    "01": " ", "100": "E", "1101": "T", "0011": "A", "11111": "O", "11100": "I", "10111": "N", "10100": "S",
    "00011": "H", "00000": "R", "111011": "D", "110011": "L", "110001": "C", "101101": "U", "101011": "M",
    "001011": "W", "001001": "F", "000101": "G", "000011": "Y", "1111011": "P", "1111001": "B", "1110100": ".",
    "1100101": "V", "1100100": "K", "1100001": "-", "1100000": "+", "1011001": "?", "1011000": "!",
    "1010101": '"', "1010100": "X", "0010101": "0", "0010100": "J", "0010001": "1", "0010000": "Q",
    "0001001": "2", "0001000": "Z", "0000101": "3", "0000100": "5", "11110101": "4", "11110100": "9",
    "11110001": "8", "11110000": "6", "11101011": "7", "11101010": "/",
}

_words: Optional[list[str]] = None


@dataclass
class Frame:
    snr: int
    dt: float
    offset: int
    speed: int
    flags: int              # FRAME_FIRST | FRAME_LAST, as parsing.FrameAssembler takes them
    text: str


def words() -> list[str]:
    global _words
    if _words is None:
        got = WORDS_PATH.read_text(encoding="latin-1").split("\n")
        if len(got) != WORDS_COUNT:
            raise ValueError(f"{WORDS_PATH.name} has {len(got)} entries, not {WORDS_COUNT}: run ./install.sh --sdr again")
        _words = got
    return _words


def parse_line(line: str) -> Optional[Frame]:
    """One line of decoder output, or None for its progress lines and undecodable frames."""
    m = LINE_RE.match(line.strip())
    if not m or m[5] not in SPEEDS or any(c not in ALPHABET[:64] for c in m[6]):
        return None
    flags = int(m[7])
    text = decode("".join(f"{ALPHABET.index(c):06b}" for c in m[6]), bool(flags & FLAG_DATA))
    if not text:
        return None
    return Frame(snr=int(m[2]), dt=float(m[3]), offset=int(m[4]), speed=SPEEDS[m[5]], flags=flags & 3, text=text)


def decode(bits: str, all_text: bool = False) -> str:
    if all_text:
        return _dense(bits[:max(bits.rfind("0"), 0)])
    if bits[0] == "1":
        body = bits[2:max(bits.rfind("0"), 2)]     # padding is a 0 and then all 1s
        return _dense(body) if bits[1] == "1" else _huffman(body)
    kind = int(bits[1:3], 2)
    if kind == 3:
        return _directed(bits)
    call = _call50(int(bits[3:53], 2))
    extra, low3 = int(bits[53:69], 2), int(bits[69:72], 2)
    if not call:
        return ""
    if kind == 0:
        grid = _grid(extra & NMAXGRID)
        what = f"@ALLCALL {CQS[low3]}" if extra >> 15 else "@HB HEARTBEAT"
        return f"{call}: {what} {grid}".rstrip() + " "
    if kind == 1:
        return f"{call}: "
    # Compound directed: to a call or group that doesn't fit a directed frame, with
    # its command. The frame before it named the sender.
    if extra <= NBASEGRID:
        return f"{call} {_grid(extra)} "
    if NUSERGRID <= extra < NMAXGRID:
        return call + _command(extra - NUSERGRID) + " "
    return f"{call} "


def _command(value: int) -> str:
    if value & 0x80:
        return f"{COMMANDS[29 if value & 0x40 else 25]} {(value & 0x3F) - 31:+03d}"
    return COMMANDS.get(value & 0x7F, "").rstrip()


def _directed(bits: str) -> str:
    source = _call28(int(bits[3:31], 2), bits[64] == "1")
    target = _call28(int(bits[31:59], 2), bits[65] == "1")
    cmd, extra = int(bits[59:64], 2), int(bits[66:72], 2)
    text = f"{source}: {target}{COMMANDS[cmd]}".rstrip() + " "
    if extra and cmd in SNR_COMMANDS:
        text += f"{extra - 31:+03d} "
    elif cmd == 5:                                  # relay: A: B>TEXT, no space
        text = text.rstrip()
    return text


def _call28(value: int, portable: bool) -> str:
    if value > NBASECALL:
        i = value - NBASECALL - 1
        return GROUPS[i] if i < len(GROUPS) else "<....>"
    chars = []
    for base, shift in ((27, 10), (27, 10), (27, 10), (10, 0), (36, 0)):
        value, r = divmod(value, base)
        chars.append(ALNUM[r + shift])
    chars.append(ALNUM[min(value, len(ALNUM) - 1)])
    call = "".join(reversed(chars))
    if call.startswith("3D0"):
        call = "3DA0" + call[3:]
    if call[0] == "Q" and "A" <= call[1] <= "Z":
        call = "3X" + call[1:]
    return call.strip() + ("/P" if portable else "")


def _call50(value: int) -> str:
    chars = []
    for base in (38, 38, 38, 2, 38, 38, 38, 2, 38, 38, 39):
        value, r = divmod(value, base)
        chars.append((" /"[r]) if base == 2 else ALNUM[r])
    return "".join(reversed(chars)).replace(" ", "")


def _grid(value: int) -> str:
    if value > NBASEGRID:
        return ""
    lat, west = value % 180, 179 - value // 180     # degrees up from the south pole; 2-degree steps, from the east
    if west < 0:
        return ""
    return f"{chr(65 + west // 10)}{chr(65 + lat // 10)}{west % 10}{lat % 10}"


def _huffman(bits: str) -> str:
    out, code = [], ""
    for b in bits:
        code += b
        if code in HUFFMAN:
            out.append(HUFFMAN[code])
            code = ""
    return "".join(out)


def _dense(bits: str) -> str:
    """JS8Call's (s,c)-dense code: 4-bit digits, 7 and up continue a word, below 7 end it
    and are followed by one bit that says whether a space comes next."""
    s, c = 7, 9
    base = [0]
    for k in range(7):
        base.append(base[-1] + s * c ** k)
    table = words()
    out, i, j, k = [], 0, 0, 0
    while i + 4 <= len(bits):
        digit = int(bits[i:i + 4], 2)
        i += 4
        if digit >= s:
            j, k = j * c + digit - s, k + 1
            if k >= len(base):
                break
            continue
        j = j * s + digit + base[k]
        if j >= WORDS_COUNT:
            break
        out.append(table[j])
        if bits[i:i + 1] == "1":
            out.append(" ")
        i += 1
        j = k = 0
    return "".join(out)
