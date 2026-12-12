"""The mobad service: finds the D1, owns it, and keeps a stable virtual controller alive."""
import collections
import json
import os
import signal
import threading
import time

from . import usb
from .backends import SimulatedBackend, SwitchUsbBackend, XInputUsbBackend
from .config import DEFAULTS, PROFILE_KEYS, Config
from .linux import UeventMonitor
from .state import CalibrationWizard, PadState, Processor
from .switchproto import scale_rumble, NEUTRAL_RUMBLE8


class ProfileConflict(ValueError):
    """A settings save was made for a profile that is no longer the active one."""


class Manager:
    def __init__(self, config_path, simulate=False, no_virtual=False):
        self.logs = collections.deque(maxlen=300)
        self.cfg = Config(config_path, log=self.log)
        self.cfg_lock = self.cfg.lock  # held for every read-modify-write of the settings
        self.simulate = simulate
        self.no_virtual = no_virtual
        self.lock = threading.RLock()
        self.backend = None
        self.virtual = None
        self.virtual_since = 0.0
        self.backend_gone_at = None
        self.raw = PadState()
        self.out = PadState()
        self.processor = Processor(self.cfg)
        self.wizard = CalibrationWizard()
        self.wake = threading.Event()
        self.stop_evt = threading.Event()
        self.xinput_resets = collections.Counter()
        self.virtual_error = None
        self.leds_from_host = None
        self._hotkey_prev = frozenset()
        self._refused = set()
        self.proc_lock = threading.Lock()
        self._last_proc = 0.0

    # ------------------------------------------------------------------ logging
    def log(self, msg):
        line = time.strftime("%H:%M:%S ") + msg
        self.logs.append(line)
        print(line, flush=True)

    # ------------------------------------------------------------------ state flow
    def on_state(self, st):
        self.raw = st
        self._check_hotkey(st.buttons)
        if self.wizard.stage != "idle":
            self.wizard.feed(st)
        self._process(st)

    def _process(self, st):
        with self.proc_lock:
            out = self.processor.apply(st)
            self._last_proc = time.monotonic()
        self.out = out
        v = self.virtual
        if v is not None:
            v.update(out)

    def _macro_clock(self):
        # Macros and shift taps change output without new input; XInput mode only reports on change,
        # so re-run the last input through the pipeline at ~125 Hz while something is playing.
        while not self.stop_evt.wait(0.008):
            if self.processor.busy() and time.monotonic() - self._last_proc > 0.008:
                try:
                    self._process(self.raw)
                except Exception as e:
                    self.log(f"Macro clock error: {e!r}")

    def _inputplumber_guard(self):
        from . import inputplumber
        next_check = 0.0
        present = False
        while not self.stop_evt.wait(2.0):
            if not self.cfg.get("release_from_inputplumber", True) or self.virtual is None:
                continue
            now = time.monotonic()
            if now >= next_check:  # is InputPlumber on the bus at all? re-check now and then
                present = inputplumber.available()
                next_check = now + 30
            if not present:
                inputplumber.forget()
                continue
            try:
                inputplumber.release(self.log)
            except Exception as e:  # noqa: BLE001 - never let this take the service down
                self.log(f"InputPlumber check failed: {e}")
                next_check = now + 30
                present = False

    def macro_record(self, action):
        with self.proc_lock:
            steps = self.processor.record("start" if action == "start" else "stop")
        self.log("Macro recording started" if action == "start" else f"Macro recorded: {len(steps)} steps")
        return steps

    def on_virtual_rumble_hd(self, data8):
        b = self.backend
        if not b or not self.cfg.get("rumble", True):
            return
        if self.cfg.get("debug_raw") and bytes(data8) != getattr(self, "_dbg_rumble", None):
            self._dbg_rumble = bytes(data8)
            from .switchproto import decode_rumble
            self.log("debug rumble in %s  L(lo,hi)=%.2f,%.2f  R(lo,hi)=%.2f,%.2f" % ((bytes(data8).hex(' '),)
                     + decode_rumble(data8[0:4]) + decode_rumble(data8[4:8])))
        k = float(self.cfg.get("rumble_strength", 1.0))
        if k < 0.999:
            data8 = scale_rumble(data8[0:4], k) + scale_rumble(data8[4:8], k)
        b.rumble_hd(data8)

    def on_virtual_rumble_simple(self, strong, weak):
        b = self.backend
        if not b or not self.cfg.get("rumble", True):
            return
        k = float(self.cfg.get("rumble_strength", 1.0))
        b.rumble_simple(strong * k, weak * k)

    def on_virtual_leds(self, value):
        self.leds_from_host = value
        b = self.backend
        if b and b.kind == "switch":
            b.set_player_leds(value)

    # ------------------------------------------------------------------ device discovery
    def _rule_matches(self, rule, dev):
        if not rule.get("enabled", True):
            return False
        try:
            if int(rule["vid"], 16) != dev.vid or int(rule["pid"], 16) != dev.pid:
                return False
        except (KeyError, ValueError):
            return False
        if rule.get("learned_port_only") and dev.sysname not in self.cfg.get("learned_ports", []):
            return False
        if rule.get("port") and rule["port"] != dev.sysname:
            return False
        return True

    def _kind_for(self, rule, dev):
        k = rule.get("kind", "auto")
        if k != "auto":
            return k
        if any(i.cls == 0xFF and i.subclass == 0x5D for i in dev.interfaces):
            return "xinput"
        return "switch"

    def scan(self):
        with self.lock:
            b = self.backend
            if b is not None and not b.alive:
                self.log(f"Backend '{b.kind}' ended")
                self.backend = None
                self.backend_gone_at = time.monotonic()
                b = None
            if b is not None or self.simulate:
                if self.simulate and b is None:
                    self.backend = SimulatedBackend(self.on_state, self.log, self.cfg)
                    self.backend.start()
                return
            for dev in usb.list_devices():
                rule = next((r for r in self.cfg.get("devices", []) if self._rule_matches(r, dev)), None)
                if not rule:
                    continue
                if any(i.cls == 0x03 and i.subclass == 0x01 for i in dev.interfaces):
                    # a keyboard or mouse (HID boot interface): never take one away from its driver
                    if dev.sysname not in self._refused:
                        self._refused.add(dev.sysname)
                        self.log(f"Not claiming {dev.ids} on port {dev.sysname}: it is a keyboard or mouse")
                    continue
                kind = self._kind_for(rule, dev)
                if kind == "xinput":
                    limit = int(self.cfg.get("xinput_recovery_resets", 2))
                    if self.xinput_resets[dev.sysname] < limit:
                        self.xinput_resets[dev.sysname] += 1
                        self.log(f"D1 on port {dev.sysname} came up in XInput mode - USB reset to retry Switch mode "
                                 f"({self.xinput_resets[dev.sysname]}/{limit})")
                        try:
                            h = usb.UsbHandle(dev)
                            h.reset()
                            h.close(reattach=False)
                        except OSError as e:
                            self.log(f"Reset failed: {e}")
                        return
                    self.backend = XInputUsbBackend(dev, self.on_state, self.log, self.cfg)
                else:
                    self.xinput_resets[dev.sysname] = 0
                    self.backend = SwitchUsbBackend(dev, self.on_state, self.log, self.cfg)
                    with self.cfg_lock:
                        ports = self.cfg.data.setdefault("learned_ports", [])
                        if dev.sysname not in ports:
                            ports.append(dev.sysname)
                            del ports[:-32]  # bounded, like validate() expects
                            self.cfg.save()
                self.log(f"Found {rule.get('name', dev.ids)} ({dev.ids}) on port {dev.sysname}")
                self.backend.start()
                self.backend_gone_at = None
                return

    # ------------------------------------------------------------------ virtual device lifecycle
    def _want_virtual(self):
        if self.no_virtual:
            return False
        p = self.cfg.get("persist", "adapter")
        b = self.backend
        if p == "always":
            return True
        if p == "adapter":
            if b is not None:
                # give the backend a moment to read calibration before the pad appears
                return b.status not in ("starting", "handshaking") or b.controller_active()
            return self.backend_gone_at is not None and time.monotonic() - self.backend_gone_at < 8
        # "controller"
        if b is not None and b.controller_active(float(self.cfg.get("idle_timeout", 60))):
            return True
        return False

    def _make_virtual(self):
        mode = self.cfg.get("output", "switchpro")
        if mode == "xbox":
            from .vxbox import VirtualXbox
            v = VirtualXbox(self.log, self.on_virtual_rumble_simple, self.cfg.get("capture_as") or None)
        else:
            from .vpro import VirtualPro
            b = self.backend
            v = VirtualPro(self.cfg.get("virtual_mac"), self.log, self.on_virtual_rumble_hd, self.on_virtual_leds,
                           imu_cal=getattr(b, "imu_cal", None), colors=getattr(b, "colors", None))
        v.start()
        return v

    def lifecycle(self):
        with self.lock:
            want = self._want_virtual()
            if want and self.virtual is None:
                try:
                    self.virtual = self._make_virtual()
                    self.virtual_since = time.monotonic()
                    self.virtual_error = None
                except OSError as e:
                    if self.virtual_error != str(e):
                        self.log(f"Could not create virtual controller: {e}")
                    self.virtual_error = str(e)
            elif not want and self.virtual is not None:
                self.virtual.close()
                self.virtual = None

    def rebuild_virtual(self):
        with self.lock:
            if self.virtual is not None:
                self.virtual.close()
                self.virtual = None
        self.wake.set()

    # ------------------------------------------------------------------ profiles
    def _check_hotkey(self, buttons):
        prev, self._hotkey_prev = self._hotkey_prev, buttons
        if not self.cfg.get("profile_hotkey", True) or "CAPTURE" not in buttons:
            return
        for b, step in (("RIGHT", 1), ("LEFT", -1)):
            if b in buttons and b not in prev:
                threading.Thread(target=self._cycle_profile, args=(step,), daemon=True).start()

    def _cycle_profile(self, step):
        names = self.profile_names()
        if len(names) < 2:
            return
        cur = self.cfg.get("active_profile")
        i = names.index(cur) if cur in names else 0
        try:
            self.profile("switch", names[(i + step) % len(names)])
        except Exception as e:
            self.log(f"Profile switch failed: {e}")
            return
        b = self.backend
        if b:  # short buzz so you know it worked without looking
            try:
                b.rumble_simple(0.5, 0.5)
                time.sleep(0.12)
                b.rumble_simple(0, 0)
            except Exception:
                pass

    def profile_names(self):
        names = list(self.cfg.get("profiles") or {})
        cur = self.cfg.get("active_profile", "Default")
        if cur not in names:
            names.insert(0, cur)
        return names

    def _snapshot(self):
        return json.loads(json.dumps({k: self.cfg.data[k] for k in PROFILE_KEYS if k in self.cfg.data}))

    def profile(self, action, name, rename_to=None):
        name = (name or "").strip() if isinstance(name, str) else ""
        if not name:
            raise ValueError("Profile name is empty")
        with self.cfg_lock:
            return self._profile(action, name, rename_to)

    def _profile(self, action, name, rename_to):
        d = json.loads(json.dumps(self.cfg.data))
        profs = d.setdefault("profiles", {})
        cur = d.get("active_profile", "Default")
        profs[cur] = self._snapshot()  # keep the active profile's current settings
        if action == "switch":
            if name not in profs:
                raise ValueError(f"No profile named {name}")
            # a profile saved before a setting existed gets that setting's default, not the last profile's
            d.update(json.loads(json.dumps({k: profs[name].get(k, DEFAULTS[k]) for k in PROFILE_KEYS})))
            d["active_profile"] = name
            self.log(f"Profile: {name}")
        elif action == "save_as":  # copy the current settings into a new profile and make it active
            profs[name] = self._snapshot()
            d["active_profile"] = name
            self.log(f"Profile '{name}' created")
        elif action == "rename":
            if name not in profs:
                raise ValueError(f"No profile named {name}")
            new = (rename_to or "").strip() if isinstance(rename_to, str) else ""
            if not new or new in profs:
                raise ValueError("Pick a new, unused name")
            profs = {(new if k == name else k): v for k, v in profs.items()}
            d["profiles"] = profs
            if cur == name:
                d["active_profile"] = new
        elif action == "delete":
            if name not in profs:
                raise ValueError(f"No profile named {name}")
            if len(profs) < 2:
                raise ValueError("Can't delete the only profile")
            profs.pop(name)
            if cur == name:
                nxt = next(iter(profs))
                d.update(json.loads(json.dumps({k: profs[nxt].get(k, DEFAULTS[k]) for k in PROFILE_KEYS})))
                d["active_profile"] = nxt
            self.log(f"Profile '{name}' deleted")
        else:
            raise ValueError("unknown profile action")
        self.apply_config(d)
        return {"active": self.cfg.get("active_profile"), "names": self.profile_names()}

    # ------------------------------------------------------------------ API helpers
    def status(self):
        b = self.backend
        v = self.virtual
        return {
            "adapter": None if b is None else {
                "kind": b.kind, "status": b.status, "rate": round(b.rate, 1),
                "device": b.info.to_dict() if b.info else None,
                "details": b.details, "gyro": b.has_gyro,
            },
            "virtual": None if v is None else {"kind": v.kind, "since": round(time.monotonic() - self.virtual_since)},
            "virtual_error": self.virtual_error,
            "host_leds": self.leds_from_host,
            "raw": self.raw.to_dict(),
            "out": self.out.to_dict(),
            "controller_active": bool(b and b.controller_active()),
            "wizard": self.wizard.status(),
            "simulate": self.simulate,
            "profile": self.cfg.get("active_profile"),
            "proc": self.processor.status(),
            "profiles": self.profile_names(),
        }

    def apply_config(self, new, from_api=False):
        """Validate, save and apply settings. `from_api`: a save from the app, which can't change profiles
        (that goes through profile()) and is refused if it was made for a profile that is no longer active."""
        if not isinstance(new, dict):
            raise ValueError("settings must be an object")
        with self.cfg_lock:
            old_output = self.cfg.get("output")
            new = dict(new)
            cur = self.cfg.get("active_profile", "Default")
            if from_api:
                new.pop("profiles", None)
                if new.get("active_profile", cur) != cur:
                    raise ProfileConflict(f"The active profile changed to {cur} - reload and try again")
            # The top-level settings are the active profile: keep its stored copy in step
            profs = dict(new.get("profiles", self.cfg.get("profiles")) or {})
            act = new.get("active_profile", cur)
            merged = {**self.cfg.data, **new}
            profs[act] = json.loads(json.dumps({k: merged[k] for k in PROFILE_KEYS if k in merged}))
            new["profiles"] = profs
            full = self.cfg.prepare(new)
            Processor(full).apply(PadState(raw_l=(2048, 2048), raw_r=(2048, 2048), imu=bytes(36)))  # dry run
            self.cfg.commit(full)
            with self.proc_lock:
                self.processor.update(self.cfg)
        self.log("Settings saved")
        if self.cfg.get("output") != old_output:
            self.rebuild_virtual()
        self.wake.set()

    def rumble_test(self, side):
        b = self.backend
        if not b:
            raise RuntimeError("No adapter connected")
        lo, hi = {"low": (0.8, 0.0), "high": (0.0, 0.8), "both": (0.8, 0.8)}.get(side, (0.8, 0.8))
        k = float(self.cfg.get("rumble_strength", 1.0))
        b.rumble_simple(lo * k, hi * k)

        def stop():
            time.sleep(0.6)
            if self.backend is b:
                b.rumble_hd(NEUTRAL_RUMBLE8)
        threading.Thread(target=stop, daemon=True).start()

    def calibrate(self, action):
        w = self.wizard
        if action == "start":
            w.start()
        elif action == "next":
            if w.stage == "idle":
                raise ValueError("Calibration isn't running")
            stage = w.next()
            if stage == "idle" and w.result:
                result, w.result = w.result, None
                self.apply_config({"calibration": result})
                self.log("Stick calibration saved")
        elif action == "cancel":
            w.cancel()
        elif action == "reset":
            w.cancel()
            self.apply_config({"calibration": {"left": None, "right": None}})
            self.log("Stick calibration reset to the controller's own")
        return w.status()

    def reconnect(self):
        b = self.backend
        if b is None:
            raise RuntimeError("No adapter connected")
        self.log("Manual reconnect requested - resetting adapter")
        if getattr(b, "h", None):
            b.h.reset()
        b.stop()

    # ------------------------------------------------------------------ main loop
    def _uevents(self):
        try:
            mon = UeventMonitor()
        except OSError as e:
            self.log(f"uevent monitor unavailable ({e}); polling only")
            return
        while not self.stop_evt.is_set():
            ev = mon.receive()
            if ev and ev.get("SUBSYSTEM") == "usb" and ev.get("DEVTYPE") == "usb_device":
                time.sleep(0.05)
                self.wake.set()
        mon.close()

    def run(self):
        from .web import serve
        signal.signal(signal.SIGTERM, lambda *_: self.stop_evt.set())
        signal.signal(signal.SIGINT, lambda *_: self.stop_evt.set())
        self.log("mobad starting" + (" (simulation)" if self.simulate else ""))
        if not self.simulate and os.geteuid() != 0:
            self.log("WARNING: not running as root - USB/uhid/uinput access will fail")
        threading.Thread(target=self._uevents, daemon=True).start()
        threading.Thread(target=self._macro_clock, daemon=True).start()
        threading.Thread(target=self._inputplumber_guard, daemon=True).start()
        port = int(self.cfg.get("web_port", 8765))
        threading.Thread(target=serve, args=(self, port), daemon=True).start()
        self.log(f"Settings UI: http://127.0.0.1:{port}")
        while not self.stop_evt.is_set():
            try:
                self.scan()
                self.lifecycle()
            except Exception as e:  # never die on a transient error
                self.log(f"Error in main loop: {e!r}")
            self.wake.wait(0.5)
            self.wake.clear()
        self.log("Stopping")
        if self.backend:
            self.backend.stop()
            self.backend.join(timeout=2)
        if self.virtual:
            self.virtual.close()
