#!/usr/bin/env bash
# Runs ON an exit server that was removed from the cascade: takes away what the
# panel put there for the tunnel, the stats, the node agent and, on an edge, the users' interface. The packages, Docker and the firewall stay.
set -u
systemctl disable --now awg-quick@awgc >/dev/null 2>&1
docker rm -f vpn-exit-stats awgscale-node >/dev/null 2>&1
rm -rf /etc/awgscale-node /var/lib/awgscale-node
rm -f /etc/amnezia/amneziawg/awgc.conf /etc/amnezia/amneziawg/awgc.key /etc/amnezia/amneziawg/awgc.psk /etc/amnezia/amneziawg/awgc.params
# an edge: the users' interface the node agent made (its alias says so), its file, and the users' server key the exits service put there
ip -o link show awg0 2>/dev/null | grep -q 'alias awgscale-edge' && ip link del awg0
head -1 /etc/amnezia/amneziawg/awg0.conf 2>/dev/null | grep -q 'written and brought up by the node agent' && rm -f /etc/amnezia/amneziawg/awg0.conf
rm -f /etc/amnezia/amneziawg/awg0.key
echo "@@OK туннель, мониторинг и агент узла с сервера убраны"
