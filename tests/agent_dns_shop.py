#!/usr/bin/env python3
"""The smart-DNS codes the shop makes (awgscale.agent.dns): dns-add with its options, dns-update
(close, reopen, a new end, an extension, the buyer, the address limit), dns-usage, and the scope
that keeps the shop to its own codes. What the gate is handed (dns-tokens.json) and what the
list shows from the gate's state file.

    uv run python tests/agent_dns_shop.py

Nothing live is touched."""
import asyncio
import base64
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="agent-dns-shop-"))
from awgscale.agent.commands import DnsAdd, DnsList, DnsRemove, DnsUpdate, DnsUsage  # noqa: E402
from awgscale.agent.dns.service import DnsDevicesService  # noqa: E402
from awgscale.agent.dns.store import device_of, record_of  # noqa: E402
from awgscale.agent.errors import Refused  # noqa: E402
from awgscale.agent.store import documents  # noqa: E402

PASS = FAIL = 0


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:600])


def packed(data):
    return base64.b64encode(json.dumps(data).encode()).decode()


class Devices:
    """The store as the agent sees it, with the store's own check of what it takes."""

    def __init__(self):
        self.records = {}

    async def read(self):
        return {token: device_of(record) for token, record in self.records.items()}

    async def save(self, devices):
        value = {token: record_of(device) for token, device in devices.items()}
        documents.check(documents.Kind.DNS, value)
        self.records = value


def refused(work):
    try:
        asyncio.run(work)
    except Refused as error:
        return str(error)
    return None


