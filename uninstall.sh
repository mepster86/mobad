#!/usr/bin/env bash
set -euo pipefail
[ "$(id -u)" -eq 0 ] || exec sudo "$0" "$@"
systemctl disable --now mobad.service 2>/dev/null || true
rm -f /etc/systemd/system/mobad.service /etc/udev/rules.d/71-mobad.rules /etc/modules-load.d/mobad.conf \
      /usr/local/bin/mobad /usr/local/share/applications/mobad.desktop
rm -rf /usr/local/lib/mobad
systemctl daemon-reload
udevadm control --reload
echo "mobad removed. Settings kept in /etc/mobad (delete that folder to remove them too)."
