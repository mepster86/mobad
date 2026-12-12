#!/usr/bin/env python3
"""mobad - userspace driver for the Mobapad D1 adapter + Mobapad Pro2-HD (ChiTu 2 HD), for Bazzite/Linux."""
import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from mobadlib.config import DEFAULT_PATH  # noqa: E402


def _api(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser(prog="mobad", description=__doc__)
    ap.add_argument("--config", default=DEFAULT_PATH)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the driver (normally started by systemd)")
    r.add_argument("--simulate", action="store_true", help="fake controller, for trying the UI")
    r.add_argument("--no-virtual", action="store_true", help="don't create a virtual controller")
    p = sub.add_parser("probe", help="diagnose how the D1 enumerates (stop the service first)")
    p.add_argument("--seconds", type=int, default=20)
    p.add_argument("--vid")
    p.add_argument("--pid")
    p.add_argument("--out")
    s = sub.add_parser("status", help="show what the running service sees")
    s.add_argument("--port", type=int, default=8765)
    u = sub.add_parser("ui", aliases=["gui"], help="open the settings app")
    u.add_argument("--port", type=int, default=None, help="the service's API port (default: from the config)")
    a = ap.parse_args()

    if a.cmd == "run":
        from mobadlib.daemon import Manager
        Manager(a.config, simulate=a.simulate, no_virtual=a.no_virtual).run()
    elif a.cmd == "probe":
        from mobadlib import probe
        vid = int(a.vid, 16) if a.vid else None
        pid = int(a.pid, 16) if a.pid else None
        sys.exit(probe.run(a.seconds, a.out, vid, pid))
    elif a.cmd == "status":
        try:
            st = _api(a.port, "/api/state")
        except OSError as e:
            print(f"mobad is not reachable on port {a.port}: {e}")
            sys.exit(1)
        ad = st["adapter"]
        print("Adapter:   ", f"{ad['kind']} - {ad['status']} ({ad['rate']} Hz)" if ad else "not found")
        if ad and ad.get("device"):
            d = ad["device"]
            print("USB:       ", d["ids"], "port", d["port"], d["manufacturer"], d["product"])
        print("Virtual:   ", st["virtual"]["kind"] if st["virtual"] else (st["virtual_error"] or "none"))
        print("Controller:", "active" if st["controller_active"] else "idle")
        print("Buttons:   ", " ".join(st["out"]["buttons"]) or "-")
        print("\nRecent log:")
        for line in _api(a.port, "/api/log")[-12:]:
            print("  " + line)
    elif a.cmd in ("ui", "gui"):
        from mobadlib import gui
        sys.exit(gui.main(a.port))


if __name__ == "__main__":
    main()
