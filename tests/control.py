#!/usr/bin/env python3
"""The control service (src/awgscale/control) on stand-ins: the exits' registry in a file, a cascade.conf and the
entry's link files in a temporary directory, `awg` a stand-in that derives a made-up public key. The states it
compiles are kept in tests/golden/control.json; the API is asked in process (as a node of a link address) and
then over real mutual TLS on localhost, with a CA made by `python -m awgscale.control ca-init`.

    uv run python tests/control.py
    GOLDEN_WRITE=1 uv run python tests/control.py      writes the golden file again

Nothing live is touched; the keys here are made up or made for this run only."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN_FILE = os.path.join(HERE, "golden", "control.json")
WRITING = os.environ.get("GOLDEN_WRITE") == "1"
GOLDEN = {} if WRITING else json.load(open(GOLDEN_FILE))

T = tempfile.mkdtemp(prefix="control-test-")
BIN, LINKS, CASCADE, PKI, OTHER = (os.path.join(T, d) for d in ("bin", "links", "cascade", "pki", "other"))
for d in (BIN, LINKS, CASCADE, OTHER):
    os.makedirs(d)
STATE_FILE = os.path.join(T, "state.json")
POLL = 2.0


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
with open(os.path.join(BIN, "awg"), "w") as f:
    f.write("#!/usr/bin/env python3\nimport base64, hashlib, sys\n"
            "if sys.argv[1:] != ['pubkey']: sys.exit(1)\n"
            "print(base64.b64encode(hashlib.sha256(sys.stdin.read().strip().encode()).digest()).decode())\n")
os.chmod(os.path.join(BIN, "awg"), 0o755)
os.environ.update(
    CONTROL_LINKS_DIR=LINKS, CASCADE_DIR=CASCADE, CONTROL_AWG=os.path.join(BIN, "awg"), CONTROL_STATE_FILE=STATE_FILE,
    CONTROL_CA_KEY=os.path.join(PKI, "ca.key"), CONTROL_CA_CERT=os.path.join(PKI, "ca.crt"),
    CONTROL_SERVER_KEY=os.path.join(PKI, "control.key"), CONTROL_SERVER_CERT=os.path.join(PKI, "control.crt"),
    CONTROL_POLL_SECONDS=str(POLL), CONTROL_BIND="127.0.0.1", CONTROL_PORT=str(PORT), CONTROL_TOKEN_FILE=os.path.join(T, "token"),
)
with open(os.environ["CONTROL_TOKEN_FILE"], "w") as f:
    f.write("s3cret-token\n")
os.environ.pop("EXITS_STATS_PORT", None)
os.environ.pop("EXITS_CLIENT_CONF", None)

import uvicorn                                                     # noqa: E402  (the environment above must be set first)

from awgscale.control.__main__ import main, server_config         # noqa: E402
from awgscale.control.app import app, local_app                   # noqa: E402
from awgscale.control.compile import Compiler                     # noqa: E402
from awgscale.control.factory import build_service, build_store, get_service  # noqa: E402
from awgscale.control.identity import WithClientName              # noqa: E402
from awgscale.control.models import NodeState                     # noqa: E402
from awgscale.control.reach import tcp_reaches                    # noqa: E402
from awgscale.control.reports import Reports                      # noqa: E402
from awgscale.control.service import ControlService               # noqa: E402
from awgscale.control.settings import get_settings                # noqa: E402
from awgscale.core.ashell import run                              # noqa: E402
from awgscale.exits.registry import Registry                      # noqa: E402
from awgscale.service.errors import Down                          # noqa: E402

LOOP = asyncio.new_event_loop()
PASS = FAIL = 0


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:1200])


def kept(key, value):
    """Is `value` what the package gave here when the golden file was written? (GOLDEN_WRITE=1: it is written now)"""
    if WRITING:
        GOLDEN[key] = value
        return True
    return GOLDEN.get(key) == value


def call(work):
    return LOOP.run_until_complete(work)


# ── the world: two exits as the stack has them (exit 3 sits on awgk2, as on a real entry) ──
PRIVATE = {"awgk1": "a" * 43 + "=", "awgk2": "b" * 43 + "=", "awgk9": "c" * 43 + "="}
NODES = {
    "1": {"address": "203.0.113.10", "ssh_port": 22, "managed": True, "port": 47211},
    "3": {"address": "203.0.113.30", "ssh_port": 2222, "managed": False, "port": 47213, "iface": "awgk2"},
}
EXITS = ['"1:awgk1:10.77.1.2:exit1-nl:2"', '"3:awgk2:10.77.2.2:exit2-nl:1"']


ENDPOINT_PORTS = {"awgk1": 47211, "awgk2": 47213, "awgk9": 47219}     # the port each exit listens on: the registry's, as on a healthy entry


def link_file(iface, address, private=None, port=None, endpoint=True):
    endpoint_line = f"Endpoint = 203.0.113.10:{port or ENDPOINT_PORTS[iface]}\n" if endpoint else ""
    with open(os.path.join(LINKS, iface + ".conf"), "w") as f:
        f.write(f"[Interface]\nPrivateKey = {private or PRIVATE[iface]}\nAddress = {address}/32\nMTU = 1280\nTable = off\nJc = 4\n\n"
                f"[Peer]\nPublicKey = {'E' * 43}=\nPresharedKey = {'P' * 43}=\n{endpoint_line}AllowedIPs = 0.0.0.0/0\n")


def world(nodes=None, exits=None, extra_ru_nets=""):
    reports = json.load(open(STATE_FILE)).get("nodereports", {}) if os.path.exists(STATE_FILE) else {}
    with open(STATE_FILE, "w") as f:
        json.dump({"exitnodes": nodes or NODES, "nodereports": reports}, f)
    extra_line = f'EXTRA_RU_NETS="{extra_ru_nets}"\n' if extra_ru_nets else ""
    with open(os.path.join(CASCADE, "cascade.conf"), "w") as f:
        f.write('CLIENT_IF="awg0"\nCLIENT_SUBNET="172.16.17.0/24"\n' + extra_line + "EXITS=(\n    " + "\n    ".join(exits or EXITS) + "\n)\n")


# the entry's users' interface, as the users service writes awg0.conf (stand-in keys); the server's private key must never travel
USERS_PRIVATE = "U" * 43 + "="
USERS = [("anna", "A" * 43 + "=", "K" * 43 + "=", "172.16.17.2"), ("boris", "B" * 43 + "=", "L" * 43 + "=", "172.16.17.3")]


def users_file(users=USERS):
    head = (f"[Interface]\nPrivateKey = {USERS_PRIVATE}\nAddress = 172.16.17.1/24\nListenPort = 39555\nJc = 4\nJmin = 10\nJmax = 50\nS1 = 33\nS2 = 77\n"
            "H1 = 1111\nH2 = 2222\nH3 = 3333\nH4 = 4444\nI1 = <b 0xc0ffee>\n")
    peers = "".join(f"\n[Peer]\n#_Name = {name}\nPublicKey = {public}\nPresharedKey = {preshared}\nAllowedIPs = {address}/32\n" for name, public, preshared, address in users)
    with open(os.path.join(LINKS, "awg0.conf"), "w") as f:
        f.write(head + peers)


def zone(lines):
    with open(os.path.join(CASCADE, "ru.zone"), "w") as f:
        f.write("".join(line + "\n" for line in lines))


link_file("awgk1", "10.77.1.2")
link_file("awgk2", "10.77.2.2")
world()
class Reach:
    """The look at an exit's SSH from outside, as a stand-in: what it answers, and who it was asked about."""

    answer = True
    asked = []

    async def __call__(self, address, port, timeout):
        Reach.asked.append((str(address), port, timeout))
        return Reach.answer


