#!/usr/bin/env python3
"""Runs INSIDE a throwaway container (see tests/node_kernel.sh): the node agent applies two firewalls with the real
exit-firewall.sh into the real kernel; the second one's report never gets through and it is put back."""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC
from ipaddress import IPv4Address, IPv4Interface, IPv4Network

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from awgscale.control.models import Accepted, FirewallState, LinkPeer, LinkState, NodeMode, NodeRole, NodeState, StatsState
from awgscale.core.ashell import run
from awgscale.node.agent import NodeAgent
from awgscale.node.errors import ControlAway
from awgscale.node.settings import NodeSettings

ROLLBACK = 1.5
PASS = FAIL = 0


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:1500])


def sh(*command):
    return subprocess.run(command, capture_output=True, text=True).stdout


def guard():
    return sh("iptables", "-S", "EXIT-GUARD") + sh("ip6tables", "-S", "EXIT-GUARD") + sh("iptables", "-S", "INPUT")


T = tempfile.mkdtemp(prefix="node-kernel-")
AWG_DIR = os.path.join(T, "awg")
os.makedirs(AWG_DIR)
for name, text in (("awgc.key", "K" * 43 + "="), ("awgc.psk", "Q" * 43 + "="), ("awgc.params", "Jc = 4\nH1 = 1")):
    with open(os.path.join(AWG_DIR, name), "w") as f:
        f.write(text + "\n")
AWG = os.path.join(T, "awg-tool")
with open(AWG, "w") as f:
    f.write("#!/bin/sh\ncat >/dev/null 2>&1 </dev/null; exit 0\n")
os.chmod(AWG, 0o755)
shutil.copy("/src/src/awgscale/exits/remote/exit-firewall.sh", "/usr/local/sbin/exit-firewall.sh")
subprocess.run(["ip", "link", "add", "awgc", "type", "dummy"], check=True)
subprocess.run(["ip", "link", "set", "awgc", "up"], check=True)
subprocess.run(["ip", "route", "add", "default", "dev", "awgc"], check=True)        # the WAN of the rendered PostUp: any device will do


def state(ssh_port):
    return NodeState.sealed(
        role=NodeRole.EXIT,
        link=LinkState(address=IPv4Interface("10.77.1.1/30"), listen_port=47211, peers=[LinkPeer(public_key="E" * 43 + "=", allowed_ips=[IPv4Network("10.77.1.2/32")])]),
        firewall=FirewallState(tcp_ports=[ssh_port], udp_ports=[47211], extra_v4=["-i awgc -p tcp -s 10.77.1.2 -d 10.77.1.1 --dport 9101"]),
        stats=StatsState(address=IPv4Address("10.77.1.1"), port=9101),
    )


class Control:
    """Control as the node sees it: reports get through while `reachable`, and it reaches the exit's SSH from outside."""

    reachable = True

    async def report(self, report):
        if not Control.reachable:
            raise ControlAway("control is not reached")
        return Accepted(verified=True if report.trial else None)

    async def state(self, since):
        raise ControlAway("not asked here")


async def main():
    scheduler = AsyncIOScheduler(timezone=UTC)
    scheduler.start()
    settings = NodeSettings(
        control_url="https://control", state_dir=os.path.join(T, "state"), mode=NodeMode.APPLY, amneziawg_dir=AWG_DIR, rollback_seconds=ROLLBACK,
        report_seconds=3600, awg=AWG, stats_timeout_seconds=0.2,
    )
    node = NodeAgent(settings, run, Control(), scheduler)
    await node.start()
    empty = guard()
    await node.take(state(22))
    kept = guard()
    ok("-A EXIT-GUARD -p tcp -m tcp --dport 22 -j RETURN" in kept and "-A EXIT-GUARD -p udp -m udp --dport 47211 -j RETURN" in kept
       and "-A EXIT-GUARD -s 10.77.1.2/32 -d 10.77.1.1/32 -i awgc -p tcp -m tcp --dport 9101 -j RETURN" in kept and "-A INPUT -j EXIT-GUARD" in kept,
       "первый файрвол: настоящий exit-firewall.sh поставил правила из exit-firewall.conf узла", kept)
    ok("EXIT-GUARD" not in empty, "до узла цепочки не было")
    Control.reachable = False
    await node.take(state(2222))
    changed = guard()
    ok("--dport 2222 -j RETURN" in changed and "--dport 22 -j RETURN" not in changed, "второй файрвол стоит (SSH на 2222)", changed)
    await asyncio.sleep(ROLLBACK + 0.7)
    ok(guard() == kept, "отчёт не дошёл — через окно ядро держит прежние правила, IPv4 и IPv6", guard())
    scheduler.shutdown(wait=False)


asyncio.run(main())
print(f"\n{PASS} of {PASS + FAIL} checks passed")
sys.exit(1 if FAIL else 0)
