#!/usr/bin/env bash
set -euo pipefail
[ "$(id -u)" -eq 0 ] || exec sudo "$0" "$@"
systemctl disable --now mobad.service 2>/dev/null || true
rm -f /etc/systemd/system/mobad.service /etc/udev/rules.d/71-mobad.rules /etc/modules-load.d/mobad.conf \
      /usr/local/bin/mobad /usr/local/share/applications/mobad.desktop \
      /usr/local/share/applications/io.github.mobad.Mobad.desktop
rm -rf /usr/local/lib/mobad
systemctl daemon-reload
udevadm control --reload
# Re-apply the default rules so the D1's hidraw nodes lose mobad's permissions now, not at the next re-plug.
udevadm trigger --subsystem-match=hidraw --action=change || true
echo "mobad removed. Settings kept in /etc/mobad (delete that folder to remove them too)."