SERVICE = build_service(get_settings(), reach=Reach())
app.dependency_overrides[get_service] = lambda: SERVICE
local_app.dependency_overrides[get_service] = lambda: SERVICE


def versions():
    return {index: SERVICE.state(index).version for index in (1, 3)}


# 1. the compile
try:
    SERVICE.state(1)
    ok(False, "до первой сборки состояния нет")
except Down:
    ok(True, "до первой сборки состояния нет: Down (503), не пустой ответ")
call(SERVICE.compile())
states = {str(index): SERVICE.state(index).model_dump(mode="json") for index in (1, 3)}
ok(kept("states", states), "состояния выходов 1 и 3 — как в золотом файле", states)
ok(states["3"]["link"]["address"] == "10.77.2.1/30" and states["3"]["stats"]["address"] == "10.77.2.1" and SERVICE.link_address(3).compressed == "10.77.2.1",
   "выход 3 на awgk2: адреса его связи — из строки каскада, а не по номеру", states["3"])
ok(states["1"]["firewall"] == {"tcp_ports": [22], "udp_ports": [47211], "extra_v4": ["-i awgc -p tcp -s 10.77.1.2 -d 10.77.1.1 --dport 9101"]},
   "файрвол — те же порты и правило мониторинга, что firewall.sh arm пишет сегодня", states["1"]["firewall"])
text = json.dumps(states)
ok(not any(private in text for private in PRIVATE.values()) and "P" * 43 not in text, "закрытых ключей и PSK в состоянии нет")
ok(all(len(state["version"]) == 64 and state["schema"] == 1 and state["role"] == "exit" for state in states.values()), "версия — sha256, схема 1, роль exit")

