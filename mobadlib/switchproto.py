"""Nintendo Switch Pro Controller protocol: report parsing/building, calibration, HD rumble, SPI flash."""
import math
import struct

# (byte offset in a 0x30/0x21 report, bit mask)
BUTTON_BITS = {
    "Y": (3, 0x01), "X": (3, 0x02), "B": (3, 0x04), "A": (3, 0x08), "R": (3, 0x40), "ZR": (3, 0x80),
    "MINUS": (4, 0x01), "PLUS": (4, 0x02), "RS": (4, 0x04), "LS": (4, 0x08), "HOME": (4, 0x10),
    "CAPTURE": (4, 0x20),
    "DOWN": (5, 0x01), "UP": (5, 0x02), "RIGHT": (5, 0x04), "LEFT": (5, 0x08), "L": (5, 0x40),
    "ZL": (5, 0x80),
}
ALL_BUTTONS = ["A", "B", "X", "Y", "L", "R", "ZL", "ZR", "MINUS", "PLUS", "HOME", "CAPTURE",
               "LS", "RS", "UP", "DOWN", "LEFT", "RIGHT"]

NEUTRAL_RUMBLE = bytes([0x00, 0x01, 0x40, 0x40])
NEUTRAL_RUMBLE8 = NEUTRAL_RUMBLE * 2

# Synthetic stick calibration advertised by the virtual controller
VSTICK_CENTER = 2048
VSTICK_RANGE = 1600


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


# ---------------------------------------------------------------- sticks

def decode_stick(b):
    x = b[0] | ((b[1] & 0x0F) << 8)
    y = (b[1] >> 4) | (b[2] << 4)
    return x, y


def encode_stick(x, y):
    x = int(clamp(round(x), 0, 4095))
    y = int(clamp(round(y), 0, 4095))
    return bytes([x & 0xFF, ((x >> 8) & 0x0F) | ((y & 0x0F) << 4), (y >> 4) & 0xFF])


def _unpack_cal9(d):
    return [
        ((d[1] << 8) & 0xF00) | d[0], (d[2] << 4) | (d[1] >> 4),
        ((d[4] << 8) & 0xF00) | d[3], (d[5] << 4) | (d[4] >> 4),
        ((d[7] << 8) & 0xF00) | d[6], (d[8] << 4) | (d[7] >> 4),
    ]


def _pack_cal9(v):
    out = bytearray()
    for a, b in ((v[0], v[1]), (v[2], v[3]), (v[4], v[5])):
        out += encode_stick(a, b)
    return bytes(out)


class StickCal:
    """Center + extents (as offsets from center) in raw 12-bit units."""

    def __init__(self, xc=2048, yc=2048, xmin=1400, xmax=1400, ymin=1400, ymax=1400):
        self.xc, self.yc, self.xmin, self.xmax, self.ymin, self.ymax = xc, yc, xmin, xmax, ymin, ymax

    def valid(self):
        return (0 < self.xc < 4095 and 0 < self.yc < 4095 and
                all(200 < v < 2600 for v in (self.xmin, self.xmax, self.ymin, self.ymax)))

    def normalize(self, x, y):
        dx = x - self.xc
        dy = y - self.yc
        fx = dx / max(1, self.xmax if dx > 0 else self.xmin)
        fy = dy / max(1, self.ymax if dy > 0 else self.ymin)
        return clamp(fx, -1.0, 1.0), clamp(fy, -1.0, 1.0)

    def to_dict(self):
        return dict(xc=self.xc, yc=self.yc, xmin=self.xmin, xmax=self.xmax, ymin=self.ymin, ymax=self.ymax)

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: int(d[k]) for k in ("xc", "yc", "xmin", "xmax", "ymin", "ymax")})

    def __repr__(self):
        return "StickCal(%s)" % self.to_dict()


def parse_left_cal(d9):
    v = _unpack_cal9(d9)
    return StickCal(xc=v[2], yc=v[3], xmax=v[0], ymax=v[1], xmin=v[4], ymin=v[5])


def parse_right_cal(d9):
    v = _unpack_cal9(d9)
    return StickCal(xc=v[0], yc=v[1], xmin=v[2], ymin=v[3], xmax=v[4], ymax=v[5])


