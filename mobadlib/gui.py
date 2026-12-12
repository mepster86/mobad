"""Native GTK4/libadwaita settings app for mobad.

Runs as the desktop user and talks to the mobad service (which runs as root) over its local JSON API
on 127.0.0.1. Settings apply as soon as they are changed.
"""
import json
import math
import threading
import time
import urllib.error
import urllib.request

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Rsvg", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, Rsvg  # noqa: E402

from . import padsvg  # noqa: E402
from .switchproto import ALL_BUTTONS as BUTTONS  # noqa: E402

APP_ID = "io.github.mobad.Mobad"
VERSION = "0.3.0"
BINS = 72  # stick range trace resolution

CSS = """
.pill{padding:2px 10px;border-radius:99px;font-size:smaller;background:alpha(currentColor,.08);}
.pill.ok{color:@success_color;background:alpha(@success_color,.15);}
.pill.warn{color:@warning_color;background:alpha(@warning_color,.15);}
.pill.bad{color:@error_color;background:alpha(@error_color,.15);}
.chip{padding:4px 8px;border-radius:6px;min-width:30px;font-size:smaller;font-weight:bold;background:alpha(currentColor,.08);}
.chip.seen{box-shadow:inset 0 0 0 1px alpha(@success_color,.6);}
.chip.on{background:#e6002d;color:white;}
.card-pad{padding:14px;}
.history{font-family:monospace;font-size:smaller;}
.macro-text{font-family:monospace;}
"""


# ----------------------------------------------------------------------------- service API
class Api:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=3) as r:
            return json.load(r)

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                return json.load(e)
            except ValueError:
                return {"ok": False, "error": f"HTTP {e.code}"}


def in_background(fn, done=None, failed=None):
    """Run fn() off the UI thread, then done(result) or failed(exception) on it."""
    def run():
        try:
            res, ok = fn(), True
        except Exception as e:  # noqa: BLE001
            res, ok = e, False

        def back():
            cb = done if ok else failed
            if cb:
                cb(res)
            return False
        GLib.idle_add(back)
    threading.Thread(target=run, daemon=True).start()


def default_port():
    try:
        with open("/etc/mobad/config.json") as f:
            return int(json.load(f).get("web_port", 8765))
    except (OSError, ValueError):
        return 8765


# ----------------------------------------------------------------------------- macro text format
def steps_to_text(steps):
    return "\n".join(f"{'+'.join(s.get('buttons') or []) or '-'} {s.get('ms', 50)}" for s in steps or [])


def text_to_steps(name, text):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.rsplit(None, 1)
        ms = 50
        what = line
        if len(parts) == 2 and parts[1].lower().rstrip("ms").isdigit():
            what, ms = parts[0], int(parts[1].lower().rstrip("ms"))
        elif line.lower().rstrip("ms").isdigit():
            what, ms = "", int(line.lower().rstrip("ms"))
        what = what.strip()
        btns = [] if what in ("", "-") or what.lower() == "wait" else [b.strip().upper() for b in what.split("+")]
        bad = next((b for b in btns if b not in BUTTONS), None)
        if bad:
            raise ValueError(f'Line {i}: unknown button "{bad}"')
        if not 1 <= ms <= 10000:
            raise ValueError(f"Line {i}: time must be 1-10000 ms")
        out.append({"buttons": btns, "ms": ms})
    if not out:
        raise ValueError(f'Macro "{name}" has no steps')
    if len(out) > 200:
        raise ValueError(f'Macro "{name}" has more than 200 steps')
    return out


def card(child, title=None):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.add_css_class("card")
    box.add_css_class("card-pad")
    if title:
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.add_css_class("heading")
        box.append(lbl)
    box.append(child)
    return box


