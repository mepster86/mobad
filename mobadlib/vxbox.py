"""Virtual Xbox 360 pad via /dev/uinput, laid out exactly like the kernel's xpad driver (with rumble).

Use this output mode for games/launchers that only understand XInput-style pads. Buttons are mapped
by position (Switch B -> Xbox A, Switch A -> Xbox B, ...). No gyro in this mode.
"""
import ctypes
import os
import select
import struct
import threading
import time

from .linux import IO, IOW, IOWR, ioctl

EV_SYN, EV_KEY, EV_ABS, EV_FF, EV_UINPUT = 0x00, 0x01, 0x03, 0x15, 0x0101
UI_FF_UPLOAD, UI_FF_ERASE = 1, 2
FF_RUMBLE, FF_GAIN = 0x50, 0x60
BTN_A, BTN_B, BTN_X, BTN_Y = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL, BTN_THUMBR = 0x136, 0x137, 0x13A, 0x13B, 0x13C, 0x13D, 0x13E
ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ, ABS_HAT0X, ABS_HAT0Y = 0, 1, 2, 3, 4, 5, 0x10, 0x11


class input_id(ctypes.Structure):
    _fields_ = [("bustype", ctypes.c_uint16), ("vendor", ctypes.c_uint16),
                ("product", ctypes.c_uint16), ("version", ctypes.c_uint16)]


class uinput_setup(ctypes.Structure):
    _fields_ = [("id", input_id), ("name", ctypes.c_char * 80), ("ff_effects_max", ctypes.c_uint32)]


class input_absinfo(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int32) for n in ("value", "minimum", "maximum", "fuzz", "flat", "resolution")]


class uinput_abs_setup(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("absinfo", input_absinfo)]


class ff_trigger(ctypes.Structure):
    _fields_ = [("button", ctypes.c_uint16), ("interval", ctypes.c_uint16)]


class ff_replay(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("delay", ctypes.c_uint16)]


class ff_envelope(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint16) for n in ("attack_length", "attack_level", "fade_length", "fade_level")]


class ff_periodic(ctypes.Structure):
    _fields_ = [("waveform", ctypes.c_uint16), ("period", ctypes.c_uint16), ("magnitude", ctypes.c_int16),
                ("offset", ctypes.c_int16), ("phase", ctypes.c_uint16), ("envelope", ff_envelope),
                ("custom_len", ctypes.c_uint32), ("custom_data", ctypes.c_void_p)]


class ff_rumble(ctypes.Structure):
    _fields_ = [("strong_magnitude", ctypes.c_uint16), ("weak_magnitude", ctypes.c_uint16)]


class ff_union(ctypes.Union):
    _fields_ = [("periodic", ff_periodic), ("rumble", ff_rumble)]


class ff_effect(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint16), ("id", ctypes.c_int16), ("direction", ctypes.c_uint16),
                ("trigger", ff_trigger), ("replay", ff_replay), ("u", ff_union)]


class uinput_ff_upload(ctypes.Structure):
    _fields_ = [("request_id", ctypes.c_uint32), ("retval", ctypes.c_int32),
                ("effect", ff_effect), ("old", ff_effect)]


class uinput_ff_erase(ctypes.Structure):
    _fields_ = [("request_id", ctypes.c_uint32), ("retval", ctypes.c_int32), ("effect_id", ctypes.c_uint32)]


