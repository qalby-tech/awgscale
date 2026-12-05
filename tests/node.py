#!/usr/bin/env python3
"""The node agent (src/awgscale/node) on stand-ins: `awg`, `ip` and `exit-firewall.sh` write down what they are
asked; the exit's files are made by today's own scripts (exits/remote/link.sh and firewall.sh arm, with /etc
moved into a temporary directory), so a node in observe on such an exit must find nothing to change. Control is
the real service (src/awgscale/control): asked in process for the unit checks, and over real mutual TLS on
localhost for the end-to-end one.

    uv run python tests/node.py
    GOLDEN_WRITE=1 uv run python tests/node.py      writes the golden files (the link, an edge's link, users and chains) again

Nothing live is touched; the keys here are made up or made for this run only."""
import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REMOTE = os.path.join(ROOT, "src", "awgscale", "exits", "remote")
GOLDEN_LINK = os.path.join(HERE, "golden", "node-awgc.conf")
WRITING = os.environ.get("GOLDEN_WRITE") == "1"

T = tempfile.mkdtemp(prefix="node-test-")
BIN, LINKS, CASCADE, PKI, EXIT, STATE, SCRIPTS = (os.path.join(T, d) for d in ("bin", "links", "cascade", "pki", "exit", "state", "scripts"))
AWG_DIR = os.path.join(EXIT, "etc", "amnezia", "amneziawg")
SBIN = os.path.join(EXIT, "usr", "local", "sbin")
for d in (BIN, LINKS, CASCADE, PKI, AWG_DIR, SBIN, SCRIPTS, os.path.join(EXIT, "etc", "sysctl.d"), os.path.join(EXIT, "etc", "modules-load.d")):
    os.makedirs(d)
FIREWALL_CONF = os.path.join(EXIT, "etc", "exit-firewall.conf")
FIREWALL_SCRIPT = os.path.join(SBIN, "exit-firewall.sh")
CALLS = os.path.join(T, "calls.jsonl")
CONTROL_STATE = os.path.join(T, "control-state.json")
FLAGS = os.path.join(T, "flags")
os.makedirs(FLAGS)
POLL = 1.5
ROLLBACK = 1.5


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CONTROL_PORT = free_port()
STATS_PORT = free_port()
while STATS_PORT == CONTROL_PORT:
    STATS_PORT = free_port()


def tool(name, body, directory=BIN):
    path = os.path.join(directory, name)
    with open(path, "w") as f:
        f.write(body)
    os.chmod(path, 0o755)
    return path


# ── the stand-ins: each call is written to CALLS; a file in FLAGS changes an answer ──
RECORD = f'''import json, os, sys, time
def record(tool, argv, stdin=""):
    with open({CALLS!r}, "a") as f:
        f.write(json.dumps({{"tool": tool, "argv": argv, "stdin": stdin}}) + "\\n")
FLAGS_DIR = {FLAGS!r}
def flag(name):
    return os.path.exists(os.path.join({FLAGS!r}, name))
'''
tool("awg", "#!/usr/bin/env python3\n" + RECORD + '''import base64, hashlib
a = sys.argv[1:]
if a == ["pubkey"]:
    print(base64.b64encode(hashlib.sha256(sys.stdin.read().strip().encode()).digest()).decode()); sys.exit(0)
if a[:1] == ["syncconf"]:
    record("awg", a, sys.stdin.read()); sys.exit(1 if flag("syncconf-fails") else 0)
if a[:1] == ["show"] and a[-1] == "latest-handshakes":
    print("KEY\\t%d" % (int(time.time()) - 10)); sys.exit(0)
if a[:1] == ["show"] and a[-1] == "transfer":
    print("KEY\\t111\\t222"); sys.exit(0)
record("awg", a); sys.exit(1)
''')
tool("ip", "#!/usr/bin/env python3\n" + RECORD + '''a = sys.argv[1:]
if a[:3] == ["-o", "link", "show"]:                  # the users' interface of an edge: there once `link add` made it
    if not flag(a[3] + "-there"):
        sys.exit(1)
    print("9: %s: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1280 qdisc noqueue state UNKNOWN mode DEFAULT\\    link/none \\    alias awgscale-edge" % a[3]); sys.exit(0)
if a[:2] == ["link", "add"]:
    open(os.path.join(FLAGS_DIR, a[2] + "-there"), "w").close()
if a[:3] == ["link", "del", "dev"]:
    os.remove(os.path.join(FLAGS_DIR, a[3] + "-there"))
if a == ["-4", "route", "get", "1.0.0.0"]:          # the server's own address: what an edge answering the name listens on
    print("1.0.0.0 via 203.0.113.1 dev ens3 src 127.0.0.1 uid 0")
    sys.exit(0)
if a == ["-4", "route", "show", "default"]:
    if not flag("no-route"):
        print("default via 203.0.113.1 dev ens3 proto static metric 100")
    sys.exit(0)
if a[:2] == ["link", "show"]:
    sys.exit(1 if flag("no-link") else 0)
if a[:3] == ["-o", "monitor", "link"]:
    while flag("no-link"):
        time.sleep(0.05)
    print("7: awgc: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1280 qdisc noqueue state UNKNOWN", flush=True)
    time.sleep(3600)
record("ip", a)
sys.exit(0)
''')
# an edge's tools: iptables-save gives back what iptables-restore was given (the format is the same), the rest writes down
RULES = os.path.join(T, "rules.txt")
tool("iptables-restore", "#!/usr/bin/env python3\n" + RECORD + f'''text = sys.stdin.read()
record("iptables-restore", sys.argv[1:], text)
open({RULES!r}, "w").write(text)
''')
tool("iptables-save", f"#!/bin/sh\ncat {RULES} 2>/dev/null; exit 0\n")
tool("iptables", "#!/usr/bin/env python3\n" + RECORD + '''a = sys.argv[1:]
record("iptables", a)
sys.exit(1 if "-D" in a else 0)
''')
tool("ipset", "#!/usr/bin/env python3\n" + RECORD + '''a = sys.argv[1:]
record("ipset", a, sys.stdin.read() if a == ["restore"] else "")
sys.exit(1 if a[:1] == ["save"] else 0)
''')
tool("conntrack", "#!/usr/bin/env python3\n" + RECORD + '''record("conntrack", sys.argv[1:])
sys.exit(1)
''')
for name in ("lsmod",):
    tool(name, "#!/bin/sh\necho 'amneziawg 1 0'\n")
for name in ("modprobe", "sysctl", "systemctl", "systemd-run", "journalctl"):
    tool(name, "#!/bin/sh\nexit 0\n")
# exit-firewall.sh as the node runs it (`bash <script> apply`): writes down the action and the file it reads
tool("exit-firewall.sh", f'''#!/usr/bin/env bash
conf=$(cat {FIREWALL_CONF} 2>/dev/null || echo ABSENT)
python3 -c 'import json, sys; open(sys.argv[1], "a").write(json.dumps({{"tool": "exit-firewall.sh", "argv": [sys.argv[2]], "stdin": sys.argv[3]}}) + "\\n")' {CALLS} "$1" "$conf"
[ -f {FLAGS}/firewall-fails ] && {{ echo "iptables: refused" >&2; exit 1; }}
exit 0
''', SBIN)


def flag(name, on=True):
    path = os.path.join(FLAGS, name)
    if on:
        open(path, "w").close()
    elif os.path.exists(path):
        os.remove(path)


def calls(tool_name=None):
    if not os.path.exists(CALLS):
        return []
    found = [json.loads(line) for line in open(CALLS)]
    return [c for c in found if tool_name is None or c["tool"] == tool_name]


