"""Configuration file handling (/etc/mobad/config.json)."""
import copy
import json
import os
import random
import tempfile
import threading
import time

DEFAULT_PATH = "/etc/mobad/config.json"

DEFAULTS = {
    "output": "switchpro",          # "switchpro" (gyro, HD rumble, Steam sees a real Pro Controller) | "xbox"
    "persist": "adapter",           # when the virtual pad exists: "always" | "adapter" | "controller"
    "idle_timeout": 60,             # seconds without input before removal, for persist=controller
    "rumble": True,
    "rumble_strength": 1.0,
    "gyro": True,
    "gyro_scale": 1.0,              # multiplies gyro rates sent to games (0..3)
    "gyro_deadzone": 0,             # raw gyro units; smaller rates are sent as 0 (kills drift/jitter)
    "player_led": 1,
    "capture_as": "",               # xbox mode: also press this Switch button when Capture is pressed
    "remap": {},                    # {"A": "B", ...}; "" disables a button
    "turbo": [],
    "turbo_hz": 15,
    "toggle": [],                   # physical buttons that latch on/off with each press
    "shift": {"button": "", "map": {}, "tap_passes": True},  # hold-to-shift layer
    "macros": {},                   # {"name": {"mode": "once|hold|toggle", "steps": [{"buttons": [...], "ms": 50}]}}
    "sticks": {
        "left": {"deadzone": 0.06, "outer": 0.97, "curve": 1.0, "invert_x": False, "invert_y": False},
        "right": {"deadzone": 0.06, "outer": 0.97, "curve": 1.0, "invert_x": False, "invert_y": False},
    },
    "calibration": {"left": None, "right": None},
    "devices": [
        {"name": "Mobapad D1 - Switch Pro mode", "vid": "057e", "pid": "2009", "kind": "switch",
         "enabled": True, "learned_port_only": False},
        {"name": "Mobapad D1 - XInput mode", "vid": "045e", "pid": "028e", "kind": "xinput",
         "enabled": True, "learned_port_only": True},
    ],
    "xinput_recovery_resets": 2,    # try USB resets to coax the D1 back into Switch mode
    "reset_on_stall": True,
    "release_from_inputplumber": True,  # stop InputPlumber re-exposing the virtual pad as an Xbox pad
    "learned_ports": [],
    "web_port": 8765,
    "virtual_mac": None,
    "profiles": {},                 # {"name": {<PROFILE_KEYS subset>}}
    "active_profile": "Default",
    "profile_hotkey": True,         # Capture + D-pad left/right cycles profiles from the controller
    "debug_raw": False,             # log raw XInput reports (for working out unknown buttons)
}

# Settings that belong to a profile (everything else is device/driver setup and stays global)
PROFILE_KEYS = ("remap", "turbo", "turbo_hz", "toggle", "shift", "sticks", "gyro", "gyro_scale", "gyro_deadzone",
                "rumble", "rumble_strength", "capture_as")


# Values replaced as a whole rather than merged key by key (so an entry can be removed)
_NO_MERGE = ("remap", "calibration", "profiles", "macros", "map")

