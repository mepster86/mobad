"""Virtual Nintendo Switch Pro Controller via /dev/uhid.

It presents itself as a genuine Bluetooth Pro Controller (057e:2009), so the kernel's hid-nintendo
driver and Steam Input both treat it exactly like the real thing -- gyro, HD rumble, player LEDs.
Every subcommand they send is answered here, from a synthetic SPI flash image, so the virtual
controller never depends on the dongle's flaky handshake and survives dongle reconnects.
"""
import os
import select
import struct
import threading
import time

from . import switchproto as sp

UHID_DESTROY, UHID_START, UHID_STOP, UHID_OPEN, UHID_CLOSE, UHID_OUTPUT = 1, 2, 3, 4, 5, 6
UHID_GET_REPORT, UHID_GET_REPORT_REPLY, UHID_CREATE2, UHID_INPUT2 = 9, 10, 11, 12
UHID_SET_REPORT, UHID_SET_REPORT_REPLY = 13, 14
UHID_EVENT_SIZE = 4 + 128 + 64 + 64 + 2 + 2 + 4 * 4 + 4096  # 4376
BUS_BLUETOOTH = 0x05
MIN_EMIT_GAP = 0.0085  # s; hid-nintendo accepts 8-17 ms between BT input reports


def _report_descriptor():
    rd = bytearray([0x06, 0x01, 0xFF, 0x09, 0x01, 0xA1, 0x01])
    usage = 1
    for rid in (0x21, 0x30, 0x31, 0x3F, 0x81):
        usage += 1
        rd += bytes([0x85, rid, 0x09, usage, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x3F, 0x81, 0x02])
    for rid in (0x01, 0x10, 0x11, 0x80, 0x82):
        usage += 1
        rd += bytes([0x85, rid, 0x09, usage, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x3F, 0x91, 0x02])
    rd += b"\xC0"
    return bytes(rd)


REPORT_DESCRIPTOR = _report_descriptor()


def _pad(b):
    return b + b"\0" * (UHID_EVENT_SIZE - len(b))


