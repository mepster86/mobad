"""Real-device backends: the D1 in Switch Pro mode, the D1 in XInput mode, and a simulator."""
import errno
import math
import queue
import struct
import threading
import time

from . import switchproto as sp
from .state import PadState
from .usb import GONE_ERRNOS, UsbHandle, UsbInfo


class Backend(threading.Thread):
    kind = "base"
    has_gyro = False

    def __init__(self, on_state, log):
        super().__init__(daemon=True)
        self.on_state = on_state
        self.log = log
        self.stop_evt = threading.Event()
        self.status = "starting"
        self.alive = True
        self.last_input = 0.0
        self.report_count = 0
        self.rate = 0.0
        self._rate_t = time.monotonic()
        self._rate_n = 0
        self.info = None
        self.details = {}

    def _count(self):
        now = time.monotonic()
        self.last_input = now
        self.report_count += 1
        self._rate_n += 1
        if now - self._rate_t >= 1.0:
            self.rate = self._rate_n / (now - self._rate_t)
            self._rate_t, self._rate_n = now, 0

    def _deliver(self, st):
        """Hand a state to the service; a processing error is logged (once a second) instead of killing the reader."""
        try:
            self.on_state(st)
        except Exception as e:  # noqa: BLE001
            now = time.monotonic()
            if now - getattr(self, "_err_t", 0) > 1.0:
                self._err_t = now
                self.log(f"Error processing input: {e!r}")

    def controller_active(self, window=1.0):
        return time.monotonic() - self.last_input < window

    def stop(self):
        self.stop_evt.set()

    # rumble API: HD rumble (8 bytes) and/or simple (low, high) 0..1
    def rumble_hd(self, data8):
        lo1, hi1 = sp.decode_rumble(data8[0:4])
        lo2, hi2 = sp.decode_rumble(data8[4:8])
        self.rumble_simple(max(lo1, lo2), max(hi1, hi2))

    def rumble_simple(self, low, high):
        pass

    def set_player_leds(self, value):
        pass


# ======================================================================= Switch Pro over USB

