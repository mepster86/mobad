"""Native GTK4/libadwaita settings app for mobad.

Runs as the desktop user and talks to the mobad service (which runs as root) over its local JSON API
on 127.0.0.1. Settings apply as soon as they are changed.
"""
import json
import math
import queue
import re
import sys
import threading
import traceback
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
        """POST JSON. HTTP errors come back as the service's JSON reply (with "ok": False), not as exceptions."""
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Mobad-Client": "1"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                j = json.load(e)
            except ValueError:
                j = None
            if not isinstance(j, dict):
                j = {"error": f"HTTP {e.code}"}
            j["ok"] = False
            if e.code == 409:
                j["conflict"] = True
            return j


def _call_back(res, ok, done, failed):
    def back():
        cb = done if ok else failed
        if cb:
            cb(res)
        elif not ok:
            print(f"mobad: background request failed: {res!r}", file=sys.stderr)
        return False
    GLib.idle_add(back)


def _run(fn):
    try:
        return fn(), True
    except Exception as e:  # noqa: BLE001
        return e, False


def in_background(fn, done=None, failed=None):
    """Run fn() off the UI thread, then done(result) or failed(exception) on it."""
    threading.Thread(target=lambda: _call_back(*_run(fn), done, failed), daemon=True).start()


class SerialWorker:
    """Like in_background, but jobs run one after another in the order they were queued. Used for everything
    that writes settings (saves and profile changes), so an older save can never land after a newer change."""

    def __init__(self):
        self.q = queue.Queue()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            fn, done, failed = self.q.get()
            _call_back(*_run(fn), done, failed)

    def __call__(self, fn, done=None, failed=None):
        self.q.put((fn, done, failed))