def main():
    tokens_file = TMP / "lists" / "dns-tokens.json"
    tokens_file.parent.mkdir()
    state_file = TMP / "state.json"
    store = Devices()
    service = DnsDevicesService(store, tokens_file, state_file)

    def gate():
        return json.loads(tokens_file.read_text())["tokens"]

    print("\n— выпуск")
    asyncio.run(service.add(DnsAdd(name="admins_tv")))
    ok(list(gate().values()) == [{"name": "admins_tv", "created": next(iter(gate().values()))["created"]}],
       "код без новых полей пишется для шлюза как всегда: только имя и время")
    end = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0)
    added = asyncio.run(service.add(DnsAdd(name="buyer_1", payload=packed({"source": "api", "customer": "tg:42", "expires": end.isoformat(), "ip_limit": 2}))))
    shop_token = added.token
    ok(gate()[shop_token] == {"name": "buyer_1", "created": gate()[shop_token]["created"], "expires": end.isoformat(), "ip_limit": 2},
       "код магазина: шлюзу — срок и предел адресов, покупатель и источник шлюзу не нужны", gate()[shop_token])
    ok(store.records[shop_token]["source"] == "api" and store.records[shop_token]["customer"] == "tg:42", "в хранилище — покупатель и источник")
    ok(refused(service.add(DnsAdd(name="bad", payload=packed({"ip_limit": 0})))) is not None
       and refused(service.add(DnsAdd(name="bad", payload=packed({"expires": "2027-01-01T00:00:00"})))) is not None
       and refused(service.add(DnsAdd(name="bad", payload=packed({"customer": "a b"})))) is not None
       and refused(service.add(DnsAdd(name="bad", payload=packed({"colour": 1})))) is not None,
       "негодные поля выпуска (0 адресов, срок без пояса, покупатель с пробелом, лишнее поле) — отказ")

    print("\n— изменение")
    changed = asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"closed": True, "only": "api"}))))
    ok(changed.state == "closed" and gate()[shop_token].get("closed") is True, "закрыть: состояние «закрыт», шлюзу — пометка, код в файле остаётся", gate()[shop_token])
    changed = asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"closed": False, "only": "api"}))))
    ok(changed.state == "active" and "closed" not in gate()[shop_token], "открыть снова")
    changed = asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"extend_days": 10, "only": "api"}))))
    ok(changed.expires == end + timedelta(days=10), "продлить: дни прибавляются к сроку, что ещё не вышел", changed.expires)
    past = datetime(2020, 1, 1, tzinfo=UTC)
    changed = asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"expires": past.isoformat()}))))
    ok(changed.state == "expired", "срок в прошлом — «срок вышел»")
    changed = asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"extend_days": 7}))))
    ok(timedelta(days=6, hours=23) < changed.expires - datetime.now(UTC) <= timedelta(days=7) and changed.state == "active",
       "продлить вышедший срок — от сейчас", changed.expires)
    changed = asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"expires": None, "customer": None, "ip_limit": None}))))
    ok(changed.expires is None and changed.customer is None and changed.ip_limit is None and gate()[shop_token] == {"name": "buyer_1", "created": gate()[shop_token]["created"]},
       "null снимает: бессрочно, без покупателя, без предела")
    ok(refused(service.update(DnsUpdate(name="buyer_1", payload=packed({"only": "api"})))) == "нечего менять"
       and refused(service.update(DnsUpdate(name="buyer_1", payload=packed({"expires": None, "extend_days": 1})))) == "либо новый срок, либо продление",
       "пустое изменение и срок вместе с продлением — отказ")

    print("\n— только свои коды")
    ok(refused(service.update(DnsUpdate(name="admins_tv", payload=packed({"closed": True, "only": "api"})))) == "нет такого устройства"
       and refused(service.usage(DnsUsage(name="admins_tv", payload=packed({"only": "api"})))) == "нет такого устройства"
       and refused(service.remove(DnsRemove(name="admins_tv", payload=packed({"only": "api"})))) == "нет такого устройства",
       "код админа для магазина не существует: ни изменить, ни прочесть, ни удалить")
    ok(asyncio.run(service.update(DnsUpdate(name="admins_tv", payload=packed({"customer": "me"})))).customer == "me", "админ без ограничения меняет любой код")

    print("\n— что видно в списке и использование")
    now = int(datetime.now(UTC).timestamp())
    state_file.write_text(json.dumps({
        "allowed": {"203.0.113.5": now + 3600},
        "owners": {"203.0.113.5": "buyer_1"},
        "seen": {"buyer_1": {"ip": "203.0.113.5", "last": now - 5, "queries": 12, "up": 300, "down": 9000,
                             "ips": {"203.0.113.5": now - 5, "203.0.113.6": now - 60},
                             "days": {"2027-01-02": {"queries": 7, "up": 100, "down": 4000}, "2027-01-01": {"queries": 5, "up": 200, "down": 5000}}}},
        "saved": now,
    }))
    listed = {device.name: device for device in asyncio.run(service.show(DnsList())).devices}
    shop = listed["buyer_1"]
    ok(shop.source == "api" and shop.queries == 12 and shop.ips == 2 and shop.up == 300 and shop.down == 9000 and shop.admitted and shop.state == "active",
       "список: источник, запросы, адреса в окне, байты, допуск", shop)
    usage = asyncio.run(service.usage(DnsUsage(name="buyer_1", payload=packed({"only": "api"}))))
    ok([(day.day.isoformat(), day.queries) for day in usage.days] == [("2027-01-01", 5), ("2027-01-02", 7)], "использование по дням, по порядку", usage)
    asyncio.run(service.update(DnsUpdate(name="buyer_1", payload=packed({"closed": True}))))
    ok(asyncio.run(service.show(DnsList())).devices[1].admitted is False, "закрытый код не показывается допущенным, даже пока шлюз не перечитал файл")
    old_state = {"allowed": {}, "seen": {"buyer_1": {"ip": "203.0.113.5", "last": now, "queries": 1}}, "saved": now}
    state_file.write_text(json.dumps(old_state))
    shop = {device.name: device for device in asyncio.run(service.show(DnsList())).devices}["buyer_1"]
    ok(shop.ips == 0 and shop.up == 0 and asyncio.run(service.usage(DnsUsage(name="buyer_1"))).days == [], "файл состояния прежнего шлюза читается: новых счётчиков просто нет")

    print("\n— удаление")
    asyncio.run(service.remove(DnsRemove(name="buyer_1", payload=packed({"only": "api"}))))
    ok(shop_token not in gate() and "buyer_1" not in {device.name for device in asyncio.run(service.show(DnsList())).devices}, "удалить свой код")

    print("\n— выгрузка хранилища")
    from awgscale.agent.store.moving import Exported
    dated = {"t": {"name": "a", "created": 1, "expires": datetime(2027, 2, 1, tzinfo=UTC)}}
    wired = Exported(files={"dns-tokens.json": {"v": 1, "tokens": dated}}).wire()
    ok(json.loads(json.dumps(wired))["files"]["dns-tokens.json"]["tokens"]["t"]["expires"] == "2027-02-01T00:00:00Z", "store-export: срок кода — строкой ISO, ответ ложится в JSON", wired)

    print(f"\n{PASS} of {PASS + FAIL} checks passed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