UI_DEV_CREATE = IO("U", 1)
UI_DEV_DESTROY = IO("U", 2)
UI_DEV_SETUP = IOW("U", 3, ctypes.sizeof(uinput_setup))
UI_ABS_SETUP = IOW("U", 4, ctypes.sizeof(uinput_abs_setup))
UI_SET_EVBIT = IOW("U", 100, 4)
UI_SET_KEYBIT = IOW("U", 101, 4)
UI_SET_ABSBIT = IOW("U", 103, 4)
UI_SET_FFBIT = IOW("U", 107, 4)
UI_SET_PHYS = IOW("U", 108, ctypes.sizeof(ctypes.c_char_p))
UI_BEGIN_FF_UPLOAD = IOWR("U", 200, ctypes.sizeof(uinput_ff_upload))
UI_END_FF_UPLOAD = IOW("U", 201, ctypes.sizeof(uinput_ff_upload))
UI_BEGIN_FF_ERASE = IOWR("U", 202, ctypes.sizeof(uinput_ff_erase))
UI_END_FF_ERASE = IOW("U", 203, ctypes.sizeof(uinput_ff_erase))

EVENT_FMT = "llHHi"
EVENT_SIZE = struct.calcsize(EVENT_FMT)

# Switch button -> xpad key, by physical position
KEYMAP = {"B": BTN_A, "A": BTN_B, "Y": BTN_X, "X": BTN_Y, "L": BTN_TL, "R": BTN_TR,
          "MINUS": BTN_SELECT, "PLUS": BTN_START, "HOME": BTN_MODE, "LS": BTN_THUMBL, "RS": BTN_THUMBR}
KEYS = [BTN_A, BTN_B, BTN_X, BTN_Y, BTN_TL, BTN_TR, BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL, BTN_THUMBR]


