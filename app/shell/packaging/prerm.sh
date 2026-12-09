#!/bin/sh
# Before the package goes: the tunnel down (the service gives the network back as it stops). An upgrade
# ($1 = upgrade) leaves both units as they are: the new package's postinst restarts the service, and
# autostart stays as the person set it.
set -e
case "$1" in
    remove|deconfigure)
        if [ -d /run/systemd/system ]; then
            systemctl disable --now awgscale-connect.service awgscale.service || true
        fi
        ;;
esac
