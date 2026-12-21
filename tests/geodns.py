#!/usr/bin/env python3
"""The geo DNS responder (src/awgscale/geodns): what a query gets by the asker's country (its own address or the
EDNS client subnet), what it refuses, the edges' health, the listener on real UDP and TCP sockets on localhost, and
the entry's service with a stand-in for control's own door. Nothing live is touched.

    uv run python tests/geodns.py"""
import asyncio
import json
import os
import socket
import struct
import sys
import tempfile
from ipaddress import IPv4Address, IPv4Network

import httpx
from dnslib import QTYPE, RCODE, DNSRecord, EDNS0, EDNSOption

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from awgscale.control.models import DnsAnswer, DnsState, EdgeTarget          # noqa: E402
from awgscale.geodns.answer import Networks, Responder, Transport            # noqa: E402
from awgscale.geodns.health import EdgeHealth                                # noqa: E402
from awgscale.geodns.server import DnsServer                                 # noqa: E402
from awgscale.geodns.service import EntryResponder                           # noqa: E402
from awgscale.geodns.settings import GeodnsSettings                          # noqa: E402

PASS = 0
FAIL = 0


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:1200])


HOME = IPv4Address("198.51.100.1")
EDGE_ONE = IPv4Address("203.0.113.1")
EDGE_TWO = IPv4Address("203.0.113.2")
STATE = DnsState(zones=["net.example.org", "test.example.org"], home=HOME,
                 edges=[EdgeTarget(address=EDGE_ONE, ssh_port=22), EdgeTarget(address=EDGE_TWO, ssh_port=2222)],
                 nameservers=["ns1.example.org", "ns2.example.org"])
HOME_NETS = [IPv4Network("5.0.0.0/8"), IPv4Network("77.88.8.0/24")]


