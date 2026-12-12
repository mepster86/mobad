"""Keep InputPlumber's hands off mobad's virtual controller.

InputPlumber (shipped with Bazzite and other gaming distros) can take over every gamepad when its
"manage all devices" setting is on. OpenGamepadUI, for one, switches it on at startup. It then grabs
mobad's virtual Pro Controller and re-exposes it as an Xbox-style pad, so games lose gyro and HD rumble.

This finds InputPlumber composite devices built from mobad's virtual devices and stops only those,
leaving InputPlumber to manage every other controller. A composite device is stopped only once its
target devices exist: stopping it half-way through setup leaves an orphaned virtual Xbox pad behind.

Uses `busctl` (part of systemd) so no D-Bus library is needed.
"""
import glob
import json
import os
import subprocess
import time

BUS = "org.shadowblip.InputPlumber"
COMPOSITE = "org.shadowblip.Input.CompositeDevice"
PHYS = "mobad-virtual"
SETUP_GRACE = 15.0  # stop anyway if a composite device never gets a gamepad target

_first_seen = {}


def _busctl(*args, timeout=3):
    r = subprocess.run(["busctl", "--system", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise OSError(r.stderr.strip() or f"busctl {args[0]} failed")
    return r.stdout


def _prop(path, name, default=None):
    data = json.loads(_busctl("get-property", "--json=short", BUS, path, COMPOSITE, name)).get("data")
    return default if data is None else data


def forget():
    """Drop remembered set-up timestamps (call when InputPlumber is gone or restarting: device paths get reused)."""
    _first_seen.clear()


def our_event_nodes():
    """/dev/input/eventN nodes belonging to mobad's virtual devices (tagged with phys=mobad-virtual)."""
    nodes = set()
    for ev in glob.glob("/sys/class/input/event*"):
        try:
            with open(os.path.join(ev, "device", "phys")) as f:
                if f.read().strip() == PHYS:
                    nodes.add("/dev/input/" + os.path.basename(ev))
        except OSError:
            pass
    return nodes


def available():
    try:
        _busctl("status", BUS, timeout=2)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def release(log):
    """Stop every fully set-up InputPlumber composite device that reads one of mobad's devices.

    Returns the number stopped. Raises OSError if InputPlumber can't be queried.
    """
    ours = our_event_nodes()
    if not ours:
        forget()
        return 0
    try:
        paths = [p for p in _busctl("tree", "--list", BUS).split()
                 if p.rsplit("/", 1)[-1].startswith("CompositeDevice")]
    except (OSError, subprocess.SubprocessError):
        forget()
        raise
    for gone in set(_first_seen) - set(paths):
        _first_seen.pop(gone, None)
    stopped = 0
    for path in paths:
        try:
            sources = {str(s).replace("evdev://", "/dev/input/") for s in _prop(path, "SourceDevicePaths", [])}
            if not sources & ours:
                continue
            targets = [str(t) for t in _prop(path, "TargetDevices", [])]
            seen = _first_seen.setdefault(path, time.monotonic())
            ready = any(t.rsplit("/", 1)[-1].startswith("gamepad") for t in targets)
            if not ready and time.monotonic() - seen < SETUP_GRACE:
                continue  # still being set up; stop it on a later pass
            name = _prop(path, "Name", path.rsplit("/", 1)[-1])
            _busctl("call", BUS, path, COMPOSITE, "Stop")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            continue  # it went away, or InputPlumber is busy: try again next pass
        _first_seen.pop(path, None)
        stopped += 1
        log(f"InputPlumber had taken over the virtual controller ({name}) - released it")
    return stopped