ENV = {**os.environ, "PATH": BIN + ":" + os.environ["PATH"]}


def sandboxed(script):
    """One of today's exit scripts with /etc and /usr/local/sbin moved into the temporary exit."""
    text = open(os.path.join(REMOTE, script)).read().replace("/etc/", EXIT + "/etc/").replace("/usr/local/sbin/", SBIN + "/")
    path = os.path.join(SCRIPTS, script)
    with open(path, "w") as f:
        f.write(text)
    return path


def run_link_sh(entry_pub, port, net):
    done = subprocess.run(["bash", sandboxed("link.sh")], env={**ENV, "ENTRY_PUB": entry_pub, "PORT": str(port), "NET": net}, capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def run_firewall_arm(ssh_port, udp_port, stats_rule):
    done = subprocess.run(["bash", sandboxed("firewall.sh"), "arm"], env={**ENV, "SSH_PORT": str(ssh_port), "UDP_PORT": str(udp_port), "STATS_RULE": stats_rule},
                          capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def pub_of(private):
    return base64.b64encode(hashlib.sha256(private.encode()).digest()).decode()


# ── the environment of both services, before they are imported ──
os.environ.update(
    CONTROL_LINKS_DIR=LINKS, CASCADE_DIR=CASCADE, CONTROL_AWG=os.path.join(BIN, "awg"), CONTROL_STATE_FILE=CONTROL_STATE,
    CONTROL_CA_KEY=os.path.join(PKI, "ca.key"), CONTROL_CA_CERT=os.path.join(PKI, "ca.crt"),
    CONTROL_SERVER_KEY=os.path.join(PKI, "control.key"), CONTROL_SERVER_CERT=os.path.join(PKI, "control.crt"),
    CONTROL_POLL_SECONDS=str(POLL), CONTROL_BIND="127.0.0.1", CONTROL_PORT=str(CONTROL_PORT), EXITS_STATS_PORT=str(STATS_PORT),
)

import uvicorn                                                     # noqa: E402  (the environment above must be set first)
from apscheduler.schedulers.asyncio import AsyncIOScheduler        # noqa: E402

from awgscale.control.__main__ import main as control_main        # noqa: E402
from awgscale.control.__main__ import server_config               # noqa: E402
from awgscale.control.app import app                              # noqa: E402
from awgscale.control.factory import build_service, get_service   # noqa: E402
from awgscale.control.identity import WithClientName              # noqa: E402
from awgscale.control.models import Accepted, FirewallState, LinkPeer, LinkState, NodeMode, NodeState  # noqa: E402
from awgscale.control.settings import get_settings as control_settings  # noqa: E402
from awgscale.core.ashell import run                              # noqa: E402
from awgscale.node.agent import NodeAgent                         # noqa: E402
from awgscale.node.cache import Cache                             # noqa: E402
from awgscale.node.client import ControlClient                    # noqa: E402
from awgscale.node.errors import ApplyFailed, ControlAway         # noqa: E402
from awgscale.node.firewall import render as render_firewall      # noqa: E402
from awgscale.node.link import LinkSecrets, render, strip         # noqa: E402
from awgscale.node.settings import NodeSettings                   # noqa: E402

LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)
PASS = FAIL = 0


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:1500])


def call(work):
    return LOOP.run_until_complete(work)


def read(path):
    try:
        return open(path).read()
    except FileNotFoundError:
        return None


# 1. the link's file: byte for byte what link.sh writes ──────────────────────
ENTRY_PRIVATE = "e" * 43 + "="
ENTRY_PUB = pub_of(ENTRY_PRIVATE)
with open(os.path.join(AWG_DIR, "awgc.key"), "w") as f:
    f.write("K" * 43 + "=\n\n")                                     # newlines at the end: `$(cat …)` drops them all
with open(os.path.join(AWG_DIR, "awgc.psk"), "w") as f:
    f.write("Q" * 43 + "=\n")
with open(os.path.join(AWG_DIR, "awgc.params"), "w") as f:
    f.write("Jc = 4\nJmin = 50\nJmax = 90\nS1 = 20\nS2 = 30\nS3 = 14\nS4 = 15\nH1 = 1\nH2 = 2\nH3 = 3\nH4 = 4\n"
            "HeaderProtectionKey = " + "h" * 43 + "=\nContentPaddingAddition = 32-128\n\n")
code, said = run_link_sh(ENTRY_PUB, 47219, "127.0.0")
ok(code == 0 and "@@OK" in said, "link.sh в песочнице отработал", said)
LINK_SH_TEXT = read(os.path.join(AWG_DIR, "awgc.conf"))
LINK = LinkState(address=IPv4Interface("127.0.0.1/30"), listen_port=47219, peers=[LinkPeer(public_key=ENTRY_PUB, allowed_ips=[IPv4Network("127.0.0.2/32")])])
SECRETS = LinkSecrets.read(Path(AWG_DIR), "awgc")
RENDERED = render(LINK, SECRETS, "ens3")
ok(RENDERED == LINK_SH_TEXT, "awgc.conf узла побайтно тот же, что пишет link.sh", (RENDERED, LINK_SH_TEXT))
if WRITING:
    with open(GOLDEN_LINK, "w") as f:
        f.write(RENDERED)
ok(read(GOLDEN_LINK) == RENDERED, "awgc.conf — как в золотом файле tests/golden/node-awgc.conf")
stripped = strip(RENDERED)
ok("Address" not in stripped and "MTU" not in stripped and "PostUp" not in stripped and "ListenPort = 47219" in stripped and "PresharedKey" in stripped
   and "HeaderProtectionKey" in stripped, "strip как awg-quick strip: без Address, MTU, PostUp/PostDown, остальное на месте", stripped)

# the firewall's file: what firewall.sh arm writes
STATS_RULE = f"-i awgc -p tcp -s 127.0.0.2 -d 127.0.0.1 --dport {STATS_PORT}"
code, said = run_firewall_arm(2222, 47219, "")
ok(code == 0 and render_firewall(FirewallState(tcp_ports=[2222], udp_ports=[47219])) == read(FIREWALL_CONF), "exit-firewall.conf без правил — как у firewall.sh arm",
   (read(FIREWALL_CONF), said))
code, said = run_firewall_arm(22, 47219, STATS_RULE)
ok(code == 0 and render_firewall(FirewallState(tcp_ports=[22], udp_ports=[47219], extra_v4=[STATS_RULE])) == read(FIREWALL_CONF),
   "exit-firewall.conf с правилом мониторинга — как у firewall.sh arm", read(FIREWALL_CONF))
for rule in ('-p tcp "$(reboot)"', "-p tcp `id`", "-p tcp\n-j ACCEPT", "a\\b", "   "):
    try:
        render_firewall(FirewallState(tcp_ports=[22], udp_ports=[1], extra_v4=[rule]))
        ok(False, f"опасное правило {rule!r} отклонено")
    except ApplyFailed:
        ok(True, f"опасное правило {rule!r} отклонено: файл читает bash под root")
EXIT_LINK = read(os.path.join(AWG_DIR, "awgc.conf"))
EXIT_FIREWALL = read(FIREWALL_CONF)
os.remove(CALLS)


# 2. control, in process: node 9 whose link address is this machine's ─────────
NODE9 = {"address": "203.0.113.90", "ssh_port": 22, "managed": True, "port": 47219}