def query(name, kind="A", subnet=None, edns=False, query_id=None):
    record = DNSRecord.question(name, kind)
    if query_id is not None:
        record.header.id = query_id
    if subnet is not None or edns:
        options = []
        if subnet is not None:
            address, prefix = subnet.split("/")
            prefix = int(prefix)
            options.append(EDNSOption(8, (1).to_bytes(2, "big") + bytes([prefix, 0]) + IPv4Address(address).packed[: (prefix + 7) // 8]))
        record.add_ar(EDNS0(udp_len=1232, opts=options))
    return record.pack()


def ask(responder, packet, source="9.9.9.9", transport=Transport.UDP):
    out = responder.answer(packet, IPv4Address(source) if source else None, transport)
    return None if out is None else DNSRecord.parse(out)


def addresses(reply):
    return sorted(str(record.rdata) for record in reply.rr if record.rtype == QTYPE.A)


def echoed(reply):
    return [bytes(option.data) for record in reply.ar if record.rtype == QTYPE.OPT for option in record.rdata if option.code == 8]


# 1. the networks
nets = Networks([IPv4Network("10.0.0.0/8"), IPv4Network("10.1.0.0/16"), IPv4Network("192.0.2.0/24")])
ok(IPv4Address("10.200.1.1") in nets and IPv4Address("192.0.2.255") in nets and IPv4Address("11.0.0.0") not in nets and IPv4Address("9.255.255.255") not in nets
   and IPv4Address("192.0.3.0") not in nets and "x" not in nets, "сети: адрес внутри, на краях и снаружи")

# 2. the answers
responder = Responder()
reply = ask(responder, query("net.example.org"))
ok(reply.header.rcode == RCODE.REFUSED and not reply.header.aa and not reply.rr, "без состояния — REFUSED: отвечать не за что")
responder.update(STATE, HOME_NETS)
reply = ask(responder, query("net.example.org"), source="5.1.2.3")
ok(reply.header.rcode == RCODE.NOERROR and reply.header.aa and addresses(reply) == [str(HOME)] and reply.rr[0].ttl == 60,
   "из домашней сети (адрес резолвера) — адрес дома, авторитетно, TTL 60", reply)
reply = ask(responder, query("net.example.org"), source="9.9.9.9")
ok(addresses(reply) == [str(EDGE_ONE), str(EDGE_TWO)], "из-за границы — все края", reply)
reply = ask(responder, query("net.example.org", subnet="5.6.7.0/24"), source="9.9.9.9")
ok(addresses(reply) == [str(HOME)] and echoed(reply) == [bytes.fromhex("0001181805060700")[:7]],
   "подсеть клиента (ECS) домашняя при чужом резолвере — дом; подсеть возвращена с охватом /24", (addresses(reply), echoed(reply)))
reply = ask(responder, query("net.example.org", subnet="8.8.8.0/24"), source="5.1.1.1")
ok(addresses(reply) == [str(EDGE_ONE), str(EDGE_TWO)], "подсеть клиента чужая при домашнем резолвере — края: решает подсеть", reply)
reply = ask(responder, query("net.example.org", subnet="198.51.100.0/24"), source="9.9.9.9")
ok(addresses(reply) == [str(HOME)], "сеть самого дома не в списке страны — всё равно дом", reply)
reply = ask(responder, query("net.example.org"), source="198.51.101.1")
ok(addresses(reply) == [str(EDGE_ONE), str(EDGE_TWO)], "соседняя с домом сеть — края", reply)
reply = ask(responder, query("NET.Example.ORG."), source=None)
ok(addresses(reply) == [str(HOME)], "страна не известна (нет адреса) — дом; имя без учёта регистра", reply)
reply = ask(responder, query("eu.net.example.org"), source="5.1.2.3")
ok(addresses(reply) == [str(EDGE_ONE), str(EDGE_TWO)], "eu.<имя> — края даже из дома (выданные конфиги «Заграница»)", reply)
reply = ask(responder, query("test.example.org"))
ok(addresses(reply) == [str(EDGE_ONE), str(EDGE_TWO)], "тестовая зона отвечает так же", reply)
first = ask(responder, query("net.example.org", query_id=1))
second = ask(responder, query("net.example.org", query_id=2))
ok([str(record.rdata) for record in first.rr] != [str(record.rdata) for record in second.rr], "порядок краёв меняется от запроса к запросу")
reply = ask(responder, query("other.net.example.org"))
ok(reply.header.rcode == RCODE.NXDOMAIN and reply.header.aa and not reply.rr and reply.auth[0].rtype == QTYPE.SOA, "неизвестное имя в зоне — NXDOMAIN с SOA", reply)
reply = ask(responder, query("example.com"))
ok(reply.header.rcode == RCODE.REFUSED and not reply.header.aa, "чужое имя — REFUSED, не рекурсия", reply)
reply = ask(responder, query("net.example.org", "AAAA"))
ok(reply.header.rcode == RCODE.NOERROR and not reply.rr and reply.auth[0].rtype == QTYPE.SOA, "AAAA — пусто, NOERROR, SOA в авторитетной части", reply)
reply = ask(responder, query("net.example.org", "NS"))
ok(sorted(str(record.rdata) for record in reply.rr) == ["ns1.example.org.", "ns2.example.org."], "NS — серверы имён", reply)
reply = ask(responder, query("net.example.org", "SOA"))
ok(reply.rr[0].rtype == QTYPE.SOA and str(reply.rr[0].rdata).startswith("ns1.example.org. hostmaster.net.example.org."), "SOA — первый сервер имён", reply)
reply = ask(responder, query("net.example.org", edns=True))
ok(any(record.rtype == QTYPE.OPT for record in reply.ar) and echoed(reply) == [], "EDNS без подсети — OPT в ответе, подсети нет")
ok(responder.answer(b"\x00\x01garbage", IPv4Address("9.9.9.9"), Transport.UDP) is None, "мусор — без ответа")
response = DNSRecord.parse(query("net.example.org")).reply().pack()
ok(responder.answer(response, IPv4Address("9.9.9.9"), Transport.UDP) is None, "ответ вместо вопроса — без ответа")
notify = DNSRecord.parse(query("net.example.org"))
notify.header.opcode = 4
reply = ask(responder, notify.pack())
ok(reply.header.rcode == RCODE.NOTIMP, "не запрос (NOTIFY) — NOTIMP", reply)

# 3. the edges' health
answers = {EDGE_ONE: True, EDGE_TWO: True}


async def probe(edge, timeout):
    return answers[edge.address]


health = EdgeHealth(1.0, probe)
health.follow(STATE)
ok(health.up(STATE) == [EDGE_ONE, EDGE_TWO], "края, которых ещё не спрашивали, — живые")
answers[EDGE_ONE] = False
asyncio.run(health.check())
asyncio.run(health.check())
ok(health.up(STATE) == [EDGE_ONE, EDGE_TWO], "две неудачи подряд — ещё живой")
asyncio.run(health.check())
ok(health.up(STATE) == [EDGE_TWO], "третья неудача — край не выдаётся", health.up(STATE))
answered = Responder(health.up)
answered.update(STATE, HOME_NETS)
ok(addresses(ask(answered, query("net.example.org"))) == [str(EDGE_TWO)], "ответ из-за границы — только живой край")
answers[EDGE_TWO] = False
for _ in range(3):
    asyncio.run(health.check())
ok(health.up(STATE) == [EDGE_ONE, EDGE_TWO], "не отвечает никто — выдаются все: виновата скорее своя сеть")
answers[EDGE_ONE] = True
asyncio.run(health.check())
ok(health.up(STATE) == [EDGE_ONE, EDGE_TWO], "один ответ после падения — ещё не живой (а живых нет — выдаются все)")
answers[EDGE_TWO] = True
asyncio.run(health.check())
asyncio.run(health.check())
ok(health.up(STATE) == [EDGE_ONE, EDGE_TWO], "два ответа подряд — оба снова живые")
health.follow(DnsState(zones=STATE.zones, home=HOME, edges=[EdgeTarget(address=EDGE_TWO, ssh_port=22)], nameservers=STATE.nameservers))
ok(health.up(STATE) == [EDGE_ONE, EDGE_TWO], "край ушёл из состояния — забыт, не мешает")


# 4. the listener on real sockets
def free_port():
    with socket.socket() as probe_socket:
        probe_socket.bind(("127.0.0.1", 0))
        return probe_socket.getsockname()[1]


async def over_sockets():
    server = DnsServer(answered)
    port = free_port()
    await server.start(IPv4Address("127.0.0.1"), port)
    loop = asyncio.get_running_loop()
    received = loop.create_future()

    class Client(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            received.set_result(data)

    transport, _ = await loop.create_datagram_endpoint(Client, remote_addr=("127.0.0.1", port))
    transport.sendto(query("net.example.org"))
    udp = DNSRecord.parse(await asyncio.wait_for(received, 3))
    transport.close()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    tcp_replies = []
    for name in ("net.example.org", "eu.net.example.org"):
        packet = query(name)
        writer.write(struct.pack("!H", len(packet)) + packet)
        await writer.drain()
        length = struct.unpack("!H", await reader.readexactly(2))[0]
        tcp_replies.append(DNSRecord.parse(await reader.readexactly(length)))
    writer.close()
    again = DnsServer(answered)
    try:
        await again.start(IPv4Address("127.0.0.1"), port)
        busy = False
    except OSError:
        busy = True
    await server.stop()
    return udp, tcp_replies, busy


udp, tcp_replies, busy = asyncio.run(over_sockets())
ok(udp.header.rcode == RCODE.NOERROR and addresses(udp) == [str(EDGE_ONE), str(EDGE_TWO)], "UDP: ответ по сокету (127.0.0.1 — не дом: края)", udp)
ok([addresses(reply) for reply in tcp_replies] == [[str(EDGE_ONE), str(EDGE_TWO)]] * 2, "TCP: два запроса на одном соединении, у каждого длина впереди", tcp_replies)
ok(busy, "занятый порт — OSError, а не тихая неудача")


# 5. the entry's service: the name from control's door, the listener opened at the first state
CONTROL = {"answer": DnsAnswer(state=None), "status": 200, "asked": []}


def door(request):
    CONTROL["asked"].append(request.headers.get("authorization"))
    return httpx.Response(CONTROL["status"], content=CONTROL["answer"].model_dump_json())


TOKEN = os.path.join(tempfile.mkdtemp(), "control-token")
with open(TOKEN, "w") as f:
    f.write("s3cret\n")


async def entry():
    port = free_port()
    settings = GeodnsSettings(bind=IPv4Address("127.0.0.1"), port=port, control_token_file=TOKEN)
    service = EntryResponder(settings, transport=httpx.MockTransport(door))
    await service.refresh()
    seen = {"closed": await tcp_open(port)}
    CONTROL["answer"] = DnsAnswer(state=STATE, home_networks=HOME_NETS)
    await service.refresh()
    seen["open"] = await tcp_open(port)
    seen["home"] = addresses(ask(service.responder, query("net.example.org"), source="77.88.8.8"))
    CONTROL["status"] = 503
    await service.refresh()
    seen["kept"] = service.responder.state == STATE and await tcp_open(port)
    CONTROL["status"] = 200
    CONTROL["answer"] = DnsAnswer(state=None)
    await service.refresh()
    seen["stopped"] = await tcp_open(port)
    await service.stop()
    return seen


async def tcp_open(port):
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        return False
    writer.close()
    return True


seen = asyncio.run(entry())
ok(seen["closed"] is False and CONTROL["asked"][0] == "Bearer s3cret", "без имени в control — порт не открыт; к двери — с токеном", (seen, CONTROL["asked"][:1]))
ok(seen["open"] is True and seen["home"] == [str(HOME)], "имя пришло — порт открыт, дом отвечает домом", seen)
ok(seen["kept"] is True, "control не ответил — имя и порт остаются прежними", seen)
ok(seen["stopped"] is False, "имя убрали в control — порт закрыт", seen)

# the own zone: the smart-DNS codes' host names, answered by the entry alone, and the ACME door
print("\n— своя зона: имена кодов для частного DNS Android и проверка сертификата")
from awgscale.geodns.answer import Responder as OwnResponder  # noqa: E402
from awgscale.geodns.own import Challenges, OwnZone  # noqa: E402
challenges = Challenges()
own = OwnResponder(own=OwnZone("Dns.Example.Net.", IPv4Address("203.0.113.5"), "ns1.example.net", challenges))
own.update(STATE, [])
label = "3f9c0a1b2c4d5e6f7a8b"
reply = ask(own, query(f"{label}.dns.example.net"))
ok(addresses(reply) == ["203.0.113.5"] and reply.header.aa == 1 and addresses(ask(own, query(f"{label.upper()}.DNS.example.net"))) == ["203.0.113.5"],
   "имя кода — адрес входа, отвечаем как хозяева зоны; регистр не важен", reply)
ok(ask(own, query("hello.dns.example.net")).header.rcode == RCODE.NXDOMAIN and ask(own, query(f"x.{label}.dns.example.net")).header.rcode == RCODE.NXDOMAIN,
   "что не похоже на метку кода — NXDOMAIN")
ns = ask(own, query("dns.example.net", "NS"))
ok([str(r.rdata) for r in ns.rr] == ["ns1.example.net."] and ask(own, query("dns.example.net", "SOA")).rr, "у зоны свои NS и SOA")
ok(ask(own, query("_acme-challenge.dns.example.net", "TXT")).rr == [], "пока проверки нет — TXT пуст")
challenges.present("abcDEF123_-x")
txt = ask(own, query("_acme-challenge.dns.example.net", "TXT"))
ok([str(r.rdata) for r in txt.rr] == ['"abcDEF123_-x"'], "Traefik передал значение — TXT его отдаёт", txt)
challenges.cleanup("abcDEF123_-x")
ok(ask(own, query("_acme-challenge.dns.example.net", "TXT")).rr == [], "после проверки значение убрано")
ok(addresses(ask(own, query("net.example.org"), source=None)) == [str(HOME)], "имя пользователей отвечается как прежде")

import os as door_os  # noqa: E402
door_os.environ.update(GEODNS_BIND="203.0.113.5", GEODNS_OWN_ZONE="dns.example.net")
from awgscale.geodns import settings as geo_settings  # noqa: E402
geo_settings.get_settings.cache_clear()
from fastapi.testclient import TestClient  # noqa: E402
from awgscale.geodns.challenge import app as door_app, get_challenges  # noqa: E402
client = TestClient(door_app)
sent = client.post("/present", json={"fqdn": "_acme-challenge.dns.example.net.", "value": "v4lue_1"})
ok(sent.status_code == 200 and get_challenges().values == ["v4lue_1"], "дверь: значение для своей зоны принято", sent.text)
ok(client.post("/present", json={"fqdn": "_acme-challenge.other.net.", "value": "x"}).status_code == 403
   and client.post("/present", json={"fqdn": "_acme-challenge.dns.example.net.", "value": "bad value!"}).status_code == 422,
   "чужая зона — 403, значение не того вида — 422")
client.post("/cleanup", json={"fqdn": "_acme-challenge.dns.example.net", "value": "v4lue_1"})
ok(get_challenges().values == [], "дверь: значение убрано")

print(f"\n{PASS} of {PASS + FAIL} checks passed")
sys.exit(1 if FAIL else 0)