class SwitchUsbBackend(Backend):
    """Speaks the Pro Controller USB protocol directly to the adapter."""
    kind = "switch"
    has_gyro = True

    def __init__(self, info: UsbInfo, on_state, log, cfg):
        super().__init__(on_state, log)
        self.info = info
        self.cfg = cfg
        self.h = None
        self.iface = None
        self.ep_in = self.ep_out = None
        self.in_size = 64
        self.counter = 0
        self.wlock = threading.Lock()
        self.cmd_lock = threading.Lock()
        self.replies = queue.Queue()
        self.cal_l = sp.StickCal()
        self.cal_r = sp.StickCal()
        self.imu_cal = None
        self.colors = None
        self.mac = None
        self.need_init = threading.Event()
        self.adapter_ok = 0.0  # last time the adapter answered a USB command
        self.init_ok = False
        self._last_rumble = sp.NEUTRAL_RUMBLE8
        self._rumble_q = queue.Queue(maxsize=1)
        self._led_value = None
        self._led_pending = False

    # ---- setup
    def open(self):
        iface = None
        for i in self.info.interfaces:
            if i.cls == 0x03 and i.ep(True):
                iface = i
                break
        if iface is None:
            iface = next((i for i in self.info.interfaces if i.ep(True)), None)
        if iface is None:
            raise RuntimeError("no interface with an interrupt IN endpoint")
        self.iface = iface
        self.ep_in = iface.ep(True)
        self.ep_out = iface.ep(False)
        self.in_size = max(self.ep_in.max_packet, 64)
        self.h = UsbHandle(self.info)
        self.h.claim(iface.number)
        self.log(f"Claimed {self.info.ids} ({self.info.product or 'unnamed'}) on port {self.info.sysname}, "
                 f"interface {iface.number}, IN 0x{self.ep_in.address:02x}"
                 + (f", OUT 0x{self.ep_out.address:02x}" if self.ep_out else ", OUT via control pipe"))

    def _write(self, data):
        pkt = bytes(data).ljust(64, b"\0")
        with self.wlock:
            if self.ep_out:
                self.h.write(self.ep_out.address, pkt, 100)
            else:
                self.h.hid_set_report(self.iface.number, pkt[0], pkt)

    # ---- reader
    def _reader(self):
        while not self.stop_evt.is_set():
            try:
                data = self.h.read(self.ep_in.address, self.in_size, 200)
            except OSError as e:
                if e.errno == errno.EPIPE:
                    try:
                        self.h.clear_halt(self.ep_in.address)
                    except OSError:
                        time.sleep(0.05)
                    continue
                if e.errno in GONE_ERRNOS or e.errno == errno.EPROTO:
                    self.log(f"Adapter went away ({e.strerror})")
                    self.alive = False
                    self.stop_evt.set()
                    return
                self.log(f"USB read error: {e}")
                time.sleep(0.05)
                continue
            if not data:
                continue
            try:
                self._on_report(data)
            except Exception as e:  # noqa: BLE001 - a bad report must not stop input
                self.log(f"Bad report from adapter: {e!r}")

    def _on_report(self, r):
        rid = r[0]
        if rid == 0x81:
            self.adapter_ok = time.monotonic()
            self.replies.put(("usb", r[1], bytes(r[2:])))
            return
        if rid in (0x30, 0x31, 0x21):
            p = sp.parse_full_report(r)
            if not p:
                return
            was_idle = not self.controller_active(1.5)
            self._count()
            if rid == 0x21 and len(r) >= 15:
                self.replies.put(("sub", r[14], bytes(r[15:]), r[13]))
            if was_idle:
                self.log("Controller input started")
                self.need_init.set()
            lx, ly = self.cal_l.normalize(*p["raw_l"])
            rx, ry = self.cal_r.normalize(*p["raw_r"])
            self._deliver(PadState(buttons=frozenset(p["buttons"]), lx=lx, ly=ly, rx=rx, ry=ry,
                                   raw_l=p["raw_l"], raw_r=p["raw_r"], imu=p["imu"],
                                   battery=p["battery"], charging=p["charging"]))
            return
        if rid == 0x3F:
            p = sp.parse_simple_report(r)
            if not p:
                return
            was_idle = not self.controller_active(1.5)
            self._count()
            if was_idle:
                self.log("Controller input started (simple HID mode, switching to full mode)")
                self.need_init.set()
            lx, ly, rx, ry = p["sticks"]
            self._deliver(PadState(buttons=frozenset(p["buttons"]), lx=lx, ly=ly, rx=rx, ry=ry))

    # ---- commands
    def _drain(self):
        try:
            while True:
                self.replies.get_nowait()
        except queue.Empty:
            pass

    def usb_command(self, cmd, wait=True, timeout=0.3):
        with self.cmd_lock:
            self._drain()
            try:
                self._write(sp.usb_cmd(cmd))
            except OSError as e:
                if e.errno in GONE_ERRNOS:
                    raise
                return None
            if not wait:
                return True
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    item = self.replies.get(timeout=max(0.0, end - time.monotonic()))
                except queue.Empty:
                    break
                if item[0] == "usb" and item[1] == cmd:
                    return item[2]
            return None

    def subcommand(self, sc, args=b"", timeout=0.25, retries=2):
        for _ in range(retries + 1):
            with self.cmd_lock:
                self._drain()
                self.counter = (self.counter + 1) & 0x0F
                try:
                    self._write(sp.subcmd_packet(self.counter, sc, args))
                except OSError as e:
                    if e.errno in GONE_ERRNOS:
                        raise
                    continue
                end = time.monotonic() + timeout
                while time.monotonic() < end:
                    try:
                        item = self.replies.get(timeout=max(0.0, end - time.monotonic()))
                    except queue.Empty:
                        break
                    if item[0] == "sub" and item[1] == sc:
                        return item[2]
            if self.stop_evt.is_set():
                break
        return None

    def spi_read(self, addr, n):
        data = self.subcommand(0x10, struct.pack("<IB", addr, n))
        if data and len(data) >= 5 + n and struct.unpack_from("<I", data, 0)[0] == addr:
            return data[5:5 + n]
        return None

    # ---- init sequences
    def usb_handshake(self):
        ok = False
        st = self.usb_command(0x01)
        if st is not None:
            ok = True
            if len(st) >= 8:
                self.mac = ":".join("%02X" % b for b in st[2:8])
        for cmd in (0x02, 0x03, 0x02):
            if self.usb_command(cmd) is not None:
                ok = True
        self.usb_command(0x04, wait=False)  # USB only, no BT timeout
        return ok

    def controller_init(self):
        self.status = "configuring controller"
        fac = self.spi_read(0x603D, 18)
        if fac:
            l, r = sp.parse_factory_stick_cal(fac)
            self.cal_l = l or self.cal_l
            self.cal_r = r or self.cal_r
        usr = self.spi_read(0x8010, 22)
        if usr:
            l, r = sp.parse_user_stick_cal(usr)
            self.cal_l = l or self.cal_l
            self.cal_r = r or self.cal_r
        self.imu_cal = self.spi_read(0x6020, 24) or self.imu_cal
        self.colors = self.spi_read(0x6050, 12) or self.colors
        info = self.subcommand(0x02)
        if info and len(info) >= 10:
            self.details["firmware"] = "%d.%02x" % (info[0], info[1])
            self.details["type"] = {1: "Joy-Con L", 2: "Joy-Con R", 3: "Pro Controller"}.get(info[2], hex(info[2]))
            self.mac = ":".join("%02X" % b for b in info[4:10])
        ok_mode = self.subcommand(0x03, b"\x30") is not None
        self.subcommand(0x40, b"\x01")
        self.subcommand(0x48, b"\x01")
        led = self._led_value if self._led_value is not None else int(self.cfg.get("player_led", 1))
        self.subcommand(0x30, bytes([led & 0xFF]))
        self.details.update({"cal_left": self.cal_l.to_dict(), "cal_right": self.cal_r.to_dict(),
                             "mac": self.mac, "spi_ok": bool(fac)})
        self.init_ok = ok_mode or bool(fac)
        self.log("Controller configured: " + ("full report mode, IMU + HD rumble on" if self.init_ok
                                             else "no subcommand replies (adapter may handle this itself)"))
        return self.init_ok

    # ---- rumble / leds
    def rumble_hd(self, data8):
        try:
            self._rumble_q.get_nowait()
        except queue.Empty:
            pass
        try:
            self._rumble_q.put_nowait(bytes(data8))
        except queue.Full:
            pass

    def rumble_simple(self, low, high):
        side = sp.encode_rumble(low, high)
        self.rumble_hd(side + side)

    def set_player_leds(self, value):
        if value != self._led_value:
            self._led_value = value
            self._led_pending = True

    def _rumbler(self):
        last_sent = 0.0
        while not self.stop_evt.is_set():
            try:
                data = self._rumble_q.get(timeout=0.5)
            except queue.Empty:
                # Re-send a non-neutral state periodically so long rumbles don't time out
                if self._last_rumble != sp.NEUTRAL_RUMBLE8 and time.monotonic() - last_sent > 0.1:
                    data = self._last_rumble
                else:
                    continue
            wait = 0.012 - (time.monotonic() - last_sent)
            if wait > 0:
                time.sleep(wait)
            self.counter = (self.counter + 1) & 0x0F
            try:
                self._write(sp.rumble_packet(self.counter, data))
            except OSError:
                pass
            self._last_rumble = data
            last_sent = time.monotonic()

    # ---- main
    def run(self):
        try:
            self.open()
        except Exception as e:
            self.log(f"Could not open adapter: {e}")
            self.alive = False
            self.status = "error"
            if self.h:
                self.h.close()
            return
        try:
            self._main()
        except Exception as e:  # noqa: BLE001 - USB errors end this backend cleanly; scan() starts a new one
            self.log(f"Adapter error: {e!r}")
        finally:
            self.alive = False
            self.stop_evt.set()
            try:
                self._write(sp.rumble_packet(0, sp.NEUTRAL_RUMBLE8))
            except OSError:
                pass
            self.h.close(reattach=True)
            self.log("Released adapter")

    def _main(self):
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._rumbler, daemon=True).start()
        self.status = "handshaking"
        if self.usb_handshake():
            self.adapter_ok = time.monotonic()
            self.log("Adapter answered the Switch Pro USB handshake")
        else:
            self.log("Adapter did not answer the USB handshake (continuing - some adapters skip it)")
        time.sleep(0.1)
        if self.controller_active(0.5):
            self.need_init.set()
        last_keepalive = time.monotonic()
        stall_since = None
        resets = 0
        while not self.stop_evt.wait(0.2):
            now = time.monotonic()
            if self.need_init.is_set():
                self.need_init.clear()
                self.controller_init()
            if self._led_pending and self.controller_active():
                self._led_pending = False
                self.subcommand(0x30, bytes([self._led_value & 0xFF]), retries=0)
            active = self.controller_active(1.5)
            self.status = "connected" if active else "waiting for controller"
            if active:
                stall_since = None
                continue
            # No input: keep the adapter in Switch/USB mode and poke it periodically.
            if now - last_keepalive > 3.0:
                last_keepalive = now
                if self.usb_handshake():
                    self.adapter_ok = now
                    if self.controller_active(0.5):
                        self.need_init.set()
            if stall_since is None:
                stall_since = now
            dead_adapter = now - max(self.adapter_ok, stall_since) > 12.0
            if (dead_adapter and self.cfg.get("reset_on_stall", True) and resets < 2
                    and self.report_count > 0):
                resets += 1
                self.log("Adapter stopped responding - resetting it on the USB bus")
                self.h.reset()
                stall_since = now


