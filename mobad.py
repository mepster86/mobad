#!/usr/bin/env python3
"""mobad - userspace driver for the Mobapad D1 adapter + Mobapad Pro2-HD (ChiTu 2 HD), for Bazzite/Linux."""
import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from mobadlib.config import DEFAULT_PATH  # noqa: E402


def _config_port(path):
    """The API port from the config file, or the default if it can't be read."""
    try:
        with open(path) as f:
            port = int(json.load(f).get("web_port", 8765))
        return port if 1 <= port <= 65535 else 8765
    except (OSError, ValueError, TypeError, AttributeError):
        return 8765


# Any POST to the API must send the header X-Mobad-Client: 1 (the service rejects it otherwise).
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
    s.add_argument("--port", type=int, default=None, help="the service's API port (default: from the config)")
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
        if a.port is None:
            a.port = _config_port(a.config)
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
        try:
            from mobadlib import gui
        except (ImportError, ValueError) as e:  # ValueError: gi.require_version found no GTK4/libadwaita/librsvg
            sys.exit(f"mobad ui needs GTK 4, libadwaita and librsvg for Python (PyGObject): {e}")
        # GTK only reports a missing display from inside the app's callbacks (and then exits 0), so check first.
        if not gui.Gtk.init_check() or gui.Gdk.Display.get_default() is None:
            sys.exit("mobad ui could not open a window: no graphical display (run it from the desktop session)")
        try:
            code = gui.main(a.port if a.port is not None else _config_port(a.config))
        except RuntimeError as e:  # e.g. "Gtk couldn't be initialized" with no display
            sys.exit(f"mobad ui could not open a window: {e}")
        sys.exit(code)


if __name__ == "__main__":
    main()