# 2. the version: the same inputs, the same version; one changed input, a new one
first = versions()
call(SERVICE.compile())
ok(versions() == first, "та же сборка ещё раз — те же версии")
world(nodes={**NODES, "1": {**NODES["1"], "ssh_port": 2200}})
call(SERVICE.compile())
changed = versions()
ok(changed[1] != first[1] and changed[3] == first[3] and SERVICE.state(1).firewall.tcp_ports == [2200], "порт SSH выхода 1 изменился — новая версия у него одного", changed)
world()
call(SERVICE.compile())
ok(versions() == first, "вход вернулся — вернулась и прежняя версия")
link_file("awgk1", "10.77.1.2", private="d" * 43 + "=")
call(SERVICE.compile())
ok(versions()[1] != first[1], "у связи входа новый ключ — новая версия")
link_file("awgk1", "10.77.1.2")
call(SERVICE.compile())
os.rename(os.path.join(LINKS, "awgk2.conf"), os.path.join(T, "awgk2.away"))
call(SERVICE.compile())
answer = SERVICE.nodes().model_dump(mode="json")
ok(versions() == first and answer["nodes"][1]["error"] == "файла связи awgk2.conf нет или он не читается" and answer["nodes"][1]["version"] == first[3],
   "файла связи нет — остаётся последнее хорошее состояние, причина рядом", answer["nodes"][1])
os.rename(os.path.join(T, "awgk2.away"), os.path.join(LINKS, "awgk2.conf"))
call(SERVICE.compile())
link_file("awgk1", "10.77.1.2", endpoint=False)
world(nodes={**NODES, "1": {**NODES["1"], "port": 70000}, "5": {**NODES["1"], "address": "203.0.113.50", "port": 70000}})
call(SERVICE.compile())
answer = {node["index"]: node for node in SERVICE.nodes().model_dump(mode="json")["nodes"]}
ok(versions() == first and "listen_port" in str(answer[1]["error"]) and answer[5]["version"] is None and answer[5]["error"] and answer[3]["error"] is None,
   "запись выхода с негодным портом (в файле связи нет Endpoint) — ошибка у него одного, остальные собираются", answer)
world()
call(SERVICE.compile())
ok(SERVICE.state(1).link.listen_port == 47211 and versions() == first, "в файле связи нет Endpoint — порт из реестра, как раньше")
link_file("awgk1", "10.77.1.2", port=51820)
call(SERVICE.compile())
ok(SERVICE.state(1).link.listen_port == 51820 and SERVICE.state(1).firewall.udp_ports == [51820] and versions()[1] != first[1],
   "порт выхода — из Endpoint файла связи входа, а не вычисленный в реестре (adopt)", SERVICE.state(1).link)
link_file("awgk1", "10.77.1.2")
call(SERVICE.compile())
with open(STATE_FILE, "w") as f:
    json.dump({"exitnodes": {"1": {"ssh_port": 22}}}, f)
call(SERVICE.compile())
ok(versions() == first, "реестр выходов не читается — состояния не меняются")
world()
call(SERVICE.compile())



class Flaky:
    """The compiler of the service, until the database goes away."""

    def __init__(self, compiler):
        self.compiler = compiler
        self.down = False

    async def compile(self):
        if self.down:
            raise Down("database: connection refused")
        return await self.compiler.compile()


flaky = Flaky(Compiler(get_settings(), Registry(build_store(get_settings())), run))
other = ControlService(get_settings(), flaky, Reports(build_store(get_settings())))
call(other.compile())
flaky.down = True
call(other.compile())
ok(other.state(1).version == first[1] and other.state(3).version == first[3], "база недоступна — состояния не меняются и не пустеют")

# 3. the API in process: a node by its certificate's name and its link address
CLIENTS = {}


def client(name, address):
    if (name, address) not in CLIENTS:
        CLIENTS[name, address] = httpx.AsyncClient(transport=httpx.ASGITransport(app=WithClientName(app, name), client=(address, 40000)), base_url="https://control")
    return CLIENTS[name, address]


async def ask(name, address, method, path, body=None):
    answer = await client(name, address).request(method, path, json=body)
    return answer.status_code, (answer.json() if answer.content else None)


code, body = call(ask("CN=3", "10.77.2.1", "GET", "/v1/state"))
ok(code == 200 and body["version"] == first[3] and body == states["3"], "узел 3 со своего адреса получает своё состояние", (code, body))
ok(NodeState.model_validate(body).digest() == body["version"], "версию из ответа можно пересчитать: sha256 канонического JSON остального")
started = time.monotonic()
code, body = call(ask("CN=3", "10.77.2.1", "GET", f"/v1/state?since={first[3]}"))
ok(code == 304 and body is None and POLL - 0.2 <= time.monotonic() - started < POLL + 1.5, "версия та же — ответ 304 без тела через время опроса", (code, time.monotonic() - started))
started = time.monotonic()
code, body = call(ask("CN=3", "10.77.2.1", "GET", "/v1/state?since=" + "0" * 64))
ok(code == 200 and body["version"] == first[3] and time.monotonic() - started < 0.5, "версия другая — ответ сразу")


