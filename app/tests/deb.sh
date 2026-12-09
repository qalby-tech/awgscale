#!/usr/bin/env bash
# =============================================================================
# app/tests/deb.sh — the headless package (app/build.sh cli) installed on a machine that runs systemd, in a
# throwaway container: the service enabled and answering, autostart switched on and off by qalby, kept over an
# install over the same version, and everything taken away again by dpkg -r. Nothing here reaches a server.
# =============================================================================
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
APP=$(cd "$HERE/.." && pwd)
IMAGE=awgscale-systemd-test:local
NAME=awgscale-deb-test-$$
package=$(ls "$APP"/target/release/bundle/cli/awgscale-cli_*_amd64.deb 2>/dev/null | tail -1 || true)
[ -n "$package" ] || { "$APP/build.sh" cli >/dev/null; package=$(ls "$APP"/target/release/bundle/cli/awgscale-cli_*_amd64.deb | tail -1); }
docker build -q -t "$IMAGE" "$HERE/systemd" >/dev/null
docker run -d --name "$NAME" --privileged --cgroupns=private --tmpfs /run --tmpfs /run/lock \
    -v "$package":/awgscale-cli.deb:ro "$IMAGE" >/dev/null
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT
export NAME
inside() { docker exec -i "$NAME" "$@"; }
export -f inside
for _ in $(seq 50); do
    state=$(inside systemctl is-system-running 2>/dev/null || true)
    [[ $state == running || $state == degraded ]] && break
    sleep 0.2
done

failed=0
passed=0
check() {
    if bash -c "$2" >/dev/null 2>&1; then passed=$((passed + 1)); else echo "FAIL $1"; failed=$((failed + 1)); fi
}
# a connection given by hand: its server is never asked here
inside sh -c 'cat > /root/home.conf' <<'CONF'
[Interface]
PrivateKey = YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE=
Address = 10.66.0.2/32
DNS = 10.66.0.1

[Peer]
PublicKey = YmJiYmJiYmJiYmJiYmJiYmJiYmJiYmJiYmJiYmJiYmI=
Endpoint = 192.0.2.1:51820
AllowedIPs = 0.0.0.0/0
CONF

check "dpkg -i installs the package" "inside dpkg -i /awgscale-cli.deb"
check "the service is enabled and runs" "inside systemctl is-enabled awgscale.service && inside systemctl is-active awgscale.service"
check "the group awgscale is made" "inside getent group awgscale"
check "qalby status answers through the service" "[[ \$(inside qalby status) == *'\"state\":\"down\"'* ]]"
check "the client is where qalby looks for it" "inside test -x /usr/libexec/awgscale/qalby-client"
check "autostart is off at first" "[[ \$(inside qalby autostart) == *off* ]] && ! inside systemctl is-enabled awgscale-connect.service"
check "autostart on refuses with nothing joined" "! inside qalby autostart on"
check "qalby join takes a config as root" "[[ \$(inside qalby join /root/home.conf --name box-1) == *Joined* ]]"
check "the network is kept in root's directory, for root alone" "[[ \$(inside stat -c %a /root/.local/share/tech.qalby.awgscale/network.json) == 600 ]]"
check "qalby autostart on enables the unit" "inside qalby autostart on && inside systemctl is-enabled awgscale-connect.service && [[ \$(inside qalby autostart --json) == *'\"autostart\":true'* ]]"
check "an install over the install keeps the service and autostart" \
    "inside dpkg -i /awgscale-cli.deb && inside systemctl is-active awgscale.service && inside systemctl is-enabled awgscale-connect.service"
check "qalby autostart off disables the unit" "inside qalby autostart off && ! inside systemctl is-enabled awgscale-connect.service"
inside qalby autostart on >/dev/null 2>&1 || true
check "dpkg -r stops and disables everything and takes the files" \
    "inside dpkg -r awgscale-cli && ! inside systemctl is-active awgscale.service && ! inside test -e /usr/bin/qalby \
     && ! inside test -e /lib/systemd/system/awgscale.service && ! inside test -e /etc/systemd/system/multi-user.target.wants/awgscale-connect.service \
     && ! inside test -e /etc/systemd/system/multi-user.target.wants/awgscale.service"
check "systemd forgets the units" "! inside systemctl cat awgscale.service"

if [ "$failed" -gt 0 ]; then
    inside journalctl -u awgscale.service --no-pager -n 20 2>/dev/null | tail -20 || true
    echo "app deb: $failed FAILED"
    exit 1
fi
echo "app deb: ok ($passed)"