LIMITS = {"macros": 100, "profiles": 50, "devices": 32, "learned_ports": 32}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict) and k not in _NO_MERGE:
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _num(v, lo, hi, integer=False):
    """True if v is a real number (not bool/NaN/str) in lo..hi."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return False
    if integer and int(v) != v:
        return False
    return lo <= v <= hi


def _buttons(v):
    from .switchproto import ALL_BUTTONS
    return isinstance(v, list) and all(isinstance(b, str) and b in ALL_BUTTONS for b in v)


def _check_sticks(v):
    if not isinstance(v, dict):
        return ["sticks must be an object"]
    errs = []
    for side in ("left", "right"):
        s = v.get(side)
        if not isinstance(s, dict):
            errs.append(f"sticks.{side} must be an object")
            continue
        if not _num(s.get("deadzone"), 0, 0.59):
            errs.append(f"{side} deadzone must be 0..0.59")
        if not _num(s.get("outer"), 0.5, 1.0):
            errs.append(f"{side} outer edge must be 0.5..1")
        if not _num(s.get("curve"), 0.3, 3.0):
            errs.append(f"{side} curve must be 0.3..3")
        if not isinstance(s.get("invert_x", False), bool) or not isinstance(s.get("invert_y", False), bool):
            errs.append(f"{side} invert settings must be true or false")
    return errs


def _check_calibration(v):
    if not isinstance(v, dict):
        return ["calibration must be an object"]
    errs = []
    for side in ("left", "right"):
        c = v.get(side)
        if c is None:
            continue
        if not isinstance(c, dict):
            errs.append(f"calibration.{side} must be an object or null")
            continue
        if not all(_num(c.get(k), 1, 4094, True) for k in ("xc", "yc")):
            errs.append(f"calibration.{side}: centre must be 1..4094")
        if not all(_num(c.get(k), 50, 4095, True) for k in ("xmin", "xmax", "ymin", "ymax")):
            errs.append(f"calibration.{side}: ranges must be 50..4095")
    return errs


def _check_macros(v):
    from .switchproto import ALL_BUTTONS
    if not isinstance(v, dict):
        return ["macros must be an object"]
    errs = []
    if len(v) > LIMITS["macros"]:
        errs.append(f"at most {LIMITS['macros']} macros")
    for name, m in v.items():
        if not str(name).strip() or len(name) > 60:
            errs.append("macro names must be 1-60 characters")
        if not isinstance(m, dict):
            errs.append(f"macro {name} must be an object")
            continue
        if m.get("mode", "once") not in ("once", "hold", "toggle"):
            errs.append(f"macro {name}: mode must be once, hold or toggle")
        steps = m.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 200:
            errs.append(f"macro {name}: needs 1-200 steps")
            continue
        for st in steps:
            if not isinstance(st, dict) or not _num(st.get("ms"), 1, 10000, True):
                errs.append(f"macro {name}: step times must be 1-10000 ms")
                break
            if not _buttons(st.get("buttons", [])):
                bad = [b for b in st.get("buttons") or [] if b not in ALL_BUTTONS] if isinstance(
                    st.get("buttons"), list) else [st.get("buttons")]
                errs.append(f"macro {name}: unknown button {bad[0] if bad else '?'}")
                break
    return errs


def _check_targets(what, table, macros):
    from .switchproto import ALL_BUTTONS
    if not isinstance(table, dict):
        return [f"{what} must be an object"]
    errs = []
    for b, t in table.items():
        if b not in ALL_BUTTONS:
            errs.append(f"{what}: unknown button {b}")
        elif not isinstance(t, str):
            errs.append(f"{what}: {b} must send a button name")
        elif t and t not in ALL_BUTTONS and not (t.startswith("macro:") and t[6:] in macros):
            errs.append(f"{what}: {b} sends unknown target {t}")
    return errs


def _check_shift(v, macros):
    from .switchproto import ALL_BUTTONS
    if not isinstance(v, dict):
        return ["shift must be an object"]
    errs = []
    if v.get("button", "") not in ("",) + tuple(ALL_BUTTONS):
        errs.append("shift button must be a controller button")
    if not isinstance(v.get("tap_passes", True), bool):
        errs.append("shift tap_passes must be true or false")
    return errs + _check_targets("shift layer", v.get("map", {}), macros)


def _check_devices(v):
    if not isinstance(v, list):
        return ["devices must be a list"]
    errs = []
    if len(v) > LIMITS["devices"]:
        errs.append(f"at most {LIMITS['devices']} device rules")
    for d in v:
        if not isinstance(d, dict):
            errs.append("each device rule must be an object")
            continue
        try:
            if not (0 <= int(d["vid"], 16) <= 0xFFFF and 0 <= int(d["pid"], 16) <= 0xFFFF):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            errs.append(f"bad device ids in {d.get('name', d)}")
        if d.get("kind") not in ("switch", "xinput", "auto"):
            errs.append(f"device kind must be switch/xinput/auto in {d.get('name', d)}")
        for k in ("name", "port"):
            if not isinstance(d.get(k, ""), str):
                errs.append(f"device {k} must be text")
    return errs


def _check_key(k, v, cfg):
    """Errors for one top-level setting (cfg is the whole config, for cross-references)."""
    macros = cfg.get("macros") if isinstance(cfg.get("macros"), dict) else {}
    checks = {
        "output": lambda: v in ("switchpro", "xbox") or "output must be switchpro or xbox",
        "persist": lambda: v in ("always", "adapter", "controller") or "persist must be always, adapter or controller",
        "idle_timeout": lambda: _num(v, 5, 86400) or "idle_timeout must be 5..86400 seconds",
        "rumble": lambda: isinstance(v, bool) or "rumble must be true or false",
        "rumble_strength": lambda: _num(v, 0, 1) or "rumble_strength must be 0..1",
        "gyro": lambda: isinstance(v, bool) or "gyro must be true or false",
        "gyro_scale": lambda: _num(v, 0, 3) or "gyro_scale must be 0..3",
        "gyro_deadzone": lambda: _num(v, 0, 500, True) or "gyro_deadzone must be 0..500",
        "player_led": lambda: _num(v, 0, 255, True) or "player_led must be 0..255",
        "capture_as": lambda: v == "" or _buttons([v]) or "capture_as must be a button or empty",
        "remap": lambda: _check_targets("remap", v, macros),
        "turbo": lambda: _buttons(v) or "turbo must be a list of buttons",
        "turbo_hz": lambda: _num(v, 1, 30) or "turbo_hz must be 1..30",
        "toggle": lambda: _buttons(v) or "toggle must be a list of buttons",
        "shift": lambda: _check_shift(v, macros),
        "macros": lambda: _check_macros(v),
        "sticks": lambda: _check_sticks(v),
        "calibration": lambda: _check_calibration(v),
        "devices": lambda: _check_devices(v),
        "xinput_recovery_resets": lambda: _num(v, 0, 10, True) or "xinput_recovery_resets must be 0..10",
        "reset_on_stall": lambda: isinstance(v, bool) or "reset_on_stall must be true or false",
        "release_from_inputplumber": lambda: isinstance(v, bool) or "release_from_inputplumber must be true or false",
        "learned_ports": lambda: (isinstance(v, list) and len(v) <= LIMITS["learned_ports"]
                                  and all(isinstance(x, str) for x in v)) or "learned_ports must be a list of ports",
        "web_port": lambda: _num(v, 1024, 65535, True) or "web_port must be 1024..65535",
        "virtual_mac": lambda: v is None or (isinstance(v, str) and len(v) == 17) or "virtual_mac must be AA:BB:..",
        "profiles": lambda: _check_profiles(v, cfg),
        "active_profile": lambda: (isinstance(v, str) and 0 < len(v.strip()) <= 60) or "profile names must be 1-60 characters",
        "profile_hotkey": lambda: isinstance(v, bool) or "profile_hotkey must be true or false",
        "debug_raw": lambda: isinstance(v, bool) or "debug_raw must be true or false",
    }
    if k not in checks:
        return [f"unknown setting {k}"]
    try:
        r = checks[k]()
    except Exception as e:  # noqa: BLE001 - a validator must report, never crash
        return [f"{k}: {e}"]
    return [] if r is True else [r] if isinstance(r, str) else list(r)


def _check_profiles(v, cfg):
    if not isinstance(v, dict):
        return ["profiles must be an object"]
    if len(v) > LIMITS["profiles"]:
        return [f"at most {LIMITS['profiles']} profiles"]
    errs = []
    for name, p in v.items():
        if name == cfg.get("active_profile"):
            continue  # the active profile's copy is rebuilt from the top-level settings on every save
        if not str(name).strip() or len(name) > 60:
            errs.append("profile names must be 1-60 characters")
        if not isinstance(p, dict):
            errs.append(f"profile {name} must be an object")
            continue
        for k, pv in p.items():
            if k not in PROFILE_KEYS:
                errs.append(f"profile {name}: unknown setting {k}")
            else:
                errs += [f"profile {name}: {e}" for e in _check_key(k, pv, cfg)]
    return errs


def validate(cfg):
    """List of problems with a whole config (empty if it is fine). Never raises."""
    if not isinstance(cfg, dict):
        return ["settings must be an object"]
    errs = []
    for k, v in cfg.items():
        errs += _check_key(k, v, cfg)
    return errs


def repair(data, log=print):
    """Reset each invalid setting to its default (used on load, so one bad value can't stop the service)."""
    for k in list(data):
        if k not in DEFAULTS:
            log(f"Config: dropping unknown setting {k}")
            data.pop(k)
        elif _check_key(k, data[k], data):
            log(f"Config: {'; '.join(_check_key(k, data[k], data))} - using the default")
            data[k] = copy.deepcopy(DEFAULTS[k])
    return data


class Config:
    def __init__(self, path=DEFAULT_PATH, log=print):
        self.path = path
        self.log = log
        self.lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self):
        try:
            with open(self.path) as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            raw = {}
        except (ValueError, OSError) as e:  # corrupt or unreadable: keep a copy, start from defaults
            bad = f"{self.path}.bad-{time.strftime('%Y%m%d-%H%M%S')}"
            try:
                os.replace(self.path, bad)
                self.log(f"Config file was unreadable ({e}); moved it to {bad} and started from defaults")
            except OSError:
                self.log(f"Config file was unreadable ({e}); using defaults")
            raw = {}
        self.data = repair(_merge(DEFAULTS, raw), self.log)
        if not self.data.get("virtual_mac"):
            self.data["virtual_mac"] = "98:B6:E9:%02X:%02X:%02X" % tuple(random.randrange(256) for _ in range(3))
            self.save()
        return self.data

    def prepare(self, new):
        """The config `new` would produce (merged over the current one), validated. Raises ValueError."""
        if not isinstance(new, dict):
            raise ValueError("settings must be an object")
        with self.lock:
            # Merge over the current settings, not the defaults: a partial update (e.g. {"debug_raw": false})
            # must not reset keys it omits, such as learned_ports (losing it stops XInput-mode pickup).
            merged = _merge(_merge(DEFAULTS, self.data), new)
            merged["virtual_mac"] = self.data.get("virtual_mac") or merged.get("virtual_mac")
        errs = validate(merged)
        if errs:
            raise ValueError("; ".join(errs))
        return merged

    def commit(self, merged):
        with self.lock:
            self.data = merged
            self.save()

    def replace(self, new):
        self.commit(self.prepare(new))

    def save(self):
        with self.lock:
            d = os.path.dirname(self.path) or "."
            try:
                os.makedirs(d, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=d, prefix=".config-", suffix=".tmp")
                try:
                    with os.fdopen(fd, "w") as f:
                        json.dump(self.data, f, indent=2)
                    os.chmod(tmp, 0o644)
                    os.replace(tmp, self.path)
                except BaseException:
                    os.unlink(tmp)
                    raise
            except OSError as e:
                self.log(f"Could not save settings: {e}")

    def __getitem__(self, k):
        return self.data[k]

    def get(self, k, default=None):
        return self.data.get(k, default)