class VirtualPro:
    kind = "switchpro"

    def __init__(self, mac, log, on_rumble, on_leds=None, imu_cal=None, colors=None):
        self.log = log
        self.on_rumble = on_rumble
        self.on_leds = on_leds
        self.mac = bytes(int(x, 16) for x in mac.split(":"))
        self.flash = sp.FlashImage.virtual_pro(imu_cal, colors)
        self.fd = None
        self.wlock = threading.Lock()
        self.timer = 0
        self.imu_enabled = True
        self.player_leds = 0
        self.opened = False
        self.state = None
        self.last_emit = 0.0
        self.last_real = 0.0
        self.pending = False
        self.stop_evt = threading.Event()
        self.threads = []

    # ---- lifecycle
    def start(self):
        self.fd = os.open("/dev/uhid", os.O_RDWR | os.O_CLOEXEC)
        name = b"Pro Controller"
        uniq = ":".join("%02x" % b for b in self.mac).encode()
        ev = struct.pack("<I128s64s64sHHIIII", UHID_CREATE2, name, b"mobad-virtual", uniq,
                         len(REPORT_DESCRIPTOR), BUS_BLUETOOTH, 0x057E, 0x2009, 0x0001, 0) + REPORT_DESCRIPTOR
        os.write(self.fd, _pad(ev))
        for target in (self._events, self._ticker):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self.threads.append(t)
        self.log("Virtual Pro Controller created (uhid, %s)" % uniq.decode())

    def close(self):
        self.stop_evt.set()
        for t in self.threads:
            t.join(timeout=1.0)
        if self.fd is not None:
            try:
                os.write(self.fd, _pad(struct.pack("<I", UHID_DESTROY)))
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None
            self.log("Virtual Pro Controller removed")

    # ---- input path
    def update(self, st):
        """Called for every processed real report."""
        self.state = st
        self.last_real = time.monotonic()
        # hid-nintendo paces its subcommands on BT-like report spacing (8-17 ms); a faster
        # stream (the D1 in XInput mode reports at ~500 Hz) triggers "subcmd_rate" warnings
        # and delayed commands. Emit at most every MIN_EMIT_GAP; the ticker sends what's pending.
        if self.last_real - self.last_emit >= MIN_EMIT_GAP:
            self._emit()
        else:
            self.pending = True

    def _sticks(self, st):
        c, r = sp.VSTICK_CENTER, sp.VSTICK_RANGE
        return (sp.encode_stick(c + st.lx * r, c + st.ly * r), sp.encode_stick(c + st.rx * r, c + st.ry * r))

    def _base(self, report_id):
        st = self.state
        self.timer = (self.timer + 1) & 0xFF
        if st is None:
            neutral = sp.encode_stick(sp.VSTICK_CENTER, sp.VSTICK_CENTER)
            return sp.build_report(report_id, self.timer, sp.battery_byte(8, False), (), neutral, neutral)
        ls, rs = self._sticks(st)
        return sp.build_report(report_id, self.timer, sp.battery_byte(st.battery, st.charging),
                               st.buttons, ls, rs)

    def _send(self, report):
        if self.fd is None:
            return
        ev = struct.pack("<IH", UHID_INPUT2, len(report)) + bytes(report)
        with self.wlock:
            try:
                os.write(self.fd, _pad(ev))
            except OSError:
                pass

    def _emit(self, stale=False):
        r = self._base(0x30)
        st = self.state
        if st is not None and st.imu and self.imu_enabled:
            imu = bytearray(st.imu)
            if stale:  # don't integrate the same gyro sample twice
                for f in range(3):
                    imu[f * 12 + 6:f * 12 + 12] = b"\0" * 6
            r[13:49] = imu
        elif self.imu_enabled:
            # gravity only, so motion consumers don't see a zero-g controller
            r[13:49] = struct.pack("<6h", 0, 0, 4096, 0, 0, 0) * 3
        self.pending = False
        self._send(r)
        self.last_emit = time.monotonic()

    def _ticker(self):
        # Keeps a steady ~66 Hz stream (like real BT) whenever the real side is quiet;
        # hid-nintendo and Steam both need continuous reports to pace their commands.
        while not self.stop_evt.wait(0.002):
            gap = time.monotonic() - self.last_emit
            if self.pending and gap >= MIN_EMIT_GAP:
                self._emit()
            elif gap >= 0.015:
                self._emit(stale=True)

    # ---- output path (from hid-nintendo / Steam)
    def _events(self):
        while not self.stop_evt.is_set():
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if not r:
                continue
            try:
                buf = os.read(self.fd, UHID_EVENT_SIZE)
            except OSError:
                continue
            if len(buf) < 4:
                continue
            try:
                self._handle_event(buf)
            except Exception as e:  # noqa: BLE001 - one failed reply must not stop rumble/LEDs
                self.log(f"Virtual controller event error: {e!r}")

    def _handle_event(self, buf):
        typ = struct.unpack_from("<I", buf, 0)[0]
        if typ == UHID_OUTPUT:
            size = struct.unpack_from("<H", buf, 4 + 4096)[0]
            self._on_output(buf[4:4 + size])
        elif typ == UHID_SET_REPORT:
            rid, rnum, rtype, size = struct.unpack_from("<IBBH", buf, 4)
            self._on_output(buf[12:12 + size])
            with self.wlock:
                os.write(self.fd, _pad(struct.pack("<IIH", UHID_SET_REPORT_REPLY, rid, 0)))
        elif typ == UHID_GET_REPORT:
            rid = struct.unpack_from("<I", buf, 4)[0]
            with self.wlock:
                os.write(self.fd, _pad(struct.pack("<IIHH", UHID_GET_REPORT_REPLY, rid, 5, 0)))
        elif typ == UHID_OPEN:
            self.opened = True
        elif typ == UHID_CLOSE:
            self.opened = False

    def _on_output(self, data):
        if not data:
            return
        rid = data[0]
        if rid in (0x01, 0x10) and len(data) >= 10:
            rumble = bytes(data[2:10])
            try:
                self.on_rumble(rumble)
            except Exception:
                pass
        if rid == 0x01 and len(data) >= 11:
            self._subcommand(data[10], bytes(data[11:]))
        elif rid == 0x80 and len(data) >= 2:
            if data[1] in (0x01, 0x02, 0x03):
                r = bytearray(64)
                r[0], r[1] = 0x81, data[1]
                if data[1] == 0x01:
                    r[3] = 0x03
                    r[4:10] = self.mac[::-1]
                self._send(r)

    def _reply(self, sc, ack, data=b""):
        r = self._base(0x21)
        r[13] = ack
        r[14] = sc
        r[15:15 + len(data)] = data[:49]
        self._send(r)
        self.last_emit = time.monotonic()

    def _subcommand(self, sc, args):
        if sc == 0x02:  # device info
            data = bytes([0x04, 0x33, 0x03, 0x02]) + self.mac + bytes([0x01, 0x01])
            self._reply(sc, 0x82, data)
        elif sc == 0x10 and len(args) >= 5:  # SPI read
            addr, n = struct.unpack_from("<IB", args, 0)
            n = min(n, 0x1D)
            self._reply(sc, 0x90, struct.pack("<IB", addr, n) + self.flash.read(addr, n))
        elif sc == 0x11 and len(args) >= 5:  # SPI write (e.g. user stick calibration)
            addr, n = struct.unpack_from("<IB", args, 0)
            self.flash.write(addr, args[5:5 + n])
            self._reply(sc, 0x80, b"\x00")
        elif sc == 0x12 and len(args) >= 4:  # sector erase
            addr = struct.unpack_from("<I", args, 0)[0]
            self.flash.erase(addr & ~0xFFF, 0x1000)
            self._reply(sc, 0x80, b"\x00")
        elif sc == 0x03:
            self._reply(sc, 0x80)
        elif sc == 0x04:  # trigger buttons elapsed time
            self._reply(sc, 0x83, b"\0" * 14)
        elif sc == 0x21:  # MCU config
            self._reply(sc, 0xA0, bytes([0x01, 0x00, 0xFF, 0x00, 0x08, 0x00, 0x1B, 0x01]))
        elif sc == 0x30:
            self.player_leds = args[0] if args else 0
            self._reply(sc, 0x80)
            if self.on_leds:
                self.on_leds(self.player_leds)
        elif sc == 0x31:
            self._reply(sc, 0xB0, bytes([self.player_leds]))
        elif sc == 0x40:
            self.imu_enabled = bool(args[0]) if args else True
            self._reply(sc, 0x80)
        elif sc == 0x50:  # regulated voltage
            self._reply(sc, 0xD0, struct.pack("<H", 0x0618))
        else:
            self._reply(sc, 0x80)
