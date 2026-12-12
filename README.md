# mobad – Mobapad D1 + Pro2-HD driver for Bazzite

A userspace driver that takes exclusive control of the **Mobapad D1** USB adapter and presents a
rock-steady **virtual Nintendo Switch Pro Controller** (gyro, HD rumble, player LEDs) to Steam and
games. Your Pro2-HD stays paired to the D1 over Bluetooth, and its Switch 2 pairing is left alone.

## Why this exists

The point is to use **one controller with both a Nintendo Switch 2 and a Bazzite/SteamOS PC**. The
Mobapad Chitu 2 / Pro2-HD stays paired to the Switch 2 as normal, and is also paired to the D1 USB
adapter in the PC. You can switch between the two without re-pairing. mobad makes the PC side
dependable: the D1 is unreliable on Linux by itself (see below), so mobad takes it over and gives
Steam and games one stable controller.

Tested on **Bazzite** (Deck edition). It should work on SteamOS too, since it uses only systemd,
Python and standard kernel interfaces, but **SteamOS itself hasn't been tested**.

| Live view and button test | Remapping, shift layer and macros |
|---|---|
| ![The Live page: a picture of the controller lighting up as buttons are pressed, with a button test checklist and recent presses](docs/screenshots/live.png) | ![The Buttons page: shift layer settings and a remap table with macro, toggle and turbo options](docs/screenshots/buttons.png) |

*Screenshots use mobad's simulated controller.*

## Why the D1 is flaky on Linux, and what mobad does about it

The D1 decides at plug-in whether it should act as an XInput pad, a Switch Pro Controller or an
Android pad, based on how the host talks to it. On Linux, three things talk to it at once:
`hid-nintendo`, Steam (via hidraw) and sometimes `xpad`. That cross-talk confuses the D1's
auto-detection, and when it drops or re-enumerates, games lose the controller.

mobad:

1. **Owns the dongle at the USB level** (usbfs). It detaches every kernel driver from the D1 and
   does the Switch Pro USB handshake itself, right away, so the D1 settles in Switch mode. Nothing
   else can talk to it.
2. **Decouples the dongle from what games see.** Games see a virtual Pro Controller (uhid,
   057e:2009 over "Bluetooth"). mobad answers all of `hid-nintendo`'s and Steam's protocol requests
   itself, so the virtual pad never depends on the D1's handshake. It also stays in place while the
   D1 reconnects, so games don't lose it.
3. **Watchdog and recovery.** It keeps the D1 alive, re-initialises the controller when input
   resumes, resets the D1 on the USB bus if it stalls, and, if the D1 boots as an Xbox pad, resets it
   to retry Switch mode. If that fails, it falls back to reading it in XInput mode (no gyro).
4. **Settings app** (native GTK4/libadwaita) with a live view, remapping, turbo, deadzones,
   response curve, stick calibration wizard, rumble strength, an Xbox 360 output mode, and USB
   device matching. Changes apply as you make them. The Live page has a picture of the controller that lights up as you press
   buttons, plus a button test checklist and a stick range/circularity trace.
5. **Profiles.** Remaps, turbo, sticks, gyro and rumble settings are saved per profile. Switch from
   the app's header bar, or on the controller by holding Capture and pressing D-pad left/right
   (a short buzz confirms). Gyro sensitivity and a gyro deadzone are per profile too.
6. **Macros, shift layer and toggle buttons.** Macros play a sequence of presses (type the steps or
   record them from the controller) once per press, looping while held, or as a toggled loop.
   A shift button gives every other button a second job while held (a quick tap still sends it).
   Toggle buttons latch on with one press and off with the next. All of these are set on the
   Buttons and Macros pages; shift and toggle settings are per profile, macros are shared.

No packages are layered. The driver uses only Python's standard library. The settings app uses
GTK4, libadwaita and librsvg through PyGObject, which Bazzite (and most desktop distros) already
ship. Everything installs into `/usr/local` and `/etc`, which are writable on Bazzite.

## Install

```bash
git clone <this repo's URL> mobad && cd mobad
./install.sh          # asks for sudo
```

Then open **mobad** from the app menu, or run `mobad ui`. Run `mobad status` for a
terminal summary.

### First run, step by step

1. Plug in the D1 and turn on the Pro2-HD **in its PC/Bluetooth mode** (the mode you pair to the D1).
   If needed, pair it to the D1: hold the D1's button until it flashes, then put the controller in
   pairing mode.
2. On the **Live** tab you should see *adapter: switch*, *controller: connected* and *virtual: Pro
   Controller*. Press buttons and move the sticks to check them.
3. In Steam → Settings → Controller, the pad appears as a **Pro Controller**. Turn on Steam Input
   for it as usual. Gyro works in Steam's gyro settings.

### If the D1 isn't detected

The default rules expect the D1 to show up as `057e:2009` (Switch Pro mode) or `045e:028e`
(XInput mode). If yours uses different IDs, collect diagnostics:

```bash
sudo systemctl stop mobad
sudo mobad probe          # re-plug the D1 and turn the controller on while it watches
sudo systemctl start mobad
```

