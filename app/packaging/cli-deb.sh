#!/usr/bin/env bash
# The package without a window (app/build.sh cli runs it in the build image): qalby, qalby-client,
# the service's unit and the one that brings the network up at boot, with the app package's own
# scripts. It and the app package hold the same files: one replaces the other.
set -euo pipefail
APP=$(cd "$(dirname "$0")/.." && pwd)
VERSION=$(sed -n 's/^ *"version": *"\([^"]*\)".*/\1/p' "$APP/shell/tauri.conf.json" | head -1)
OUT=$APP/target/release/bundle/cli
ROOT=$(mktemp -d)
trap 'rm -rf -- "$ROOT"' EXIT
install -D -m 0755 "$APP/target/qalby/qalby" "$ROOT/usr/bin/qalby"
install -D -m 0755 "$APP/target/release/qalby-client" "$ROOT/usr/libexec/awgscale/qalby-client"
install -D -m 0644 "$APP/shell/packaging/awgscale.service" "$ROOT/lib/systemd/system/awgscale.service"
install -D -m 0644 "$APP/shell/packaging/awgscale-connect.service" "$ROOT/lib/systemd/system/awgscale-connect.service"
install -D -m 0755 "$APP/shell/packaging/postinst.sh" "$ROOT/DEBIAN/postinst"
install -D -m 0755 "$APP/shell/packaging/prerm.sh" "$ROOT/DEBIAN/prerm"
install -D -m 0755 "$APP/shell/packaging/postrm.sh" "$ROOT/DEBIAN/postrm"
cat > "$ROOT/DEBIAN/control" <<CONTROL
Package: awgscale-cli
Version: $VERSION
Architecture: amd64
Maintainer: awgscale
Depends: iproute2, nftables
Conflicts: awgscale
Replaces: awgscale
Section: net
Priority: optional
Description: awgscale VPN without a window
 qalby: the service that holds the tunnel, and its command line (join, up,
 location, protect, route, autostart).
CONTROL
mkdir -p "$OUT"
dpkg-deb --root-owner-group --build "$ROOT" "$OUT/awgscale-cli_${VERSION}_amd64.deb" >/dev/null
echo "cli: $OUT/awgscale-cli_${VERSION}_amd64.deb"
