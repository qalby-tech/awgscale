#!/usr/bin/env python3
"""Runs INSIDE a throwaway container (see tests/node_kernel.sh): the node agent makes this container's network an edge
in the real kernel, with the real iptables, ipset, conntrack and exit-firewall.sh. Around it, network namespaces stand
in for the world:

    user  — u0 (172.16.17.2 and the paused 172.16.17.3) ⇄ awg0 of the node (a veth: no amneziawg module here)
    home  — h0 10.77.4.2 ⇄ awgc 10.77.4.1 of the node; the home entry: 172.16.17.1 (DNS :53, app API :8088), a home site 2.56.24.5
    wan   — w0 192.0.2.2 ⇄ wan0 192.0.2.1 of the node (its default route); a foreign site 8.8.8.8, the home site 2.56.24.5 reached
            directly, the public resolver 1.1.1.1:53

Every server answers with its namespace and the source address it saw. `awg` is a stand-in: the handshake of awgc is
what the file HANDSHAKE says."""
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC
from ipaddress import IPv4Address, IPv4Interface, IPv4Network

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from awgscale.control.models import (
    Accepted, FirewallState, Forward, LinkPeer, LinkState, Masking, NodeMode, NodeRole, NodeState, Protocol, RoutingState, StatsState, UserPeer, UsersState,
)
from awgscale.core.ashell import run
from awgscale.node.agent import NodeAgent
from awgscale.node.errors import ControlAway
from awgscale.node.link import LinkSecrets, render
from awgscale.node.settings import NodeSettings

PASS = FAIL = 0
ZONE = 8700


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:1500])


def sh(*command, check=False, stdin=None):
    done = subprocess.run(command, capture_output=True, text=True, input=stdin)
    if check and done.returncode != 0:
        raise SystemExit(f"{command}: {done.stderr}")
    return done.stdout


def ns(name, *command, check=True):
    return sh("ip", "netns", "exec", name, *command, check=check)


T = tempfile.mkdtemp(prefix="node-edge-")
AWG_DIR = os.path.join(T, "awg")
os.makedirs(AWG_DIR)
for name, text in (("awgc.key", "K" * 43 + "="), ("awgc.psk", "Q" * 43 + "="), ("awgc.params", "Jc = 4\nH1 = 1"), ("awg0.key", "U" * 43 + "=")):
    with open(os.path.join(AWG_DIR, name), "w") as f:
        f.write(text + "\n")
HANDSHAKE = os.path.join(T, "handshake")
AWG = os.path.join(T, "awg-tool")
with open(AWG, "w") as f:
    f.write(f"""#!/bin/sh
case "$*" in
    "show awgc latest-handshakes") echo "E	$(cat {HANDSHAKE})" ;;
    "show awgc transfer") echo "E	1	2" ;;
    *) cat >/dev/null ;;
esac
exit 0
""")
os.chmod(AWG, 0o755)
shutil.copy("/src/src/awgscale/exits/remote/exit-firewall.sh", "/usr/local/sbin/exit-firewall.sh")


def handshake(seconds_ago):
    with open(HANDSHAKE, "w") as f:
        f.write(str(int(time.time()) - seconds_ago))


handshake(5)

# ── the world around the node ──
for name in ("user", "home", "wan"):
    sh("ip", "netns", "add", name, check=True)
    ns(name, "ip", "link", "set", "lo", "up")
sh("ip", "link", "add", "awgc", "type", "veth", "peer", "name", "h0", "netns", "home", check=True)
sh("ip", "link", "add", "wan0", "type", "veth", "peer", "name", "w0", "netns", "wan", check=True)
sh("ip", "addr", "add", "10.77.4.1/30", "dev", "awgc", check=True)
sh("ip", "addr", "add", "192.0.2.1/24", "dev", "wan0", check=True)
for device in ("awgc", "wan0"):
    sh("ip", "link", "set", device, "up", check=True)
