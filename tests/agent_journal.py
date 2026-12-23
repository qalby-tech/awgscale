#!/usr/bin/env python3
"""The journal of the agent (awgscale.agent.journal) and the validation of its
commands (awgscale.agent.commands): thousands of generated inputs give the
answers recorded in tests/golden/agent_journal.json.

    uv run python tests/agent_journal.py
    GOLDEN_WRITE=1 uv run python tests/agent_journal.py    (records the golden file anew)

One line per check, the last line is "N of M checks passed".
"""
import asyncio
import base64
import hashlib
import json
import os
import random
import socket
import sys
import tempfile
import time
from pathlib import Path

import httpx

from awgscale.agent import commands
from awgscale.agent.dispatcher import Dispatcher
from awgscale.agent.journal.models import Entry, Kind, Who
from awgscale.agent.journal.reader import JournalReader, entries_of
from awgscale.agent.journal.service import Journal
from awgscale.agent.journal.texts import describe
from awgscale.agent.journal.writer import JournalWriter, datagram
from awgscale.agent.protocol import ASKING_DEVICE
from awgscale.agent.shares import shares_percent

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="agent-journal-")
n = failed = 0


GOLDEN_FILE = os.path.join(HERE, "golden", "agent_journal.json")
WRITE = os.environ.get("GOLDEN_WRITE") == "1"
GOLDEN = {} if WRITE else json.load(open(GOLDEN_FILE))


def as_golden(key, value):
    """→ (the value as JSON keeps it, what the golden file has for it); GOLDEN_WRITE=1 records it instead."""
    value = json.loads(json.dumps(value, ensure_ascii=False))
    if WRITE:
        GOLDEN[key] = value
    return value, GOLDEN.get(key)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def ok(cond, what, got=None):
    global n, failed
    n += 1
    failed += not cond
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or got is None else f"   — got: {got!r}"[:700]))


