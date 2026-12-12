"""The controller picture: a white Mobapad Chitu 2 Pro HD, coloured to match live input.

Drawn in the coordinates of a 1080x871 front photo of the controller, so positions match the real pad.
"""

import math
import re

ACCENT = "#e6002d"
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_BASE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 871">
<defs>
 <linearGradient id="plate" x1="0" y1="0" x2="0" y2="1">
  <stop offset="0" stop-color="#ffffff"/><stop offset=".75" stop-color="#f6f7f9"/><stop offset="1" stop-color="#eceef2"/>
 </linearGradient>
 <linearGradient id="grip" x1="0" y1="0" x2="0" y2="1">
  <stop offset="0" stop-color="#eef0f4"/><stop offset="1" stop-color="#dde0e7"/>
 </linearGradient>
 <radialGradient id="capg" cx=".45" cy=".4" r=".65">
  <stop offset="0" stop-color="#f3f4f6"/><stop offset="1" stop-color="#d9dce1"/>
 </radialGradient>
 <filter id="drop" x="-10%" y="-10%" width="120%" height="125%">
  <feDropShadow dx="0" dy="10" stdDeviation="14" flood-color="#000" flood-opacity=".45"/>
 </filter>
</defs>
<style>
 .key{fill:#eff1f4;stroke:#c9cdd4;stroke-width:2.5}
 .shoulder{fill:#e4e7ec;stroke:#c4c9d1;stroke-width:2.5}
 .lbl{font-family:sans-serif;font-weight:500;font-size:40px;fill:#7d838d;text-anchor:middle;dominant-baseline:central}
 .s{font-size:24px;font-weight:600}
 .glyph{fill:none;stroke:#7d838d;stroke-width:4;stroke-linecap:round;stroke-linejoin:round}
 .glyphf{fill:#7d838d}
 .ring{fill:#f7f8fa;stroke:#d5d9df;stroke-width:2.5}
 .well{fill:#e2e5ea}
 .cap{fill:url(#capg);stroke:#bfc4cc;stroke-width:2.5}
 .knurl{fill:none;stroke:#c2c7cf;stroke-width:9;stroke-dasharray:2.5 2.5}
 .top{fill:#eceef1;stroke:#d3d7dd;stroke-width:2}
 .recess{fill:#3a3d44;stroke:#3a3d44;stroke-width:9;stroke-linejoin:round}
 .led{stroke:#2b2f36;stroke-width:8;stroke-linecap:round}
 .inert{fill:#f2f3f6;stroke:#c9cdd4;stroke-width:2.5}
 @DYNAMIC@
</style>

<!-- triggers (back) and bumpers (front), peeking above the shell -->
<path id="k_ZL" class="shoulder" d="M140 120 C150 50 230 18 350 22 L356 80 Z"/>
<text id="t_ZL" class="lbl s" x="262" y="44">ZL</text>
<path id="k_ZR" class="shoulder" d="M940 120 C930 50 850 18 730 22 L724 80 Z"/>
<text id="t_ZR" class="lbl s" x="818" y="44">ZR</text>
<path id="k_L" class="shoulder" d="M84 190 C96 110 170 60 352 54 L356 98 C240 98 150 124 100 182 Z"/>
<text id="t_L" class="lbl s" x="222" y="71">L</text>
<path id="k_R" class="shoulder" d="M996 190 C984 110 910 60 728 54 L724 98 C840 98 930 124 980 182 Z"/>
<text id="t_R" class="lbl s" x="858" y="71">R</text>

<!-- shell: matte grips, glossy face plate -->
<path fill="url(#grip)" stroke="#c8ccd4" stroke-width="2.5" filter="url(#drop)" d="M225 90 C420 78 660 78 855 90 C950 96 1000 150 1010 240 C1030 400 1048 570 1040 700 C1032 790 980 830 930 815 C880 800 850 740 810 680 C780 640 740 630 700 630 L380 630 C340 630 300 640 270 680 C230 740 200 800 150 815 C100 830 48 790 40 700 C32 570 50 400 70 240 C80 150 130 96 225 90 Z"/>

<path fill="url(#plate)" stroke="#d8dbe1" stroke-width="2" d="M200 100 C400 86 680 86 880 100 C950 108 985 150 992 230 C1000 330 990 420 960 500 C930 570 880 622 780 630 L300 630 C200 622 150 570 120 500 C90 420 80 330 88 230 C95 150 130 108 200 100 Z"/>

<!-- left stick -->
<circle class="ring" cx="228" cy="268" r="96"/>
<circle class="well" cx="228" cy="268" r="74"/>
<g transform="translate(@LX@ @LY@)">
 <circle id="k_LS" class="cap" cx="228" cy="268" r="68"/>
 <circle class="knurl" cx="228" cy="268" r="62"/>
 <circle class="top" cx="228" cy="268" r="50"/>
</g>

<!-- right stick -->
<circle class="ring" cx="705" cy="447" r="96"/>
<circle class="well" cx="705" cy="447" r="74"/>
<g transform="translate(@RX@ @RY@)">
 <circle id="k_RS" class="cap" cx="705" cy="447" r="68"/>
 <circle class="knurl" cx="705" cy="447" r="62"/>
 <circle class="top" cx="705" cy="447" r="50"/>
</g>

<!-- d-pad: one cross in a dark recess, each direction lights up separately -->
<path class="recess" d="M357 366 H419 V429 H482 V491 H419 V554 H357 V491 H294 V429 H357 Z"/>
<path id="k_UP" class="key" d="M357 430 V374 a8 8 0 0 1 8 -8 h46 a8 8 0 0 1 8 8 V430 Z"/>
<path id="k_DOWN" class="key" d="M357 490 V546 a8 8 0 0 0 8 8 h46 a8 8 0 0 0 8 -8 V490 Z"/>
<path id="k_LEFT" class="key" d="M358 429 H302 a8 8 0 0 0 -8 8 v46 a8 8 0 0 0 8 8 H358 Z"/>
<path id="k_RIGHT" class="key" d="M418 429 H474 a8 8 0 0 1 8 8 v46 a8 8 0 0 1 -8 8 H418 Z"/>
<rect x="356" y="428" width="64" height="64" fill="#eff1f4"/>
<path id="t_UP" class="glyphf" d="M381 392 L395 392 L388 381 Z"/>
<path id="t_DOWN" class="glyphf" d="M381 528 L395 528 L388 539 Z"/>
<path id="t_LEFT" class="glyphf" d="M320 453 L320 467 L309 460 Z"/>
<path id="t_RIGHT" class="glyphf" d="M456 453 L456 467 L467 460 Z"/>

<!-- face buttons -->
<circle id="k_X" class="key" cx="840" cy="200" r="37"/><text id="t_X" class="lbl" x="840" y="201">X</text>
<circle id="k_Y" class="key" cx="765" cy="277" r="37"/><text id="t_Y" class="lbl" x="765" y="278">Y</text>
<circle id="k_A" class="key" cx="915" cy="280" r="37"/><text id="t_A" class="lbl" x="915" y="281">A</text>
<circle id="k_B" class="key" cx="845" cy="355" r="37"/><text id="t_B" class="lbl" x="845" y="356">B</text>

<!-- minus / plus, capture / home -->
<circle id="k_MINUS" class="key" cx="420" cy="175" r="26"/><path id="t_MINUS" class="glyph" d="M409 175 H431"/>
<circle id="k_PLUS" class="key" cx="665" cy="175" r="26"/><path id="t_PLUS" class="glyph" d="M654 175 H676 M665 164 V186"/>
<circle id="k_CAPTURE" class="key" cx="468" cy="275" r="26"/><path id="t_CAPTURE" class="glyph" d="M458 265 h20 v20 h-20 Z M468 275 h0.1"/>
<circle id="k_HOME" class="key" cx="615" cy="275" r="26"/><path id="t_HOME" class="glyph" d="M604 285 V273 L615 263 L626 273 V285 Z"/>

<!-- player LEDs -->
<path id="led0" class="led" d="M534 376 L554 390"/>
<path id="led1" class="led" d="M534 402 L554 416"/>
<path id="led2" class="led" d="M534 428 L554 442"/>
<path id="led3" class="led" d="M534 454 L554 468"/>

<!-- settings + M (handled inside the controller, never reported to the PC) -->
<rect class="inert" x="472" y="568" width="66" height="34" rx="17"/>
<circle cx="505" cy="585" r="8" fill="none" stroke="#7d838d" stroke-width="3.5" stroke-dasharray="4 2.3"/>
<rect class="inert" x="548" y="568" width="66" height="34" rx="17"/>
<text class="lbl s" x="581" y="586">M</text>
@BATTERY@
</svg>"""


def _num(v, lo, hi, default=0.0):
    """v as a float clamped to lo..hi; anything unusable (None, NaN, text) becomes default."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(v):
        return default
    return max(lo, min(hi, v))


def _ids(names):
    """Only names that are plain identifiers can go into the CSS (anything else could break the SVG)."""
    return [b for b in (names or ()) if isinstance(b, str) and _IDENT.fullmatch(b)]


def render(on=(), untested=(), sticks=(0, 0, 0, 0), leds=0, battery=None, charging=False):
    """on: buttons drawn pressed; untested: buttons drawn with a dashed outline; sticks: -1..1 (y up)."""
    on = _ids(on)
    css = []
    for b in _ids(untested):
        if b not in on:
            css.append(f"#k_{b}{{stroke:#e2a93b;stroke-dasharray:9 6;stroke-width:4}}")
    for b in on:
        if b in ("LS", "RS"):
            css.append(f"#k_{b}{{stroke:{ACCENT};stroke-width:9}}")
        else:
            css.append(f"#k_{b}{{fill:{ACCENT};stroke:#a30020}}"
                       f"#t_{b}{{fill:#ffffff;stroke:#ffffff}}")
    leds = int(_num(leds, 0, 255))
    for i in range(4):
        if leds & (1 << i) or leds & (16 << i):
            css.append(f"#led{i}{{stroke:#35c26b}}")
    batt = ""
    if battery is not None:
        p = _num(battery, 0, 8) / 8
        col = "#e5484d" if p < .25 else "#e2a93b" if p < .5 else "#35c26b"
        txt = f"{round(p * 100)}%" + (" ⚡" if charging else "")
        batt = (f'<rect x="510" y="164" width="54" height="24" rx="5" fill="none" stroke="#9aa1ad" stroke-width="2.5"/>'
                f'<rect x="564" y="171" width="5" height="10" rx="2" fill="#9aa1ad"/>'
                f'<rect x="514" y="168" width="{46 * p:.1f}" height="16" rx="3" fill="{col}"/>'
                f'<text class="lbl s" x="540" y="212">{txt}</text>')
    sticks = list(sticks or ())[:4]
    lx, ly, rx, ry = [_num(v, -1.0, 1.0) for v in sticks + [0] * (4 - len(sticks))]
    return (_BASE.replace("@DYNAMIC@", "".join(css)).replace("@BATTERY@", batt)
            .replace("@LX@", f"{lx * 18:.1f}").replace("@LY@", f"{-ly * 18:.1f}")
            .replace("@RX@", f"{rx * 18:.1f}").replace("@RY@", f"{-ry * 18:.1f}"))
