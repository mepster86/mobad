"""The controller picture (a white Chitu 2 Pro HD-style pad) as SVG, coloured to match live input."""

ACCENT = "#e6002d"

_BASE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 400">
<defs>
 <linearGradient id="shell" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset=".7" stop-color="#eef0f3"/><stop offset="1" stop-color="#dde1e6"/></linearGradient>
 <filter id="drop" x="-10%" y="-10%" width="120%" height="130%"><feDropShadow dx="0" dy="6" stdDeviation="8" flood-color="#000" flood-opacity=".45"/></filter>
</defs>
<style>
 .key{fill:#e9ebef;stroke:#b9bfc9;stroke-width:1.2}
 .lbl{font-family:sans-serif;font-weight:600;font-size:13px;fill:#6b7280;text-anchor:middle;dominant-baseline:central}
 .s{font-size:9px}
 .well{fill:#dfe2e7;stroke:#c3c8d0}
 .cap{fill:#3a3f48;stroke:#22262c;stroke-width:1.5}
 .capin{fill:#4a505a}
 .glyph{fill:#6b7280}
 .led{fill:#cdd1d8}
 @DYNAMIC@
</style>
<path id="k_ZL" class="key" d="M92 74 C100 40 140 28 200 34 L204 66 Z"/><text id="t_ZL" class="lbl s" x="150" y="46">ZL</text>
<path id="k_ZR" class="key" d="M508 74 C500 40 460 28 400 34 L396 66 Z"/><text id="t_ZR" class="lbl s" x="450" y="46">ZR</text>
<path id="k_L" class="key" d="M70 100 C80 70 120 56 210 58 L212 76 C150 76 110 84 70 100 Z"/><text id="t_L" class="lbl s" x="130" y="69">L</text>
<path id="k_R" class="key" d="M530 100 C520 70 480 56 390 58 L388 76 C450 76 490 84 530 100 Z"/><text id="t_R" class="lbl s" x="470" y="69">R</text>
<path fill="url(#shell)" stroke="#c9ced6" stroke-width="1.5" filter="url(#drop)" d="M150 72 Q300 60 450 72 C520 78 562 112 576 172 C594 252 590 338 546 364 C506 386 470 362 450 322 C430 286 410 272 380 272 L220 272 C190 272 170 286 150 322 C130 362 94 386 54 364 C10 338 6 252 24 172 C38 112 80 78 150 72 Z"/>
<path fill="#f7f8fa" opacity=".55" d="M150 86 Q300 76 450 86 C505 92 540 118 552 170 C560 210 560 240 556 262 L44 262 C40 240 40 210 48 170 C60 118 95 92 150 86 Z"/>
<circle class="well" cx="172" cy="148" r="40"/>
<g transform="translate(@LX@ @LY@)"><circle id="k_LS" class="cap" cx="172" cy="148" r="27"/><circle class="capin" cx="172" cy="148" r="19"/></g>
<g transform="translate(232 222)">
 <circle class="well" r="40"/>
 <path id="k_UP" class="key" d="M-11 -11 L-11 -34 Q0 -38 11 -34 L11 -11 Z"/><path id="t_UP" class="glyph" d="M-5 -24 L5 -24 L0 -30 Z"/>
 <path id="k_DOWN" class="key" d="M-11 11 L-11 34 Q0 38 11 34 L11 11 Z"/><path id="t_DOWN" class="glyph" d="M-5 24 L5 24 L0 30 Z"/>
 <path id="k_LEFT" class="key" d="M-11 -11 L-34 -11 Q-38 0 -34 11 L-11 11 Z"/><path id="t_LEFT" class="glyph" d="M-24 -5 L-24 5 L-30 0 Z"/>
 <path id="k_RIGHT" class="key" d="M11 -11 L34 -11 Q38 0 34 11 L11 11 Z"/><path id="t_RIGHT" class="glyph" d="M24 -5 L24 5 L30 0 Z"/>
 <rect x="-11" y="-11" width="22" height="22" fill="#e9ebef"/>
</g>
<circle class="well" cx="428" cy="148" r="48" opacity=".6"/>
<circle id="k_X" class="key" cx="428" cy="116" r="15"/><text id="t_X" class="lbl" x="428" y="116">X</text>
<circle id="k_A" class="key" cx="460" cy="148" r="15"/><text id="t_A" class="lbl" x="460" y="148">A</text>
<circle id="k_B" class="key" cx="428" cy="180" r="15"/><text id="t_B" class="lbl" x="428" y="180">B</text>
<circle id="k_Y" class="key" cx="396" cy="148" r="15"/><text id="t_Y" class="lbl" x="396" y="148">Y</text>
<circle class="well" cx="368" cy="222" r="40"/>
<g transform="translate(@RX@ @RY@)"><circle id="k_RS" class="cap" cx="368" cy="222" r="27"/><circle class="capin" cx="368" cy="222" r="19"/></g>
<rect id="k_MINUS" class="key" x="246" y="110" width="22" height="9" rx="4"/>
<path id="k_PLUS" class="key" d="M347 104 h8 v7 h7 v8 h-7 v7 h-8 v-7 h-7 v-8 h7 Z"/>
<rect id="k_CAPTURE" class="key" x="264" y="146" width="18" height="18" rx="4"/><circle id="t_CAPTURE" cx="273" cy="155" r="4.5" fill="#9aa1ad"/>
<circle id="k_HOME" class="key" cx="327" cy="155" r="11"/><path id="t_HOME" d="M321 157 L327 150 L333 157 L333 161 L321 161 Z" fill="#9aa1ad"/>
<rect id="led0" class="led" x="276" y="250" width="8" height="4" rx="1.5"/><rect id="led1" class="led" x="288" y="250" width="8" height="4" rx="1.5"/>
<rect id="led2" class="led" x="300" y="250" width="8" height="4" rx="1.5"/><rect id="led3" class="led" x="312" y="250" width="8" height="4" rx="1.5"/>
@BATTERY@
<text class="lbl s" x="300" y="94" style="letter-spacing:2px;fill:#a3a9b3">MOBAPAD</text>
</svg>"""


def render(on=(), untested=(), sticks=(0, 0, 0, 0), leds=0, battery=None, charging=False):
    """on: buttons drawn pressed; untested: buttons drawn with a dashed outline; sticks: -1..1 (y up)."""
    css = []
    for b in untested:
        if b not in on:
            css.append(f"#k_{b}{{stroke:#e2a93b;stroke-dasharray:3 2;stroke-width:1.6}}")
    for b in on:
        if b in ("LS", "RS"):
            css.append(f"#k_{b}{{stroke:{ACCENT};stroke-width:4}}")
        else:
            css.append(f"#k_{b}{{fill:{ACCENT};stroke:#a30020}}#t_{b}{{fill:#ffffff}}")
    for i in range(4):
        if leds & (1 << i) or leds & (16 << i):
            css.append(f"#led{i}{{fill:#35c26b}}")
    batt = ""
    if battery is not None:
        p = max(0.0, min(1.0, battery / 8))
        col = "#e5484d" if p < .25 else "#e2a93b" if p < .5 else "#35c26b"
        txt = f"{round(p * 100)}%" + (" +" if charging else "")
        batt = (f'<rect x="284" y="196" width="28" height="12" rx="2" fill="none" stroke="#9aa1ad" stroke-width="1.2"/>'
                f'<rect x="312" y="199" width="3" height="6" rx="1" fill="#9aa1ad"/>'
                f'<rect x="286" y="198" width="{24 * p:.1f}" height="8" rx="1" fill="{col}"/>'
                f'<text class="lbl s" x="298" y="219">{txt}</text>')
    lx, ly, rx, ry = sticks
    return (_BASE.replace("@DYNAMIC@", "".join(css)).replace("@BATTERY@", batt)
            .replace("@LX@", f"{lx * 13:.1f}").replace("@LY@", f"{-ly * 13:.1f}")
            .replace("@RX@", f"{rx * 13:.1f}").replace("@RY@", f"{-ry * 13:.1f}"))