async def woken():
    waiting = asyncio.create_task(ask("CN=3", "10.77.2.1", "GET", f"/v1/state?since={first[3]}"))
    await asyncio.sleep(0.3)
    world(nodes={**NODES, "3": {**NODES["3"], "ssh_port": 2223}})
    await SERVICE.compile()
    return await waiting


started = time.monotonic()
code, body = call(woken())
ok(code == 200 and body["version"] != first[3] and body["firewall"]["tcp_ports"] == [2223] and time.monotonic() - started < POLL - 0.5,
   "ждущий опрос будит новая версия, не таймер", (code, time.monotonic() - started))
world()
call(SERVICE.compile())
for name, address, why in (("CN=1", "10.77.2.1", "узел 1 с адреса узла 3"), ("CN=3", "10.77.3.1", "узел 3 с адреса по своему номеру, а связь у него — awgk2"),
                           ("CN=7", "10.77.7.1", "узел, которого нет в реестре"), ("CN=panel", "10.77.2.1", "панель за состоянием"),
                           ("CN=nobody", "10.77.2.1", "чужое имя"), (None, "10.77.2.1", "без сертификата")):
    code, body = call(ask(name, address, "GET", "/v1/state"))
    ok(code == 403 and body["ok"] is False, f"отказ 403: {why}", (code, body))
code, body = call(ask("CN=1", "10.77.2.1", "POST", "/v1/report", {"mode": "observe"}))
ok(code == 403, "отчёт не со своего адреса — 403", (code, body))

REPORT = {"applied": first[3], "mode": "observe", "error": None, "pending": ["firewall: tcp 22 → 2222"], "handshake_age_seconds": 12.5, "received_bytes": 1000, "sent_bytes": 2000, "load": 0.25, "stats_answers": True,
          "trial": None}
code, body = call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", REPORT))
ok((code, body) == (200, {"ok": True, "verified": None}) and Reach.asked == [], "отчёт узла принят; испытания нет — SSH снаружи не проверяется", (code, body, Reach.asked))
code, body = call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", {**REPORT, "mode": "apply", "trial": first[3]}))
ok((code, body) == (200, {"ok": True, "verified": True}) and Reach.asked == [("203.0.113.30", 2222, 3.0)],
   "отчёт с файрволом на испытании: control проверил SSH выхода 3 снаружи (адрес и порт из реестра, короткое ожидание) — подтверждено", (code, body, Reach.asked))
Reach.answer = False
code, body = call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", {**REPORT, "mode": "apply", "trial": first[3]}))
ok((code, body) == (200, {"ok": True, "verified": False}), "SSH снаружи не ответил — отчёт принят, но не подтверждён", (code, body))
Reach.answer = True
ok(call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", {**REPORT, "trial": "abc"}))[0] == 422, "версия на испытании не по форме — 422")
code, body = call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", REPORT))
ok(call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", {**REPORT, "index": 1}))[0] == 422 and call(ask("CN=3", "10.77.2.1", "POST", "/v1/report", {"mode": "fix"}))[0] == 422,
   "отчёт не по форме (лишнее поле, чужой режим) — 422")
code, body = call(ask("CN=panel", "127.0.0.1", "GET", "/v1/nodes"))
three = body["nodes"][1] if code == 200 else {}
ok(code == 200 and [node["index"] for node in body["nodes"]] == [1, 3] and three["applied"] == first[3] and three["report"] == REPORT and three["reported"] and body["compiled"],
   "панель видит узлы: версии, применённую версию и время отчёта", body)
nodes_shape = [{key: node[key] for key in ("index", "role", "version", "error", "applied")} for node in body["nodes"]]
ok(kept("nodes", nodes_shape), "список узлов — как в золотом файле", nodes_shape)
ok(call(ask("CN=3", "10.77.2.1", "GET", "/v1/nodes"))[0] == 403, "узлу список узлов не дают")
ok(json.load(open(STATE_FILE))["nodereports"]["3"]["report"] == REPORT, "отчёт записан и в хранилище (meta, nodereports)")
fresh = Reports(build_store(get_settings()))
call(fresh.load())
ok(fresh.last(3) is not None and fresh.last(3).report.model_dump(mode="json") == REPORT, "после перезапуска последний отчёт узла на месте")
for found in CLIENTS.values():
    call(found.aclose())



async def real_reach():
    listener = await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0)
    open_port = listener.sockets[0].getsockname()[1]
    reached = await tcp_reaches(__import__("ipaddress").IPv4Address("127.0.0.1"), open_port, 2)
    listener.close()
    await listener.wait_closed()
    started = time.monotonic()
    closed = await tcp_reaches(__import__("ipaddress").IPv4Address("127.0.0.1"), free_port(), 2)
    return reached, closed, time.monotonic() - started