This writes a new `/tmp/mobad-probe-*.txt` (the exact name is printed at the end), which shows
exactly how the D1 enumerates, whether it changes modes, and its raw reports. You can also go to the
**Adapter** tab, press Refresh with the D1 plugged in, and press **Use** on its row to add a rule.

## Settings worth knowing

| Setting | What it does |
|---|---|
| Present to games as | **Switch Pro** (gyro and HD rumble, best with Steam) or **Xbox 360** (for non-Steam games that only understand XInput; buttons are mapped by position) |
| Keep virtual pad | *While D1 plugged in* (default), *While controller on* (the pad disappears after the idle timeout), or *Always* |
| Buttons → Swap A/B and X/Y | Xbox-style positions if you prefer them. Steam also has a "Use Nintendo button layout" toggle for Pro Controllers |
| Sticks → Calibrate | Two-step wizard (centre, then rotate). Overrides the controller's own calibration |

The config is stored in `/etc/mobad/config.json`. The service owns it; the app changes it through
the service. Invalid settings are rejected, and the file keeps its last good values. If the file
itself is damaged, the service moves it aside to `config.json.bad-<date>` and starts with the
defaults.

## Security

- The service runs as **root**, because it has to take the D1 away from the kernel and create
  virtual controllers. The systemd unit sandboxes it (read-only system, no access to home folders,
  network limited to this machine).
- Its JSON API listens only on `127.0.0.1` and has **no password**. Any program running on your PC
  can read and change mobad's settings through it, including Flatpak apps, which share the host
  network by default. It can't be reached from other computers.
- Web pages can't use it: the service checks the `Host` header and requires a custom header on every
  change, which a browser won't send for another site.
- mobad never claims keyboards or mice.

## Known issues

These come from the D1 itself. In testing on Bazzite it always came up in **XInput (Xbox 360) mode**,
even after mobad's automatic USB resets, and in that mode it doesn't send everything the
controller has:

- **Capture doesn't work.** Pressing it changes nothing in the D1's report, so there's nothing for
  mobad to read or remap. (Home works.)
- **The rear paddles don't work as separate buttons.** The left paddle arrives as an exact copy of
  **B**, so mobad can't tell the two apart, and the right paddle sends nothing at all.
- **No gyro** in XInput mode either.

All of these should work if the D1 comes up in Switch Pro mode (USB ID 057e:2009), but it never did
in testing, so that's unconfirmed. If you get Switch mode, please open an issue saying what you did.

## Notes and limits

- Only one controller is supported (the first matching adapter).
- **InputPlumber** (Bazzite's controller service) can take over every gamepad when its "manage all
  devices" setting is on, which OpenGamepadUI switches on when it starts. It would then show mobad's
  Pro Controller to games as an Xbox pad, without gyro. mobad watches for this and releases just its
  own controller, leaving InputPlumber to manage any others (Output → Reliability → *Keep InputPlumber
  off the controller*).
- While mobad runs, a **wired genuine Pro Controller** on 057e:2009 is also taken over and re-exposed
  through the virtual pad. Untick the Switch rule on the Adapter tab if you don't want that.
- The service's JSON API (which the app uses) only listens on localhost, port 8765 by default.
- Uninstall: `./uninstall.sh` (your settings in `/etc/mobad` are kept).

## Files

```
mobad.py               CLI: run | probe | status | ui
mobadlib/__init__.py   Package marker
mobadlib/usb.py        usbfs access (claim, interrupt transfers, reset)
mobadlib/switchproto.py Pro Controller protocol, calibration, HD rumble, SPI flash image
mobadlib/backends.py   D1 Switch-mode backend (handshake, watchdog), XInput fallback, simulator
mobadlib/vpro.py       Virtual Pro Controller (uhid)
mobadlib/vxbox.py      Virtual Xbox 360 pad with rumble (uinput)
mobadlib/daemon.py     Device discovery and virtual pad lifecycle
mobadlib/web.py        Local JSON API used by the app
mobadlib/state.py      Remap, shift layer, toggles, macros, sticks and gyro processing
mobadlib/config.py     Settings file, defaults, validation, profiles
mobadlib/linux.py      Kernel interfaces (ioctl numbers, uevent netlink monitor)
mobadlib/inputplumber.py Keeps InputPlumber off mobad's virtual pad (over D-Bus, via busctl)
mobadlib/probe.py      `mobad probe` diagnostics
mobadlib/gui.py        Settings app (GTK4 / libadwaita)
mobadlib/padsvg.py     The controller picture
packaging/mobad.service systemd unit (sandboxed)
packaging/71-mobad.rules udev rule (keeps other programs off the D1's raw HID node)
packaging/io.github.mobad.Mobad.desktop App menu entry
install.sh             Installs into /usr/local and /etc (asks for sudo)
uninstall.sh           Removes it again (keeps /etc/mobad)
LICENSE                MIT license
docs/screenshots/      Screenshots used in this README
Chitu2-Pro-HD.png      Photo of the controller
```

To try the app without hardware, run a simulated service on a spare port and point the app at it:

```bash
echo '{"web_port": 8799}' > /tmp/m.json
python3 mobad.py --config /tmp/m.json run --simulate --no-virtual &
python3 mobad.py ui --port 8799
```

## License

MIT. See [LICENSE](LICENSE).