def t_validation():
    print("\n— команды: проверка запроса")
    rng = random.Random(7)
    # the questions about the users at scale (clients, day, traffic), the home country, the app and the exits' countries came after the recording: they are checked by name below, not drawn
    newer = {commands.Command.CLIENTS, commands.Command.DAY, commands.Command.TRAFFIC, commands.Command.COUNTRY_SET, commands.Command.APP_ME, commands.Command.APP_EXITS, commands.Command.APP_EXIT, commands.Command.APP_FILTER, commands.Command.APP_ROUTE, commands.Command.RULE_ROUTE, commands.Command.RULES_GET, commands.Command.EXIT_COUNTRY,
             commands.Command.EXIT_MODE, commands.Command.EXITS_AGENTS, commands.Command.EXIT_ROLE, commands.Command.EXIT_ROLE_SET, commands.Command.DNS_UPDATE, commands.Command.DNS_USAGE,
             commands.Command.SHOP_ORDER, commands.Command.SHOP_ORDERS, commands.Command.SHOP_PAY, commands.Command.SHOP_TRANSFER, commands.Command.SHOP_CANCEL, commands.Command.SHOP_SCANNED}
    names = [command.value for command in commands.Command if command not in newer] + ["bogus", "", "cascade-set", "store-init", "Invite-list"]
    pool = ["on", "off", "auto", "1", "12", "100", "0", "force", "reboot", "list", "geo", "none", "7d", "0d", "12h", "ann", "-ann", "a b", "x" * 33, "abc123", "ABC123",
            "a.example.com", "/path?x=1", "/pa th", "aGVsbG8=", "aGVs bG8=", "A" * 22, "A" * 21, "", "ann\n", "exit1-nl", "x" * 900, "QQ==", "example", "exa_mple.com", "имя"]
    cases = [[rng.choice(names)] + [rng.choice(pool) for _ in range(rng.choice([0, 0, 1, 1, 1, 2, 2, 3, 4]))] for _ in range(20000)]
    cases += [[], None, "state", ["state", 1], [["state"]], ("state",), {"0": "state"}, ["remove"] + ["ann"] * 60, ["remove"] + ["ann"] * 61, ["suspend", "on"] + ["a"] * 60,
              ["suspend", "on"] + ["a"] * 61, ["expire", "none"] + ["a"] * 60, ["expire", "none"] + ["a"] * 61, ["sites-set", "A" * 120000], ["sites-set", "A" * 120001],
              ["weights-set", "A" * 2000], ["weights-set", "A" * 2001], ["invite-add", "A" * 400], ["invite-add", "A" * 401], ["exit-add", "A" * 800], ["exit-add", "A" * 801],
              ["probe", "a.com", "/" + "a" * 600], ["probe", "a.com", "/" + "a" * 601]]
    ok(commands.parse(["clients", "A" * 8000]) is not None and commands.parse(["clients", "A" * 8001]) is None and commands.parse(["clients"]) is None,
       "clients: один запрос в base64, не длиннее 8000")
    ok(commands.parse(["day", "1763300000"]) is not None and commands.parse(["day", "0"]) is None and commands.parse(["day", "-1"]) is None and commands.parse(["day"]) is None,
       "day: начало суток в секундах")
    ok(commands.parse(["traffic"]) is not None and commands.parse(["traffic", "x"]) is None, "traffic: без аргументов")
    ok(commands.parse(["country-set", "kz"]) is not None and all(commands.parse(["country-set", wrong]) is None for wrong in ("KZ", "kaz", "k", "", "kz\n")) and commands.parse(["country-set"]) is None,
       "country-set: код страны из двух строчных латинских букв")
    ok(commands.parse(["app-me", "172.16.17.14"]) is not None and all(commands.parse(["app-me", wrong]) is None for wrong in ("172.16.17.256", "172.16.17", "a.b.c.d", "", "172.16.17.14\n", "01.2.3.4"))
       and commands.parse(["app-me"]) is None, "app-me: адрес в туннеле")
    ok(commands.parse(["app-exits"]) is not None and commands.parse(["app-exits", "x"]) is None, "app-exits: без аргументов")
    ok(commands.parse(["app-exit", "172.16.17.14", "auto"]) is not None and commands.parse(["app-exit", "172.16.17.14", "3"]) is not None
       and all(commands.parse(["app-exit", "172.16.17.14", wrong]) is None for wrong in ("0", "100", "Auto", "")) and commands.parse(["app-exit", "172.16.17.14"]) is None,
       "app-exit: адрес и выход (номер или auto)")
    ok(all(commands.parse(["app-filter", "172.16.17.14", level]) is not None for level in ("std", "off", "kids", "pro", "proplus", "ultimate", "auto"))
       and all(commands.parse(["app-filter", "172.16.17.14", wrong]) is None for wrong in ("max", "Pro", "", "std\n")) and commands.parse(["app-filter", "172.16.17.14"]) is None,
       "app-filter: адрес и уровень защиты (или auto)")
    ok(all(commands.parse(["app-route", "172.16.17.14", route]) is not None for route in ("smart", "all"))
       and all(commands.parse(["app-route", "172.16.17.14", wrong]) is None for wrong in ("ALL", "geo", "", "all\n")) and commands.parse(["app-route", "172.16.17.14"]) is None,
       "app-route: адрес и маршрут (smart или all)")
    ok(commands.parse(["rule-route", "eyJjaGFuZ2VzIjogW119"]) is not None and commands.parse(["rule-route"]) is None
       and all(commands.parse(["rule-route", wrong]) is None for wrong in ("", "not base64!", "eyJ9\n")) and commands.parse(["rule-route", "eyJ9", "x"]) is None,
       "rule-route: одно слово — изменения в base64 (их проверяет сам сервис)")
    ok(all(commands.parse(["exit-country", "3", country]) is not None for country in ("nl", "de", "auto"))
       and all(commands.parse(["exit-country", "3", wrong]) is None for wrong in ("NL", "nld", "n", "", "Auto", "nl\n", "auto\n"))
       and all(commands.parse(["exit-country", wrong, "nl"]) is None for wrong in ("0", "100", "x", "")) and commands.parse(["exit-country", "3"]) is None and commands.parse(["exit-country", "3", "nl", "x"]) is None,
       "exit-country: номер выхода и код страны из двух строчных латинских букв (или auto)")
    ok(all(commands.parse(["exit-mode", "3", mode]) is not None for mode in ("observe", "apply"))
       and all(commands.parse(["exit-mode", "3", wrong]) is None for wrong in ("Apply", "fast", "", "apply\n")) and commands.parse(["exit-mode", "0", "apply"]) is None
       and commands.parse(["exit-mode", "3"]) is None and commands.parse(["exits-agents"]) is not None and commands.parse(["exits-agents", "x"]) is None,
       "exit-mode: номер выхода и режим агента (observe или apply); exits-agents: без аргументов")
    ok(all(commands.parse([command, "3", role]) is not None for command in ("exit-role", "exit-role-set") for role in ("exit", "edge"))
       and all(commands.parse(["exit-role", "3", wrong]) is None for wrong in ("Edge", "entry", "", "edge\n")) and commands.parse(["exit-role", "0", "edge"]) is None
       and commands.parse(["exit-role-set", "3"]) is None and commands.parse(["exit-role", "3", "edge", "x"]) is None,
       "exit-role и exit-role-set: номер выхода и роль (exit или edge)")
    ok(commands.parse(["qr", "ann"]) is not None and commands.parse(["qr", "ann", "eu"]) is None and commands.parse(["qr"]) is None,
       "qr: только имя (вход выбирает DNS по географии)")
    ok(commands.parse(["dns-update", "ann", "eyJ9"]) is not None and commands.parse(["dns-update", "ann"]) is None and commands.parse(["dns-update", "-x", "eyJ9"]) is None
       and commands.parse(["dns-usage", "ann"]) is not None and commands.parse(["dns-usage", "ann", "eyJ9", "x"]) is None
       and commands.parse(["dns-add", "ann", "A" * 401]) is None and commands.parse(["dns-remove", "ann", "not base64!"]) is None,
       "dns-update: имя и изменения в base64; dns-usage, dns-add, dns-remove: имя и, по желанию, base64 (их проверяет сам сервис)")
    passed = [commands.parse(case) is not None for case in cases]
    valid = [case for case, through in zip(cases, passed) if through]
    seen, expected = as_golden("validation", digest(passed))
    ok(seen == expected and len(valid) > 2000, f"{len(cases)} запросов (из них пропущено {len(valid)}): разбор пропускает ровно записанные", [seen, expected])
    valid += [["clients", "A" * 8000], ["day", "1763300000"], ["traffic"], ["country-set", "kz"], ["app-me", "172.16.17.14"], ["app-exits"], ["app-exit", "172.16.17.14", "auto"], ["app-filter", "172.16.17.14", "pro"], ["app-route", "172.16.17.14", "all"], ["rule-route", "eyJjaGFuZ2VzIjogW119"], ["rules-get"], ["exit-country", "3", "nl"], ["exit-country", "3", "auto"],
              ["exit-mode", "3", "apply"], ["exits-agents"], ["exit-role", "3", "edge"], ["exit-role-set", "3", "exit"], ["qr", "ann"],
              ["dns-update", "ann", "eyJjbG9zZWQiOiB0cnVlfQ=="], ["dns-usage", "ann"], ["dns-usage", "ann", "eyJvbmx5IjogImFwaSJ9"], ["dns-add", "ann", "eyJvbmx5IjogImFwaSJ9"],
              ["shop-order", "eyJ9"], ["shop-orders"], ["shop-pay", "eyJ9"], ["shop-transfer", "eyJ9"], ["shop-cancel", "eyJ9"], ["shop-scanned", "eyJ9"]]
    ok(all(commands.parse(case).to_args() == case for case in valid), "пропущенный запрос передаётся команде теми же аргументами, что пришли")
    ok({command.value for command in commands.REQUESTS} == {case[0] for case in valid}, "у каждой команды сокета есть своя модель, и каждая встретилась в выборке",
       sorted({command.value for command in commands.REQUESTS} - {case[0] for case in valid}))