sh("ip", "route", "add", "default", "via", "192.0.2.2", check=True)
ns("home", "ip", "addr", "add", "10.77.4.2/30", "dev", "h0")
ns("home", "ip", "link", "set", "h0", "up")
ns("home", "ip", "route", "add", "default", "via", "10.77.4.1")
for address in ("172.16.17.1/32", "2.56.24.5/32"):
    ns("home", "ip", "addr", "add", address, "dev", "lo")
ns("wan", "ip", "addr", "add", "192.0.2.2/24", "dev", "w0")
ns("wan", "ip", "link", "set", "w0", "up")
for address in ("8.8.8.8/32", "2.56.24.5/32", "1.1.1.1/32"):
    ns("wan", "ip", "addr", "add", address, "dev", "lo")

SERVER = os.path.join(T, "server.py")
with open(SERVER, "w") as f:
    f.write("""import socket, sys, threading
name = sys.argv[1]
def udp(address, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((address, port))
    while True:
        data, peer = s.recvfrom(100); s.sendto(f"{name} {peer[0]}".encode(), peer)
def tcp(address, port):
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind((address, port)); s.listen()
    while True:
        c, peer = s.accept(); c.sendall(f"{name} {peer[0]}".encode()); c.close()
for spec in sys.argv[2:]:
    kind, address, port = spec.split(":")
    threading.Thread(target=udp if kind == "udp" else tcp, args=(address, int(port)), daemon=True).start()
threading.Event().wait()
""")
SERVERS = [
    subprocess.Popen(["ip", "netns", "exec", "home", "python3", SERVER, "home", "udp:172.16.17.1:53", "tcp:172.16.17.1:53", "tcp:172.16.17.1:8088", "udp:2.56.24.5:7"]),
    subprocess.Popen(["ip", "netns", "exec", "wan", "python3", SERVER, "wan", "udp:8.8.8.8:7", "udp:2.56.24.5:7", "udp:1.1.1.1:53"]),
]
PROBE = os.path.join(T, "probe.py")
with open(PROBE, "w") as f:
    f.write("""import socket, sys
kind, source, port_from, address, port = sys.argv[1:]
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind((source, int(port_from))); s.settimeout(1.5)
try:
    s.connect((address, int(port)))
    if kind == "udp":
        s.send(b"hi")
    print(s.recv(100).decode())
except OSError as e:
    print("none", type(e).__name__)
""")


def probe(address, port, kind="udp", source="172.16.17.2", port_from=0):
    """What a user sends from the user namespace: who answered and the source they saw; `none` without an answer."""
    return sh("ip", "netns", "exec", "user", "python3", PROBE, kind, source, str(port_from), address, str(port)).strip()


def make_user_side():
    """awg0 as a veth into the user namespace, marked as the node's own (the node makes an amneziawg one itself)."""
    sh("ip", "link", "add", "awg0", "type", "veth", "peer", "name", "u0", "netns", "user", check=True)
    sh("ip", "link", "set", "dev", "awg0", "alias", "awgscale-edge", check=True)
    mac = open("/sys/class/net/awg0/address").read().strip()
    for address in ("172.16.17.2/32", "172.16.17.3/32"):
        ns("user", "ip", "addr", "add", address, "dev", "u0")
    ns("user", "ip", "link", "set", "u0", "up")
    ns("user", "ip", "route", "add", "169.254.0.1", "dev", "u0")
    ns("user", "ip", "route", "add", "default", "via", "169.254.0.1", "dev", "u0")
    ns("user", "ip", "neigh", "add", "169.254.0.1", "lladdr", mac, "dev", "u0", "nud", "permanent")