def pack_left_cal(c):
    return _pack_cal9([c.xmax, c.ymax, c.xc, c.yc, c.xmin, c.ymin])


def pack_right_cal(c):
    return _pack_cal9([c.xc, c.yc, c.xmin, c.ymin, c.xmax, c.ymax])


def parse_factory_stick_cal(d18):
    """SPI 0x603D, 18 bytes -> (left, right) or Nones if blank/invalid."""
    if len(d18) < 18:
        return None, None
    left = None if d18[0:9] == b"\xff" * 9 else parse_left_cal(d18[0:9])
    right = None if d18[9:18] == b"\xff" * 9 else parse_right_cal(d18[9:18])
    return (left if left and left.valid() else None), (right if right and right.valid() else None)


def parse_user_stick_cal(d22):
    """SPI 0x8010, 22 bytes: B2 A1 + left9, B2 A1 + right9."""
    left = right = None
    if len(d22) >= 22:
        if d22[0:2] == b"\xb2\xa1":
            left = parse_left_cal(d22[2:11])
        if d22[11:13] == b"\xb2\xa1":
            right = parse_right_cal(d22[13:22])
    return (left if left and left.valid() else None), (right if right and right.valid() else None)


# ---------------------------------------------------------------- input reports

def parse_full_report(r):
    """Parse a 0x21/0x30/0x31 report. Returns dict or None."""
    if len(r) < 13:
        return None
    buttons = set()
    for name, (idx, mask) in BUTTON_BITS.items():
        if r[idx] & mask:
            buttons.add(name)
    lx, ly = decode_stick(r[6:9])
    rx, ry = decode_stick(r[9:12])
    out = {
        "id": r[0], "timer": r[1],
        "battery": (r[2] >> 5) * 2,  # 0,2,4,6,8
        "charging": bool(r[2] & 0x10),
        "buttons": buttons,
        "raw_l": (lx, ly), "raw_r": (rx, ry),
        "imu": None,
    }
    if r[0] in (0x30, 0x31) and len(r) >= 49:
        out["imu"] = bytes(r[13:49])
    return out


# Simple-HID mode (0x3F). Byte 1/2 bit layouts and 16-bit sticks.
SIMPLE_BITS = {
    "B": (1, 0x01), "A": (1, 0x02), "Y": (1, 0x04), "X": (1, 0x08), "L": (1, 0x10), "R": (1, 0x20),
    "ZL": (1, 0x40), "ZR": (1, 0x80), "MINUS": (2, 0x01), "PLUS": (2, 0x02), "LS": (2, 0x04),
    "RS": (2, 0x08), "HOME": (2, 0x10), "CAPTURE": (2, 0x20),
}
HAT = {0: ("UP",), 1: ("UP", "RIGHT"), 2: ("RIGHT",), 3: ("DOWN", "RIGHT"), 4: ("DOWN",),
       5: ("DOWN", "LEFT"), 6: ("LEFT",), 7: ("UP", "LEFT")}


def parse_simple_report(r):
    if len(r) < 12 or r[0] != 0x3F:
        return None
    buttons = set(n for n, (i, m) in SIMPLE_BITS.items() if r[i] & m)
    buttons.update(HAT.get(r[3], ()))
    lx, ly, rx, ry = struct.unpack_from("<HHHH", r, 4)
    # 16-bit, Y grows downward -> normalise to -1..1, up positive
    def n(v):
        return clamp((v - 32768) / 32767.0, -1.0, 1.0)
    return {"buttons": buttons, "sticks": (n(lx), -n(ly), n(rx), -n(ry))}


def build_report(report_id, timer, battery_byte, buttons, lstick3, rstick3):
    r = bytearray(64)
    r[0] = report_id
    r[1] = timer & 0xFF
    r[2] = battery_byte
    for name in buttons:
        bit = BUTTON_BITS.get(name)
        if bit:
            r[bit[0]] |= bit[1]
    r[6:9] = lstick3
    r[9:12] = rstick3
    r[12] = 0x0C  # vibrator input report
    return r


def battery_byte(level, charging):
    level = 8 if level is None else int(clamp(level, 0, 8))
    return ((level & 0x0E) << 4) | (0x10 if charging else 0)