reached, closed, took = call(real_reach())
ok(reached is True and closed is False and took < 1, "настоящая проверка: открытый порт — да, закрытый — нет и сразу", (reached, closed, took))

# 2a. an edge: exit 4 with the role edge, the entry's users' interface, the paused users and the home country's networks
EDGE_NODES = {**NODES, "4": {"address": "203.0.113.40", "ssh_port": 22, "managed": True, "port": 47214, "role": "edge"}}
EDGE_EXITS = EXITS + ['"4:awgk4:10.77.4.2:edge-de:1"']
ENDPOINT_PORTS["awgk4"] = 47214
PRIVATE["awgk4"] = "e" * 43 + "="
link_file("awgk4", "10.77.4.2")
users_file()
zone(["2.56.24.0/22", "5.8.0.0/19", "5.8.32.0/19", "not a network", "999.1.1.1/8"])
with open(os.path.join(CASCADE, "suspended.ips"), "w") as f:
    f.write("172.16.17.3\n")
world(nodes=EDGE_NODES, exits=EDGE_EXITS, extra_ru_nets="77.88.8.8 195.0.0.0/24")
call(SERVICE.compile())
edge = SERVICE.state(4).model_dump(mode="json")
ok(kept("edge", edge), "состояние края 4 — как в золотом файле", edge)
ok(versions() == first, "у выходов с ролью exit (и без роли в записи) состояние то же, версия та же")
ok(edge["role"] == "edge" and edge["users"]["address"] == "172.16.17.1/24" and edge["users"]["listen_port"] == 39555 and edge["users"]["interface"] == "awg0",
   "край: интерфейс пользователей — адрес и порт из awg0.conf входа", edge["users"])
ok(edge["users"]["peers"] == [{"public_key": "A" * 43 + "=", "preshared_key": "K" * 43 + "=", "allowed_ips": ["172.16.17.2/32"]},
                              {"public_key": "B" * 43 + "=", "preshared_key": "L" * 43 + "=", "allowed_ips": ["172.16.17.3/32"]}],
   "край: пиры — ключ, PSK и адрес /32 каждого пользователя", edge["users"]["peers"])
ok(edge["users"]["masking"] == {"Jc": "4", "Jmin": "10", "Jmax": "50", "S1": "33", "S2": "77", "H1": "1111", "H2": "2222", "H3": "3333", "H4": "4444", "I1": "<b 0xc0ffee>"},
   "край: параметры маскировки — те, что есть в файле, слово в слово", edge["users"]["masking"])
ok(edge["users"]["suspended"] == ["172.16.17.3"], "край: адреса приостановленных пользователей — из suspended.ips", edge["users"]["suspended"])
ok(edge["firewall"]["udp_ports"] == [39555, 47214] and edge["firewall"]["tcp_ports"] == [22], "край: порт пользователей открыт в файрволе рядом с портом связи", edge["firewall"])
ok(edge["routing"]["home_networks"] == ["2.56.24.0/22", "5.8.0.0/18", "77.88.8.8/32", "195.0.0.0/24"] and edge["routing"]["home_address"] == "172.16.17.1",
   "край: домашние сети — список страны и EXTRA_RU_NETS, слитые; мусорные строки пропущены", edge["routing"])
ok(edge["routing"]["forwards"] == [{"protocol": "tcp", "port": 53}, {"protocol": "tcp", "port": 8088}, {"protocol": "udp", "port": 53}],
   "край: DNS (53) и API приложения (8088) — на 172.16.17.1 входа", edge["routing"]["forwards"])
code, body = call(ask("CN=4", "10.77.4.1", "GET", "/v1/state"))
edge_text = json.dumps(body)
ok(code == 200 and body == edge, "узел 4 со своего адреса получает состояние края", (code, body))
ok(USERS_PRIVATE not in json.dumps(edge) and USERS_PRIVATE not in edge_text and PRIVATE["awgk4"] not in edge_text and "PrivateKey" not in edge_text,
   "закрытого ключа интерфейса пользователей в состоянии края нет (ни в JSON, ни в ответе)")
ok("K" * 43 not in repr(SERVICE.state(4)), "PSK пользователей не видны в repr состояния")
ok(NodeState.model_validate(body).digest() == body["version"], "версию края можно пересчитать по ответу")
ok(SERVICE.nodes().model_dump(mode="json")["nodes"][2]["role"] == "edge", "в списке узлов роль края — edge")
edge_first = SERVICE.state(4).version
users_file(USERS + [("vera", "C" * 43 + "=", "M" * 43 + "=", "172.16.17.4")])
call(SERVICE.compile())
ok(SERVICE.state(4).version != edge_first and versions() == first and len(SERVICE.state(4).users.peers) == 3,
   "новый пользователь в awg0.conf — новая версия у края, у выходов прежняя")
