"""JS8 test signals: a small transmit-side encoder, so the SDR feeds can be tested
with real audio through the real decoder. Used by tests only; nothing here is
reachable from the tracker.

Frame layout, LDPC parity rows and CRC follow JS8Call (GPL-3.0).
"""
from __future__ import annotations

import numpy as np

import js8frames

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-+/?."
RATE = 12000
# sub mode: samples per symbol, seconds before the first symbol, frame period
MODES = {"A": (1920, 0.5, 15), "B": (1200, 0.2, 10), "C": (600, 0.1, 6), "E": (3840, 0.5, 30)}
COSTAS_A = ((4, 2, 5, 6, 1, 3, 0),) * 3
COSTAS_B = ((0, 6, 2, 3, 5, 4, 1), (1, 5, 0, 2, 3, 6, 4), (2, 5, 0, 6, 4, 1, 3))

PARITY = """
    23bba830e23b6b6f50982e 1f8e55da218c5df3309052 ca7b3217cd92bd59a5ae20 56f78313537d0f4382964e
    6be396b5e2e819e373340c 293548a138858328af4210 cb6c6afcdc28bb3f7c6e86 3f2a86f5c5bd225c961150
    849dd2d63673481860f62c 56cdaec6e7ae14b43feeee 04ef5cfa3766ba778f45a4 c525ae4bd4f627320a3974
    41fd9520b2e4abeb2f989c 7fb36c24085a34d8c1dbc4 40fc3e44bb7d2bb2756e44 d38ab0a1d2e52a8ec3bc76
    3d0f929ef3949bd84d4734 45d3814f504064f80549ae f14dbf263825d0bd04b05e db714f8f64e8ac7af1a76e
    8d0274de71e7c1a8055eb0 51f81573dd4049b082de14 d8f937f31822e57c562370 b6537f417e61d1a7085336
    ecbd7c73b9cd34c3720c8a 3d188ea477f6fa41317a4e 1ac4672b549cd6dba79bcc a377253773ea678367c3f6
    0dbd816fba1543f721dc72 ca4186dd44c3121565cf5c 29c29dba9c545e267762fe 1616d78018d0b4745ca0f2
    fe37802941d66dde02b99c a9fa8e50bcb032c85e3304 83f640f1a48a8ebc0443ea 3776af54ccfbae916afde6
    a8fc906976c35669e79ce0 f08a91fb2e1f78290619a8 cc9da55fe046d0cb3a770c d36d662a69ae24b74dcbd8
    40907b01280f03c0323946 d037db825175d851f3af00 1bf1490607c54032660ede 0af7723161ec223080be86
    eca9afa0f6b01d92305edc 7a8dec79a51e8ac5388022 9059dfa2bb20ef7ef73ad4 6abb212d9739dfc02580f2
    f6ad4824b87c80ebfce466 d747bfc5fd65ef70fbd9bc 612f63acc025b6ab476f7c 05209a0abb530b9e7e34b0
    45b7ab6242b77474d9f11a 6c280d2a0523d9c4bc5946 f1627701a2d692fd9449e6 8d9071b7e7a6a2eed6965e
    bf4f56e073271f6ab4bf80 c0fc3ec4fb7d2bb2756644 57da6d13cb96a7689b2790 a9fa2eefa6f8796a355772
    164cc861bdd803c547f2ac cc6de59755420925f90ed2 a0c0033a52ab6299802fd2 b274db8abd3c6f396ea356
    97d4169cb33e7435718d90 81cfc6f18c35b1e1f17114 481a2a0df8a23583f82d6c 081c29a10d468ccdbcecb6
    2c4142bf42b01e71076acc a6573f3dc8b16c9d19f746 c87af9a5d5206abca532a8 012dee2198eba82b19a1da
    b1ca4ea2e3d173bad4379c b33ec97be83ce413f9acc8 5b0f7742bca86b8012609a 37d8e0af9258b9e8c5f9b2
    35ad3fb0faeb5f1b0c30dc 6114e08483043fd3f38a8a cd921fdf59e882683763f6 95e45ecd0135aca9d6e6ae
    2e547dd7a05f6597aac516 14cd0f642fc0c5fe3a65ca 3a0a1dfd7eee29c2e827e0 c8b5dffc335095dcdcaf2a
    3dd01a59d86310743ec752 8abdb889efbe39a510a118 3f231f212055371cf3e2a2
""".split()


