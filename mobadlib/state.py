"""Controller state model and the user-configurable processing pipeline (remap, deadzones, calibration)."""
import math
import time
from dataclasses import dataclass, field, replace

from .switchproto import ALL_BUTTONS, StickCal, clamp

MAX_MACRO_STEPS = 200


@dataclass
class PadState:
    buttons: frozenset = frozenset()
    lx: float = 0.0  # -1..1, right positive
    ly: float = 0.0  # -1..1, up positive
    rx: float = 0.0
    ry: float = 0.0
    raw_l: tuple = None  # raw 12-bit stick values, when the backend has them
    raw_r: tuple = None
    imu: bytes = None    # 36 bytes: 3 frames of accel xyz + gyro xyz (int16 LE), Switch convention
    battery: int = None  # 0..8
    charging: bool = False
    ts: float = field(default_factory=time.monotonic)

    def to_dict(self):
        imu = None
        if self.imu:
            import struct
            imu = list(struct.unpack_from("<6h", self.imu, 0))
        return {
            "buttons": sorted(self.buttons),
            "sticks": [round(self.lx, 4), round(self.ly, 4), round(self.rx, 4), round(self.ry, 4)],
            "raw_l": self.raw_l, "raw_r": self.raw_r,
            "imu": imu, "battery": self.battery, "charging": self.charging,
        }


PRESETS = {
    "none": {},
    "xbox_positional": {"A": "B", "B": "A", "X": "Y", "Y": "X"},
}


def _radial(x, y, inner, outer, curve):
    mag = math.hypot(x, y)
    if mag <= inner or mag == 0:
        return 0.0, 0.0
    outer = max(outer, inner + 0.01)
    m = clamp((mag - inner) / (outer - inner), 0.0, 1.0)
    if curve != 1.0:
        m = m ** curve
    k = m / mag
    return clamp(x * k, -1.0, 1.0), clamp(y * k, -1.0, 1.0)