def as_number(v, lo, hi, default):
    """v as a float in lo..hi, or default if it isn't a usable number."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v)) if math.isfinite(v) else default


def default_port():
    try:
        with open("/etc/mobad/config.json") as f:
            return int(json.load(f).get("web_port", 8765))
    except (OSError, ValueError):
        return 8765


# ----------------------------------------------------------------------------- macro text format
def steps_to_text(steps):
    return "\n".join(f"{'+'.join(s.get('buttons') or []) or '-'} {s.get('ms', 50)}" for s in steps or [])


# a step's time at the end of a line: "50", "50ms", "50 ms", "1.5s" (any letters after the number are checked)
_TIME = re.compile(r"(?:^|(?<=\s))(\d+(?:\.\d*)?|\.\d+)\s*([^\W\d_]*)$")


def text_to_steps(name, text):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        ms = 50
        what = line
        m = _TIME.search(line)
        if m:
            num, unit = float(m.group(1)), m.group(2).lower()
            if unit in ("", "ms"):
                ms = num
            elif unit in ("s", "sec", "secs"):
                ms = num * 1000
            else:
                raise ValueError(f'Line {i}: unknown time unit "{m.group(2)}" (use ms or s, e.g. 50ms or 0.5s)')
            ms = int(round(ms))
            what = line[:m.start()]
        what = what.strip()
        btns = [] if what in ("", "-") or what.lower() == "wait" else [b.strip().upper() for b in what.split("+")]
        for j, b in enumerate(btns):
            if not b:
                raise ValueError(f'Line {i}: missing button {"before" if j == 0 else "after"} "+"')
            if b not in BUTTONS:
                raise ValueError(f'Line {i}: unknown button "{b}"')
        if not 1 <= ms <= 10000:
            raise ValueError(f"Line {i}: time must be 1 ms to 10 s (10000 ms)")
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
        self._save_gen = 0         # bumped to make replies to earlier saves stale
        self._reloading = 0
        self._profile_busy = False
        self.writer = SerialWorker()
        self._online = None
        # live tester state
        self.pad_view = "out"
        self.seen = set()
        self.prev_raw = set()
        self.history = []
        self.range = {"l": [0.0] * BINS, "r": [0.0] * BINS}
        self._svg_key = None
        self._svg_handle = None
        self.recording = None      # name of the macro being recorded into
        self._rec_busy = False     # a start/stop request is in flight

        self.toasts = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toasts.set_child(tv)
        self.set_content(self.toasts)

        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        sw = self.switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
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

        # Narrower windows: page tabs show their icon above the label; narrower still, the Live page's picture
        # and side panel, and its three cards, stack vertically. (Only one breakpoint applies at a time, so the
        # narrow one repeats the medium one's setter.) With breakpoints the window's minimum size must be set
        # explicitly; every page fits in this.
        self.set_size_request(720, 400)
        medium = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1120sp"))
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 960sp"))
        for bp in (medium, narrow):
            bp.add_setter(self.switcher, "policy", Adw.ViewSwitcherPolicy.NARROW)
        for w in (self.live_row, self.live_grid):
            narrow.add_setter(w, "orientation", Gtk.Orientation.VERTICAL)
        self.add_breakpoint(medium)
        self.add_breakpoint(narrow)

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

    def cancel_save(self):
        """Drop a pending save, and ignore the replies to saves already sent."""
        if self._save_src:
            GLib.source_remove(self._save_src)
            self._save_src = None
        self._save_gen += 1

    def _save_now(self):
        self._save_src = None
        if self.cfg is None:
            return False
        body = json.loads(json.dumps(self.cfg))
        body.pop("profiles", None)  # profiles are only changed through /api/profile
        gen = self._save_gen
        self.writer(lambda: self.api.post("/api/config", body), lambda j: self._saved(j, gen),
                    lambda e: gen == self._save_gen and self.toast(f"Couldn't save: {e}"))
        return False

    def flush_save(self):
        """Send a pending save now (it is queued ahead of anything sent after it, e.g. a profile change)."""
        if self._save_src:
            GLib.source_remove(self._save_src)
            self._save_now()

    def _saved(self, j, gen):
        if gen != self._save_gen:
            return  # sent before a profile change or reload: its reply no longer matters
        if j.get("ok"):
            profs = (j.get("config") or {}).get("profiles")
            if isinstance(profs, dict) and self.cfg is not None:
                self.cfg["profiles"] = profs
        elif j.get("conflict"):
            # the active profile changed under us (e.g. the controller's profile hotkey): take the service's
            self.cancel_save()
            self.toast("Profile changed - reloaded")
            self.reload_config(discard=True)
        else:
            err = j.get("error") or "Couldn't save"
            self.cancel_save()
            self.toast(err)
            self.reload_config(discard=True, keep_drafts=err)

    def reload_config(self, then=None, discard=False, keep_drafts=None):
        """Fetch the config and refill every page. Pending edits are sent first unless discard is set.
        keep_drafts: an error message; macro text the user typed is kept (with this error) instead of replaced."""
        if discard:
            self.cancel_save()
        else:
            self.flush_save()
        self._reloading += 1

        def got(c):
            self._reloading -= 1
            if not isinstance(c, dict):
                return failed(ValueError("bad reply"))
            self.cfg = c
            try:
                self.fill(keep_drafts)
            finally:
                if then:
                    then()

        def failed(e):
            self._reloading -= 1
            if self._online:
                self.toast(f"Couldn't load settings: {e}")
                GLib.timeout_add_seconds(3, lambda: self.reload_config(then) and False if self._online
                                         else then and then() and False)
            elif then:
                then()
        # through the writer queue, so it reads the config after any save queued before it
        self.writer(lambda: self.api.get("/api/config"), got, failed)

    def fill(self, keep_drafts=None):
        """Push self.cfg into every widget. One bad value must not stop the rest from being filled."""
        was, self.loading = self.loading, True
        try:
            for f in self.binders + [self.rebuild_remap, lambda: self.rebuild_macros(keep_drafts),
                                     self.rebuild_rules, self.fill_profiles]:
                try:
                    f()
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        finally:
            self.loading = was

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
        self.binders.append(lambda: r.set_value(as_number(self.cget(path), lo, hi, lo)))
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
        self.binders.append(lambda: sc.set_value(as_number(self.cget(path), lo, hi, lo)))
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
                self.reload_config(lambda: self.set_pages_sensitive(bool(self._online)), discard=True)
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
        if (self.cfg and st.get("profile") and st["profile"] != self.cfg.get("active_profile")
                and not self._reloading and not self._profile_busy):
            self.toast(f"Profile: {st['profile']}")
            self.reload_config(discard=True)  # edits still pending belong to the old profile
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
        was, self.loading = self.loading, True
        self.profile_dd.set_model(Gtk.StringList.new(names))
        self.profile_dd.set_selected(names.index(act))
        self.loading = was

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
        if self._profile_busy:
            return
        # Pending edits go out first (the writer queue keeps the order); no new edits until the change is done.
        self.flush_save()
        self._profile_busy = True
        self.set_pages_sensitive(False)

        def finish():
            self._profile_busy = False
            self.set_pages_sensitive(bool(self._online))

        def done(j):
            self.cancel_save()  # replies to saves sent before the change are stale now
            if j.get("ok"):
                self.toast(f"Profile: {j.get('active')}")
            else:
                self.toast(j.get("error") or "Profile change failed")
            self.reload_config(finish, discard=True)

        def failed(e):
            self.toast(f"Profile change failed: {e}")
            self.reload_config(finish, discard=True)
        self.writer(lambda: self.api.post("/api/profile", {"action": action, "name": name, "rename_to": rename_to}),
                    done, failed)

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
        # picture and side panel side by side; a window breakpoint stacks them when the window is narrow
        row = self.live_row = Gtk.Box(spacing=18)
        # small minimum width; the picture is scaled to fit (keeping its shape) in whatever it is given
        self.pad = Gtk.DrawingArea(hexpand=True, content_height=440, content_width=260)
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
        # natural sizes kept within the panel's 300px, so the panel is exactly 300px wide beside the picture
        # and fills the width when stacked under it
        self.proc_box = Adw.WrapBox(child_spacing=6, line_spacing=4, natural_line_length=240,
                                    natural_line_length_unit=Adw.LengthUnit.PX)
        side.append(self.proc_box)
        self.cov_label = Gtk.Label(xalign=0)
        side.append(self.cov_label)
        self.cov_bar = Gtk.LevelBar(min_value=0, max_value=len(BUTTONS))
        side.append(self.cov_bar)
        self.left_label = Gtk.Label(xalign=0, wrap=True, max_width_chars=20)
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
                               "full edge to check its range.", xalign=0, wrap=True, max_width_chars=20)
        note.add_css_class("dim-label")
        side.append(note)
        row.append(side)
        top.append(row)
        outer.append(card(top, "Buttons"))

        # connection / sticks / motion
        grid = self.live_grid = Gtk.Box(spacing=16)
        conn = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True, width_request=200)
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
        grid.get_last_child().set_hexpand(True)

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
        grid.get_last_child().set_hexpand(True)

        self.imu_area = Gtk.DrawingArea(content_height=230, content_width=200, hexpand=True)
        self.imu_area.set_draw_func(self.draw_imu)
        grid.append(card(self.imu_area, "Motion (gyro / accel)"))
        grid.get_last_child().set_hexpand(True)
        outer.append(grid)

        clamp = Adw.Clamp(maximum_size=1200, tightening_threshold=1200, child=outer)
        return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

    def reset_test(self):
        self.seen.clear()
        self.history.clear()
        self.range = {"l": [0.0] * BINS, "r": [0.0] * BINS}
        if self.state:
            self.update_live(self.state)

    def reset_adapter(self):
        in_background(lambda: self.api.post("/api/reconnect", {}),
                      lambda j: self.toast("Adapter reset" if j.get("ok") else j.get("error") or "Reset failed"),
                      lambda e: self.toast(f"Couldn't reset the adapter: {e}"))

    def rumble(self, side):
        in_background(lambda: self.api.post("/api/rumble", {"side": side}),
                      lambda j: None if j.get("ok") else self.toast(j.get("error") or "Rumble failed"),
                      lambda e: self.toast(f"Rumble failed: {e}"))

    def track_input(self, st):
        raw = set(st["raw"].get("buttons") or [])
        remap = (self.cfg or {}).get("remap")
        remap = remap if isinstance(remap, dict) else {}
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
            leds = (self.cfg or {}).get("player_led")  # padsvg copes with odd values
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
        c = (self.cfg or {}).get("calibration")
        c = c if isinstance(c, dict) else {}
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
                self.toast(j.get("error") or "Calibration failed")
                return
            if action == "reset" or (action == "next" and (j.get("wizard") or {}).get("stage") == "idle"):
                self.toast("Calibration saved")
                self.reload_config()
        in_background(lambda: self.api.post("/api/calibrate", {"action": action}), done,
                      lambda e: self.toast(f"Calibration failed: {e}"))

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
        self.sg_toggle = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self.sg_turbo = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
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

        def dict_at(d, k):
            v = d.get(k) if isinstance(d, dict) else None
            return v if isinstance(v, dict) else {}

        def names_at(k):
            v = self.cfg.get(k)
            return {x for x in v if isinstance(x, str)} if isinstance(v, list) else set()
        remap = dict_at(self.cfg, "remap")
        smap = dict_at(dict_at(self.cfg, "shift"), "map")
        turbo, toggle = names_at("turbo"), names_at("toggle")
        head = Adw.ActionRow(title="Physical button", activatable=False)
        head.add_css_class("dim-label")
        # each heading shares a size group with the widgets of its column, so they line up
        for text, sg, xalign in (("Sends", self.sg_send, 0), ("With shift held", self.sg_shift, 0),
                                 ("Toggle", self.sg_toggle, .5), ("Turbo", self.sg_turbo, .5)):
            lab = Gtk.Label(label=text, xalign=xalign)
            sg.add_widget(lab)
            head.add_suffix(lab)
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
            for wdg, sg in ((tg, self.sg_toggle), (tb, self.sg_turbo)):
                box = Gtk.Box(width_request=58, hexpand=False)  # hexpand set: the check's doesn't propagate
                wdg.set_halign(Gtk.Align.CENTER)
                wdg.set_hexpand(True)
                box.append(wdg)
                sg.add_widget(box)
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
        rm = {k: v for k, v in (self.cfg.get("remap") or {}).items() if isinstance(v, str) and v.startswith("macro:")}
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
                        "entry). One step per line: buttons joined with +, then how long to hold them in ms "
                        "(or add s for seconds), e.g. “A+B 50” or “A 1.5s”. Use “- 100” for a pause. Record "
                        "captures what you press on the controller, with your timing.\n\nOnce: plays through "
                        "once per press. While held: loops while you hold the button. Toggle loop: press to "
                        "start looping, press again to stop.")
        add = Gtk.Button(label="Add macro", valign=Gtk.Align.CENTER)
        add.add_css_class("suggested-action")
        add.connect("clicked", lambda *_: self.add_macro())
        g.set_header_suffix(add)
        self.macro_page.add(g)
        self.macro_groups = []
        return self.macro_page

    def rebuild_macros(self, keep_drafts=None):
        """Rebuild the macro editors from self.cfg. keep_drafts: an error message; editors whose text differs from
        the config keep the user's text and show the error instead of losing it."""
        drafts = {g.macro_name: g.get_text() for g in self.macro_groups} if keep_drafts else {}
        was, self.loading = self.loading, True
        try:
            for g in self.macro_groups:
                self.macro_page.remove(g)
            self.macro_groups = []
            macros = self.cfg.get("macros")
            macros = macros if isinstance(macros, dict) else {}
            for name, m in macros.items():
                g = self.macro_group(name, m if isinstance(m, dict) else {})
                self.macro_groups.append(g)
                self.macro_page.add(g)
                if name in drafts and drafts[name] != g.get_text():
                    g.textview.get_buffer().set_text(drafts[name])  # re-checked; not saved while loading
                    if not g.info.has_css_class("error"):  # (a mistake in the text itself is shown first)
                        g.show_error(keep_drafts)
        finally:
            self.loading = was
        # a recording keeps going across rebuilds, as long as its macro still exists
        if self.recording and self.recording not in macros and not self._rec_busy:
            self.stop_recording(keep=False)
        self.sync_record_buttons()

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
        steps = m.get("steps")
        tv.get_buffer().set_text(steps_to_text(steps if isinstance(steps, list) else []))
        sw = Gtk.ScrolledWindow(child=tv, min_content_height=120, margin_top=12)
        sw.add_css_class("card")
        g.add(sw)
        info = Gtk.Label(xalign=0, margin_top=6, wrap=True)
        info.add_css_class("caption")
        g.add(info)

        def get_text():
            buf = tv.get_buffer()
            return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)

        def show_error(msg):
            info.set_label(msg)
            info.add_css_class("error")

        def check(save):
            try:
                steps = text_to_steps(g.macro_name, get_text())
            except ValueError as e:
                show_error(str(e))
                return
            info.remove_css_class("error")
            info.set_label(f"{len(steps)} steps, {sum(s['ms'] for s in steps)} ms total")
            if save and not self.loading:
                self.cfg["macros"][g.macro_name]["steps"] = steps
                self.schedule_save(600)
        tv.get_buffer().connect("changed", lambda *_: check(True))
        check(False)
        g.textview, g.info, g.get_text, g.show_error, g.check = tv, info, get_text, show_error, check
        btns = Gtk.Box(spacing=6, margin_top=6)
        rec = Gtk.Button(label="● Record")
        rec.connect("clicked", lambda *_: self.toggle_record(g))
        btns.append(rec)
        g.rec_btn = rec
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
        if self.recording == old:
            self.recording = new
        self._retarget(lambda n: new if n == old else n)
        self._macros_changed()

    def delete_macro(self, name):
        if self.recording == name and not self._rec_busy:
            self.stop_recording(keep=False)
        self.cfg.get("macros", {}).pop(name, None)
        self._retarget(lambda n: None if n == name else n)
        self._macros_changed()

    def macro_group_named(self, name):
        return next((g for g in self.macro_groups if g.macro_name == name), None)

    def sync_record_buttons(self):
        for g in self.macro_groups:
            on = g.macro_name == self.recording
            g.rec_btn.set_label("■ Stop" if on else "● Record")
            (g.rec_btn.add_css_class if on else g.rec_btn.remove_css_class)("destructive-action")
            if on:
                g.info.remove_css_class("error")
                g.info.set_label("Recording… press buttons on the controller (timing starts at your first press)")

    def toggle_record(self, g):
        if self._rec_busy:
            return
        if self.recording == g.macro_name:
            self.stop_recording()
        elif self.recording:
            self.toast("Already recording another macro")
        else:
            self.start_recording(g.macro_name)

    def start_recording(self, name):
        self._rec_busy = True

        def started(j):
            self._rec_busy = False
            if not j.get("ok"):
                self.toast(j.get("error") or "Couldn't start recording")
                return
            self.recording = name
            if self.macro_group_named(name) is None:  # deleted or renamed while starting
                self.stop_recording(keep=False)
            self.sync_record_buttons()

        def failed(e):
            self._rec_busy = False
            self.toast(f"Couldn't start recording: {e}")
        in_background(lambda: self.api.post("/api/macro", {"action": "start"}), started, failed)

    def stop_recording(self, keep=True):
        """Stop the service's recorder. keep: put what was recorded into the macro's editor."""
        name = self.recording
        self._rec_busy = True

        def stopped(j):
            self._rec_busy = False
            self.recording = None
            self.sync_record_buttons()
            if not keep:
                return
            g = self.macro_group_named(name)  # look it up again: the page may have been rebuilt meanwhile
            if g is None:
                return
            if j.get("ok") and j.get("steps"):
                g.textview.get_buffer().set_text(steps_to_text(j["steps"]))
                return
            g.check(False)
            self.toast(j.get("error") or ("Nothing was pressed" if j.get("ok") else "Couldn't stop recording"))

        def failed(e):
            self._rec_busy = False
            self.recording = None
            self.sync_record_buttons()
            self.toast(f"Couldn't stop recording: {e}")
        in_background(lambda: self.api.post("/api/macro", {"action": "stop"}), stopped, failed)

    def update_recording(self, st):
        rec = (st.get("proc") or {}).get("recording")
        g = self.macro_group_named(self.recording) if self.recording else None
        if g and rec:
            g.info.set_label(
                f"Recording… {rec.get('steps', 0)} steps so far" if rec.get("started")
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

    def rebuild_rules(self, expanded=None):
        """expanded: indexes of rules to show expanded; by default the ones expanded now stay expanded."""
        if expanded is None:
            expanded = {i for i, r in enumerate(self.rule_rows) if r.get_expanded()}
        was, self.loading = self.loading, True
        try:
            for r in self.rule_rows:
                self.rules_group.remove(r)
            self.rule_rows = []
            devices = self.cfg.get("devices")
            for i, rule in enumerate(devices if isinstance(devices, list) else []):
                row = self.rule_row(i, rule if isinstance(rule, dict) else {})
                row.set_expanded(i in expanded)
                self.rule_rows.append(row)
                self.rules_group.add(row)
            ports = self.cfg.get("learned_ports")
            ports = [str(p) for p in ports] if isinstance(ports, list) else []
            self.ports_row.set_subtitle(GLib.markup_escape_text(", ".join(ports) or "none yet"))
        finally:
            self.loading = was

    @staticmethod
    def rule_titles(ex, rule):
        ex.set_title(GLib.markup_escape_text(str(rule.get("name") or "(unnamed)")))
        ex.set_subtitle(GLib.markup_escape_text(f"{rule.get('vid')}:{rule.get('pid')} · {rule.get('kind', 'auto')}"))

    def rule_row(self, i, rule):
        ex = Adw.ExpanderRow()
        self.rule_titles(ex, rule)
        sw = Gtk.Switch(active=bool(rule.get("enabled", True)), valign=Gtk.Align.CENTER)
        sw.connect("notify::active", lambda s, _p: self.edit_rule(i, "enabled", s.get_active()))
        ex.add_suffix(sw)
        for key, title in (("name", "Name"), ("vid", "Vendor ID (hex)"), ("pid", "Product ID (hex)")):
            e = Adw.EntryRow(title=title, text=str(rule.get(key) or ""), show_apply_button=True)
            e.connect("apply", lambda r, k=key: self.edit_rule(i, k, r.get_text().strip().lower() if k != "name"
                                                               else r.get_text().strip()))
            ex.add_row(e)
        kinds = ["switch", "xinput", "auto"]
        kr = Adw.ComboRow(title="Mode", model=Gtk.StringList.new(kinds))
        kr.set_selected(kinds.index(rule.get("kind", "auto")) if rule.get("kind") in kinds else 2)
        kr.connect("notify::selected", lambda r, _p: self.edit_rule(i, "kind", kinds[r.get_selected()]))
        ex.add_row(kr)
        lp = Adw.SwitchRow(title="Known port only", active=bool(rule.get("learned_port_only")))
        lp.connect("notify::active", lambda r, _p: self.edit_rule(i, "learned_port_only", r.get_active()))
        ex.add_row(lp)
        dr = Adw.ButtonRow(title="Delete rule")
        dr.add_css_class("destructive-action")
        dr.connect("activated", lambda *_: self.delete_rule(i))
        ex.add_row(dr)
        return ex

    def edit_rule(self, i, key, value):
        if self.loading:
            return
        rule = self.cfg["devices"][i]
        rule[key] = value
        self.rule_titles(self.rule_rows[i], rule)  # update in place, so the row stays open
        self.schedule_save(0)

    def delete_rule(self, i):
        self.cfg["devices"].pop(i)
        open_ = {j if j < i else j - 1 for j, r in enumerate(self.rule_rows) if r.get_expanded() and j != i}
        self.rebuild_rules(open_)
        self.schedule_save(0)

    def add_rule(self, rule):
        self.cfg.setdefault("devices", []).append(rule)
        self.rebuild_rules()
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
        in_background(lambda: self.api.get("/api/log"), got, lambda e: None)  # offline shows the banner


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
