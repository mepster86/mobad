#!/usr/bin/env bash
# Installs mobad on Bazzite (or any systemd Linux). Uses only writable paths: /usr/local and /etc.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || exec sudo "$0" "$@"
cd "$(dirname "$(readlink -f "$0")")"

command -v python3 >/dev/null || { echo "python3 is required"; exit 1; }

echo ">> Installing files"
# Start mobadlib from empty so modules removed or renamed in this version don't linger.
rm -rf /usr/local/lib/mobad/mobadlib
install -d /usr/local/lib/mobad/mobadlib /usr/local/bin /usr/local/share/applications /etc/mobad
install -m 0644 mobadlib/*.py /usr/local/lib/mobad/mobadlib/
install -m 0755 mobad.py /usr/local/lib/mobad/mobad.py
ln -sf /usr/local/lib/mobad/mobad.py /usr/local/bin/mobad
install -m 0644 packaging/mobad.service /etc/systemd/system/mobad.service
install -m 0644 packaging/71-mobad.rules /etc/udev/rules.d/71-mobad.rules
install -m 0644 packaging/io.github.mobad.Mobad.desktop /usr/local/share/applications/io.github.mobad.Mobad.desktop
rm -f /usr/local/share/applications/mobad.desktop  # old name of the desktop entry
printf 'uhid\nuinput\n' > /etc/modules-load.d/mobad.conf
command -v restorecon >/dev/null && restorecon -RF /usr/local/lib/mobad /etc/systemd/system/mobad.service /etc/udev/rules.d/71-mobad.rules \
    /usr/local/share/applications/io.github.mobad.Mobad.desktop /etc/mobad 2>/dev/null || true

echo ">> Loading kernel modules"
modprobe uhid || true
modprobe uinput || true

echo ">> Reloading udev and systemd"
udevadm control --reload
udevadm trigger --subsystem-match=hidraw --action=change || true
systemctl daemon-reload
systemctl enable mobad.service >/dev/null
systemctl restart mobad.service

sleep 1
systemctl --no-pager --lines=5 status mobad.service || true
echo
echo "Done. Settings: 'mobad' in the app menu, or run: mobad ui"
echo "Status from a terminal: mobad status"