class Processor:
    def __init__(self, cfg):
        self.update(cfg)

    def update(self, cfg):
        self.remap = {k: v for k, v in (cfg.get("remap") or {}).items() if k in ALL_BUTTONS}
        self.sticks = cfg.get("sticks", {})
        self.gyro = bool(cfg.get("gyro", True))
        self.gyro_scale = float(cfg.get("gyro_scale", 1.0))
        self.gyro_dz = int(cfg.get("gyro_deadzone", 0))
        cal = cfg.get("calibration") or {}
        self.cal_l = StickCal.from_dict(cal["left"]) if cal.get("left") else None
        self.cal_r = StickCal.from_dict(cal["right"]) if cal.get("right") else None
        self.turbo = set(cfg.get("turbo") or [])
        self.turbo_hz = float(cfg.get("turbo_hz", 15))
        # toggle: physical buttons that latch (press = held down, press again = released)
        self.toggle = {b for b in (cfg.get("toggle") or []) if b in ALL_BUTTONS}
        # shift layer: while shift["button"] is held, other buttons use shift["map"]
        sh = cfg.get("shift") or {}
        old_shift = getattr(self, "shift_btn", "")
        self.shift_btn = sh.get("button") if sh.get("button") in ALL_BUTTONS else ""
        self.shift_map = {k: v for k, v in (sh.get("map") or {}).items() if k in ALL_BUTTONS}
        self.shift_tap = bool(sh.get("tap_passes", True))
        self.macros = cfg.get("macros") or {}
        # runtime state survives a settings save, minus anything that no longer applies
        self._latched = getattr(self, "_latched", set()) & self.toggle
        self._prev_phys = getattr(self, "_prev_phys", frozenset())
        self._running = {k: v for k, v in getattr(self, "_running", {}).items() if k in self.macros}
        self._macro_prev = getattr(self, "_macro_prev", set())
        same_shift = self.shift_btn == old_shift  # a new shift button starts fresh: no phantom tap
        self._shift_held = getattr(self, "_shift_held", False) and same_shift
        self._shift_used = getattr(self, "_shift_used", False) and same_shift
        self._tap_until = getattr(self, "_tap_until", 0.0) if same_shift else 0.0
        self._rec = getattr(self, "_rec", None)

    def _stick(self, side, x, y, raw, cal):
        if cal is not None and raw is not None:
            x, y = cal.normalize(*raw)
        s = self.sticks.get(side, {})
        if s.get("invert_x"):
            x = -x
        if s.get("invert_y"):
            y = -y
        return _radial(x, y, float(s.get("deadzone", 0.06)), float(s.get("outer", 0.97)),
                       float(s.get("curve", 1.0)))

    def _imu(self, imu):
        if not self.gyro or not imu:
            return None
        if len(imu) < 36:
            return imu
        if self.gyro_scale == 1.0 and not self.gyro_dz:
            return imu
        import struct
        v = list(struct.unpack("<18h", imu[:36]))
        for f in range(3):
            for i in range(3, 6):
                g = v[f * 6 + i]
                g = 0 if abs(g) <= self.gyro_dz else g
                v[f * 6 + i] = int(clamp(g * self.gyro_scale, -32767, 32767))
        return struct.pack("<18h", *v) + imu[36:]

    # ---------------------------------------------------------------- macro recording
    def record(self, action):
        """'start' arms the recorder (timing starts at the first press); 'stop' returns the steps."""
        if action == "start":
            self._rec = {"t": None, "last": frozenset(), "steps": []}
            return []
        rec, self._rec = self._rec, None
        if not rec:
            return []
        steps = rec["steps"]
        if rec["t"] is not None and rec["last"]:
            steps.append({"buttons": sorted(rec["last"]), "ms": max(16, round((time.monotonic() - rec["t"]) * 1000))})
        if steps and steps[-1]["buttons"]:
            steps.append({"buttons": [], "ms": 30})
        return steps[:MAX_MACRO_STEPS]

    def _record(self, phys, now):
        rec = self._rec
        if rec is None:
            return
        if rec["t"] is None:
            if phys:
                rec["t"], rec["last"] = now, phys
            return
        if phys != rec["last"] and len(rec["steps"]) < MAX_MACRO_STEPS:
            rec["steps"].append({"buttons": sorted(rec["last"]), "ms": max(1, round((now - rec["t"]) * 1000))})
            rec["t"], rec["last"] = now, phys

    def busy(self):
        """True while output changes over time without new input (macros, shift tap, held turbo)."""
        return (bool(self._running) or time.monotonic() < self._tap_until
                or bool(self.turbo & self._prev_phys))

    def status(self):
        return {"latched": sorted(self._latched), "macros_running": sorted(self._running),
                "shift": self._shift_held,
                "recording": None if self._rec is None else
                {"steps": len(self._rec["steps"]), "started": self._rec["t"] is not None}}

    def _macro_buttons(self, held, now):
        out = set()
        for name in held - self._macro_prev:  # newly pressed
            m = self.macros.get(name)
            if not m:
                continue
            if m.get("mode") == "toggle" and name in self._running:
                del self._running[name]
            else:
                self._running[name] = now
        self._macro_prev = held
        for name in list(self._running):
            m = self.macros.get(name) or {}
            mode = m.get("mode", "once")
            steps = m.get("steps") or []
            total = sum(max(1, int(s.get("ms", 50))) for s in steps) / 1000.0
            if (mode == "hold" and name not in held) or total <= 0:
                del self._running[name]
                continue
            el = now - self._running[name]
            if el >= total:
                if mode == "once":
                    del self._running[name]
                    continue
                el %= total  # hold / toggle loop
                self._running[name] = now - el
            acc = 0.0
            for s in steps:
                acc += max(1, int(s.get("ms", 50))) / 1000.0
                if el < acc:
                    out.update(b for b in (s.get("buttons") or []) if b in ALL_BUTTONS)
                    break
        return out

    def apply(self, st: PadState) -> PadState:
        now = time.monotonic()
        phys = frozenset(st.buttons)
        # toggle buttons latch on each fresh press
        for b in self.toggle & (phys - self._prev_phys):
            self._latched ^= {b}
        self._prev_phys = phys
        held = (set(phys) - self.toggle) | self._latched
        # turbo works on physical buttons (like toggle): a held turbo button is released every other phase
        if self.turbo and int(now * self.turbo_hz * 2) % 2:
            held -= self.turbo
        # shift layer
        shift_on = bool(self.shift_btn) and self.shift_btn in held
        if shift_on:
            held.discard(self.shift_btn)
            if not self._shift_held:
                self._shift_used = False
            self._shift_held = True
            if held:
                self._shift_used = True
        elif self._shift_held:
            self._shift_held = False
            if self.shift_tap and not self._shift_used:
                self._tap_until = now + 0.08  # a lone tap still sends the button's normal action
        if now < self._tap_until and not shift_on:
            held.add(self.shift_btn)
        btn, macro_held = set(), set()
        for b in held:
            target = self.shift_map[b] if shift_on and b in self.shift_map else self.remap.get(b, b)
            if not target:
                continue
            if target.startswith("macro:"):
                macro_held.add(target[6:])
            else:
                btn.add(target)
        self._record(frozenset(btn), now)  # record what games would see (after remap / shift), minus macros
        btn |= self._macro_buttons(macro_held, now)
        lx, ly = self._stick("left", st.lx, st.ly, st.raw_l, self.cal_l)
        rx, ry = self._stick("right", st.rx, st.ry, st.raw_r, self.cal_r)
        return replace(st, buttons=frozenset(btn), lx=lx, ly=ly, rx=rx, ry=ry,
                       imu=self._imu(st.imu))