users_file()
call(SERVICE.compile())
ok(SERVICE.state(4).version == edge_first, "пользователь ушёл — версия края прежняя")
zone(["2.56.24.0/22", "5.8.0.0/19", "5.8.32.0/19", "31.13.0.0/16"])
call(SERVICE.compile())
ok(SERVICE.state(4).version != edge_first and versions() == first, "список сетей страны изменился — новая версия у края, у выходов прежняя")
zone(["2.56.24.0/22", "5.8.0.0/19", "5.8.32.0/19"])
world(nodes=EDGE_NODES, exits=EDGE_EXITS)
call(SERVICE.compile())
ok(SERVICE.state(4).version != edge_first and versions() == first, "EXTRA_RU_NETS изменились — новая версия у края")
world(nodes=EDGE_NODES, exits=EDGE_EXITS, extra_ru_nets="77.88.8.8 195.0.0.0/24")
os.remove(os.path.join(CASCADE, "suspended.ips"))
call(SERVICE.compile())
ok(SERVICE.state(4).version != edge_first and SERVICE.state(4).users.suspended == [], "пауза снята — новая версия у края")
with open(os.path.join(CASCADE, "suspended.ips"), "w") as f:
    f.write("172.16.17.3\n")
call(SERVICE.compile())
ok(SERVICE.state(4).version == edge_first, "всё вернулось — вернулась и версия края")
zone([])
call(SERVICE.compile())
answer = {node["index"]: node for node in SERVICE.nodes().model_dump(mode="json")["nodes"]}
ok(SERVICE.state(4).version == edge_first and "пуст" in str(answer[4]["error"]) and answer[4]["role"] == "edge" and versions() == first and answer[1]["error"] is None,
   "список страны пуст — у края остаётся последнее хорошее состояние, причина рядом; выходы собираются", answer[4])
zone(["2.56.24.0/22", "5.8.0.0/19", "5.8.32.0/19"])
os.rename(os.path.join(LINKS, "awg0.conf"), os.path.join(T, "awg0.away"))
call(SERVICE.compile())
answer = {node["index"]: node for node in SERVICE.nodes().model_dump(mode="json")["nodes"]}
ok(SERVICE.state(4).version == edge_first and answer[4]["error"] == "файла пользователей awg0.conf нет или он не читается" and versions() == first,
   "файла пользователей нет — у края последнее хорошее состояние, выходы не задеты", answer[4])
os.rename(os.path.join(T, "awg0.away"), os.path.join(LINKS, "awg0.conf"))
# 2b. geo DNS: the users' name in an edge's state, its firewall opened for DNS and the web, the entry's responder's answer
GEO = {"dns_zones": "net.example.org Test.Example.org.", "dns_home": "198.51.100.1", "dns_nameservers": "ns1.example.org ns2.example.org"}
DNS_SERVICE = build_service(get_settings().model_copy(update=GEO), reach=Reach())
call(SERVICE.compile())
call(DNS_SERVICE.compile())
geo_edge = DNS_SERVICE.state(4).model_dump(mode="json")
ok(geo_edge["dns"] == {"zones": ["net.example.org", "test.example.org"], "home": "198.51.100.1", "edges": [{"address": "203.0.113.40", "ssh_port": 22}],
                       "nameservers": ["ns1.example.org", "ns2.example.org"]},
   "geo DNS: у края — зоны (строчными, без точки), адрес дома, края с портами SSH, серверы имён", geo_edge.get("dns"))
ok(geo_edge["firewall"]["tcp_ports"] == [22, 53, 80, 443] and geo_edge["firewall"]["udp_ports"] == [53, 39555, 47214],
   "geo DNS: файрвол края открывает 53 (UDP и TCP), 80 и 443", geo_edge["firewall"])
ok(DNS_SERVICE.state(1).version == SERVICE.state(1).version and "dns" not in DNS_SERVICE.state(1).model_dump(mode="json"),
   "geo DNS: состояние выхода не меняется")
ok("dns" not in SERVICE.state(4).model_dump(mode="json") and SERVICE.dns().state is None and SERVICE.dns().home_networks == [],
   "без GEODNS_* у края нет части dns, входу отвечать нечем")
geo_answer = DNS_SERVICE.dns().model_dump(mode="json")
ok(geo_answer["state"] == geo_edge["dns"] and geo_answer["home_networks"] == geo_edge["routing"]["home_networks"],
   "geo DNS: входу — то же имя и домашние сети, что у края", geo_answer)
zone([])
call(DNS_SERVICE.compile())
ok(DNS_SERVICE.dns().model_dump(mode="json") == geo_answer, "список страны пуст — входу остаётся прошлый ответ, не пустой")
zone(["2.56.24.0/22", "5.8.0.0/19", "5.8.32.0/19"])
call(DNS_SERVICE.compile())
world(nodes={**EDGE_NODES, "4": {**EDGE_NODES["4"], "role": "exit"}}, exits=EDGE_EXITS, extra_ru_nets="77.88.8.8 195.0.0.0/24")
call(SERVICE.compile())
ok(SERVICE.state(4).role == "exit" and SERVICE.state(4).users is None and "users" not in SERVICE.state(4).model_dump(mode="json"),
   "та же запись с ролью exit — состояние выхода, без пользователей и маршрутов")