# ── the states ──
LINK = LinkState(address=IPv4Interface("10.77.4.1/30"), listen_port=47214, peers=[LinkPeer(public_key="E" * 43 + "=", allowed_ips=[IPv4Network("10.77.4.2/32")])])
STATS = StatsState(address=IPv4Address("10.77.4.1"), port=9101)
STATS_RULE = "-i awgc -p tcp -s 10.77.4.2 -d 10.77.4.1 --dport 9101"
ZONE_NETWORKS = sorted([IPv4Network("2.56.24.0/22"), *(IPv4Network(f"30.{n // 256}.{n % 256}.0/24") for n in range(ZONE - 1))])
EXIT = NodeState.sealed(role=NodeRole.EXIT, link=LINK, firewall=FirewallState(tcp_ports=[22], udp_ports=[47214], extra_v4=[STATS_RULE]), stats=STATS)


def edge(suspended=("172.16.17.3",), networks=ZONE_NETWORKS):
    users = UsersState(
        interface="awg0", address=IPv4Interface("172.16.17.1/24"), listen_port=39555, masking=Masking(Jc="4", H1="1111"),
        peers=[UserPeer(public_key=letter * 43 + "=", preshared_key=letter.lower() * 43 + "=", allowed_ips=[IPv4Network(f"172.16.17.{n}/32")])
               for n, letter in ((2, "A"), (3, "B"))],
        suspended=[IPv4Address(address) for address in suspended],
    )
    routing = RoutingState(
        home_networks=networks, home_address=IPv4Address("172.16.17.1"),
        forwards=[Forward(protocol=Protocol.TCP, port=53), Forward(protocol=Protocol.TCP, port=8088), Forward(protocol=Protocol.UDP, port=53)],
    )
    return NodeState.sealed(
        role=NodeRole.EDGE, link=LINK, firewall=FirewallState(tcp_ports=[22], udp_ports=[39555, 47214], extra_v4=[STATS_RULE]), stats=STATS,
        users=users, routing=routing,
    )


class Control:
    """Control as the node sees it: reports get through while `reachable`; it reaches the exit's SSH from outside."""

    reachable = True

    async def report(self, report):
        if not Control.reachable:
            raise ControlAway("control is not reached")
        return Accepted(verified=True if report.trial else None)

    async def state(self, since):
        raise ControlAway("not asked here")


def residue():
    """What an edge could leave behind: its chains and jumps, sets, rule, table, interface, files."""
    saved = "\n".join(line for line in sh("iptables-save").splitlines() if "EDGE" in line or "awg0" in line)
    return {
        "iptables": saved,
        "ipset": sh("ipset", "list", "-n").strip(),
        "rules": sh("ip", "-4", "rule", "show").strip(),
        "table": sh("ip", "-4", "route", "show", "table", "300").strip(),
        "awg0": sh("ip", "-o", "link", "show", "awg0").strip(),
        "routes": sh("ip", "-4", "route", "show").strip(),
        "files": sorted(os.listdir(AWG_DIR)),
    }