class VirtualXbox:
    kind = "xbox"

    def __init__(self, log, on_rumble_simple, capture_as=None):
        self.log = log
        self.on_rumble_simple = on_rumble_simple
        self.capture_as = capture_as
        self.fd = None
        self.effects = {}
        self.playing = {}
        self.gain = 1.0
        self.last = {}
        self.stop_evt = threading.Event()
        self.thread = None

    def start(self):
        fd = os.open("/dev/uinput", os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        ioctl(fd, UI_SET_EVBIT, EV_KEY)
        for k in KEYS:
            ioctl(fd, UI_SET_KEYBIT, k)
        ioctl(fd, UI_SET_EVBIT, EV_ABS)
        ioctl(fd, UI_SET_EVBIT, EV_FF)
        ioctl(fd, UI_SET_FFBIT, FF_RUMBLE)
        ioctl(fd, UI_SET_FFBIT, FF_GAIN)
        for code, lo, hi, fuzz, flat in ((ABS_X, -32768, 32767, 16, 128), (ABS_Y, -32768, 32767, 16, 128),
                                         (ABS_RX, -32768, 32767, 16, 128), (ABS_RY, -32768, 32767, 16, 128),
                                         (ABS_Z, 0, 255, 0, 0), (ABS_RZ, 0, 255, 0, 0),
                                         (ABS_HAT0X, -1, 1, 0, 0), (ABS_HAT0Y, -1, 1, 0, 0)):
            ioctl(fd, UI_SET_ABSBIT, code)
            ioctl(fd, UI_ABS_SETUP, uinput_abs_setup(code, input_absinfo(0, lo, hi, fuzz, flat, 0)))
        setup = uinput_setup(input_id(0x03, 0x045E, 0x028E, 0x0110), b"Microsoft X-Box 360 pad", 16)
        ioctl(fd, UI_DEV_SETUP, setup)
        phys = ctypes.create_string_buffer(b"mobad-virtual")
        ioctl(fd, UI_SET_PHYS, phys)  # lets mobad recognise its own device (see inputplumber.py)
        ioctl(fd, UI_DEV_CREATE)
        self.fd = fd
        self.thread = threading.Thread(target=self._ff_loop, daemon=True)
        self.thread.start()
        self.log("Virtual Xbox 360 pad created (uinput)")

    def close(self):
        self.stop_evt.set()
        if self.thread:
            self.thread.join(timeout=1.0)
        if self.fd is not None:
            try:
                ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None
            self.log("Virtual Xbox pad removed")

    def _ev(self, buf, typ, code, value):
        buf += struct.pack(EVENT_FMT, 0, 0, typ, code, int(value))

    def update(self, st):
        if self.fd is None:
            return
        out = bytearray()
        vals = {}
        btn = set(st.buttons)
        if self.capture_as and "CAPTURE" in btn:
            btn.add(self.capture_as)
        for sw, key in KEYMAP.items():
            vals[(EV_KEY, key)] = 1 if sw in btn else 0
        vals[(EV_ABS, ABS_Z)] = 255 if "ZL" in btn else 0
        vals[(EV_ABS, ABS_RZ)] = 255 if "ZR" in btn else 0
        vals[(EV_ABS, ABS_HAT0X)] = (1 if "RIGHT" in btn else 0) - (1 if "LEFT" in btn else 0)
        vals[(EV_ABS, ABS_HAT0Y)] = (1 if "DOWN" in btn else 0) - (1 if "UP" in btn else 0)
        vals[(EV_ABS, ABS_X)] = int(st.lx * 32767)
        vals[(EV_ABS, ABS_Y)] = int(-st.ly * 32767)
        vals[(EV_ABS, ABS_RX)] = int(st.rx * 32767)
        vals[(EV_ABS, ABS_RY)] = int(-st.ry * 32767)
        for (typ, code), v in vals.items():
            if self.last.get((typ, code)) != v:
                self._ev(out, typ, code, v)
                self.last[(typ, code)] = v
        if out:
            self._ev(out, EV_SYN, 0, 0)
            try:
                os.write(self.fd, out)
            except OSError:
                pass

    def _apply_rumble(self):
        strong = weak = 0.0
        now = time.monotonic()
        for eid, until in list(self.playing.items()):
            if until and now > until:
                del self.playing[eid]
                continue
            e = self.effects.get(eid)
            if e:
                strong = max(strong, e[0] / 65535.0)
                weak = max(weak, e[1] / 65535.0)
        self.on_rumble_simple(strong * self.gain, weak * self.gain)

    def _ff_loop(self):
        active_before = False
        while not self.stop_evt.is_set():
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if r:
                try:
                    data = os.read(self.fd, EVENT_SIZE * 32)
                except BlockingIOError:
                    data = b""
                except OSError:
                    continue
                for off in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
                    _, _, typ, code, value = struct.unpack_from(EVENT_FMT, data, off)
                    try:
                        self._handle(typ, code, value)
                    except Exception as e:  # noqa: BLE001 - keep force feedback working after one error
                        self.log(f"Force feedback error: {e!r}")
            # expire timed effects
            if self.playing or active_before:
                self._apply_rumble()
                active_before = bool(self.playing)

    def _handle(self, typ, code, value):
        if typ == EV_UINPUT and code == UI_FF_UPLOAD:
            up = uinput_ff_upload()
            up.request_id = value
            ioctl(self.fd, UI_BEGIN_FF_UPLOAD, up)
            e = up.effect
            if e.type == FF_RUMBLE:
                self.effects[e.id] = (e.u.rumble.strong_magnitude, e.u.rumble.weak_magnitude, e.replay.length)
            up.retval = 0
            ioctl(self.fd, UI_END_FF_UPLOAD, up)
        elif typ == EV_UINPUT and code == UI_FF_ERASE:
            er = uinput_ff_erase()
            er.request_id = value
            ioctl(self.fd, UI_BEGIN_FF_ERASE, er)
            self.effects.pop(er.effect_id, None)
            self.playing.pop(er.effect_id, None)
            er.retval = 0
            ioctl(self.fd, UI_END_FF_ERASE, er)
        elif typ == EV_FF:
            if code == FF_GAIN:
                self.gain = value / 0xFFFF
            elif value:
                e = self.effects.get(code)
                length = e[2] if e else 0
                self.playing[code] = (time.monotonic() + length / 1000.0) if length else 0
                self._apply_rumble()
            else:
                self.playing.pop(code, None)
                self._apply_rumble()