for found in list(CLIENTS.values()):
    call(found.aclose())
CLIENTS.clear()
world()
call(SERVICE.compile())


# 4. the CA: made once; a request is signed only for an exit's number or the panel
PEM_CA = os.path.join(PKI, "ca.crt")


def run_main(args):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


code, out, err = run_main(["ca-init"])
ok(code == 0 and all(os.path.isfile(os.path.join(PKI, name)) for name in ("ca.key", "ca.crt", "control.key", "control.crt")), "ca-init делает CA и сертификат сервиса", (code, out, err))
ok(all(os.stat(os.path.join(PKI, name)).st_mode & 0o077 == 0 for name in ("ca.key", "control.key")), "закрытые ключи — только для владельца")
before = open(PEM_CA).read()
code, out, err = run_main(["ca-init"])
ok(code == 1 and "never made again" in err and open(PEM_CA).read() == before, "второй ca-init ничего не меняет", (code, err))
server_text = subprocess.run(["openssl", "x509", "-in", os.path.join(PKI, "control.crt"), "-noout", "-text"], capture_output=True, text=True).stdout
ok("TLS Web Server Authentication" in server_text and "DNS:control" in server_text and "CA:FALSE" in server_text, "сертификат сервиса — для сервера, имя control")


def request(name, directory=T):
    key = os.path.join(directory, f"{name}.key")
    csr = os.path.join(directory, f"{name}.csr")
    subprocess.run(["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", key, "-out", csr, "-subj", f"/CN={name}"],
                   check=True, capture_output=True)
    return key, csr


def signed(name):
    key, csr = request(name)
    code, out, err = run_main(["sign", csr])
    if code != 0:
        return None
    certificate = os.path.join(T, f"{name}.crt")
    with open(certificate, "w") as f:
        f.write(out)
    return certificate, key


NINE = signed("9")
ONE = signed("1")
PANEL = signed("panel")
ok(NINE and ONE and PANEL, "запросы узлов 9 и 1 и панели подписаны")
node_text = subprocess.run(["openssl", "x509", "-in", NINE[0], "-noout", "-text"], capture_output=True, text=True).stdout
ok("TLS Web Client Authentication" in node_text and "Server Authentication" not in node_text and "CA:FALSE" in node_text, "сертификат узла — только для клиента")
for name in ("60", "0", "07", "control", "x"):
    ok(signed(name) is None, f"запрос с именем {name!r} не подписывается")
BROKEN = os.path.join(T, "broken")
os.makedirs(BROKEN)
_, csr = request("9", BROKEN)
with open(csr) as f:
    broken = f.read().replace("A", "B", 3)
with open(csr, "w") as f:
    f.write(broken)
ok(run_main(["sign", csr])[0] == 1, "испорченный запрос не подписывается")
_, csr = request("multi")
subprocess.run(["openssl", "req", "-new", "-key", os.path.join(T, "multi.key"), "-out", csr, "-subj", "/O=evil/CN=9"], check=True, capture_output=True)
ok(run_main(["sign", csr])[0] == 1, "запрос с лишними частями имени не подписывается")
ok(run_main(["sign"])[0] == 2 and run_main(["nonsense"])[0] == 2, "неверный вызов — код 2")

# the entry's own door: the exits service sends a node's request with the token, for that very node
LOCAL = httpx.AsyncClient(transport=httpx.ASGITransport(app=local_app), base_url="http://control")


async def local(method, path, body=None, token="s3cret-token"):
    answer = await LOCAL.request(method, path, json=body, headers={"Authorization": "Bearer " + token} if token else {})
    return answer.status_code, (answer.json() if answer.content else None)


DOOR = os.path.join(T, "door")
os.makedirs(DOOR)
_, three_csr = request("3", DOOR)
code, body = call(local("POST", "/v1/sign", {"index": 3, "request": open(three_csr).read()}))
three_text = subprocess.run(["openssl", "x509", "-noout", "-subject", "-nameopt", "RFC2253"], input=body["certificate"] if code == 200 else "", capture_output=True, text=True).stdout
ok(code == 200 and three_text.strip() == "subject=CN=3" and body["ca"] == open(PEM_CA).read(), "входная дверь: запрос узла 3 подписан, к сертификату приложен CA", (code, body))
code, body = call(local("POST", "/v1/sign", {"index": 4, "request": open(three_csr).read()}))
ok(code == 400 and body["error"] == "запрос сертификата назван 3, а прислан для узла 4", "запрос с CN=3, присланный для узла 4, не подписывается", (code, body))
_, panel_csr = request("panel", DOOR)
ok(call(local("POST", "/v1/sign", {"index": 3, "request": open(panel_csr).read()}))[0] == 400, "запрос панели через дверь для узлов не подписывается")
ok(call(local("POST", "/v1/sign", {"index": 3, "request": open(three_csr).read()}, token="wrong"))[0] == 401 and call(local("GET", "/v1/health", token=None))[0] == 401,
   "без верного токена — 401")