# ======================================================================= XInput fallback

XI_BUTTONS = [  # (byte, mask, switch-name) -- positional: Xbox A (bottom) = Switch B (bottom)
    (2, 0x01, "UP"), (2, 0x02, "DOWN"), (2, 0x04, "LEFT"), (2, 0x08, "RIGHT"),
    (2, 0x10, "PLUS"), (2, 0x20, "MINUS"), (2, 0x40, "LS"), (2, 0x80, "RS"),
    (3, 0x01, "L"), (3, 0x02, "R"), (3, 0x04, "HOME"),
    (3, 0x10, "B"), (3, 0x20, "A"), (3, 0x40, "Y"), (3, 0x80, "X"),
]


class XInputUsbBackend(Backend):
    """Used when the D1 comes up in Xbox 360 mode. No gyro is available this way."""
    kind = "xinput"

    def __init__(self, info: UsbInfo, on_state, log, cfg):
        super().__init__(on_state, log)
        self.info = info
        self.cfg = cfg
        self.h = None
        self.wlock = threading.Lock()

    def open(self):
        iface = next((i for i in self.info.interfaces if i.cls == 0xFF and i.subclass == 0x5D and i.ep(True)),
                     None) or next((i for i in self.info.interfaces if i.ep(True)), None)
        if iface is None:
            raise RuntimeError("no XInput interface")
        self.iface = iface
        self.ep_in = iface.ep(True)
        self.ep_out = iface.ep(False)
        self.h = UsbHandle(self.info)
        self.h.claim(iface.number)
        self.log(f"Claimed {self.info.ids} in XInput mode on port {self.info.sysname} (no gyro in this mode)")

    def _write(self, data):
        if not self.ep_out:
            return
        with self.wlock:
            try:
                self.h.write(self.ep_out.address, bytes(data), 100)
            except OSError:
                pass

    def rumble_hd(self, data8):
        # On the D1 + Pro2-HD the two XInput motors are the left and right grips (Jon's test,
        # 2026-12-11), so map HD rumble by side, not by frequency band.
        self.rumble_simple(max(sp.decode_rumble(data8[0:4])), max(sp.decode_rumble(data8[4:8])))

    def rumble_simple(self, low, high):
        self._write(bytes([0x00, 0x08, 0x00, int(sp.clamp(low, 0, 1) * 255),
                           int(sp.clamp(high, 0, 1) * 255), 0, 0, 0]))

    def run(self):
        try:
            self.open()
        except Exception as e:
            self.log(f"Could not open adapter (XInput): {e}")
            self.alive = False
            if self.h:
                self.h.close()
            return
        try:
            self._main()
        except Exception as e:  # noqa: BLE001
            self.log(f"Adapter error (XInput): {e!r}")
        finally:
            self.alive = False
            self.rumble_simple(0, 0)
            self.h.close(reattach=True)

    def _main(self):
        self._write(bytes([0x01, 0x03, 0x06]))  # player 1 LED
        self.status = "connected (XInput mode)"
        while not self.stop_evt.is_set():
            try:
                r = self.h.read(self.ep_in.address, max(self.ep_in.max_packet, 32), 200)
            except OSError as e:
                if e.errno in GONE_ERRNOS or e.errno == errno.EPROTO:
                    self.log("Adapter went away")
                    break
                time.sleep(0.05)
                continue
            if not r or len(r) < 14 or r[0] != 0x00:
                continue
            self._count()
            if self.cfg.get("debug_raw"):
                sig = bytes(r[2:4]) + bytes([r[4] > 30, r[5] > 30]) + bytes(r[14:])
                if sig != getattr(self, "_dbg_sig", None):
                    self._dbg_sig = sig
                    self.log("debug xinput raw %s" % bytes(r).hex(' '))
            btn = set(name for i, m, name in XI_BUTTONS if r[i] & m)
            if r[4] > 30:
                btn.add("ZL")
            if r[5] > 30:
                btn.add("ZR")
            lx, ly, rx, ry = struct.unpack_from("<hhhh", r, 6)
            self._deliver(PadState(buttons=frozenset(btn), lx=lx / 32767, ly=ly / 32767,
                                   rx=rx / 32767, ry=ry / 32767))
            self.status = "connected (XInput mode)" if self.controller_active() else "waiting for controller"