def tones(payload: str, flags: int, mode: str = "A") -> list[int]:
    """The 79 tones of one frame: 12 characters of payload plus the first/last flags."""
    bits = [int(b) for c in payload for b in f"{ALPHABET.index(c):06b}"] + [int(b) for b in f"{flags:03b}"]
    crc = 0                                       # CRC-12 over the 75 bits, zero-filled to 88
    for bit in bits + [0] * 13:
        crc = (crc << 1) | bit
        if crc & 0x1000:
            crc ^= 0x1C06
    bits += [int(b) for b in f"{crc ^ 42:012b}"]
    word = int("".join(map(str, bits)), 2)
    # 88 bits of hex per row, of which the first 87 count
    parity = [bin((int(row, 16) >> 1) & word).count("1") & 1 for row in PARITY]

    def symbols(b):
        return [b[i] * 4 + b[i + 1] * 2 + b[i + 2] for i in range(0, 87, 3)]
    c = COSTAS_A if mode == "A" else COSTAS_B
    return [*c[0], *symbols(parity), *c[1], *symbols(bits), *c[2]]


def signal(payload: str, flags: int, mode: str = "A", offset: float = 1500.0, rate: float = RATE) -> np.ndarray:
    """One frame as a complex tone at `offset` Hz, amplitude 1, from its first symbol."""
    nsps, _, _ = MODES[mode]
    spacing = RATE / nsps
    n = int(79 * nsps * rate / RATE)
    which = np.minimum((np.arange(n) * RATE / rate / nsps).astype(int), 78)
    freq = offset + np.array(tones(payload, flags, mode))[which] * spacing
    return np.exp(2j * np.pi * np.cumsum(freq) / rate)


def amplitude(snr_db: float, noise_rms: float, rate: float = RATE) -> float:
    """Tone amplitude for an SNR in 2500 Hz against real white noise of this rms."""
    noise_2500 = noise_rms ** 2 * 2500 / (rate / 2)
    return float(np.sqrt(2 * noise_2500 * 10 ** (snr_db / 10)))


# ---- packing text into frames (the inverse of js8frames.py) --------------------

def _payload(bits: str) -> str:
    assert len(bits) == 72, len(bits)
    return "".join(ALPHABET[int(bits[i:i + 6], 2)] for i in range(0, 72, 6))


def _call28(call: str) -> int:
    if call in js8frames.GROUPS:
        return js8frames.NBASECALL + 1 + js8frames.GROUPS.index(call)
    c = call if call[2:3].isdigit() else " " + call
    v = [js8frames.ALNUM.index(x) for x in c.ljust(6)]
    n = v[0]
    for x, base in ((v[1], 36), (v[2], 10), (v[3] - 10, 27), (v[4] - 10, 27), (v[5] - 10, 27)):
        n = n * base + x
    return n


def _call50(call: str) -> int:
    word = list(call)
    for i in (3, 7):
        if len(word) > i and word[i] != "/":
            word.insert(i, " ")
    n = 0
    for x, base in zip("".join(word).ljust(11), (39, 38, 38, 2, 38, 38, 38, 2, 38, 38, 38)):
        n = n * base + ("/" == x if base == 2 else js8frames.ALNUM.index(x))
    return n


def _grid(grid: str) -> int:
    west = (ord(grid[0]) - 65) * 10 + int(grid[2])
    return (179 - west) * 180 + (ord(grid[1]) - 65) * 10 + int(grid[3])


def heartbeat(call: str, grid: str, cq: bool = False) -> str:
    return _payload(f"000{_call50(call):050b}{(int(cq) << 15) | _grid(grid):016b}000")


def directed(source: str, target: str, command: str, snr: int | None = None) -> str:
    cmd = next(k for k, v in js8frames.COMMANDS.items() if v.strip() == command)
    return _payload(f"011{_call28(source):028b}{_call28(target):028b}{cmd:05b}00{0 if snr is None else snr + 31:06b}")


def compound(call: str, command: str | None = None) -> str:
    """The sender's frame, or with a command the target's (a group JS8Call has no number for)."""
    if command is None:
        return _payload(f"001{_call50(call):050b}{js8frames.NMAXGRID:016b}000")
    cmd = next(k for k, v in js8frames.COMMANDS.items() if v.strip() == command)
    return _payload(f"010{_call50(call):050b}{js8frames.NUSERGRID + cmd:016b}000")


def text_frames(text: str) -> list[str]:
    codes = {v: k for k, v in js8frames.HUFFMAN.items()}
    frames, bits = [], ""
    for ch in text:
        if len(bits) + len(codes[ch]) > 69:
            frames.append(bits)
            bits = ""
        bits += codes[ch]
    return [_payload(("10" + b + "0").ljust(72, "1")) for b in [*frames, bits]]


def message(*payloads: str) -> list[tuple[str, int]]:
    """Frames of one message with their first/last flags."""
    return [(p, (i == 0) | (i == len(payloads) - 1) << 1) for i, p in enumerate(payloads)]
