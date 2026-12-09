#!/bin/sh
# After the package is installed: the group whose members may switch the VPN on, the person who
# installed it in that group, and the service (re)started on the new files; a network brought up at
# boot comes back with it (awgscale-connect.service requires the service).
set -e
getent group awgscale >/dev/null || groupadd --system awgscale
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
    usermod -aG awgscale "$SUDO_USER" || true
fi
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload || true
    systemctl enable awgscale.service || true
    systemctl restart awgscale.service || true
fi