def t_shares():
    print("\n— доли выходов")
    rng = random.Random(3)
    cases = [[rng.randint(0, 99) for _ in range(rng.randint(0, 6))] for _ in range(5000)] + [[], [0], [0, 0], [1], [2, 1], [1, 1, 1], [67, 33], [1, 99]]
    seen, expected = as_golden("shares", digest([shares_percent(case) for case in cases]))
    ok(seen == expected and shares_percent([2, 1]) == [67, 33] and shares_percent([1, 1, 1]) == [34, 33, 33], f"{len(cases)} наборов весов: проценты — как записано", [seen, expected])


def t_texts():
    print("\n— журнал: что пишется о команде")
    rng = random.Random(11)
    people = ["ann", "bob", "carl", "dan", "eve", "fay", "gus", "hal", "ivy", "jon"]
    words = ["Дом", "Офис", "Дача", "Игры", "YouTube", "ИИ"]
    domains = ["youtube.com", "t.me", "openai.com", "*.perplexity.ai", "10.20.0.0/16", "notion.so", "canva.com"]

    def some(pool, most):
        return rng.sample(pool, rng.randint(0, min(most, len(pool))))

    def user_group(group_id):
        return {"id": group_id, "name": rng.choice(words), "space": rng.random() < 0.3, "exit": rng.choice([None, None, 1, 3]), "filter": rng.choice(["std", "kids", "off", None]), "members": some(people, 5)}

    def space(space_id):
        return {"id": space_id, "name": rng.choice(words), "on": rng.random() < 0.6, "members": some(people, 4)}

    def site_group(group_id):
        by_link = rng.random() < 0.25
        return {"id": group_id, "name": rng.choice(words), "on": rng.random() < 0.7, "items": some(domains, 6), **({"url": "https://example.org/list.txt"} if by_link else {})}

    def listing(make):
        return [make(group_id) for group_id in some(["aaaaaa", "bbbbbb", "cccccc", "dddddd", "eeeeee", "ffffff", "gggggg", "hhhhhh"], 8)]

    def exits():
        return {"exits": [{"name": f"exit{i}-nl", "weight": rng.choice([0, 1, 2, 5, None])} for i in range(rng.randint(0, 4))]}

    def case():
        command = rng.choice(["add", "remove", "expire", "suspend", "dns-add", "dns-remove", "block-set", "block-lists", "exit-add", "exit-attach", "exit-rename", "exit-remove",
                              "exit-update", "user-exit", "cascade-set", "weights-set", "mode-set", "spaces-set", "ugroups-set", "sites-set", "sites-refresh", "state", "qr"])
        arguments = [command] + {"add": [rng.choice(people)] + rng.choice([[], ["7d"]]), "expire": [rng.choice(["none", "12h"])] + some(people, 10) + ["zed"], "suspend": [rng.choice(["on", "off"])] + some(people, 10) + ["zed"],
                                 "user-exit": [rng.choice(["auto", "3"])] + some(people, 10) + ["zed"], "mode-set": [rng.choice(["list", "geo"])], "dns-add": ["tv"], "dns-remove": ["tv"]}.get(command, ["x"])
        reply = {"ok": rng.random() < 0.8}
        if rng.random() < 0.1:
            reply |= {"conflict": True, **({"error": "список изменился"} if rng.random() < 0.5 else {})}
        if rng.random() < 0.3:
            reply["already"] = True
        reply |= {"removed": some(people, 10), "name": "exit4-de", "address": "198.51.100.40", "was": "exit4", "reboot": rng.random() < 0.5, "exit_name": rng.choice([None, "exit2-nl"]), "cascade": exits()}
        before = None
        if command == "spaces-set":
            before = listing(space)
            reply["spaces"] = [dict(item, on=rng.random() < 0.5) for item in rng.sample(before, len(before) // 2)] + listing(space)[:2]
        if command == "ugroups-set":
            before = listing(user_group)
            reply["groups"] = [dict(item, name=rng.choice(words), members=some(people, 5), exit=rng.choice([None, 1]), filter=rng.choice(["std", "kids"]), space=rng.random() < 0.5) for item in rng.sample(before, len(before) // 2)] + listing(user_group)[:2]
        if command in ("sites-set", "sites-refresh"):
            before = listing(site_group)
            reply["groups"] = [dict(item, name=rng.choice(words), items=some(domains, 6), on=rng.random() < 0.5) for item in rng.sample(before, len(before) // 2)] + listing(site_group)[:2]
        if rng.random() < 0.1:
            before = None
        return arguments, before, reply
    cases = [case() for _ in range(20000)]
    described = [describe(arguments, before, reply) for arguments, before, reply in cases]
    written = {one[0] for one in described} - {None}
    seen, expected = as_golden("texts", digest(described))
    ok(seen == expected and len(written) > 3000, f"{len(cases)} ответов команд ({len(written)} разных записей): текст и пометка «плохая новость» — как записано", [seen, expected])
    ok(describe(["add", "ann", "7d"], None, {"ok": True}) == ("Создан пользователь ann, срок 7d", False) and describe(["remove", "ann"], None, {"ok": False, "removed": ["ann"]}) == ("Удалён пользователь ann", True)
       and describe(["weights-set", "x"], None, {"ok": True, "cascade": {"exits": [{"name": "a", "weight": 3}, {"name": "b", "weight": 1}]}}) == ("Доли выходов: a 75%, b 25%", False)
       and describe(["state"], None, {"ok": True}) == (None, False), "несколько записей дословно: создание, удаление, доли; чтение ничего не пишет")
    ok(describe(["exit-country", "1", "nl"], None, {"ok": True, "name": "exit1-nl", "country": "nl"}) == ("Выход exit1-nl: страна NL", False)
       and describe(["exit-country", "1", "auto"], None, {"ok": True, "name": "exit1-nl", "country": "de"}) == ("Выход exit1-nl: страна DE найдена по адресу", False)
       and describe(["exit-country", "1", "auto"], None, {"ok": True, "already": True, "kept": True, "name": "exit1", "country": "fi"}) == ("Выход exit1: страну по адресу найти не удалось — оставлена прежняя (FI)", False)
       and describe(["exit-country", "1", "auto"], None, {"ok": True, "already": True, "kept": True, "name": "exit1", "country": None}) == ("Выход exit1: страну по адресу найти не удалось — страны по-прежнему нет", False)
       and describe(["exit-country", "1", "nl"], None, {"ok": True, "already": True, "name": "exit1-nl", "country": "nl"}) == (None, False)
       and describe(["exit-country", "1", "zz"], None, {"ok": False, "error": "нет такой страны"}) == (None, False),
       "exit-country: страна выхода в журнале; auto без находки — прежняя оставлена, так и записано; та же — ничего, отказ — ничего")
    ok(describe(["exit-mode", "1", "apply"], None, {"ok": True, "name": "exit1-nl", "mode": "apply", "already": False}) == ("Начата смена режима агента выхода exit1-nl: применение", False)
       and describe(["exit-mode", "1", "observe"], None, {"ok": True, "name": "exit1-nl", "mode": "observe", "already": False}) == ("Начата смена режима агента выхода exit1-nl: наблюдение", False)
       and describe(["exit-mode", "1", "apply"], None, {"ok": True, "name": "exit1-nl", "mode": "apply", "already": True}) == (None, False)
       and describe(["exit-mode", "1", "apply"], None, {"ok": False, "error": "этот выход настроен вручную"}) == (None, False),
       "exit-mode: смена режима агента в журнале; тот же режим — ничего, отказ — ничего")
    ok(describe(["exit-role", "1", "edge"], None, {"ok": True, "name": "exit1-nl", "role": "edge"}) == ("Начата смена роли выхода exit1-nl: вход ЕС", False)
       and describe(["exit-role", "1", "exit"], None, {"ok": True, "name": "exit1-nl", "role": "exit"}) == ("Начата смена роли выхода exit1-nl: выход", False)
       and describe(["exit-role-set", "1", "edge"], None, {"ok": True, "name": "exit1-nl"}) == ("Выход exit1-nl: роль в каскаде — вход ЕС", False)
       and describe(["exit-role-set", "1", "edge"], None, {"ok": True, "name": "exit1-nl", "already": True}) == (None, False)
       and describe(["exit-role", "1", "edge"], None, {"ok": False, "error": "нет"}) == (None, False),
       "exit-role и exit-role-set в журнале; без изменения и при отказе — ничего")
    countries_only = {"ok": True, "countries_only": True, "cascade": {"exits": [{"name": "a", "weight": 3, "country": "nl"}, {"name": "b", "weight": 1}]}}
    ok(describe(["cascade-set", "x"], None, countries_only) == ("Страны выходов: a NL, b —", False)
       and describe(["cascade-set", "x"], None, dict(countries_only, countries_only=None)) == ("Доли выходов: a 75%, b 25%", False),
       "cascade-set, изменивший только страны, — своя запись, не «Доли выходов»")
    home = {"id": "aaaaa1", "name": "Дом", "space": False, "exit": None, "filter": "pro", "members": ["ann"]}
    ok(describe(["ugroups-set", "x"], [home], {"ok": True, "groups": [dict(home, no_doh=True)]}) == ("Группа «Дом»: без чужого DNS — включено", False)
       and describe(["ugroups-set", "x"], [dict(home, no_doh=True)], {"ok": True, "groups": [home]}) == ("Группа «Дом»: без чужого DNS — выключено", False)
       and describe(["ugroups-set", "x"], [dict(home, no_doh=True)], {"ok": True, "groups": [dict(home, no_doh=True, name="Офис")]}) == ("Группа «Дом» переименована в «Офис»", False),
       "«Без чужого DNS» включён или выключен — своя запись; не менялся — о нём ни слова")


def t_transport():
    print("\n— журнал: запись и чтение")
    path = os.path.join(TMP, "journald.sock")
    receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    receiver.bind(path)
    receiver.settimeout(2)
    writer = JournalWriter(Path(path), "vpn-journal")
    sent = []
    same = True
    for line in ('{"t":1,"text":"Создан пользователь ann"}', "первая\nвторая", "", "x" * 3000):
        writer.send(line)
        got = receiver.recv(65536)
        same = same and got == datagram(line, "vpn-journal")
        sent.append(base64.b64encode(got).decode())
    seen, expected = as_golden("datagrams", sent)
    ok(same and seen == expected, "датаграмма в journald байт в байт записанная (в том числе значение с переводом строки)", [seen, expected])
    before = int(time.time())
    asyncio.run(Journal(None, writer).write("ж" * 900, True, Kind.EXIT, Who.BOT))
    sent = json.loads(receiver.recv(65536).split(b"\n")[0].split(b"=", 1)[1])
    ok(set(sent) == {"t", "text", "bad", "kind", "who"} and sent["text"] == "ж" * 500 and sent["bad"] is True and sent["kind"] == "exit" and sent["who"] == "bot" and before <= sent["t"] <= before + 5,
       "запись: t (секунды Unix), text (не длиннее 500), bad, kind, who — как прежде", sent)
    entry = Entry(at=__import__("datetime").datetime.fromtimestamp(1700000000, __import__("datetime").UTC), text="Проверка")
    ok(entry.line() == json.dumps({"t": 1700000000, "text": "Проверка", "bad": False, "kind": "change", "who": "system"}, ensure_ascii=False), "строка записи — тот же JSON, в том же порядке полей", entry.line())

    async def from_app(device, who):
        ASKING_DEVICE.set(device)
        await Journal(None, writer).write("Режим: всё зарубежное", False, Kind.CHANGE, who)
    asyncio.run(from_app("phone", Who.APP))
    by_app = json.loads(receiver.recv(65536).split(b"\n")[0].split(b"=", 1)[1])
    asyncio.run(from_app("phone", Who.PANEL))
    by_panel = json.loads(receiver.recv(65536).split(b"\n")[0].split(b"=", 1)[1])
    ok(by_app["who"] == "app" and by_app["device"] == "phone" and "device" not in by_panel,
       "изменение из приложения: в записи и чьё устройство; у панели этого поля нет, как прежде", [by_app, by_panel])
    receiver.close()

    lines = [json.dumps({"t": 3, "text": "третья", "bad": False, "kind": "change", "who": "panel"}, ensure_ascii=False), "{оборванная", "[1, 2]", "5", '{"text": "без времени", "extra": {"a": 1}}',
             '{"t": 2.5, "text": "дробное время"}', '{"t": "строкой", "text": "время строкой"}', '{"t": null}']
    kept = []
    for line in lines:                       # what is shown: every line that is a JSON object
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            kept.append(item)
    ok(entries_of(lines) == kept and json.dumps(entries_of(lines)) == json.dumps(kept), "из строк Loki показываются записи как они есть, в том же виде; не-записи пропущены", entries_of(lines))

    asked = []

    def loki(request):
        asked.append(request)
        if loki.status != 200:
            return httpx.Response(loki.status, text="boom")
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "streams", "result": [
            {"stream": {"job": "vpn-journal"}, "values": [["3000000000", lines[0]], ["1000000000", '{"t": 1, "text": "первая"}']]},
            {"stream": {"job": "vpn-journal", "detected_level": "info"}, "values": [["4000000000", "{оборванная"], ["2000000000", '{"t": 2, "text": "вторая"}']]}]}})
    loki.status = 200
    journal = Journal(JournalReader("http://loki:3100", "vpn-journal", 400, httpx.MockTransport(loki)), writer)
    reply = asyncio.run(journal.show(commands.Journal(), None, None))
    query = dict(asked[-1].url.params)
    ok(reply["ok"] is True and [item["text"] for item in reply["items"]] == ["третья", "вторая", "первая"], "команда journal: несколько потоков сведены по времени, новые первыми", reply)
    ok(asked[-1].url.path == "/loki/api/v1/query_range" and query["query"] == '{job="vpn-journal"}' and query["direction"] == "backward" and query["limit"] == "300"
       and 399.9 < (int(query["end"]) - int(query["start"])) / 1e9 / 86400 < 400.1 and int(query["end"]) / 1e9 > time.time(), "запрос к Loki: поток vpn-journal, от новых к старым, 300 строк, окно 400 дней", query)
    loki.status = 500
    ok(asyncio.run(journal.show(commands.Journal(), None, None)) == {"ok": False, "error": "Журнал сейчас недоступен"}, "Loki не отвечает — отказ прежними словами, а не пустой журнал")


def t_dispatch():
    print("\n— диспетчер: команда journal выполняется новым кодом")
    os.environ.update({"VPN_LOKI_URL": "http://127.0.0.1:1"})
    from awgscale.agent.factory import get_dispatcher
    reply = asyncio.run(get_dispatcher().dispatch(["journal"]))
    ok(reply == {"ok": False, "error": "Журнал сейчас недоступен"}, "journal отвечает без прежнего файла агента вовсе (его здесь нет)", reply)
    ok(isinstance(get_dispatcher(), Dispatcher) and len(get_dispatcher().commands) == len(commands.Command), "обработчик есть у каждой команды сокета")


def main():
    t_validation()
    t_shares()
    t_texts()
    t_transport()
    t_dispatch()
    if WRITE:
        with open(GOLDEN_FILE, "w") as fh:
            json.dump(GOLDEN, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.write("\n")
    print(f"\n{n - failed} of {n} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