def world(ssh_port=22, endpoint_port=47219):
    with open(CONTROL_STATE, "w") as f:
        json.dump({"exitnodes": {"9": {**NODE9, "ssh_port": ssh_port}}}, f)
    with open(os.path.join(CASCADE, "cascade.conf"), "w") as f:
        f.write('CLIENT_IF="awg0"\nEXITS=(\n    "9:awgk9:127.0.0.2:local:1"\n)\n')
    with open(os.path.join(LINKS, "awgk9.conf"), "w") as f:
        f.write(f"[Interface]\nPrivateKey = {ENTRY_PRIVATE}\nAddress = 127.0.0.2/32\nMTU = 1280\nTable = off\n\n"
                f"[Peer]\nPublicKey = {'E' * 43}=\nPresharedKey = {'P' * 43}=\nEndpoint = 203.0.113.90:{endpoint_port}\nAllowedIPs = 0.0.0.0/0\n")
    call(SERVICE.compile())
    return SERVICE.state(9)


class Reach:
    """Control's look at the exit's SSH from outside, as a stand-in: what it answers, and who it was asked about."""

    answer = True
    asked = []

    async def __call__(self, address, port, timeout):
        Reach.asked.append((str(address), port))
        return Reach.answer


SERVICE = build_service(control_settings(), reach=Reach())
app.dependency_overrides[get_service] = lambda: SERVICE              # the routes ask this service, with the stand-in look
FIRST = world()
ok(FIRST.link == LINK and FIRST.firewall.extra_v4 == [STATS_RULE], "control собирает для узла 9 ту связь и тот файрвол, что сделали link.sh и firewall.sh", FIRST)


def run_main(args):
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
        code = control_main(args)
    return code, out.getvalue()


ok(run_main(["ca-init"])[0] == 0, "CA control сделан")
NODE_KEY = os.path.join(PKI, "node.key")
NODE_CSR = os.path.join(PKI, "node.csr")
NODE_CERT = os.path.join(PKI, "node.crt")
subprocess.run(["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", NODE_KEY, "-out", NODE_CSR, "-subj", "/CN=9"],
               check=True, capture_output=True)
code, certificate = run_main(["sign", NODE_CSR])
with open(NODE_CERT, "w") as f:
    f.write(certificate)
ok(code == 0, "сертификат узла 9 подписан")