class CalibrationWizard:
    """Collects raw stick samples: 'center' (hands off) then 'range' (rotate both sticks)."""

    def __init__(self):
        self.stage = "idle"
        self.samples = {"left": [], "right": []}
        self.ext = {}
        self.result = None

    def start(self):
        self.stage = "center"
        self.samples = {"left": [], "right": []}
        self.ext = {}
        self.result = None

    def feed(self, st: PadState):
        if self.stage == "idle" or st.raw_l is None or st.raw_r is None:
            return
        if self.stage == "center":
            self.samples["left"].append(st.raw_l)
            self.samples["right"].append(st.raw_r)
            self.samples["left"] = self.samples["left"][-200:]
            self.samples["right"] = self.samples["right"][-200:]
        elif self.stage == "range":
            for side, raw in (("left", st.raw_l), ("right", st.raw_r)):
                e = self.ext.setdefault(side, [raw[0], raw[0], raw[1], raw[1]])
                e[0], e[1] = min(e[0], raw[0]), max(e[1], raw[0])
                e[2], e[3] = min(e[2], raw[1]), max(e[3], raw[1])

    def next(self):
        if self.stage == "center":
            if not self.samples["left"]:
                raise ValueError("No raw stick data yet - is the controller connected in Switch mode?")
            self.centers = {}
            for side in ("left", "right"):
                s = self.samples[side]
                self.centers[side] = (sum(p[0] for p in s) / len(s), sum(p[1] for p in s) / len(s))
            self.stage = "range"
        elif self.stage == "range":
            out = {}
            for side in ("left", "right"):
                if side not in self.ext:
                    raise ValueError("No movement recorded on the %s stick" % side)
                xc, yc = self.centers[side]
                mnx, mxx, mny, mxy = self.ext[side]
                shrink = 0.96  # so full deflection is reliably reachable
                c = StickCal(int(xc), int(yc), int((xc - mnx) * shrink), int((mxx - xc) * shrink),
                             int((yc - mny) * shrink), int((mxy - yc) * shrink))
                if not c.valid():
                    raise ValueError("The %s stick range looks wrong (%s) - try again, rotating fully" % (side, c))
                out[side] = c.to_dict()
            self.result = out
            self.stage = "idle"
        return self.stage

    def cancel(self):
        self.stage = "idle"

    def status(self):
        return {"stage": self.stage,
                "samples": len(self.samples["left"]),
                "extents": self.ext}