async def main():
    scheduler = AsyncIOScheduler(timezone=UTC)
    scheduler.start()
    settings = NodeSettings(
        control_url="https://control", state_dir=os.path.join(T, "state"), mode=NodeMode.APPLY, amneziawg_dir=AWG_DIR, rollback_seconds=30,
        report_seconds=3600, path_check_seconds=3600, awg=AWG, stats_timeout_seconds=0.2, users_kind="dummy",
    )
    node = NodeAgent(settings, run, Control(), scheduler)
    await node.start()
    secrets = LinkSecrets.read(__import__("pathlib").Path(AWG_DIR), "awgc")

    # an exit, then an edge made from nothing (awg0 a dummy the node makes), then the exit again
    await node.take(EXIT)
    before = residue()
    exit_link = open(os.path.join(AWG_DIR, "awgc.conf")).read()
    ok(exit_link == render(LINK, secrets, "wan0"), "выход: awgc.conf в форме выхода")
    await node.report()                     # control answered: the home path is the link
    started = time.monotonic()
    await node.take(edge())
    took = time.monotonic() - started
    report, _ = await node.build_report()
    made = sh("ip", "-o", "link", "show", "awg0")
    ok(report.error is None and "alias awgscale-edge" in made and "mtu 1280" in made and ",UP" in made, "edge: узел сам сделал awg0 (alias, MTU 1280, включён)", (report, made))
    ok(f"add edge_home 30.33.250.0/24" in sh("ipset", "save", "edge_home") and sh("ipset", "save", "edge_home").count("\nadd ") == ZONE,
       f"зона — набор hash:net из {ZONE} сетей, применение заняло {took:.1f} с", took)
    link_text = open(os.path.join(AWG_DIR, "awgc.conf")).read()
    ok("Table = off" in link_text and "AllowedIPs = 0.0.0.0/0" in link_text, "awgc.conf edge: AllowedIPs 0.0.0.0/0 и Table = off")
    guard = sh("iptables", "-S", "EXIT-GUARD")
    ok("--dport 39555 -j RETURN" in guard, "порт пользователей открыт настоящим exit-firewall.sh (через испытание)", guard)
    await node.take(EXIT)
    after = residue()
    ok(after == before, "edge → выход: ни правил, ни наборов, ни правила маршрутизации, ни awg0, ни awg0.conf не осталось", (before, after))
    ok(open(os.path.join(AWG_DIR, "awgc.conf")).read() == exit_link and "--dport 39555" not in sh("iptables", "-S", "EXIT-GUARD"),
       "awgc.conf снова в форме выхода, порт пользователей закрыт")

    # an edge with a user behind awg0
    make_user_side()
    await node.take(edge())
    report, _ = await node.build_report()
    ok(report.error is None, "edge с пользователем применён", report)
    ok(probe("2.56.24.5", 7) == "home 172.16.17.2", "домашняя сеть → в связь, источник — адрес пользователя (без маскарада)", probe("2.56.24.5", 7))
    ok(probe("8.8.8.8", 7) == "wan 192.0.2.1", "чужой адрес → в WAN, с маскарадом", probe("8.8.8.8", 7))
    ok(probe("172.16.17.1", 53, port_from=5353) == "home 172.16.17.2", "DNS 172.16.17.1:53 (udp) → в связь к дому, источник сохранён")
    ok(probe("172.16.17.1", 53, kind="tcp") == "home 172.16.17.2" and probe("172.16.17.1", 8088, kind="tcp") == "home 172.16.17.2",
       "DNS по tcp и API приложения :8088 → в связь")
    ok(probe("2.56.24.5", 7, source="172.16.17.3").startswith("none") and probe("8.8.8.8", 7, source="172.16.17.3").startswith("none"),
       "приостановленный адрес отброшен — и домой, и наружу")
    await node.take(edge())
    report, _ = await node.build_report()
    ok(report.pending == [] and report.error is None, "второе применение той же версии: ядро сравнено — менять нечего", report.pending)

    # the link goes quiet: home and DNS fall back to the WAN and the resolver, the app API fails
    handshake(1000)
    await node.check_path()
    ok(probe("2.56.24.5", 7) == "wan 192.0.2.1", "связь молчит: домашняя сеть → напрямую в WAN, с маскарадом", probe("2.56.24.5", 7))
    ok(probe("172.16.17.1", 53, port_from=5353) == "wan 192.0.2.1", "DNS → публичный резолвер (ответ от 172.16.17.1, тот же порт клиента — старое соединение забыто)",
       probe("172.16.17.1", 53, port_from=5353))
    ok(probe("172.16.17.1", 8088, kind="tcp").startswith("none"), "API приложения не отвечает")
    handshake(5)
    await node.check_path()
    ok(probe("2.56.24.5", 7) == "home 172.16.17.2" and probe("172.16.17.1", 53, port_from=5353) == "home 172.16.17.2", "связь вернулась: дом и DNS снова через неё")
    Control.reachable = False
    await node.report()
    scheduler.add_job(node.check_path, "date", id="path-now")       # the scheduled check, as the job runs it
    await asyncio.sleep(0.3)
    ok(probe("2.56.24.5", 7) == "home 172.16.17.2", "control не ответил один раз — путь тот же (окно control_away_seconds)")
    Control.reachable = True

    # awg-quick@awgc restarted: the link goes and comes back; its route in table 300 is made again
    watcher = asyncio.create_task(node.watch_links())
    await asyncio.sleep(0.3)
    sh("ip", "link", "set", "awgc", "down", check=True)
    sh("ip", "link", "set", "awgc", "up", check=True)
    for _ in range(50):
        await asyncio.sleep(0.1)
        if sh("ip", "-4", "route", "show", "table", "300").strip() and "awgscale-edge link" in sh("iptables-save", "-t", "mangle"):
            break
    ok(sh("ip", "-4", "route", "show", "table", "300").strip() == "default dev awgc scope link" and probe("2.56.24.5", 7) == "home 172.16.17.2",
       "связь пропала и вернулась (ip monitor link) — маршрут таблицы 300 восстановлен", sh("ip", "-4", "route", "show", "table", "300"))
    watcher.cancel()

    # unpaused: the set is swapped, the user passes
    await node.take(edge(suspended=()))
    ok(probe("8.8.8.8", 7, source="172.16.17.3") == "wan 192.0.2.1", "пауза снята — адрес снова проходит")

    # the link is gone altogether (awg-quick@awgc stopped): home goes directly at once, on the kernel's event
    watcher = asyncio.create_task(node.watch_links())
    await asyncio.sleep(0.3)
    sh("ip", "link", "del", "awgc", check=True)
    for _ in range(30):
        await asyncio.sleep(0.1)
        if "awgscale-edge direct" in sh("iptables-save", "-t", "mangle"):
            break
    ok(probe("2.56.24.5", 7) == "wan 192.0.2.1", "связи нет вовсе (ip monitor link: удалена) — дом сразу напрямую в WAN", probe("2.56.24.5", 7))

    # the link comes back as a new device; then someone deletes awg0: the node makes it again
    sh("ip", "link", "add", "awgc", "type", "dummy", check=True)
    sh("ip", "addr", "add", "10.77.4.1/30", "dev", "awgc", check=True)
    sh("ip", "link", "set", "awgc", "up", check=True)
    for _ in range(50):
        await asyncio.sleep(0.1)
        if sh("ip", "-4", "route", "show", "table", "300").strip() and "awgscale-edge link" in sh("iptables-save", "-t", "mangle"):
            break
    ok(sh("ip", "-4", "route", "show", "table", "300").strip() == "default dev awgc scope link" and "awgscale-edge link" in sh("iptables-save", "-t", "mangle"),
       "связь появилась снова — таблица 300 и путь через связь вернулись", (await node.build_report())[0])
    sh("ip", "link", "del", "awg0", check=True)
    for _ in range(30):
        await asyncio.sleep(0.1)
        if "alias awgscale-edge" in sh("ip", "-o", "link", "show", "awg0"):
            break
    remade = sh("ip", "-o", "link", "show", "awg0")
    ok("alias awgscale-edge" in remade and ",UP" in remade and "172.16.17.0/24 dev awg0" in sh("ip", "-4", "route", "show"),
       "awg0 удалили (ip monitor link) — узел сделал его снова, с маршрутом пользователей", remade)
    watcher.cancel()

    await node.take(EXIT)
    after = residue()
    ok({**after, "routes": ""} == {**before, "routes": ""} and "awg0" not in after["routes"], "edge → выход: следов нет", (before, after))
    scheduler.shutdown(wait=False)


try:
    asyncio.run(main())
finally:
    for server in SERVERS:
        server.kill()
print(f"\n{PASS} of {PASS + FAIL} checks passed")
sys.exit(1 if FAIL else 0)
