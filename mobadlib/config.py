"""Configuration file handling (/etc/mobad/config.json)."""
import copy
import json
import os
import random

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
}

# Settings that belong to a profile (everything else is device/driver setup and stays global)
PROFILE_KEYS = ("remap", "turbo", "turbo_hz", "toggle", "shift", "sticks", "gyro", "gyro_scale", "gyro_deadzone",
                "rumble", "rumble_strength", "capture_as")


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict) and k not in ("remap", "calibration", "profiles", "macros", "shift"):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def validate(cfg):
    errs = []
    if cfg.get("output") not in ("switchpro", "xbox"):
        errs.append("output must be switchpro or xbox")
    if cfg.get("persist") not in ("always", "adapter", "controller"):
        errs.append("persist must be always, adapter or controller")
    for side in ("left", "right"):
        s = cfg["sticks"][side]
        if not (0 <= float(s["deadzone"]) < 0.6):
            errs.append(f"{side} deadzone out of range")
        if not (0.5 <= float(s["outer"]) <= 1.0):
            errs.append(f"{side} outer edge out of range")
        if not (0.3 <= float(s["curve"]) <= 3.0):
            errs.append(f"{side} curve out of range")
    for d in cfg.get("devices", []):
        try:
            int(d["vid"], 16)
            int(d["pid"], 16)
        except (KeyError, ValueError):
            errs.append(f"bad device ids in {d}")
        if d.get("kind") not in ("switch", "xinput", "auto"):
            errs.append(f"device kind must be switch/xinput/auto in {d}")
    if not (0.0 <= float(cfg.get("gyro_scale", 1)) <= 3.0):
        errs.append("gyro_scale must be 0..3")
    if not (0 <= int(cfg.get("gyro_deadzone", 0)) <= 500):
        errs.append("gyro_deadzone must be 0..500")
    from .switchproto import ALL_BUTTONS
    macros = cfg.get("macros") or {}
    if not isinstance(macros, dict):
        errs.append("macros must be an object")
        macros = {}
    for name, m in macros.items():
        if not str(name).strip():
            errs.append("a macro has no name")
        if m.get("mode", "once") not in ("once", "hold", "toggle"):
            errs.append(f"macro {name}: mode must be once, hold or toggle")
        steps = m.get("steps") or []
        if not steps or len(steps) > 200:
            errs.append(f"macro {name}: needs 1-200 steps")
        for s in steps:
            if not (1 <= int(s.get("ms", 0)) <= 10000):
                errs.append(f"macro {name}: step times must be 1-10000 ms")
                break
            bad = [b for b in s.get("buttons", []) if b not in ALL_BUTTONS]
            if bad:
                errs.append(f"macro {name}: unknown button {bad[0]}")
                break
    for k, table in (("remap", cfg.get("remap") or {}), ("shift layer", (cfg.get("shift") or {}).get("map") or {})):
        for b, t in table.items():
            if t and t not in ALL_BUTTONS and not (t.startswith("macro:") and t[6:] in macros):
                errs.append(f"{k}: {b} sends unknown target {t}")
    sb = (cfg.get("shift") or {}).get("button", "")
    if sb and sb not in ALL_BUTTONS:
        errs.append("shift button must be a controller button")
    if not isinstance(cfg.get("profiles", {}), dict):
        errs.append("profiles must be an object")
    if not str(cfg.get("active_profile", "")).strip():
        errs.append("active_profile must have a name")
    if not (0.0 <= float(cfg.get("rumble_strength", 1)) <= 1.0):
        errs.append("rumble_strength must be 0..1")
    return errs


class Config:
    def __init__(self, path=DEFAULT_PATH):
        self.path = path
        self.data = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self):
        try:
            with open(self.path) as f:
                self.data = _merge(DEFAULTS, json.load(f))
        except FileNotFoundError:
            self.data = copy.deepcopy(DEFAULTS)
        if not self.data.get("virtual_mac"):
            self.data["virtual_mac"] = "98:B6:E9:%02X:%02X:%02X" % tuple(random.randrange(256) for _ in range(3))
            self.save()
        return self.data

    def replace(self, new):
        # Merge over the current settings, not the defaults: a partial update (e.g. {"debug_raw": false})
        # must not silently reset keys it omits, such as learned_ports (losing it stops XInput-mode pickup).
        merged = _merge(_merge(DEFAULTS, self.data), new)
        errs = validate(merged)
        if errs:
            raise ValueError("; ".join(errs))
        merged["virtual_mac"] = self.data.get("virtual_mac") or merged.get("virtual_mac")
        self.data = merged
        self.save()

    def save(self):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def __getitem__(self, k):
        return self.data[k]

    def get(self, k, default=None):
        return self.data.get(k, default)