# ======================================================================= Simulator (UI testing)

class SimulatedBackend(Backend):
    kind = "simulated"
    has_gyro = True

    def __init__(self, on_state, log, cfg):
        super().__init__(on_state, log)
        self.details = {"type": "Simulated Pro Controller", "mac": "98:B6:E9:00:00:01"}

    def rumble_simple(self, low, high):
        if low or high:
            self.log(f"(sim) rumble low={low:.2f} high={high:.2f}")

    def run(self):
        self.status = "connected"
        t0 = time.monotonic()
        while not self.stop_evt.wait(1 / 120):
            t = time.monotonic() - t0
            self._count()
            seq = sp.ALL_BUTTONS
            btn = frozenset([seq[int(t * 2) % len(seq)]])
            a = t * 1.3
            raw_l = (int(2048 + 1500 * math.cos(a)), int(2048 + 1500 * math.sin(a)))
            raw_r = (int(2048 + 700 * math.sin(t)), 2048)
            imu = b"".join(struct.pack("<6h", 0, 0, 4096, int(800 * math.sin(t)), 0, 0) for _ in range(3))
            cal = sp.StickCal(2048, 2048, 1500, 1500, 1500, 1500)
            lx, ly = cal.normalize(*raw_l)
            rx, ry = cal.normalize(*raw_r)
            self._deliver(PadState(buttons=btn, lx=lx, ly=ly, rx=rx, ry=ry, raw_l=raw_l, raw_r=raw_r,
                                   imu=imu, battery=6, charging=False))
        self.alive = False
