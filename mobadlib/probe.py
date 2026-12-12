"""`mobad probe`: diagnostic capture of how the D1 enumerates and what it sends.

Run with the service stopped. It watches USB plug events (so the D1's mode flips are visible),
then claims the adapter, tries the Switch handshake and dumps raw reports to a text file.
"""
import json
import subprocess
import time

from . import usb
from .backends import SwitchUsbBackend
from .linux import UeventMonitor


def _hex(b):
    return " ".join("%02x" % x for x in b)


def run(seconds=20, out_path=None, vid=None, pid=None):
    lines = []

    def say(s=""):
        print(s, flush=True)
        lines.append(s)

    active = subprocess.run(["systemctl", "is-active", "--quiet", "mobad"]).returncode == 0
    if active:
        say("! mobad.service is running and owns the adapter. Stop it first:  sudo systemctl stop mobad")
        return 1

    say("== USB devices now ==")
    before = {d.sysname: d for d in usb.list_devices()}
    for d in before.values():
        say(json.dumps(d.to_dict()))

    say(f"\n== Watching USB for {seconds}s: unplug and re-plug the D1 now, then turn the controller on ==")
    try:
        mon = UeventMonitor()
    except OSError as e:
        mon = None
        say(f"(no uevents: {e})")
    t0 = time.monotonic()
    while mon and time.monotonic() - t0 < seconds:
        ev = mon.receive()
        if ev and ev.get("SUBSYSTEM") in ("usb", "hid", "hidraw", "input"):
            say("%6.2fs %-6s %-7s %s %s %s" % (time.monotonic() - t0, ev.get("ACTION"), ev.get("SUBSYSTEM"),
                                               ev.get("PRODUCT", ev.get("HID_ID", "")),
                                               ev.get("HID_NAME", ev.get("DRIVER", "")), ev.get("DEVPATH", "")))

    now = usb.list_devices()
    say("\n== USB devices after ==")
    for d in now:
        if d.sysname not in before or before[d.sysname].ids != d.ids:
            say("NEW/CHANGED: " + json.dumps(d.to_dict()))

    target = None
    for d in now:
        if vid is not None and (d.vid, d.pid) == (vid, pid):
            target = d
        elif vid is None and (d.vid, d.pid) in ((0x057E, 0x2009), (0x045E, 0x028E)):
            target = target or d
    if not target:
        say("\nNo D1 found (looked for 057e:2009 / 045e:028e). Pass --vid/--pid to probe another device.")
    else:
        say(f"\n== Probing {target.ids} on port {target.sysname} ==")
        if target.vid == 0x045E:
            say("The D1 is in XInput mode right now.")
        logs = []
        b = SwitchUsbBackend(target, lambda st: None, lambda m: logs.append(m), {"player_led": 1})
        raw = []
        orig = b._on_report

        def tap(r):
            if len(raw) < 60:
                raw.append((time.monotonic(), bytes(r)))
            orig(r)
        b._on_report = tap
        b.start()
        time.sleep(6)
        b.stop()
        b.join(timeout=3)
        for m in logs:
            say("  log: " + m)
        say(f"  details: {json.dumps(b.details)}")
        say(f"  reports received: {b.report_count}")
        t_first = raw[0][0] if raw else 0
        for t, r in raw:
            say("  %7.3f %s" % (t - t_first, _hex(r)))

    out_path = out_path or time.strftime("/tmp/mobad-probe-%Y%m%d-%H%M%S.txt")
    with open(out_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\nSaved to {out_path}")
    return 0