code, body = call(local("GET", "/v1/health"))
ok(code == 200 and body["ok"] is True and body["compiled"], "здоровье: сервис отвечает, состояния собраны", (code, body))
local_app.dependency_overrides[get_service] = lambda: DNS_SERVICE
code, body = call(local("GET", "/v1/dns"))
ok(code == 200 and body["state"]["home"] == "198.51.100.1" and body["home_networks"], "входная дверь отдаёт имя для DNS по географии", (code, body))
ok(call(local("GET", "/v1/dns", token="wrong"))[0] == 401, "имя для DNS — только с токеном")
local_app.dependency_overrides[get_service] = lambda: SERVICE
code, body = call(local("GET", "/v1/nodes"))
ok(code == 200 and [node["index"] for node in body["nodes"]] == [1, 3], "входная дверь отдаёт и список узлов (сервис выходов ждёт там первый отчёт)", (code, body))
ok(call(local("POST", "/v1/sign", {"index": 60, "request": "x"}))[0] == 422, "номер узла вне 1…50 — 422")
call(LOCAL.aclose())

# a CA of somebody else, with a node 9 of its own
foreign_key = os.path.join(OTHER, "ca.key")
foreign_ca = os.path.join(OTHER, "ca.crt")
subprocess.run(["openssl", "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", foreign_key, "-out", foreign_ca,
                "-days", "2", "-subj", "/CN=other"], check=True, capture_output=True)
foreign_node_key, foreign_csr = request("9", OTHER)
foreign_node = os.path.join(OTHER, "9.crt")
subprocess.run(["openssl", "x509", "-req", "-in", foreign_csr, "-CA", foreign_ca, "-CAkey", foreign_key, "-days", "2", "-out", foreign_node], check=True, capture_output=True)

# 5. over mutual TLS: a node 9 whose link address is this machine's (its tunnel address in the cascade is 127.0.0.2)
link_file("awgk9", "127.0.0.2")
world(nodes={**NODES, "9": {"address": "203.0.113.90", "ssh_port": 22, "managed": True, "port": 47219}}, exits=EXITS + ['"9:awgk9:127.0.0.2:local:1"'])
call(SERVICE.compile())
ok(str(SERVICE.link_address(9)) == "127.0.0.1", "у узла 9 адрес связи 127.0.0.1")
server = uvicorn.Server(server_config(get_settings()))
threading.Thread(target=server.run, daemon=True).start()
deadline = time.monotonic() + 15
while not server.started and time.monotonic() < deadline:
    time.sleep(0.05)
BASE = f"https://127.0.0.1:{PORT}"


def tls_get(path, certificate=None, trusted=PEM_CA):
    context = ssl.create_default_context(cafile=trusted)
    if certificate:
        context.load_cert_chain(*certificate)
    try:
        with httpx.Client(verify=context, timeout=10) as http:
            answer = http.get(BASE + path, extensions={"sni_hostname": "control"})
        return answer.status_code, answer.json()
    except (httpx.HTTPError, ssl.SSLError) as e:
        return None, type(e).__name__


code, body = tls_get("/v1/state", NINE)
ok(code == 200 and body["version"] == SERVICE.state(9).version and body["link"]["address"] == "127.0.0.1/30", "узел 9 по mTLS со своего адреса получает состояние", (code, body))
code, body = tls_get("/v1/state", ONE)
ok(code == 403 and "не со своего адреса" in body["error"], "узел 1 с чужого адреса — 403: имя из сертификата дошло до проверки", (code, body))
ok(tls_get("/v1/state")[0] is None, "без сертификата соединения нет")
ok(tls_get("/v1/state", (foreign_node, foreign_node_key))[0] is None, "сертификат чужого CA — соединения нет")
ok(tls_get("/v1/state", NINE, trusted=foreign_ca)[0] is None, "узел не верит серверу не своего CA")
code, body = tls_get("/v1/nodes", PANEL)
ok(code == 200 and [node["index"] for node in body["nodes"]] == [1, 3, 9], "панель по mTLS видит три узла", (code, body))
ok(tls_get("/v1/nodes", NINE)[0] == 403, "узлу 9 список не дают")
server.should_exit = True

if WRITING:
    with open(GOLDEN_FILE, "w") as f:
        json.dump(GOLDEN, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
shutil.rmtree(T, ignore_errors=True)
print(f"\n{PASS} of {PASS + FAIL} checks passed")
sys.exit(1 if FAIL else 0)
