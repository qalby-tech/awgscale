#!/bin/sh
# After the package went: systemd forgets its units.
set -e
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload || true
fi