class Stats(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b'{"load1": 0.1}'
        self.send_response(200 if self.path == "/v1/system" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


STATS = ThreadingHTTPServer(("127.0.0.1", STATS_PORT), Stats)
threading.Thread(target=STATS.serve_forever, daemon=True).start()


class Gate(httpx.AsyncBaseTransport):
    """Control in process, as node 9 from its link address; `down` cuts everything, `reports_down` only the reports."""

    down = False
    reports_down = False

    def __init__(self, context):
        self.inner = httpx.ASGITransport(app=WithClientName(app, "CN=9"), client=("127.0.0.1", 40000))

    async def handle_async_request(self, request):
        if Gate.down or (Gate.reports_down and request.url.path == "/v1/report"):
            raise httpx.ConnectError("control is not reached")
        return await self.inner.handle_async_request(request)


def settings(mode, **more):
    values = dict(
        control_url="https://control", ca_cert=os.path.join(PKI, "ca.crt"), cert=NODE_CERT, key=NODE_KEY, state_dir=STATE, mode=mode,
        amneziawg_dir=AWG_DIR, firewall_conf=FIREWALL_CONF, firewall_script=FIREWALL_SCRIPT, rollback_seconds=ROLLBACK, report_seconds=3600,
        poll_timeout_seconds=POLL + 5, backoff_seconds=0.1, backoff_max_seconds=0.3, awg=os.path.join(BIN, "awg"), ip=os.path.join(BIN, "ip"),
    )
    return NodeSettings(**{**values, **more})


AGENTS = []


def agent(mode, transport=Gate, **more):
    """A node agent as __main__ makes one, with its own scheduler (started), and its client."""
    async def made():
        scheduler = AsyncIOScheduler(timezone=UTC)
        scheduler.start()
        found = settings(mode, **more)
        client = ControlClient(found, transport)
        made_agent = NodeAgent(found, run, client, scheduler)
        AGENTS.append((scheduler, client))
        return made_agent, client
    return call(made())


def stop_agents():
    for scheduler, client in AGENTS:
        scheduler.shutdown(wait=False)
        call(client.forget())
    AGENTS.clear()


def files():
    return read(os.path.join(AWG_DIR, "awgc.conf")), read(FIREWALL_CONF)


def wait(seconds):
    call(asyncio.sleep(seconds))


CACHE = Cache(Path(STATE))
LAST_REPORT = {}


def reported():
    return SERVICE.nodes().model_dump(mode="json")["nodes"][0]["report"]


# 3. observe: says what it would change, writes nothing ───────────────────────
node, client = agent(NodeMode.OBSERVE)
call(node.start())
state = call(client.state(None))
ok(state is not None and state.version == FIRST.version, "узел получает своё состояние от control по его API")
call(node.take(state))
report = reported()
ok(report and report["mode"] == "observe" and report["pending"] == [] and report["error"] is None and report["applied"] is None,
   "наблюдение на выходе, который сделал сервис выходов: менять нечего, применённой версии нет", report)
ok(calls("awg") == [] and calls("exit-firewall.sh") == [] and files() == (EXIT_LINK, EXIT_FIREWALL), "наблюдение ничего не пишет и ничего не запускает", calls())
SECOND = world(ssh_port=2222, endpoint_port=47220)
call(node.take(call(client.state(FIRST.version))))
report = reported()
ok(report["pending"] == ["link: ListenPort 47219 → 47220", "firewall: tcp 22 → 2222", "firewall: udp 47219 → 47220"],
   "наблюдение называет, что бы изменилось: порт связи и порты файрвола", report["pending"])
ok(files() == (EXIT_LINK, EXIT_FIREWALL) and calls("awg") == [] and calls("exit-firewall.sh") == [], "и снова ничего не записано и не запущено", calls())
ok(CACHE.seen() is not None and CACHE.seen().version == SECOND.version and CACHE.applied() is None and CACHE.trial() is None,
   "увиденное — отдельно (seen.json), не как применённое", os.listdir(STATE))
ok(report["stats_answers"] is True and report["received_bytes"] == 111 and report["sent_bytes"] == 222 and 9 <= report["handshake_age_seconds"] <= 15
   and report["load"] >= 0, "в отчёте: мониторинг отвечает, байты и возраст рукопожатия связи, нагрузка", report)
stop_agents()

# 4. apply: changes it, keeps it once a report got through, and a second apply changes nothing ──
node, client = agent(NodeMode.APPLY)
call(node.start())
ok(calls() == [], "в apply без сохранённого состояния при старте ничего не делается")
call(node.take(call(client.state(None))))
link_text, firewall_text = files()
synced = calls("awg")
ok("ListenPort = 47220" in link_text and link_text.replace("47220", "47219") == EXIT_LINK and firewall_text == 'TCP_PORTS="2222"\nUDP_PORTS="47220"\n'
   f'EXTRA_V4=("{STATS_RULE}")\n', "применено: awgc.conf с новым портом, остальное как было; exit-firewall.conf с новыми портами", (link_text, firewall_text))
ok(len(synced) == 1 and synced[0]["argv"] == ["syncconf", "awgc", "/dev/stdin"] and synced[0]["stdin"] == strip(link_text),
   "связь изменена через awg syncconf awgc (то, что дал бы awg-quick strip, через stdin), без перезапуска", synced)
ok([c["argv"] for c in calls("exit-firewall.sh")] == [["apply"]] and calls("exit-firewall.sh")[0]["stdin"] + "\n" == firewall_text,
   "exit-firewall.sh apply запущен уже с новым файлом", calls("exit-firewall.sh"))
ok(oct(os.stat(os.path.join(AWG_DIR, "awgc.conf")).st_mode & 0o777) == "0o600", "awgc.conf — только для владельца, как у link.sh")
report = reported()
ok(report["applied"] == SECOND.version and report["mode"] == "apply" and report["error"] is None and len(report["pending"]) == 3,
   "отчёт: применена новая версия, сказано, что изменилось", report)
ok(CACHE.applied().version == SECOND.version and CACHE.trial() is None, "отчёт дошёл — файрвол оставлен, состояние сохранено (state.json)")
ok(Reach.asked == [("203.0.113.90", 2222)], "файрвол на испытании: control проверил SSH выхода снаружи — его адрес и порт из реестра", Reach.asked)
before = len(calls())
call(node.take(call(client.state(None))))
ok(len(calls()) == before and files() == (link_text, firewall_text) and reported()["pending"] == [], "второе применение той же версии ничего не меняет и не запускает",
   calls()[before:])
wait(ROLLBACK + 0.5)
ok(files() == (link_text, firewall_text) and CACHE.applied().version == SECOND.version, "отчёт дошёл — по истечении окна ничего не откатывается")
stop_agents()

# 5. a start without control: the kept state is applied first ────────────────
APPLIED_LINK, APPLIED_FIREWALL = files()
with open(os.path.join(AWG_DIR, "awgc.conf"), "w") as f:
    f.write(EXIT_LINK)
with open(FIREWALL_CONF, "w") as f:
    f.write(EXIT_FIREWALL)
Gate.down = True
node, client = agent(NodeMode.APPLY)
call(node.start())
ok(files() == (APPLIED_LINK, APPLIED_FIREWALL), "control недоступен: при старте сохранённое состояние применено (связь и файрвол)")
ok(CACHE.trial() is None, "применение при старте не ставит файрвол на испытание — без control это обычное дело")
wait(ROLLBACK + 0.5)
ok(files() == (APPLIED_LINK, APPLIED_FIREWALL), "и через окно отката ничего не откатилось")
report, _ = call(node.build_report())
ok(report.applied == SECOND.version and report.error is None, "отчёт (не отправленный) — применена сохранённая версия", report)
ok(call(node.report()) is False, "отчёт не доходит — это не ошибка применения")
stop_agents()
Gate.down = False

# 6. a firewall change with no report getting through is put back ────────────
os.remove(CALLS)
node, client = agent(NodeMode.APPLY)
call(node.start())
THIRD = world(ssh_port=2200, endpoint_port=47220)
Gate.reports_down = True
call(node.take(call(client.state(SECOND.version))))
ok(files()[1].startswith('TCP_PORTS="2200"') and CACHE.trial() is not None and CACHE.trial().previous_firewall == APPLIED_FIREWALL and CACHE.applied().version == SECOND.version,
   "новый файрвол применён и стоит на испытании; прежний файл сохранён; state.json — прежняя версия", (files()[1], CACHE.trial()))
wait(ROLLBACK + 0.7)
ok(files() == (APPLIED_LINK, APPLIED_FIREWALL) and calls("exit-firewall.sh")[-1]["stdin"] + "\n" == APPLIED_FIREWALL,
   "отчёт не дошёл за окно — прежний exit-firewall.conf возвращён и применён", calls("exit-firewall.sh"))
ok(CACHE.trial() is None and CACHE.applied().version == SECOND.version and CACHE.rejected().version == THIRD.version, "испытание снято, откатанная версия запомнена")
Gate.reports_down = False
call(node.report())
report = reported()
ok(report["applied"] == SECOND.version and "откатан" in (report["error"] or "") and report["pending"] == [f"firewall: rolled back to {SECOND.version[:12]}"],
   "отчёт говорит об откате", report)
before = len(calls())
call(node.take(call(client.state(None))))
ok(len(calls()) == before and files()[1] == APPLIED_FIREWALL and "не применяется" in reported()["error"], "откатанная версия снова не применяется — ждём новую", reported())
stop_agents()

# 6b. a report that gets through, but control does not reach SSH from outside: the change is put back all the same
Reach.answer = False
Reach.asked.clear()
node, client = agent(NodeMode.APPLY)
call(node.start())
UNVERIFIED = world(ssh_port=2210, endpoint_port=47220)
call(node.take(call(client.state(None))))
report = reported()
ok(report["trial"] == UNVERIFIED.version and Reach.asked == [("203.0.113.90", 2210)] and CACHE.trial() is not None and CACHE.applied().version == SECOND.version,
   "отчёт дошёл, но SSH снаружи не ответил: файрвол остаётся на испытании, отчёт называет версию на испытании", (report, Reach.asked))
call(node.report())
ok(CACHE.trial() is not None and len(Reach.asked) == 2, "и следующий дошедший отчёт его не оставляет, пока control не подтвердит", Reach.asked)
wait(ROLLBACK + 0.7)
ok(files() == (APPLIED_LINK, APPLIED_FIREWALL) and CACHE.trial() is None and CACHE.rejected().version == UNVERIFIED.version,
   "без подтверждения от control файрвол откатан в срок, хотя отчёты доходили", files())
call(node.report())
report = reported()
ok(report["trial"] is None and "SSH" in (report["error"] or "") and len(Reach.asked) == 2, "после отката: испытания нет, control SSH больше не проверяет, в отчёте — почему откат", report)
stop_agents()
Reach.answer = True

# 7. the trial survives a restart ─────────────────────────────────────────────
FOURTH = world(ssh_port=2201, endpoint_port=47220)
Gate.reports_down = True
node, client = agent(NodeMode.APPLY)
call(node.start())
call(node.take(call(client.state(None))))
ok(files()[1].startswith('TCP_PORTS="2201"') and CACHE.trial() is not None, "файрвол версии 4 на испытании")
stop_agents()                                                             # the node stops in the middle of the window
node, client = agent(NodeMode.APPLY)
call(node.start())
ok(files()[1].startswith('TCP_PORTS="2201"') and CACHE.trial() is not None, "после перезапуска в окне: испытание продолжается, файрвол тот же")
wait(ROLLBACK + 0.7)
ok(files() == (APPLIED_LINK, APPLIED_FIREWALL) and CACHE.trial() is None and CACHE.rejected().version == FOURTH.version,
   "перезапуск посреди окна — откат всё равно случился в срок", files())
stop_agents()
FIFTH = world(ssh_port=2202, endpoint_port=47220)
node, client = agent(NodeMode.APPLY)
call(node.start())
call(node.take(call(client.state(None))))
ok(files()[1].startswith('TCP_PORTS="2202"') and CACHE.trial() is not None, "файрвол версии 5 на испытании")
stop_agents()
wait(ROLLBACK + 0.3)                                                      # the node is away past the deadline
node, client = agent(NodeMode.APPLY)
call(node.start())
ok(files() == (APPLIED_LINK, APPLIED_FIREWALL) and CACHE.trial() is None and CACHE.rejected().version == FIFTH.version,
   "узел вернулся после срока — откат сразу при старте, до вопроса к control", files())
stop_agents()
Gate.reports_down = False

# 8. a firewall that was never there: the rollback takes it away again ─────────
saved_applied = CACHE.applied()
CACHE.set_applied(None)
os.remove(FIREWALL_CONF)
SIXTH = world(ssh_port=2203, endpoint_port=47220)
Gate.reports_down = True
node, client = agent(NodeMode.APPLY)
call(node.start())
call(node.take(call(client.state(None))))
ok(read(FIREWALL_CONF) is not None and CACHE.trial().previous_firewall is None and CACHE.trial().previous is None, "первый файрвол на испытании, до него файла не было")
wait(ROLLBACK + 0.7)
ok(read(FIREWALL_CONF) is None and calls("exit-firewall.sh")[-1]["argv"] == ["remove"] and CACHE.applied() is None,
   "откат первого файрвола: файл убран, exit-firewall.sh remove (apply без файла оставил бы только SSH на 22)", calls("exit-firewall.sh")[-2:])
stop_agents()
SIXTH_B = world(ssh_port=2205, endpoint_port=47220)
node, client = agent(NodeMode.APPLY)
call(node.start())
call(node.take(call(client.state(None))))
os.chmod(os.path.dirname(FIREWALL_CONF), 0o555)                          # the file cannot go, as one mounted by itself
wait(ROLLBACK + 0.7)
os.chmod(os.path.dirname(FIREWALL_CONF), 0o755)
ok(calls("exit-firewall.sh")[-1]["argv"] == ["remove"] and read(FIREWALL_CONF) == "" and CACHE.trial() is None,
   "файл убрать нельзя — правила всё равно сняты (remove первым), файл опустошён, испытание снято", (calls("exit-firewall.sh")[-1:], read(FIREWALL_CONF)))
os.remove(FIREWALL_CONF)
stop_agents()
Gate.reports_down = False

# 9. a script that refuses: the file is put back at once ───────────────────────
with open(FIREWALL_CONF, "w") as f:
    f.write(APPLIED_FIREWALL)
CACHE.set_applied(saved_applied)
SEVENTH = world(ssh_port=2204, endpoint_port=47220)
flag("firewall-fails")
node, client = agent(NodeMode.APPLY)
call(node.start())
call(node.take(call(client.state(None))))
report = reported()
ok(read(FIREWALL_CONF) == APPLIED_FIREWALL and CACHE.trial() is None and CACHE.applied().version == SECOND.version and "exit-firewall.sh apply" in (report["error"] or ""),
   "exit-firewall.sh отказал — прежний файл сразу на месте, испытания нет, ошибка в отчёте", report)
flag("firewall-fails", False)
call(node.tick())
ok(read(FIREWALL_CONF).startswith('TCP_PORTS="2204"') and reported()["error"] is None and reported()["applied"] == SEVENTH.version,
   "со следующим отчётом по расписанию неудавшееся применение повторено и прошло", reported())
stop_agents()

# 10. the link's interface is missing: the file is written, the node waits for the interface ──
EIGHTH = world(ssh_port=2204, endpoint_port=47221)
flag("no-link")
node, client = agent(NodeMode.APPLY)
call(node.start())
before = len(calls("awg"))
call(node.take(call(client.state(None))))
report = reported()
ok("ListenPort = 47221" in files()[0] and len(calls("awg")) == before and "интерфейса awgc нет" in (report["error"] or "") and CACHE.applied().version == SEVENTH.version
   and report["handshake_age_seconds"] is None, "интерфейса нет: файл записан, syncconf не звали, ошибка в отчёте, версия не сохранена", report)


async def link_appears():
    watcher = asyncio.create_task(node.watch_links())
    await asyncio.sleep(0.3)
    flag("no-link", False)
    for _ in range(50):
        await asyncio.sleep(0.1)
        if CACHE.applied().version == EIGHTH.version:
            break
    watcher.cancel()


call(link_appears())
ok(CACHE.applied().version == EIGHTH.version and calls("awg")[-1]["argv"][0] == "syncconf" and reported()["error"] is None,
   "интерфейс появился (ip monitor link) — состояние применено без нового вопроса к control", reported())
stop_agents()

# 11. a state that does not hold together is not applied ───────────────────────
node, client = agent(NodeMode.APPLY)
call(node.start())
before = files()
forged = EIGHTH.model_copy(update={"firewall": FirewallState(tcp_ports=[1], udp_ports=[1])})
call(node.take(forged))
ok(files() == before and "не сходится" in reported()["error"], "состояние, чья версия не сходится с содержимым, не применяется", reported())
stop_agents()

# 11b. a link directory that cannot be written: an error in the report, not a dead agent
node, client = agent(NodeMode.APPLY)
call(node.start())
world(ssh_port=2204, endpoint_port=47222)
os.chmod(AWG_DIR, 0o555)
call(node.take(call(client.state(None))))
os.chmod(AWG_DIR, 0o700)
ok("awgc.conf не записан" in (reported()["error"] or "") and CACHE.applied().version == EIGHTH.version, "каталог связи только для чтения — ошибка в отчёте, узел работает дальше",
   reported())
stop_agents()
ok(world(ssh_port=2204, endpoint_port=47221).version == EIGHTH.version, "мир вернулся к версии 8")

# 12. end to end: control over real mutual TLS on localhost, the node's long poll ──
from awgscale.node.client import tls_transport  # noqa: E402


async def end_to_end():
    server = uvicorn.Server(server_config(control_settings()))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    scheduler = AsyncIOScheduler(timezone=UTC)
    scheduler.start()
    found = settings(NodeMode.APPLY, control_url=f"https://127.0.0.1:{CONTROL_PORT}")
    client = ControlClient(found, tls_transport)
    node = NodeAgent(found, run, client, scheduler)
    await node.start()
    following = asyncio.create_task(node.follow())
    results = {}
    for _ in range(50):
        await asyncio.sleep(0.1)
        last = SERVICE.nodes().nodes[0]
        if last.applied == EIGHTH.version:
            break
    results["first"] = SERVICE.nodes().nodes[0]
    await asyncio.sleep(POLL + 0.5)                       # a long poll that ends in 304 and is asked again
    with open(CONTROL_STATE, "w") as f:
        json.dump({"exitnodes": {"9": {**NODE9, "ssh_port": 2299}}}, f)
    await SERVICE.compile()
    started = time.monotonic()
    newest = SERVICE.state(9).version
    for _ in range(50):
        await asyncio.sleep(0.05)
        if SERVICE.nodes().nodes[0].applied == newest:
            break
    results["woken"] = time.monotonic() - started
    results["second"] = SERVICE.nodes().nodes[0]
    results["newest"] = newest
    following.cancel()
    scheduler.shutdown(wait=False)
    await client.forget()
    server.should_exit = True
    await serving
    return results


results = call(end_to_end())
ok(results["first"].applied == EIGHTH.version and results["first"].report.mode is NodeMode.APPLY, "по mTLS: узел спросил состояние, применил и отчитался", results["first"])
ok(results["second"].applied == results["newest"] and results["woken"] < POLL and read(FIREWALL_CONF).startswith('TCP_PORTS="2299"'),
   "новую версию узел получает долгим опросом сразу (не по таймеру), применяет и отчитывается", results)
ok(CACHE.trial() is None and CACHE.applied().version == results["newest"], "отчёт по mTLS дошёл — файрвол оставлен")

# the node believes no other control: a server certificate of another CA is refused
OTHER_KEY = os.path.join(T, "other.key")
OTHER_CA = os.path.join(T, "other.crt")
subprocess.run(["openssl", "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", OTHER_KEY, "-out", OTHER_CA,
                "-days", "2", "-subj", "/CN=other"], check=True, capture_output=True)


async def foreign():
    server = uvicorn.Server(server_config(control_settings()))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    answers = {}
    for name, found in (("foreign", settings(NodeMode.APPLY, control_url=f"https://127.0.0.1:{CONTROL_PORT}", ca_cert=OTHER_CA)),
                        ("wrong-name", settings(NodeMode.APPLY, control_url=f"https://127.0.0.1:{CONTROL_PORT}", server_name="panel"))):
        client = ControlClient(found, tls_transport)
        try:
            await client.state(None)
            answers[name] = "answered"
        except ControlAway as e:
            answers[name] = str(e)
        await client.forget()
    server.should_exit = True
    await serving
    return answers


answers = call(foreign())
ok(all("CERTIFICATE_VERIFY_FAILED" in answer or "certificate" in answer.lower() for answer in answers.values()),
   "узел не верит серверу чужого CA и серверу не с именем control", answers)

# 13. an edge (stage 2): the users' interface, the routing, the link in its edge form ──
from awgscale.control.models import NodeRole                     # noqa: E402
from awgscale.node.routing import Path as HomePath               # noqa: E402
from awgscale.node.routing import rules as edge_rules            # noqa: E402
from awgscale.node.users import render as render_users           # noqa: E402

GOLDEN_EDGE_LINK = os.path.join(HERE, "golden", "node-edge-awgc.conf")
GOLDEN_EDGE_USERS = os.path.join(HERE, "golden", "node-edge-awg0.conf")
GOLDEN_EDGE_RULES = os.path.join(HERE, "golden", "node-edge-rules.txt")
EDGE = NodeState.model_validate(json.load(open(os.path.join(HERE, "golden", "control.json")))["edge"])
EXIT_OF_EDGE = NodeState.sealed(role=NodeRole.EXIT, link=EDGE.link, firewall=EDGE.firewall.model_copy(update={"udp_ports": [EDGE.link.listen_port]}), stats=EDGE.stats)
USERS_KEY = "S" * 43 + "="


def golden(path, text, what):
    if WRITING:
        with open(path, "w") as f:
            f.write(text)
    ok(read(path) == text, f"{what} — как в золотом файле tests/golden/{os.path.basename(path)}", text)


ok(EDGE.digest() == EDGE.version and EDGE.role is NodeRole.EDGE, "состояние edge из золотого файла control читается узлом, версия сходится")
edge_link = render(EDGE.link, SECRETS, "ens3", edge=True)
exit_link = render(EDGE.link, SECRETS, "ens3")
golden(GOLDEN_EDGE_LINK, edge_link, "awgc.conf edge")
ok([line for line in edge_link.splitlines() if line not in exit_link.splitlines()] == ["Table = off", "AllowedIPs = 0.0.0.0/0"]
   and [line for line in exit_link.splitlines() if line not in edge_link.splitlines()] == ["AllowedIPs = 10.77.4.2/32"],
   "awgc.conf edge отличается от выхода только Table = off и AllowedIPs 0.0.0.0/0", edge_link)
users_text = render_users(EDGE.users, USERS_KEY)
golden(GOLDEN_EDGE_USERS, users_text, "awg0.conf edge")
ok("Address" not in users_text and "MTU" not in users_text and strip(users_text) == users_text and "PresharedKey = KKKK" in users_text
   and users_text.index("Jc = 4") < users_text.index("S1 = 33") < users_text.index("H1 = 1111") < users_text.index("I1 = <b 0xc0ffee>"),
   "awg0.conf: без адреса (172.16.17.1 — домашний), то, что берёт awg setconf; маскировка в порядке файла входа, PSK пиров на месте", users_text)
rules_text = "".join(f"## {path}\n" + edge_rules(EDGE.users, EDGE.routing, "ens3", path, IPv4Address("1.1.1.1")).restore_text(path) for path in HomePath)
golden(GOLDEN_EDGE_RULES, rules_text, "цепочки edge (связь и напрямую)")
link_rules = edge_rules(EDGE.users, EDGE.routing, "ens3", HomePath.LINK, IPv4Address("1.1.1.1")).restore_text(HomePath.LINK)
direct_rules = edge_rules(EDGE.users, EDGE.routing, "ens3", HomePath.DIRECT, IPv4Address("1.1.1.1")).restore_text(HomePath.DIRECT)
ok("--match-set edge_home dst -j MARK --set-mark 0x300" in link_rules and "-d 172.16.17.1/32 -p tcp -m tcp --dport 8088 -j MARK" in link_rules and "-j DNAT" not in link_rules
   and "-s 172.16.17.0/24 -o ens3 -j MASQUERADE" in link_rules and "-i awg0 -m set --match-set edge_susp src -j DROP" in link_rules,
   "связь: дом и переадресации помечены в таблицу 300, маскарад только в WAN, приостановленные отброшены", link_rules)
ok("--dport 53 -j DNAT --to-destination 1.1.1.1" in direct_rules and "8088" not in direct_rules and "-j MARK" not in direct_rules,
   "напрямую: ничего не помечено в связь, DNS — к публичному резолверу, API приложения не переадресуется", direct_rules)

EDGE_STATE = os.path.join(T, "edge-state")
PROC = os.path.join(T, "proc")
os.makedirs(os.path.join(PROC, "net", "ipv4", "conf", "all"))
with open(os.path.join(PROC, "net", "ipv4", "ip_forward"), "w") as f:
    f.write("1\n")
with open(os.path.join(PROC, "net", "ipv4", "conf", "all", "rp_filter"), "w") as f:
    f.write("2\n")
EDGE_CACHE = Cache(Path(EDGE_STATE))


class Answers:
    """Control as an edge's node sees it: reports get through while `reachable`, SSH is reached from outside."""

    reachable = True

    async def report(self, report):
        if not Answers.reachable:
            raise ControlAway("control is not reached")
        return Accepted(verified=True if report.trial else None)

    async def state(self, since):
        raise ControlAway("not asked here")


def edge_agent(mode, **more):
    async def made():
        scheduler = AsyncIOScheduler(timezone=UTC)
        scheduler.start()
        found = settings(mode, state_dir=EDGE_STATE, proc_sys=PROC, iptables=os.path.join(BIN, "iptables"), iptables_save=os.path.join(BIN, "iptables-save"),
                         iptables_restore=os.path.join(BIN, "iptables-restore"), ipset=os.path.join(BIN, "ipset"), conntrack=os.path.join(BIN, "conntrack"), **{"rollback_seconds": 30, "stats_timeout_seconds": 0.2, **more})
        made_agent = NodeAgent(found, run, Answers(), scheduler)
        AGENTS.append((scheduler, ControlClient(found, Gate)))
        return made_agent
    return call(made())


def forget_calls():
    with contextlib.suppress(FileNotFoundError):
        os.remove(CALLS)


def changing():
    """The calls that would change something: everything but reading."""
    return [c for c in calls() if c["tool"] in ("iptables-restore", "iptables", "conntrack") or c["tool"] == "ipset" and c["argv"][:1] != ["save"]
            or c["tool"] == "awg" or c["tool"] == "ip" and c["argv"][:1] in (["link"], ["rule"]) or c["argv"][2:3] in (["add"], ["replace"], ["del"])]


with open(os.path.join(AWG_DIR, "awgc.conf"), "w") as f:
    f.write(exit_link)
for name in ("awg0.key",):
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(AWG_DIR, name))
forget_calls()

# the server's key of the users is not there yet: nothing is applied, the report says why
node = edge_agent(NodeMode.APPLY)
call(node.start())
call(node.take(EDGE))
report, _ = call(node.build_report())
ok("awg0.key" in (report.error or "") and read(os.path.join(AWG_DIR, "awgc.conf")) == exit_link and changing() == [] and EDGE_CACHE.applied() is None,
   "ключа awg0.key нет: ошибка в отчёте, ничего не применено — и связь осталась в форме выхода", (report.error, changing()))
stop_agents()
with open(os.path.join(AWG_DIR, "awg0.key"), "w") as f:
    f.write(USERS_KEY + "\n")

# observe: says what it would change, in short Russian lines; writes nothing
forget_calls()
node = edge_agent(NodeMode.OBSERVE)
call(node.start())
call(node.take(EDGE))
report, _ = call(node.build_report())
ok(report.error is None and report.pending[:2] == ["link: Table — → off (after awg-quick@awgc restarts)", "link: AllowedIPs 10.77.4.2/32 → 0.0.0.0/0"]
   and {"пользователи: +интерфейс awg0", "пиры: +2", "маршруты: +172.16.17.0/24 → awg0", "маршруты: +правила edge", "маршруты: +домашние сети (4)",
        "пауза: +адреса (1)", "маршруты: +правило fwmark 0x300 → таблица 300", "маршруты: таблица 300 → awgc"} <= set(report.pending)
   and any(line.startswith("firewall: udp") and line.endswith("→ 39555 47214") for line in report.pending),
   "наблюдение на выходе, который станет edge: связь, интерфейс пользователей, пиры, маршруты, наборы, файрвол", report.pending)
ok(changing() == [] and read(os.path.join(AWG_DIR, "awg0.conf")) is None, "и ничего не записано и не запущено", changing())
seen_path = os.path.join(EDGE_STATE, "seen.json")
ok(oct(os.stat(seen_path).st_mode & 0o777) == "0o600" and "K" * 43 + "=" in read(seen_path) and EDGE_CACHE.seen() == EDGE,
   "seen.json с PSK пользователей — 0600, PSK текстом (JSON), читается обратно с той же версией", oct(os.stat(seen_path).st_mode))
stop_agents()

# apply: the link in its edge form, awg0 made by the node, the sets, the chains, the rule and the table
forget_calls()
node = edge_agent(NodeMode.APPLY)
call(node.start())
call(node.report())                                                      # control answered: home goes through the link
call(node.take(EDGE))
report, _ = call(node.build_report())
done = [(c["tool"], c["argv"][:4]) for c in changing()]
ok(report.error is None and EDGE_CACHE.applied() == EDGE and read(os.path.join(AWG_DIR, "awgc.conf")) == edge_link
   and read(os.path.join(AWG_DIR, "awg0.conf")) == users_text, "edge применён: awgc.conf в форме edge, awg0.conf записан, состояние сохранено", report)
ok(done[:7] == [("awg", ["syncconf", "awgc", "/dev/stdin"]), ("ip", ["link", "add", "awg0", "type"]), ("ip", ["link", "set", "dev", "awg0"]),
                ("awg", ["syncconf", "awg0", "/dev/stdin"]), ("ip", ["link", "set", "dev", "awg0"]), ("ip", ["-4", "route", "replace", "172.16.17.0/24"]),
                ("ipset", ["restore"])] and done[7][0] == "iptables-restore" and sum(1 for c in changing() if c["tool"] == "iptables" and "-I" in c["argv"]) == 6,
   "порядок: связь, awg0 сделан (amneziawg, alias), syncconf, MTU и включён, маршрут 172.16.17.0/24, наборы, цепочки, шесть переходов", done)
ipset_text = [c for c in calls("ipset") if c["argv"] == ["restore"]][0]["stdin"]
ok("swap edge_home_new edge_home" in ipset_text and "add edge_susp_new 172.16.17.3/32" in ipset_text and "add edge_home_new 5.8.0.0/18" in ipset_text,
   "наборы наполняются рядом и подменяются разом (swap)", ipset_text)
ok("-I PREROUTING 1 -j EDGE-RAW" in " ".join(" ".join(c["argv"]) for c in calls("iptables")) and any(c["argv"][:3] == ["-4", "rule", "add"] for c in calls("ip"))
   and any(c["argv"][:4] == ["-4", "route", "replace", "default"] and "300" in c["argv"] for c in calls("ip")), "переход, правило fwmark и таблица 300 поставлены")
ok(EDGE_CACHE.edge() is not None and oct(os.stat(os.path.join(EDGE_STATE, "state.json")).st_mode & 0o777) == "0o600", "edge.json — узел сделал edge; state.json с PSK — 0600")
synced_users = [c for c in calls("awg") if c["argv"][1:2] == ["awg0"]][0]["stdin"]
ok(synced_users == strip(users_text) and "PresharedKey = LLLL" in synced_users, "awg0 получил файл через stdin awg syncconf")

# the path: control silent → home and DNS directly; the check is the job's
before = len(calls("iptables-restore"))
call(node.check_path())
ok(len(calls("iptables-restore")) == before, "связь жива и control отвечал — путь тот же, ничего не переписано")
node._NodeAgent__contact = node._NodeAgent__contact - __import__("datetime").timedelta(seconds=1000)
call(node.check_path())
switched = calls("iptables-restore")[-1]["stdin"] if len(calls("iptables-restore")) > before else ""
ok("DNAT --to-destination 1.1.1.1" in switched and "awgscale-edge direct" in switched and calls("conntrack")[-1]["argv"] == ["-D", "--mark", "0x300"],
   "control молчит дольше окна — дом напрямую, DNS к резолверу, соединения через связь забыты", (switched, calls("conntrack")))
call(node.report())                                                      # control answers again: back at once
ok("awgscale-edge link" in calls("iptables-restore")[-1]["stdin"] and calls("conntrack")[-1]["argv"] == ["-D", "--mark", "0x301"],
   "control ответил — сразу обратно через связь, прямые соединения домой забыты", calls("conntrack")[-1])

# back to an exit: everything of the edge goes, the link takes the exit's form again
forget_calls()
call(node.take(EXIT_OF_EDGE))
report, _ = call(node.build_report())
ok(report.error is None and read(os.path.join(AWG_DIR, "awgc.conf")) == exit_link and read(os.path.join(AWG_DIR, "awg0.conf")) is None
   and not os.path.exists(os.path.join(FLAGS, "awg0-there")) and EDGE_CACHE.edge() is None and os.path.exists(os.path.join(AWG_DIR, "awg0.key")),
   "edge → выход: awgc.conf в форме выхода, awg0 удалён, awg0.conf удалён (ключ остаётся), edge.json снят", report)
removed = " | ".join(" ".join(c["argv"]) for c in calls("iptables"))
ok(all(f"-X {chain}" in removed for chain in ("EDGE-RAW", "EDGE-MARK", "EDGE-MSS", "EDGE-DNAT", "EDGE-SNAT", "EDGE-FORWARD"))
   and any(c["argv"][:2] == ["destroy", "edge_home"] for c in calls("ipset")) and any(c["argv"][:3] == ["-4", "rule", "del"] for c in calls("ip"))
   and any(c["argv"][:4] == ["-4", "route", "flush", "table"] for c in calls("ip")), "переходы, цепочки, наборы, правило и таблица сняты", removed)
ok(set(report.pending) >= {"маршруты: −правила edge", "пользователи: −интерфейс awg0", "пользователи: −awg0.conf", "link: AllowedIPs 0.0.0.0/0 → 10.77.4.2/32"},
   "отчёт называет, что снято", report.pending)
forget_calls()
call(node.take(EXIT_OF_EDGE))
ok([c for c in calls() if c["tool"] in ("iptables", "ipset", "iptables-restore", "conntrack")] == [], "выход без edge.json: ни одного вопроса к iptables и ipset")
stop_agents()

# an edge on trial whose reports never get through: the exit comes back whole
Answers.reachable = False
node = edge_agent(NodeMode.APPLY, rollback_seconds=ROLLBACK)
call(node.start())
call(node.take(EDGE))
ok(os.path.exists(os.path.join(FLAGS, "awg0-there")) and EDGE_CACHE.trial() is not None and EDGE_CACHE.edge() is not None, "выход → edge на испытании: awg0 и правила стоят")
forget_calls()
wait(ROLLBACK + 1)
report, _ = call(node.build_report())
ok(not os.path.exists(os.path.join(FLAGS, "awg0-there")) and EDGE_CACHE.edge() is None and EDGE_CACHE.trial() is None and EDGE_CACHE.applied() == EXIT_OF_EDGE
   and read(os.path.join(AWG_DIR, "awgc.conf")) == exit_link and read(os.path.join(AWG_DIR, "awg0.conf")) is None
   and any(c["argv"][-2:] == ["-X", "EDGE-MARK"] for c in calls("iptables")) and "пользователи и маршруты edge: откатаны" in report.pending,
   "отчёт не дошёл за окно: файрвол, awg0, цепочки и awgc.conf выхода — всё как до испытания", (report.pending, EDGE_CACHE.edge()))
stop_agents()
Answers.reachable = True
os.remove(os.path.join(EDGE_STATE, "rejected.json"))                    # the same version is tried again below

# a restart, and a reboot, of an edge: the kept state is applied at start, before control is asked
node = edge_agent(NodeMode.APPLY)
call(node.start())
call(node.take(EDGE))
ok(EDGE_CACHE.applied() == EDGE and EDGE_CACHE.trial() is None, "edge применён и оставлен")
stop_agents()
Answers.reachable = False
forget_calls()
node = edge_agent(NodeMode.APPLY)
call(node.start())
ok([c for c in calls() if c["tool"] in ("iptables-restore", "conntrack") or c["argv"][:2] == ["link", "add"]] == [],
   "перезапуск агента на живом edge (control ещё не спрошен, рукопожатие свежее): ничего не переписано, соединения не тронуты", changing())
stop_agents()
flag("awg0-there", False)
os.remove(RULES)
forget_calls()
node = edge_agent(NodeMode.APPLY)
call(node.start())
restored = calls("iptables-restore")
ok(any(c["argv"][:3] == ["link", "add", "awg0"] for c in calls("ip")) and restored and "awgscale-edge link" in restored[-1]["stdin"]
   and any(c["argv"] == ["restore"] for c in calls("ipset")), "после перезагрузки (ядро пустое, control недоступен): узел сам делает awg0, наборы и цепочки из сохранённого состояния",
   changing())
call(node.take(EXIT_OF_EDGE))
Answers.reachable = True
stop_agents()

# what is refused: an edge without its parts, another role, a strict rp_filter
node = edge_agent(NodeMode.APPLY)
call(node.start())
call(node.take(NodeState.sealed(role=NodeRole.EDGE, link=EDGE.link, firewall=EDGE.firewall, stats=EDGE.stats)))
ok("нет пользователей" in call(node.build_report())[0].error, "edge без пользователей и маршрутизации не применяется")
call(node.take(NodeState.sealed(role=NodeRole.ENTRY_HOME, link=EDGE.link, firewall=EDGE.firewall, stats=EDGE.stats)))
ok("роль entry-home" in call(node.build_report())[0].error, "роль entry-home этот узел не применяет")
with open(os.path.join(PROC, "net", "ipv4", "conf", "all", "rp_filter"), "w") as f:
    f.write("1\n")
forget_calls()
call(node.take(EDGE))
ok("rp_filter" in (call(node.build_report())[0].error or "") and changing() == [] and read(os.path.join(AWG_DIR, "awgc.conf")) == exit_link,
   "rp_filter строгий: edge не применяется (ответы из дома отбрасывались бы), ничего не тронуто", call(node.build_report())[0].error)
stop_agents()


# the users' one name on an edge: the responder and the web pass on the server's own address, off without `dns`
from dnslib import DNSRecord                                          # noqa: E402

from awgscale.control.models import DnsState, EdgeTarget              # noqa: E402

with open(os.path.join(PROC, "net", "ipv4", "conf", "all", "rp_filter"), "w") as f:
    f.write("0\n")


DNS_PORT = free_port()
WEB_PORT = free_port()
while WEB_PORT == DNS_PORT:                 # the name answers on TCP too: one port for both and the web pass cannot bind
    WEB_PORT = free_port()
GEO_STATE = NodeState.sealed(
    role=NodeRole.EDGE, link=EDGE.link, firewall=EDGE.firewall, stats=EDGE.stats, users=EDGE.users, routing=EDGE.routing,
    dns=DnsState(zones=["net.example.org"], home="127.0.0.2", edges=[EdgeTarget(address="127.0.0.1", ssh_port=free_port())], nameservers=["ns1.example.org"]),
)
HOME_SAW = []


async def home_side(reader, writer):
    HOME_SAW.append(await reader.read(200))
    writer.write(b"from home")
    await writer.drain()
    writer.close()


async def ask_name():
    loop = asyncio.get_running_loop()
    got = loop.create_future()

    class Client(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            got.set_result(data)

    # asked from another /24 than home's 127.0.0.2: the home entry's own network counts as home
    transport, _ = await loop.create_datagram_endpoint(Client, local_addr=("127.1.0.1", 0), remote_addr=("127.0.0.1", DNS_PORT))
    transport.sendto(DNSRecord.question("net.example.org").pack())
    try:
        return DNSRecord.parse(await asyncio.wait_for(got, 3))
    finally:
        transport.close()


async def through_web():
    reader, writer = await asyncio.open_connection("127.0.0.1", WEB_PORT)
    writer.write(b"hello")
    await writer.drain()
    try:
        back = await asyncio.wait_for(reader.read(100), 3)
    except TimeoutError:
        back = b"(nothing in 3 s)"
    writer.close()
    return back


async def web_closed():
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", WEB_PORT)
    except OSError:
        return True
    writer.close()
    return False


def geo_round():
    home = call(asyncio.start_server(home_side, "127.0.0.2", WEB_PORT))
    node = edge_agent(NodeMode.APPLY, dns_port=DNS_PORT, web_ports=[WEB_PORT])
    call(node.take(GEO_STATE))
    answer = call(ask_name())
    back = call(through_web())
    call(node.take(EDGE))
    closed = call(web_closed())
    home.close()
    return answer, back, closed


geo_answer, geo_back, geo_closed = geo_round()
ok([str(record.rdata) for record in geo_answer.rr] == ["127.0.0.1"] and geo_answer.header.aa, "край с dns отвечает на имя на своём адресе (спрашивающий не из дома — края)", geo_answer)
ok(geo_back == b"from home" and HOME_SAW and HOME_SAW[0].startswith(b"PROXY TCP4 127.0.0.1 127.0.0.1 ") and HOME_SAW[0].endswith(f" {WEB_PORT}\r\nhello".encode()),
   "веб края передан домой: сначала строка PROXY v1 с адресом спрашивающего, потом его байты; ответ дома — обратно", (geo_back, HOME_SAW))
ok(geo_closed, "состояние без dns — порты края закрыты")
stop_agents()


# the TLS context: made once, made anew when a certificate file changes ──────────
CONTEXTS = []


class Counted(Gate):
    def __init__(self, context):
        CONTEXTS.append(context)
        super().__init__(context)


node, client = agent(NodeMode.OBSERVE, transport=Counted)
call(node.report())
call(node.report())
ok(len(CONTEXTS) == 2 and CONTEXTS[0] is CONTEXTS[1], "один TLS-контекст на все отчёты", len(CONTEXTS))
stamp = os.stat(NODE_CERT).st_mtime_ns + 1_000_000_000
os.utime(NODE_CERT, ns=(stamp, stamp))
call(node.report())
ok(CONTEXTS[-1] is not CONTEXTS[0], "сертификат обновлён: контекст прочитан заново")
stop_agents()

STATS.shutdown()
shutil.rmtree(T, ignore_errors=True)
print(f"\n{PASS} of {PASS + FAIL} checks passed")
sys.exit(1 if FAIL else 0)