# ----------------------------------------------------------------------------- main window
class Window(Adw.ApplicationWindow):
    def __init__(self, app, api):
        super().__init__(application=app, title="mobad", default_width=1180, default_height=860)
        self.api = api
        self.cfg = None
        self.state = None
        self.loading = False       # True while widgets are being filled from config
        self.binders = []          # functions that push self.cfg into widgets
        self._save_src = None
        self._online = None
        # live tester state
        self.pad_view = "out"
        self.seen = set()
        self.prev_raw = set()
        self.history = []
        self.range = {"l": [0.0] * BINS, "r": [0.0] * BINS}
        self._svg_key = None
        self._svg_handle = None
        self.recording_box = None

        self.toasts = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toasts.set_child(tv)
        self.set_content(self.toasts)

        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        sw = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(sw)
        pills = Gtk.Box(spacing=6, margin_start=12, margin_end=12, margin_bottom=6)
        self.p_adapter, self.p_ctl, self.p_virt = (Gtk.Label(label="…") for _ in range(3))
        for p in (self.p_adapter, self.p_ctl, self.p_virt):
            p.add_css_class("pill")
            pills.append(p)

        menu = Gio.Menu()
        menu.append("New profile…", "win.profile-new")
        menu.append("Rename profile…", "win.profile-rename")
        menu.append("Delete profile", "win.profile-delete")
        sect = Gio.Menu()
        sect.append("About mobad", "win.about")
        menu.append_section(None, sect)
        mb = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu")
        header.pack_end(mb)
        self.profile_dd = Gtk.DropDown.new_from_strings([])
        self.profile_dd.set_tooltip_text("Profile")
        self.profile_dd.connect("notify::selected", self.on_profile_selected)
        header.pack_end(self.profile_dd)
        for name, cb in (("profile-new", self.profile_new), ("profile-rename", self.profile_rename),
                         ("profile-delete", self.profile_delete), ("about", self.show_about)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_a, f=cb: f())
            self.add_action(act)

        tv.add_top_bar(header)
        tv.add_top_bar(pills)
        self.banner = Adw.Banner(title="Can't reach the mobad service. Is it running? (systemctl status mobad)")
        tv.add_top_bar(self.banner)
        tv.set_content(self.stack)

        self.stack.add_titled_with_icon(self.build_live(), "live", "Live", "input-gaming-symbolic")
        self.stack.add_titled_with_icon(self.build_output(), "output", "Output", "audio-volume-high-symbolic")
        self.stack.add_titled_with_icon(self.build_sticks(), "sticks", "Sticks", "find-location-symbolic")
        self.stack.add_titled_with_icon(self.build_buttons(), "buttons", "Buttons", "input-keyboard-symbolic")
        self.stack.add_titled_with_icon(self.build_macros(), "macros", "Macros", "media-record-symbolic")
        self.stack.add_titled_with_icon(self.build_adapter(), "adapter", "Adapter", "drive-removable-media-symbolic")
        self.stack.add_titled_with_icon(self.build_log(), "log", "Log", "text-x-generic-symbolic")
        self.stack.connect("notify::visible-child-name", self.on_page)
        self.set_pages_sensitive(False)

        self._poll_pending = False
        self._stop = threading.Event()
        threading.Thread(target=self.poll_loop, daemon=True).start()
        GLib.timeout_add(1000, self.slow_tick)
        self.connect("close-request", lambda *_: self._stop.set() or False)

    # ------------------------------------------------------------------ helpers
    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=3))

    def set_pages_sensitive(self, on):
        self.stack.set_sensitive(on)

    def cget(self, path, default=None):
        d = self.cfg
        for k in path:
            if not isinstance(d, dict) or k not in d:
                return default
            d = d[k]
        return d

    def cset(self, path, value):
        if self.loading or self.cfg is None:
            return
        d = self.cfg
        for k in path[:-1]:
            d = d.setdefault(k, {})
        d[path[-1]] = value
        self.schedule_save()

    def schedule_save(self, delay=350):
        if self._save_src:
            GLib.source_remove(self._save_src)
        self._save_src = GLib.timeout_add(delay, self._save_now)

    def _save_now(self):
        self._save_src = None
        body = json.loads(json.dumps(self.cfg))
        in_background(lambda: self.api.post("/api/config", body), self._saved,
                      lambda e: self.toast(f"Couldn't save: {e}"))
        return False

    def flush_save(self):
        """Send a pending save right away (synchronously), e.g. before switching profile."""
        if self._save_src:
            GLib.source_remove(self._save_src)
            self._save_src = None
            j = self.api.post("/api/config", json.loads(json.dumps(self.cfg)))
            if j.get("ok"):
                self.cfg["profiles"] = j["config"].get("profiles", {})

    def _saved(self, j):
        if j.get("ok"):
            self.cfg["profiles"] = j["config"].get("profiles", {})
        else:
            self.toast(j.get("error") or "Couldn't save")
            self.reload_config()

    def reload_config(self, then=None):
        def got(c):
            self.cfg = c
            self.fill()
            if then:
                then()
        in_background(lambda: self.api.get("/api/config"), got, lambda e: None)

    def fill(self):
        self.loading = True
        try:
            for b in self.binders:
                b()
            self.rebuild_remap()
            self.rebuild_macros()
            self.rebuild_rules()
            self.fill_profiles()
        finally:
            self.loading = False

    # row builders bound to a config path
    def switch_row(self, title, subtitle, path):
        r = Adw.SwitchRow(title=title, subtitle=subtitle or "")
        r.connect("notify::active", lambda w, _p: self.cset(path, w.get_active()))
        self.binders.append(lambda: r.set_active(bool(self.cget(path))))
        return r

    def spin_row(self, title, subtitle, path, lo, hi, step=1):
        r = Adw.SpinRow.new_with_range(lo, hi, step)
        r.set_title(title)
        r.set_subtitle(subtitle or "")
        r.connect("notify::value", lambda w, _p: self.cset(path, int(w.get_value())))
        self.binders.append(lambda: r.set_value(float(self.cget(path, lo))))
        return r

    def combo_row(self, title, subtitle, path, options):
        r = Adw.ComboRow(title=title, subtitle=subtitle or "")
        r.set_model(Gtk.StringList.new([lbl for _v, lbl in options]))
        r.connect("notify::selected", lambda w, _p: self.cset(path, options[w.get_selected()][0])
                  if w.get_selected() < len(options) else None)

        def bind():
            v = self.cget(path)
            idx = next((i for i, (ov, _l) in enumerate(options) if ov == v), 0)
            r.set_selected(idx)
        self.binders.append(bind)
        return r

    def scale_row(self, title, subtitle, path, lo, hi, step, fmt, digits=2, cast=float):
        r = Adw.ActionRow(title=title, subtitle=subtitle or "")
        sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        sc.set_size_request(240, -1)
        sc.set_valign(Gtk.Align.CENTER)
        sc.set_draw_value(True)
        sc.set_value_pos(Gtk.PositionType.LEFT)
        sc.set_format_value_func(lambda _s, v: fmt(v))
        sc.connect("value-changed", lambda w: self.cset(path, cast(round(w.get_value(), digits))))
        r.add_suffix(sc)
        self.binders.append(lambda: sc.set_value(float(self.cget(path, lo))))
        return r

    # ------------------------------------------------------------------ polling
    def poll_loop(self):
        while not self._stop.is_set():
            try:
                st = self.api.get("/api/state")
            except Exception:  # noqa: BLE001
                st = None
            if not self._poll_pending:
                self._poll_pending = True
                GLib.idle_add(self.on_state, st)
            self._stop.wait(1 / 30 if st else 1.0)

    def on_state(self, st):
        self._poll_pending = False
        online = st is not None
        if online != self._online:
            self._online = online
            self.banner.set_revealed(not online)
            if online:
                self.reload_config(lambda: self.set_pages_sensitive(True))
            else:
                self.set_pages_sensitive(False)
                self.pill(self.p_adapter, "mobad not running", "bad")
                self.pill(self.p_ctl, "controller: –", "")
                self.pill(self.p_virt, "virtual: –", "")
        if not online:
            return False
        self.state = st
        a = st.get("adapter")
        self.pill(self.p_adapter, f"adapter: {a['kind']}" + (" (sim)" if st.get("simulate") else "") if a
                  else "adapter: not found", "ok" if a else "bad")
        self.pill(self.p_ctl, "controller: connected" if st.get("controller_active")
                  else "controller: " + (a["status"] if a else "–"),
                  "ok" if st.get("controller_active") else ("warn" if a else ""))
        v = st.get("virtual")
        self.pill(self.p_virt, ("virtual: " + ("Xbox 360" if v["kind"] == "xbox" else "Pro Controller")) if v
                  else ("virtual: error" if st.get("virtual_error") else "virtual: none"),
                  "ok" if v else ("bad" if st.get("virtual_error") else ""))
        if self.cfg and st.get("profile") and st["profile"] != self.cfg.get("active_profile"):
            self.toast(f"Profile: {st['profile']}")
            self.reload_config()
        self.track_input(st)
        page = self.stack.get_visible_child_name()
        if page == "live":
            self.update_live(st)
        elif page == "sticks":
            self.update_calibration(st)
        elif page == "macros":
            self.update_recording(st)
        return False

    def slow_tick(self):
        if self._stop.is_set():
            return False
        if self._online and self.stack.get_visible_child_name() == "log":
            self.refresh_log()
        return True

    def on_page(self, *_):
        name = self.stack.get_visible_child_name()
        if name == "adapter":
            self.refresh_usb()
        elif name == "log":
            self.refresh_log()

    @staticmethod
    def pill(lbl, text, cls):
        lbl.set_label(text)
        for c in ("ok", "warn", "bad"):
            lbl.remove_css_class(c)
        if cls:
            lbl.add_css_class(cls)

    # ------------------------------------------------------------------ profiles
    def fill_profiles(self):
        names = list((self.cfg.get("profiles") or {}).keys())
        act = self.cfg.get("active_profile", "Default")
        if act not in names:
            names.insert(0, act)
        self._profile_names = names
        self.loading = True
        self.profile_dd.set_model(Gtk.StringList.new(names))
        self.profile_dd.set_selected(names.index(act))
        self.loading = False

    def on_profile_selected(self, dd, _p):
        if self.loading or not self.cfg:
            return
        i = dd.get_selected()
        if i >= len(self._profile_names):
            return
        name = self._profile_names[i]
        if name != self.cfg.get("active_profile"):
            self.profile_action("switch", name)

    def profile_action(self, action, name, rename_to=None):
        def work():
            self.flush_save()
            return self.api.post("/api/profile", {"action": action, "name": name, "rename_to": rename_to})

        def done(j):
            if j.get("ok"):
                self.toast(f"Profile: {j['active']}")
            else:
                self.toast(j.get("error") or "Profile change failed")
            self.reload_config()
        in_background(work, done, lambda e: self.toast(str(e)))

    def ask_name(self, heading, body, initial, ok_label, cb):
        d = Adw.AlertDialog(heading=heading, body=body)
        entry = Gtk.Entry(text=initial, activates_default=True)
        d.set_extra_child(entry)
        d.add_response("cancel", "Cancel")
        d.add_response("ok", ok_label)
        d.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("ok")
        d.set_close_response("cancel")
        d.connect("response", lambda _d, r: cb(entry.get_text().strip()) if r == "ok" and entry.get_text().strip()
                  else None)
        d.present(self)

    def profile_new(self):
        self.ask_name("New profile", "Starts as a copy of the current settings.", "", "Create",
                      lambda n: self.profile_action("save_as", n))

    def profile_rename(self):
        cur = self.cfg.get("active_profile") if self.cfg else None
        if cur:
            self.ask_name("Rename profile", f"New name for “{cur}”:", cur, "Rename",
                          lambda n: n != cur and self.profile_action("rename", cur, n))

    def profile_delete(self):
        cur = self.cfg.get("active_profile") if self.cfg else None
        if not cur:
            return
        d = Adw.AlertDialog(heading=f"Delete “{cur}”?", body="Its settings are lost. Another profile becomes active.")
        d.add_response("cancel", "Cancel")
        d.add_response("delete", "Delete")
        d.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_close_response("cancel")
        d.connect("response", lambda _d, r: r == "delete" and self.profile_action("delete", cur))
        d.present(self)

    def show_about(self):
        about = Adw.AboutDialog(application_name="mobad", version=VERSION, application_icon="input-gaming",
                                comments="Userspace driver and settings for the Mobapad D1 adapter "
                                         "and Chitu 2 / Pro2-HD controllers on Linux.",
                                license_type=Gtk.License.MIT_X11)
        about.present(self)

    # ------------------------------------------------------------------ Live page
    def build_live(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                        margin_top=18, margin_bottom=18, margin_start=18, margin_end=18)

        # buttons + controller picture
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.chips = {}
        chipbox = Adw.WrapBox(child_spacing=6, line_spacing=6)
        for b in BUTTONS:
            c = Gtk.Label(label=b)
            c.add_css_class("chip")
            self.chips[b] = c
            chipbox.append(c)
        top.append(chipbox)
        row = Gtk.Box(spacing=18)
        self.pad = Gtk.DrawingArea(hexpand=True, content_height=440, content_width=545)
        self.pad.set_draw_func(self.draw_pad)
        row.append(self.pad)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=300)
        self.view_toggle = Adw.ToggleGroup(halign=Gtk.Align.START)
        self.view_toggle.add(Adw.Toggle(label="Physical", name="raw"))
        self.view_toggle.add(Adw.Toggle(label="Sent to games", name="out"))
        self.view_toggle.set_active_name("out")
        self.view_toggle.connect("notify::active-name",
                                 lambda g, _p: setattr(self, "pad_view", g.get_active_name() or "out"))
        side.append(self.view_toggle)
        self.proc_box = Adw.WrapBox(child_spacing=6, line_spacing=4)
        side.append(self.proc_box)
        self.cov_label = Gtk.Label(xalign=0)
        side.append(self.cov_label)
        self.cov_bar = Gtk.LevelBar(min_value=0, max_value=len(BUTTONS))
        side.append(self.cov_bar)
        self.left_label = Gtk.Label(xalign=0, wrap=True)
        self.left_label.add_css_class("dim-label")
        side.append(self.left_label)
        lbl = Gtk.Label(label="Recent presses", xalign=0)
        lbl.add_css_class("heading")
        side.append(lbl)
        self.hist_label = Gtk.Label(xalign=0, yalign=0, selectable=False)
        self.hist_label.add_css_class("history")
        hs = Gtk.ScrolledWindow(min_content_height=130, max_content_height=130, child=self.hist_label)
        hs.add_css_class("card")
        side.append(hs)
        btns = Gtk.Box(spacing=10)
        rb = Gtk.Button(label="Reset test")
        rb.connect("clicked", lambda *_: self.reset_test())
        btns.append(rb)
        self.trace_on = Gtk.CheckButton(label="Stick range trace", active=True)
        btns.append(self.trace_on)
        side.append(btns)
        note = Gtk.Label(label="Untested buttons have a dashed orange outline. Push each stick round its "
                               "full edge to check its range.", xalign=0, wrap=True)
        note.add_css_class("dim-label")
        side.append(note)
        row.append(side)
        top.append(row)
        outer.append(card(top, "Buttons"))

        # connection / sticks / motion
        grid = Gtk.Box(spacing=16, homogeneous=True)
        conn = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.conn_grid = Gtk.Grid(column_spacing=14, row_spacing=6)
        conn.append(self.conn_grid)
        bb = Adw.WrapBox(child_spacing=6, line_spacing=6)
        for label, cb in (("Reset adapter", self.reset_adapter), ("Rumble low", lambda: self.rumble("low")),
                          ("Rumble high", lambda: self.rumble("high"))):
            b = Gtk.Button(label=label)
            b.connect("clicked", lambda *_a, f=cb: f())
            bb.append(b)
        conn.append(bb)
        grid.append(card(conn, "Connection"))

        sticks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sb = Gtk.Box(spacing=16, halign=Gtk.Align.CENTER)
        self.stick_areas, self.stick_labels = {}, {}
        for side_ in ("l", "r"):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            da = Gtk.DrawingArea(content_width=140, content_height=140)
            da.set_draw_func(self.draw_stick, side_)
            self.stick_areas[side_] = da
            lab = Gtk.Label()
            lab.add_css_class("dim-label")
            lab.add_css_class("caption")
            self.stick_labels[side_] = lab
            col.append(da)
            col.append(lab)
            sb.append(col)
        sticks.append(sb)
        n = Gtk.Label(label="Grey dot = raw input, red dot = what games see. Green = furthest the stick "
                            "has reached in each direction.", wrap=True, xalign=0)
        n.add_css_class("dim-label")
        n.add_css_class("caption")
        sticks.append(n)
        grid.append(card(sticks, "Sticks"))

        self.imu_area = Gtk.DrawingArea(content_height=230, hexpand=True)
        self.imu_area.set_draw_func(self.draw_imu)
        grid.append(card(self.imu_area, "Motion (gyro / accel)"))
        outer.append(grid)

        clamp = Adw.Clamp(maximum_size=1200, child=outer)
        return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

    def reset_test(self):
        self.seen.clear()
        self.history.clear()
        self.range = {"l": [0.0] * BINS, "r": [0.0] * BINS}
        if self.state:
            self.update_live(self.state)

    def reset_adapter(self):
        in_background(lambda: self.api.post("/api/reconnect", {}),
                      lambda j: self.toast("Adapter reset" if j.get("ok") else j.get("error", "Failed")))

    def rumble(self, side):
        in_background(lambda: self.api.post("/api/rumble", {"side": side}),
                      lambda j: None if j.get("ok") else self.toast(j.get("error", "Rumble failed")))

    def track_input(self, st):
        raw = set(st["raw"].get("buttons") or [])
        remap = (self.cfg or {}).get("remap") or {}
        for b in raw - self.prev_raw:
            self.seen.add(b)
            self.history.insert(0, (time.strftime("%H:%M:%S"), b, remap.get(b, b)))
        del self.history[40:]
        self.prev_raw = raw
        s = st["raw"]["sticks"]
        for key, x, y in (("l", s[0], s[1]), ("r", s[2], s[3])):
            m = math.hypot(x, y)
            if m >= 0.3:
                a = (math.atan2(y, x) + 2 * math.pi) % (2 * math.pi)
                i = int(a / (2 * math.pi) * BINS) % BINS
                self.range[key][i] = max(self.range[key][i], min(m, 1.5))

    def update_live(self, st):
        on = set(st["raw"]["buttons"] if self.pad_view == "raw" else st["out"]["buttons"])
        for b, c in self.chips.items():
            (c.add_css_class if b in on else c.remove_css_class)("on")
            (c.add_css_class if b in self.seen else c.remove_css_class)("seen")
        self.pad.queue_draw()
        for da in self.stick_areas.values():
            da.queue_draw()
        self.imu_area.queue_draw()
        raw = st["raw"]
        for k, key in (("l", "raw_l"), ("r", "raw_r")):
            circ = self.circularity(k)
            self.stick_labels[k].set_label(("Left" if k == "l" else "Right")
                                           + (f" ({', '.join(map(str, raw[key]))})" if raw.get(key) else "")
                                           + (f" · {circ}% round" if circ is not None else ""))
        n = len(self.seen & set(BUTTONS))
        self.cov_label.set_markup(f"Button test: <b>{n} / {len(BUTTONS)}</b> pressed")
        self.cov_bar.set_value(n)
        left = [b for b in BUTTONS if b not in self.seen]
        self.left_label.set_label("Not pressed yet: " + ", ".join(left) if left else "All buttons work ✓")
        self.hist_label.set_markup("\n".join(
            f"{t} <b>{GLib.markup_escape_text(b)}</b>"
            + (f" → {GLib.markup_escape_text(('▶ ' + s[6:]) if s.startswith('macro:') else (s or '(disabled)'))}"
               if s != b else "")
            for t, b, s in self.history) or "Press any button…")
        # shift / toggle / macro status
        pr = st.get("proc") or {}
        items = []
        if pr.get("shift"):
            items.append(("Shift layer on", "warn"))
        items += [(f"{b} latched", "ok") for b in pr.get("latched") or []]
        items += [(f"▶ {m}", "ok") for m in pr.get("macros_running") or []]
        if pr.get("recording"):
            items.append((f"● recording ({pr['recording']['steps']} steps)", "bad"))
        key = repr(items)
        if getattr(self, "_proc_key", None) != key:
            self._proc_key = key
            while (c := self.proc_box.get_first_child()):
                self.proc_box.remove(c)
            for text, cls in items:
                lab = Gtk.Label(label=text)
                lab.add_css_class("pill")
                lab.add_css_class(cls)
                self.proc_box.append(lab)
        # connection details
        a = st.get("adapter")
        rows = []
        if a:
            d = a.get("device")
            det = a.get("details") or {}
            rows += [("Mode", {"switch": "Switch Pro (USB)", "xinput": "XInput (no gyro)"}.get(a["kind"], a["kind"])),
                     ("Status", a["status"]), ("Report rate", f"{a['rate']} Hz")]
            if d:
                rows += [("USB", f"{d['ids']} on port {d['port']}"), ("Name", f"{d['manufacturer']} {d['product']}")]
            if det.get("type"):
                rows.append(("Reports as", f"{det['type']} fw {det.get('firmware') or '?'}"))
            if raw.get("battery") is not None:
                rows.append(("Battery", f"{round(raw['battery'] / 8 * 100)}%" + (" (charging)" if raw.get("charging") else "")))
        else:
            rows.append(("Status", "Waiting for the D1. Plug it in, or check the Adapter page."))
        if st.get("virtual_error"):
            rows.append(("Virtual error", st["virtual_error"]))
        if getattr(self, "_conn_key", None) != rows:
            self._conn_key = rows
            while (c := self.conn_grid.get_first_child()):
                self.conn_grid.remove(c)
            for i, (k, v) in enumerate(rows):
                kl = Gtk.Label(label=k, xalign=0, yalign=0)
                kl.add_css_class("dim-label")
                self.conn_grid.attach(kl, 0, i, 1, 1)
                self.conn_grid.attach(Gtk.Label(label=v, xalign=0, wrap=True, hexpand=True), 1, i, 1, 1)

    def circularity(self, k):
        r = self.range[k]
        if any(v == 0 for v in r):
            return None
        return round(sum(min(v, 1) for v in r) / BINS * 100)

    def draw_pad(self, _area, cr, w, h):
        st = self.state
        if not st:
            return
        on = st["raw"]["buttons"] if self.pad_view == "raw" else st["out"]["buttons"]
        s = st["raw"]["sticks"] if self.pad_view == "raw" else st["out"]["sticks"]
        leds = st.get("host_leds")
        if leds is None:
            leds = int((self.cfg or {}).get("player_led", 0) or 0)
        key = (tuple(on), tuple(round(v, 2) for v in s), leds, st["raw"].get("battery"),
               st["raw"].get("charging"), frozenset(self.seen))
        if key != self._svg_key:
            svg = padsvg.render(on=set(on), untested=[b for b in BUTTONS if b not in self.seen], sticks=s,
                                leds=leds, battery=st["raw"].get("battery"), charging=st["raw"].get("charging"))
            self._svg_handle = Rsvg.Handle.new_from_data(svg.encode())
            self._svg_key = key
        vp = Rsvg.Rectangle()
        vp.x, vp.y, vp.width, vp.height = 0, 0, w, h
        self._svg_handle.render_document(cr, vp)

    def draw_stick(self, _area, cr, w, h, k):
        st = self.state
        R, C = min(w, h) / 2 - 8, (w / 2, h / 2)
        cr.set_source_rgba(1, 1, 1, .05)
        cr.arc(C[0], C[1], R + 6, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(.5, .55, .62, .6)
        cr.set_line_width(1)
        cr.arc(C[0], C[1], R, 0, 2 * math.pi)
        cr.stroke()
        cr.move_to(C[0] - R, C[1])
        cr.line_to(C[0] + R, C[1])
        cr.move_to(C[0], C[1] - R)
        cr.line_to(C[0], C[1] + R)
        cr.stroke()
        if self.trace_on.get_active():
            cr.set_source_rgba(.21, .76, .42, .9)
            cr.set_line_width(1.5)
            for i, m in enumerate(self.range[k]):
                if m:
                    cr.new_sub_path()
                    cr.arc_negative(C[0], C[1], min(m, 1.1) * R, -i / BINS * 2 * math.pi,
                                    -(i + 1) / BINS * 2 * math.pi)
            cr.stroke()
        if not st:
            return
        o = 0 if k == "l" else 2
        raw, out = st["raw"]["sticks"][o:o + 2], st["out"]["sticks"][o:o + 2]
        cr.set_source_rgb(.55, .58, .63)
        cr.arc(C[0] + raw[0] * R, C[1] - raw[1] * R, 5, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgb(.9, 0, .18)
        cr.arc(C[0] + out[0] * R, C[1] - out[1] * R, 6, 0, 2 * math.pi)
        cr.fill()

    def draw_imu(self, area, cr, w, h):
        st = self.state
        imu = st["out"].get("imu") if st else None
        layout = area.create_pango_layout("")
        fg = area.get_color()
        if not imu:
            a = st.get("adapter") if st else None
            layout.set_text("No motion data in XInput mode." if a and a.get("gyro") is False
                            else "No motion data (gyro off, or no controller).", -1)
            layout.set_width(int(w * Pango.SCALE))
            layout.set_wrap(Pango.WrapMode.WORD)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, .6)
            cr.move_to(0, 0)
            from gi.repository import PangoCairo
            PangoCairo.show_layout(cr, layout)
            return
        from gi.repository import PangoCairo
        names = ["Accel X", "Accel Y", "Accel Z", "Gyro X", "Gyro Y", "Gyro Z"]
        rowh = h / 6
        for i, name in enumerate(names):
            v = imu[i]
            mx = 8192 if i < 3 else 6000
            y = i * rowh
            layout.set_text(f"{name}  {v}", -1)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, .7)
            cr.move_to(0, y)
            PangoCairo.show_layout(cr, layout)
            by = y + rowh * .55
            cr.set_source_rgba(fg.red, fg.green, fg.blue, .1)
            cr.rectangle(0, by, w, 8)
            cr.fill()
            p = max(-1.0, min(1.0, v / mx)) * w / 2
            cr.set_source_rgb(.9, 0, .18)
            cr.rectangle(w / 2 + min(0, p), by, abs(p), 8)
            cr.fill()

    # ------------------------------------------------------------------ Output & rumble page
    def build_output(self):
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(title="Virtual controller")
        g.add(self.combo_row("Present to games as", "Switch Pro keeps gyro and HD rumble in Steam", ("output",),
                             [("switchpro", "Switch Pro"), ("xbox", "Xbox 360 (no gyro)")]))
        g.add(self.combo_row("Keep virtual pad", "When it should exist", ("persist",),
                             [("adapter", "While D1 plugged in"), ("controller", "While controller on"),
                              ("always", "Always")]))
        g.add(self.spin_row("Idle timeout (s)", "For “While controller on”", ("idle_timeout",), 5, 3600, 5))
        g.add(self.combo_row("Player LED", "Sent to the controller until a game sets its own", ("player_led",),
                             [(1, "1"), (3, "2"), (7, "3"), (15, "4")]))
        g.add(self.combo_row("Capture in Xbox mode", "Also press this button when Capture is held", ("capture_as",),
                             [("", "Nothing")] + [(b, b) for b in BUTTONS if b != "CAPTURE"]))
        page.add(g)
        g = Adw.PreferencesGroup(title="Gyro")
        g.add(self.switch_row("Gyro passthrough", None, ("gyro",)))
        g.add(self.scale_row("Sensitivity", "Scales the turn rate games see", ("gyro_scale",), 0, 3, 0.05,
                             lambda v: f"×{v:.2f}"))
        g.add(self.scale_row("Deadzone", "Ignores tiny movements (stops drift and hand tremor)", ("gyro_deadzone",),
                             0, 300, 5, lambda v: f"{int(v)}", digits=0, cast=int))
        page.add(g)
        g = Adw.PreferencesGroup(title="Rumble")
        g.add(self.switch_row("Rumble enabled", None, ("rumble",)))
        g.add(self.scale_row("Strength", None, ("rumble_strength",), 0, 1, 0.05, lambda v: f"{round(v * 100)}%"))
        r = Adw.ActionRow(title="Test", subtitle="Uses the saved strength")
        for side in ("low", "high", "both"):
            b = Gtk.Button(label=side.capitalize(), valign=Gtk.Align.CENTER)
            b.connect("clicked", lambda *_a, s=side: self.rumble(s))
            r.add_suffix(b)
        g.add(r)
        page.add(g)
        g = Adw.PreferencesGroup(title="Profiles")
        g.add(self.switch_row("Profile hotkey", "Hold Capture and press D-pad left/right to change profile "
                                                "(a short buzz confirms)", ("profile_hotkey",)))
        page.add(g)
        g = Adw.PreferencesGroup(title="Reliability")
        g.add(self.switch_row("Reset the D1 if it stalls", "USB-level reset after about 12 s of silence",
                              ("reset_on_stall",)))
        g.add(self.spin_row("XInput-mode recovery resets", "If the D1 boots as an Xbox pad, reset it this many "
                                                           "times to get Switch mode back",
                            ("xinput_recovery_resets",), 0, 5))
        g.add(self.switch_row("Keep InputPlumber off the controller",
                              "If InputPlumber takes over the virtual controller (it shows up in games as an Xbox "
                              "pad), release it. Other controllers are left to InputPlumber.",
                              ("release_from_inputplumber",)))
        page.add(g)
        return page

    # ------------------------------------------------------------------ Sticks page
    def build_sticks(self):
        page = Adw.PreferencesPage()
        for side in ("left", "right"):
            g = Adw.PreferencesGroup(title=f"{side.capitalize()} stick")
            g.add(self.scale_row("Inner deadzone", None, ("sticks", side, "deadzone"), 0, 0.4, 0.01,
                                 lambda v: f"{v:.2f}"))
            g.add(self.scale_row("Outer edge", None, ("sticks", side, "outer"), 0.6, 1, 0.01, lambda v: f"{v:.2f}"))
            g.add(self.scale_row("Response curve", "1 = linear, above 1 = finer near the centre",
                                 ("sticks", side, "curve"), 0.5, 2.5, 0.05, lambda v: f"{v:.2f}"))
            g.add(self.switch_row("Invert X", None, ("sticks", side, "invert_x")))
            g.add(self.switch_row("Invert Y", None, ("sticks", side, "invert_y")))
            page.add(g)
        g = Adw.PreferencesGroup(title="Calibration")
        self.cal_row = Adw.ActionRow(title="Calibration")
        self.cal_btns = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self.cal_row.add_suffix(self.cal_btns)
        g.add(self.cal_row)
        page.add(g)
        self._cal_key = None
        return page

    def update_calibration(self, st):
        c = (self.cfg or {}).get("calibration") or {}
        custom = bool(c.get("left") or c.get("right"))
        w = st.get("wizard") or {"stage": "idle"}
        stage = w["stage"]
        if stage == "idle":
            self.cal_row.set_title("Using your custom calibration" if custom
                                   else "Using the controller's own calibration")
            self.cal_row.set_subtitle("Recalibrate if a stick drifts or can't reach its edge")
        elif stage == "center":
            self.cal_row.set_title("Step 1: let go of both sticks")
            self.cal_row.set_subtitle(f"Then press Next ({w.get('samples', 0)} samples)")
        else:
            self.cal_row.set_title("Step 2: rotate both sticks slowly round the edge 3 times")
            self.cal_row.set_subtitle("Then press Finish")
        key = (stage, custom)
        if key == self._cal_key:
            return
        self._cal_key = key
        while (ch := self.cal_btns.get_first_child()):
            self.cal_btns.remove(ch)
        btns = {"idle": [("Calibrate sticks", "start", True)] + ([("Reset to controller's own", "reset", False)]
                                                                  if custom else []),
                "center": [("Next", "next", True), ("Cancel", "cancel", False)],
                "range": [("Finish", "next", True), ("Cancel", "cancel", False)]}[stage]
        for label, action, primary in btns:
            b = Gtk.Button(label=label)
            if primary:
                b.add_css_class("suggested-action")
            b.connect("clicked", lambda *_a, act=action: self.calibrate(act))
            self.cal_btns.append(b)

    def calibrate(self, action):
        def done(j):
            if not j.get("ok"):
                self.toast(j.get("error", "Calibration failed"))
                return
            if action == "reset" or (action == "next" and j["wizard"]["stage"] == "idle"):
                self.toast("Calibration saved")
                self.reload_config()
        in_background(lambda: self.api.post("/api/calibrate", {"action": action}), done)

    # ------------------------------------------------------------------ Buttons page
    def build_buttons(self):
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(title="Shift layer",
                                 description="Hold the shift button to give every other button a second job "
                                             "(the “With shift” column below), like Steam Input's mode shift.")
        g.add(self.combo_row("Shift button", "Games don't see it while it acts as shift", ("shift", "button"),
                             [("", "None")] + [(b, b) for b in BUTTONS]))
        g.add(self.switch_row("A quick tap still sends it", "Press and release shift on its own and it acts as "
                                                            "its normal button", ("shift", "tap_passes")))
        page.add(g)
        self.remap_group = Adw.PreferencesGroup(
            title="Remap", description="Each physical button sends the button you pick, or plays a macro (▶). "
                                       "Toggle: one press holds it down, the next press releases it.")
        presets = Gtk.Box(spacing=6)
        for label, m in (("As labelled", {}), ("Swap A/B and X/Y", {"A": "B", "B": "A", "X": "Y", "Y": "X"})):
            b = Gtk.Button(label=label)
            b.add_css_class("flat")
            b.connect("clicked", lambda *_a, mm=m: self.preset(mm))
            presets.append(b)
        self.remap_group.set_header_suffix(presets)
        page.add(self.remap_group)
        self.remap_rows = []
        self.sg_send = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.sg_shift = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        g = Adw.PreferencesGroup(title="Turbo")
        g.add(self.spin_row("Turbo rate (presses/s)", "For buttons with Turbo ticked", ("turbo_hz",), 2, 30))
        page.add(g)
        return page

    def targets(self):
        ms = list(((self.cfg or {}).get("macros") or {}).keys())
        return [("", "(disabled)")] + [(b, b) for b in BUTTONS] + [("macro:" + m, "▶ " + m) for m in ms]

    def rebuild_remap(self):
        for r in self.remap_rows:
            self.remap_group.remove(r)
        self.remap_rows = []
        targets = self.targets()
        shift_targets = [("=", "(same as normal)")] + targets
        remap = self.cfg.get("remap") or {}
        smap = (self.cfg.get("shift") or {}).get("map") or {}
        turbo, toggle = set(self.cfg.get("turbo") or []), set(self.cfg.get("toggle") or [])
        head = Adw.ActionRow(title="Physical button", activatable=False)
        head.add_css_class("dim-label")
        for text, sg in (("Sends", self.sg_send), ("With shift held", self.sg_shift)):
            lab = Gtk.Label(label=text, xalign=0)
            sg.add_widget(lab)
            head.add_suffix(lab)
        for text in ("Toggle", "Turbo"):
            head.add_suffix(Gtk.Label(label=text, width_chars=6))
        self.remap_group.add(head)
        self.remap_rows.append(head)
        for b in BUTTONS:
            row = Adw.ActionRow(title=b)
            cur = remap.get(b, b)
            dd = Gtk.DropDown.new_from_strings([l for _v, l in targets])
            dd.set_valign(Gtk.Align.CENTER)
            dd.set_selected(next((i for i, (v, _l) in enumerate(targets) if v == cur), 0))
            dd.connect("notify::selected", self.on_remap, b, targets)
            self.sg_send.add_widget(dd)
            sc = smap.get(b, "=")
            sdd = Gtk.DropDown.new_from_strings([l for _v, l in shift_targets])
            sdd.set_valign(Gtk.Align.CENTER)
            sdd.set_selected(next((i for i, (v, _l) in enumerate(shift_targets) if v == sc), 0))
            sdd.connect("notify::selected", self.on_shift_map, b, shift_targets)
            self.sg_shift.add_widget(sdd)
            tg = Gtk.CheckButton(active=b in toggle, valign=Gtk.Align.CENTER, tooltip_text="Toggle")
            tg.connect("toggled", self.on_list_flag, "toggle", b)
            tb = Gtk.CheckButton(active=b in turbo, valign=Gtk.Align.CENTER, tooltip_text="Turbo")
            tb.connect("toggled", self.on_list_flag, "turbo", b)
            for wdg in (dd, sdd):
                row.add_suffix(wdg)
            for wdg in (tg, tb):
                box = Gtk.Box(width_request=58, halign=Gtk.Align.CENTER)
                wdg.set_halign(Gtk.Align.CENTER)
                wdg.set_hexpand(True)
                box.append(wdg)
                row.add_suffix(box)
            self.remap_group.add(row)
            self.remap_rows.append(row)

    def on_remap(self, dd, _p, b, targets):
        if self.loading:
            return
        v = targets[dd.get_selected()][0]
        rm = self.cfg.setdefault("remap", {})
        if v == b:
            rm.pop(b, None)
        else:
            rm[b] = v
        self.schedule_save()

    def on_shift_map(self, dd, _p, b, targets):
        if self.loading:
            return
        v = targets[dd.get_selected()][0]
        sm = self.cfg.setdefault("shift", {}).setdefault("map", {})
        if v == "=":
            sm.pop(b, None)
        else:
            sm[b] = v
        self.schedule_save()

    def on_list_flag(self, chk, key, b):
        if self.loading:
            return
        s = set(self.cfg.get(key) or [])
        (s.add if chk.get_active() else s.discard)(b)
        self.cfg[key] = [x for x in BUTTONS if x in s]
        self.schedule_save()

    def preset(self, m):
        rm = {k: v for k, v in (self.cfg.get("remap") or {}).items() if v.startswith("macro:")}
        rm.update(m)
        self.cfg["remap"] = rm
        self.loading = True
        self.rebuild_remap()
        self.loading = False
        self.schedule_save()

    # ------------------------------------------------------------------ Macros page
    def build_macros(self):
        self.macro_page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(
            title="Macros",
            description="A macro plays a sequence of button presses. Assign it on the Buttons page (pick a ▶ "
                        "entry). One step per line: buttons joined with +, then how long to hold them in ms, "
                        "e.g. “A+B 50”. Use “- 100” for a pause. Record captures what you press on the "
                        "controller, with your timing.\n\nOnce: plays through once per press. While held: "
                        "loops while you hold the button. Toggle loop: press to start looping, press again "
                        "to stop.")
        add = Gtk.Button(label="Add macro", valign=Gtk.Align.CENTER)
        add.add_css_class("suggested-action")
        add.connect("clicked", lambda *_: self.add_macro())
        g.set_header_suffix(add)
        self.macro_page.add(g)
        self.macro_groups = []
        return self.macro_page

    def rebuild_macros(self):
        for g in self.macro_groups:
            self.macro_page.remove(g)
        self.macro_groups = []
        self.recording_box = None
        for name, m in (self.cfg.get("macros") or {}).items():
            self.macro_groups.append(self.macro_group(name, m))
            self.macro_page.add(self.macro_groups[-1])

    def macro_group(self, name, m):
        g = Adw.PreferencesGroup(title=GLib.markup_escape_text(name))
        g.macro_name = name
        name_row = Adw.EntryRow(title="Name", text=name, show_apply_button=True)
        name_row.connect("apply", lambda r: self.rename_macro(g, r.get_text().strip()))
        g.add(name_row)
        modes = [("once", "Once"), ("hold", "While held"), ("toggle", "Toggle loop")]
        mode_row = Adw.ComboRow(title="Mode", model=Gtk.StringList.new([l for _v, l in modes]))
        mode_row.set_selected(next((i for i, (v, _l) in enumerate(modes) if v == m.get("mode", "once")), 0))

        def mode_changed(r, _p):
            if not self.loading:
                self.cfg["macros"][g.macro_name]["mode"] = modes[r.get_selected()][0]
                self.schedule_save()
        mode_row.connect("notify::selected", mode_changed)
        g.add(mode_row)
        tv = Gtk.TextView(monospace=True, top_margin=8, bottom_margin=8, left_margin=10, right_margin=10)
        tv.get_buffer().set_text(steps_to_text(m.get("steps")))
        sw = Gtk.ScrolledWindow(child=tv, min_content_height=120, margin_top=12)
        sw.add_css_class("card")
        g.add(sw)
        info = Gtk.Label(xalign=0, margin_top=6)
        info.add_css_class("caption")
        g.add(info)

        def check(save):
            buf = tv.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            try:
                steps = text_to_steps(g.macro_name, text)
            except ValueError as e:
                info.set_label(str(e))
                info.add_css_class("error")
                return
            info.remove_css_class("error")
            info.set_label(f"{len(steps)} steps, {sum(s['ms'] for s in steps)} ms total")
            if save and not self.loading:
                self.cfg["macros"][g.macro_name]["steps"] = steps
                self.schedule_save(600)
        tv.get_buffer().connect("changed", lambda *_: check(True))
        check(False)
        g.textview = tv
        g.info = info
        btns = Gtk.Box(spacing=6, margin_top=6)
        rec = Gtk.Button(label="● Record")
        rec.connect("clicked", lambda *_: self.toggle_record(g, rec))
        btns.append(rec)
        spacer = Gtk.Box(hexpand=True)
        btns.append(spacer)
        dl = Gtk.Button(label="Delete")
        dl.add_css_class("destructive-action")
        dl.connect("clicked", lambda *_: self.delete_macro(g.macro_name))
        btns.append(dl)
        g.add(btns)
        return g

    def add_macro(self):
        ms = self.cfg.setdefault("macros", {})
        i = len(ms) + 1
        while f"Macro {i}" in ms:
            i += 1
        ms[f"Macro {i}"] = {"mode": "once", "steps": [{"buttons": ["A"], "ms": 50}, {"buttons": [], "ms": 50},
                                                      {"buttons": ["B"], "ms": 50}]}
        self._macros_changed()

    def _macros_changed(self):
        self.loading = True
        self.rebuild_macros()
        self.rebuild_remap()
        self.loading = False
        self.schedule_save(0)

    def _retarget(self, fn):
        """Apply fn(macro_name) -> new name or None to every button that plays a macro."""
        for table in (self.cfg.setdefault("remap", {}), self.cfg.setdefault("shift", {}).setdefault("map", {})):
            for b, t in list(table.items()):
                if t and t.startswith("macro:"):
                    n = fn(t[6:])
                    if n is None:
                        table.pop(b)
                    else:
                        table[b] = "macro:" + n

    def rename_macro(self, g, new):
        old = g.macro_name
        ms = self.cfg.get("macros") or {}
        if not new or new == old:
            return
        if new in ms:
            self.toast(f"There's already a macro called “{new}”")
            return
        self.cfg["macros"] = {(new if k == old else k): v for k, v in ms.items()}
        self._retarget(lambda n: new if n == old else n)
        self._macros_changed()

    def delete_macro(self, name):
        self.cfg.get("macros", {}).pop(name, None)
        self._retarget(lambda n: None if n == name else n)
        self._macros_changed()

    def toggle_record(self, g, btn):
        if self.recording_box is g:
            def stopped(j):
                self.recording_box = None
                btn.set_label("● Record")
                btn.remove_css_class("destructive-action")
                if j.get("ok") and j.get("steps"):
                    g.textview.get_buffer().set_text(steps_to_text(j["steps"]))
                else:
                    self.toast(j.get("error") or "Nothing was pressed")
            in_background(lambda: self.api.post("/api/macro", {"action": "stop"}), stopped)
            return
        if self.recording_box:
            self.toast("Already recording another macro")
            return

        def started(j):
            if j.get("ok"):
                self.recording_box = g
                btn.set_label("■ Stop")
                btn.add_css_class("destructive-action")
                g.info.set_label("Recording… press buttons on the controller (timing starts at your first press)")
        in_background(lambda: self.api.post("/api/macro", {"action": "start"}), started)

    def update_recording(self, st):
        rec = (st.get("proc") or {}).get("recording")
        if self.recording_box and rec:
            self.recording_box.info.set_label(
                f"Recording… {rec['steps']} steps so far" if rec.get("started")
                else "Recording… press buttons on the controller (timing starts at your first press)")

    # ------------------------------------------------------------------ Adapter page
    def build_adapter(self):
        page = Adw.PreferencesPage()
        self.rules_group = Adw.PreferencesGroup(
            title="Adapter match rules",
            description="mobad takes exclusive control of USB devices matching an enabled rule. “Known port "
                        "only” means the rule only applies on a USB port where the D1 has already been seen in "
                        "Switch mode, so a real Xbox pad elsewhere is left alone.")
        add = Gtk.Button(label="Add rule", valign=Gtk.Align.CENTER)
        add.connect("clicked", lambda *_: self.add_rule({"name": "New rule", "vid": "0000", "pid": "0000",
                                                         "kind": "auto", "enabled": False}))
        self.rules_group.set_header_suffix(add)
        page.add(self.rules_group)
        self.rule_rows = []
        g = Adw.PreferencesGroup()
        self.ports_row = Adw.ActionRow(title="Ports seen with the D1")
        fb = Gtk.Button(label="Forget", valign=Gtk.Align.CENTER)
        fb.connect("clicked", lambda *_: self.forget_ports())
        self.ports_row.add_suffix(fb)
        g.add(self.ports_row)
        page.add(g)
        self.usb_group = Adw.PreferencesGroup(title="USB devices right now",
                                              description="Plug the D1 in and refresh. “Use” adds a match rule "
                                                          "for that device.")
        rb = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Refresh")
        rb.connect("clicked", lambda *_: self.refresh_usb())
        self.usb_group.set_header_suffix(rb)
        page.add(self.usb_group)
        self.usb_rows = []
        return page

    def rebuild_rules(self):
        for r in self.rule_rows:
            self.rules_group.remove(r)
        self.rule_rows = []
        for i, rule in enumerate(self.cfg.get("devices") or []):
            self.rule_rows.append(self.rule_row(i, rule))
            self.rules_group.add(self.rule_rows[-1])
        ports = self.cfg.get("learned_ports") or []
        self.ports_row.set_subtitle(", ".join(ports) or "none yet")

    def rule_row(self, i, rule):
        ex = Adw.ExpanderRow(title=GLib.markup_escape_text(rule.get("name") or "(unnamed)"),
                             subtitle=f"{rule.get('vid')}:{rule.get('pid')} · {rule.get('kind', 'auto')}")
        sw = Gtk.Switch(active=rule.get("enabled", True), valign=Gtk.Align.CENTER)
        sw.connect("notify::active", lambda s, _p: self.edit_rule(i, "enabled", s.get_active()))
        ex.add_suffix(sw)
        for key, title in (("name", "Name"), ("vid", "Vendor ID (hex)"), ("pid", "Product ID (hex)")):
            e = Adw.EntryRow(title=title, text=str(rule.get(key) or ""), show_apply_button=True)
            e.connect("apply", lambda r, k=key: self.edit_rule(i, k, r.get_text().strip().lower() if k != "name"
                                                               else r.get_text().strip(), rebuild=True))
            ex.add_row(e)
        kinds = ["switch", "xinput", "auto"]
        kr = Adw.ComboRow(title="Mode", model=Gtk.StringList.new(kinds))
        kr.set_selected(kinds.index(rule.get("kind", "auto")) if rule.get("kind") in kinds else 2)
        kr.connect("notify::selected", lambda r, _p: self.edit_rule(i, "kind", kinds[r.get_selected()], rebuild=True))
        ex.add_row(kr)
        lp = Adw.SwitchRow(title="Known port only", active=bool(rule.get("learned_port_only")))
        lp.connect("notify::active", lambda r, _p: self.edit_rule(i, "learned_port_only", r.get_active()))
        ex.add_row(lp)
        dr = Adw.ButtonRow(title="Delete rule")
        dr.add_css_class("destructive-action")
        dr.connect("activated", lambda *_: self.delete_rule(i))
        ex.add_row(dr)
        return ex

    def edit_rule(self, i, key, value, rebuild=False):
        if self.loading:
            return
        self.cfg["devices"][i][key] = value
        if rebuild:
            self.loading = True
            self.rebuild_rules()
            self.loading = False
        self.schedule_save(0)

    def delete_rule(self, i):
        self.cfg["devices"].pop(i)
        self.loading = True
        self.rebuild_rules()
        self.loading = False
        self.schedule_save(0)

    def add_rule(self, rule):
        self.cfg.setdefault("devices", []).append(rule)
        self.loading = True
        self.rebuild_rules()
        self.loading = False
        self.rule_rows[-1].set_expanded(True)
        self.schedule_save(0)
        self.toast(f"Rule added: {rule['name']}")

    def forget_ports(self):
        self.cfg["learned_ports"] = []
        self.ports_row.set_subtitle("none yet")
        self.schedule_save(0)

    def refresh_usb(self):
        def got(devs):
            for r in self.usb_rows:
                self.usb_group.remove(r)
            self.usb_rows = []
            for d in devs:
                ifs = ", ".join(f"{x['class']}/{x['subclass']}/{x['protocol']}" + (f" ({x['driver']})" if x.get("driver")
                                                                                    else "")
                                for x in d.get("interfaces") or [])
                row = Adw.ActionRow(title=GLib.markup_escape_text(f"{d['manufacturer']} {d['product']}".strip()
                                                                  or d["ids"]),
                                    subtitle=GLib.markup_escape_text(f"{d['ids']} · port {d['port']} · {ifs}"))
                b = Gtk.Button(label="Use", valign=Gtk.Align.CENTER)
                b.connect("clicked", lambda *_a, dd=d: self.add_rule({
                    "name": dd.get("product") or dd["ids"], "vid": dd["vid"], "pid": dd["pid"], "kind": "auto",
                    "enabled": True, "learned_port_only": False}))
                row.add_suffix(b)
                self.usb_group.add(row)
                self.usb_rows.append(row)
        in_background(lambda: self.api.get("/api/usb"), got, lambda e: self.toast(f"Couldn't list USB devices: {e}"))

    # ------------------------------------------------------------------ Log page
    def build_log(self):
        self.log_view = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                     top_margin=12, bottom_margin=12, left_margin=14, right_margin=14)
        self.log_scroll = Gtk.ScrolledWindow(child=self.log_view, vexpand=True)
        return self.log_scroll

    def refresh_log(self):
        def got(lines):
            adj = self.log_scroll.get_vadjustment()
            at_end = adj.get_value() + adj.get_page_size() >= adj.get_upper() - 20
            text = "\n".join(lines)
            buf = self.log_view.get_buffer()
            if buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False) != text:
                buf.set_text(text)
                if at_end:
                    GLib.idle_add(lambda: adj.set_value(adj.get_upper()) or False)
        in_background(lambda: self.api.get("/api/log"), got)


class App(Adw.Application):
    def __init__(self, port):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.port = port

    def do_startup(self):
        Adw.Application.do_startup(self)
        prov = Gtk.CssProvider()
        prov.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        win = self.get_active_window() or Window(self, Api(self.port))
        win.present()


def main(port=None):
    return App(port or default_port()).run([])