# ---------------------------------------------------------------- HD rumble

def _enc_freq(f):
    return round(math.log2(f / 10.0) * 32.0)


def encode_amp(a):
    if a <= 0:
        return 0
    a = min(a, 1.0)
    if a > 0.23:
        e = math.log2(a * 8.7) * 32
    elif a > 0.12:
        e = math.log2(a * 17) * 16
    else:
        e = a / 0.12 * 16
    return int(clamp(round(e), 0, 100))


def decode_amp(e):
    if e <= 0:
        return 0.0
    if e > 32:
        return clamp(2 ** (e / 32.0) / 8.7, 0.0, 1.0)
    if e > 16:
        return clamp(2 ** (e / 16.0) / 17.0, 0.0, 1.0)
    return e / 16.0 * 0.12


def encode_rumble(low_amp, high_amp, low_freq=160.0, high_freq=320.0):
    """One side (4 bytes) of an HD rumble packet."""
    eh, el = encode_amp(high_amp), encode_amp(low_amp)
    if eh == 0 and el == 0:
        return NEUTRAL_RUMBLE
    hf = (_enc_freq(high_freq) - 0x60) * 4
    lf = _enc_freq(low_freq) - 0x40
    lf_amp = el // 2 + 64
    return bytes([hf & 0xFF, (eh * 2 + ((hf >> 8) & 0xFF)) & 0xFF,
                  (lf + (0x80 if el & 1 else 0)) & 0xFF, lf_amp & 0xFF])


def decode_rumble(side4):
    """Approximate (low_amp, high_amp) 0..1 from one 4-byte side."""
    eh = side4[1] >> 1
    el = (side4[3] - 64) * 2 + (side4[2] >> 7)
    return decode_amp(max(el, 0)), decode_amp(eh)


def scale_rumble(side4, k):
    if k >= 0.999:
        return bytes(side4)
    lo, hi = decode_rumble(side4)
    return encode_rumble(lo * k, hi * k)


# ---------------------------------------------------------------- SPI flash

DEFAULT_IMU_CAL = bytes.fromhex("000000000000" "004000400040" "000000000000" "3b343b343b34")
DEFAULT_COLORS = bytes.fromhex("2d2d2d" "e6e6e6" "2d2d2d" "2d2d2d")
STICK_PARAMS = bytes.fromhex("0f30619630f3d41454411554c7799c333663")


class FlashImage:
    SIZE = 0x80000

    def __init__(self):
        self.mem = bytearray(b"\xff" * self.SIZE)

    def read(self, addr, n):
        if addr < 0 or addr + n > self.SIZE:
            return b"\xff" * n
        return bytes(self.mem[addr:addr + n])

    def write(self, addr, data):
        if 0 <= addr and addr + len(data) <= self.SIZE:
            self.mem[addr:addr + len(data)] = data

    def erase(self, addr, n):
        self.write(addr, b"\xff" * n)

    @classmethod
    def virtual_pro(cls, imu_cal=None, colors=None):
        f = cls()
        f.write(0x6012, b"\x03")            # device type: Pro Controller
        f.write(0x601B, b"\x01")            # colour info present
        f.write(0x6020, imu_cal if imu_cal and len(imu_cal) == 24 else DEFAULT_IMU_CAL)
        c = StickCal(VSTICK_CENTER, VSTICK_CENTER, VSTICK_RANGE, VSTICK_RANGE, VSTICK_RANGE, VSTICK_RANGE)
        f.write(0x603D, pack_left_cal(c) + pack_right_cal(c))
        f.write(0x6050, colors if colors and len(colors) == 12 else DEFAULT_COLORS)
        f.write(0x6080, bytes.fromhex("50fd0000c60f"))
        f.write(0x6086, STICK_PARAMS)
        f.write(0x6098, STICK_PARAMS)
        return f


def usb_cmd(cmd):
    return bytes([0x80, cmd])


def subcmd_packet(counter, sc, args=b"", rumble=NEUTRAL_RUMBLE8):
    return bytes([0x01, counter & 0x0F]) + bytes(rumble) + bytes([sc]) + bytes(args)


def rumble_packet(counter, rumble8):
    return bytes([0x10, counter & 0x0F]) + bytes(rumble8)
