#!/usr/bin/env bash
# The node's firewall in a real kernel: the node image (docker/build.sh node), in a throwaway network namespace
# with nothing but NET_ADMIN, runs the real exit-firewall.sh through the node agent (tests/node_kernel_inside.py):
# a first firewall kept (its report got through), then a change whose report never does — after the window the
# kernel's EXIT-GUARD chains (IPv4 and IPv6) are what they were before the change.
# `awg syncconf` is not tried here: this machine has no amneziawg module; awg is a stand-in, awgc a dummy link.
# An edge (tests/node_kernel_edge.py): the node makes the container an edge, network namespaces stand in for a user, the
# home entry and the internet (so that container also has SYS_ADMIN for `ip netns`, and NET_BIND_SERVICE for its servers).
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
IMAGE=${NODE_TEST_IMAGE:-awgscale-node:local}
TAG=${IMAGE##*:} "$HERE/docker/build.sh" node >/dev/null
inside() { docker run --rm --network none --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW --security-opt no-new-privileges:true -v "$HERE:/src:ro" "$@"; }
pass=0; fail=0
ok() { if [ "$1" = 0 ]; then pass=$((pass + 1)); echo "ok   $2"; else fail=$((fail + 1)); echo "FAIL $2"; fi; }

# the image's own package (not the mounted source) applies and undoes the firewall
said=$(inside "$IMAGE" python /src/tests/node_kernel_inside.py 2>&1) && code=0 || code=$?
grep -v '^ok ' <<<"$said" | grep -v '^$' | grep -v 'checks passed' || true
[ "$code" = 0 ]; ok $? "файрвол узла в настоящем ядре: поставлен, при недошедшем отчёте откатан"

said=$(docker run --rm --network none --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW --cap-add NET_BIND_SERVICE --cap-add SYS_ADMIN \
    --security-opt apparmor=unconfined --sysctl net.ipv4.ip_forward=1 -v "$HERE:/src:ro" "$IMAGE" python /src/tests/node_kernel_edge.py 2>&1) && code=0 || code=$?
grep -v '^ok ' <<<"$said" | grep -v '^$' | grep -v 'checks passed' || true
[ "$code" = 0 ]; ok $? "edge в настоящем ядре: дом в связь с адресом пользователя, остальное в WAN с маскарадом, DNS в связь, откат при молчащей связи, пауза, edge → выход без следов"

# the entry point as the container starts it: settings from NODE_*, control away, a clean stop on SIGTERM
said=$(inside -e NODE_CONTROL_URL=https://127.0.0.1:1 "$IMAGE" timeout --preserve-status -s TERM 3 python -m awgscale.node 2>&1) && code=0 || code=$?
[ "$code" = 0 ] && grep -q 'mode observe' <<<"$said" && grep -q 'control is not reached' <<<"$said"; ok $? "python -m awgscale.node: читает NODE_*, без control ждёт и пробует, по SIGTERM выходит чисто"
said=$(inside "$IMAGE" python -m awgscale.node 2>&1) && code=0 || code=$?
[ "$code" != 0 ] && grep -q 'control_url' <<<"$said"; ok $? "без NODE_CONTROL_URL узел не стартует и называет настройку"
echo
echo "$pass of $((pass + fail)) checks passed"
[ "$fail" = 0 ]
