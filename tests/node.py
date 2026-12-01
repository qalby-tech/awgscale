#!/usr/bin/env python3
"""The node agent (src/awgscale/node) on stand-ins: `awg`, `ip` and `exit-firewall.sh` write down what they are
asked; the exit's files are made by today's own scripts (exits/remote/link.sh and firewall.sh arm, with /etc
moved into a temporary directory), so a node in observe on such an exit must find nothing to change. Control is
the real service (src/awgscale/control): asked in process for the unit checks, and over real mutual TLS on
localhost for the end-to-end one.

    uv run python tests/node.py
    GOLDEN_WRITE=1 uv run python tests/node.py      writes the golden link file again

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
from ipaddress import IPv4Interface, IPv4Network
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
from awgscale.control.models import FirewallState, LinkPeer, LinkState, NodeMode, NodeState  # noqa: E402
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

STATS.shutdown()
shutil.rmtree(T, ignore_errors=True)
print(f"\n{PASS} of {PASS + FAIL} checks passed")
sys.exit(1 if FAIL else 0)
