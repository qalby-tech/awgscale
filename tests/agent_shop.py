#!/usr/bin/env python3
"""The shop's orders (awgscale.agent.shop) on a real Postgres: a buyer pays to an address of
their own, any number of them the same sum at once; what they send adds up, pays an order once and issues the buyer's code in the same transaction, a second
order extends that code, and what is not the buyer's is not there.

    PG_DSN=… PG_PASSWORD=… uv run python tests/agent_shop.py

Nothing live is touched."""
import asyncio
import base64
import json
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

TMP = Path(tempfile.mkdtemp(prefix="agent-shop-"))
from awgscale.agent.commands import DnsAdd, DnsList, ShopCancel, ShopOrder, ShopOrders, ShopPay, ShopScanned, ShopTransfer  # noqa: E402
from awgscale.agent.dns.service import DnsDevicesService  # noqa: E402
from awgscale.agent.dns.store import StoredDevices  # noqa: E402
from awgscale.agent.errors import Refused  # noqa: E402
from awgscale.agent.shop.service import ShopService  # noqa: E402
from awgscale.agent.store.store import Store  # noqa: E402

DSN = os.environ["PG_DSN"]
PASSWORD_FILE = TMP / "password"
PASSWORD_FILE.write_text(os.environ["PG_PASSWORD"] + "\n")
LOOP = asyncio.new_event_loop()
PASS = FAIL = 0
PRICE = 3 * 10**18
TX_A = "0x" + "a" * 64
TX_B = "0x" + "b" * 64


def ok(cond, text, seen=None):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok  ", text)
    else:
        FAIL += 1
        print("FAIL", text, "" if seen is None else "→ " + repr(seen)[:600])


def run(work):
    return LOOP.run_until_complete(work)


def packed(data):
    return base64.b64encode(json.dumps(data).encode()).decode()


def refused(work):
    try:
        run(work)
    except Refused as error:
        return str(error)
    return None


def main():
    with psycopg.connect(DSN, password=os.environ["PG_PASSWORD"], autocommit=True) as connection:
        connection.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    store = Store(DSN, PASSWORD_FILE)

    async def make():
        async with store.transaction() as tx:
            await tx.create_schema()
            tx.trust()
            await tx.set_meta("ready", "1")
            await tx.set_meta("moved:dns", "1")
    run(make())
    (TMP / "lists").mkdir()
    devices = DnsDevicesService(StoredDevices(store), TMP / "lists" / "dns-tokens.json", TMP / "state.json")
    shop = ShopService(store, devices)

    def home(customer):
        return {"address": "0x" + f"{customer:040x}", "salt": "0x" + f"{customer:064x}"}

    def order(customer=42, code=None, plan="1m", price=PRICE):
        asked = {"customer": customer, "plan": plan, "days": 30, "price": price, "start_block": 1000, "due_minutes": 30, **home(customer)}
        if code:
            asked["code"] = code
        return run(shop.order(ShopOrder(payload=packed(asked)))).order

    print("\n— заказ")
    first = order()
    amount = int(first["amount"])
    ok(amount == PRICE and first["state"] == "pending" and len(first["id"]) == 8,
       "сумма — ровно цена; заказ ждёт оплаты", first)
    others = [order(customer=1000 + n) for n in range(30)]
    ok({int(o["amount"]) for o in others} == {PRICE} and len({b["address"] for b in run(shop.orders(ShopOrders())).buyers}) == 31, "у всех заказов одна сумма, у каждого покупателя свой адрес")
    order()
    order()
    ok(refused(shop.order(ShopOrder(payload=packed({"customer": 42, "plan": "1m", "days": 30, "price": PRICE, "start_block": 1, "due_minutes": 30, **home(42)}))))
       == "слишком много неоплаченных заказов", "больше трёх неоплаченных заказов у одного покупателя — отказ")
    ok(refused(shop.order(ShopOrder(payload=packed({"customer": 7, "plan": "1m", "days": 30, "price": PRICE, "start_block": 1, "due_minutes": 30, **home(7),
                                                    "code": "someone_else"})))) == "нет такого устройства", "продлить чужой или несуществующий код — нет такого")

    print("\n— оплата")
    paid = run(shop.pay(ShopPay(payload=packed({"order": first["id"], "tx": TX_A, "log_index": 3, "ip_limit": 3}))))
    ok(paid.name == f"tg42_{first['id']}" and paid.token and not paid.extended and paid.order["state"] == "paid" and paid.order["issued"] == paid.name,
       "оплата: выдан код покупателя, имя — из покупателя и заказа", paid)
    listed = {d.name: d for d in run(devices.show(DnsList())).devices}[paid.name]
    ok(listed.customer == "tg:42" and listed.source == "api" and listed.ip_limit == 3 and timedelta(days=29, hours=23) < listed.expires - datetime.now(UTC) <= timedelta(days=30),
       "код: покупатель, источник магазина, предел адресов, срок 30 дней", listed)
    again = run(shop.pay(ShopPay(payload=packed({"order": first["id"], "tx": TX_A, "log_index": 3, "ip_limit": 3}))))
    ok(again.already and again.token == paid.token and len(run(devices.show(DnsList())).devices) == 1, "тот же перевод ещё раз — ничего нового, тот же код")
    ok(refused(shop.pay(ShopPay(payload=packed({"order": others[0]["id"], "tx": TX_A, "log_index": 3, "ip_limit": 3})))) == "этот перевод уже засчитан другому заказу",
       "перевод, уже засчитанный одному заказу, другой заказ не оплачивает")
    ok(refused(shop.pay(ShopPay(payload=packed({"order": first["id"], "tx": TX_B, "log_index": 0, "ip_limit": 3})))) == "заказ уже оплачен", "оплаченный заказ другим переводом не оплачивается")

    print("\n— продление")
    renewal = order(code=paid.name, plan="3m")
    extended = run(shop.pay(ShopPay(payload=packed({"order": renewal["id"], "tx": TX_B, "log_index": 0, "ip_limit": 3}))))
    ok(extended.extended and extended.name == paid.name and extended.token == paid.token
       and timedelta(days=59, hours=23) < extended.expires - datetime.now(UTC) <= timedelta(days=60), "продление: тот же код, срок +30 дней", extended)

    print("\n— отмена, список, отметка блока")
    pending = order(customer=99)
    ok(refused(shop.cancel(ShopCancel(payload=packed({"order": pending["id"], "customer": 98})))) == "нет такого заказа", "чужой заказ не отменить")
    run(shop.cancel(ShopCancel(payload=packed({"order": pending["id"], "customer": 99}))))
    late = run(shop.pay(ShopPay(payload=packed({"order": pending["id"], "tx": "0x" + "c" * 64, "log_index": 1, "ip_limit": 3}))))
    ok(late.order["state"] == "paid", "отменённый заказ, который всё же оплатили, засчитывается: деньги покупателя")
    run(shop.scanned(ShopScanned(payload=packed({"block": 123456}))))
    shown = run(shop.orders(ShopOrders()))
    ok(shown.scanned == 123456 and len(shown.orders) == 35 and all(isinstance(o["amount"], str) for o in shown.orders), "список заказов окна и последний просмотренный блок", (shown.scanned, len(shown.orders)))
    print("\n— звёзды Telegram")
    stars = run(shop.order(ShopOrder(payload=packed({"customer": 77, "plan": "1m", "days": 30, "price": 250, "start_block": 0,
                                                     "due_minutes": 30, "method": "stars"})))).order
    ok(stars["amount"] == "250" and stars["method"] == "stars", "заказ за звёзды: ровно цена, без уникальной части", stars)
    ok(refused(shop.pay(ShopPay(payload=packed({"order": stars["id"], "tx": "0x" + "d" * 64, "log_index": 0, "ip_limit": 3})))) == "этот заказ оплачивается другим способом"
       and refused(shop.pay(ShopPay(payload=packed({"order": first["id"], "tx": "stxCharge-1", "log_index": 0, "ip_limit": 3})))) == "этот заказ оплачивается другим способом",
       "перевод в сети не оплачивает заказ за звёзды, и наоборот")
    ok(refused(shop.pay(ShopPay(payload=packed({"order": stars["id"], "tx": "stxCharge-1", "log_index": 0, "ip_limit": 3, "amount": 200})))) == "оплачено не столько, сколько стоит заказ",
       "звёзд меньше цены — отказ")
    starred = run(shop.pay(ShopPay(payload=packed({"order": stars["id"], "tx": "stxCharge-1", "log_index": 0, "ip_limit": 3, "amount": 250}))))
    ok(starred.name == f"tg77_{stars['id']}" and starred.order["state"] == "paid" and starred.order["tx"] == "stxCharge-1", "оплата звёздами: код выдан", starred)

    print("\n— переводы на адрес покупателя")
    unit = 10**18

    def sent(customer, amount, n, index=0):
        return shop.transfer(ShopTransfer(payload=packed({"customer": customer, "tx": "0x" + f"{n:064x}", "log_index": index, "amount": amount, "tolerance": unit // 2, "ip_limit": 3})))
    crowd = [order(customer=5000 + n, price=8 * unit) for n in range(10)]

    async def together():
        return await asyncio.gather(*(sent(5000 + n, 8 * unit, 100 + n) for n in range(10)))
    credits = run(together())
    ok([c.order["id"] for c in credits] == [o["id"] for o in crowd] and all(c.state == "paid" for c in credits) and len({c.paid.token for c in credits}) == 10,
       "десять покупателей одновременно прислали по 8 USDT — каждому оплачен свой заказ, у каждого своя ссылка", [c.state for c in credits])
    before = len(run(devices.show(DnsList())).devices)
    for n in range(10):
        order(customer=5100 + n, price=8 * unit)

    async def beside_the_admin():
        return await asyncio.gather(*(sent(5100 + n, 8 * unit, 120 + n) for n in range(10)), *(devices.add(DnsAdd(name=f"admin_{n}")) for n in range(10)))
    run(beside_the_admin())
    ok(len(run(devices.show(DnsList())).devices) == before + 20, "десять оплат и десять кодов из панели одновременно — ни один код не потерян", len(run(devices.show(DnsList())).devices) - before)
    ok(run(sent(5000, 8 * unit, 100)).state == "already", "тот же перевод ещё раз — ничего не меняет")
    order(customer=6000, price=8 * unit)
    short = run(sent(6000, 5 * unit, 200))
    ok(short.state == "short" and short.missing == str(3 * unit), "прислал 5 из 8 — не хватает 3", short)
    ok(run(sent(6000, 3 * unit, 201)).state == "paid", "дослал 3 — заказ оплачен")
    order(customer=6001, price=8 * unit)
    ok(run(sent(6001, 8 * unit - unit // 2, 202)).state == "paid", "биржа вычла 0.5 — засчитано")
    order(customer=6002, price=8 * unit)
    ok(run(sent(6002, 8 * unit - unit // 2 - 1, 203)).state == "short", "меньше допуска — нет")
    order(customer=6003, price=3 * unit)
    big = order(customer=6003, price=25 * unit)
    over = run(sent(6003, 26 * unit, 204))
    ok(over.order["id"] == big["id"] and over.extra == str(unit), "из двух заказов оплачен подходящий по сумме, лишнее названо", over)
    ok(run(sent(6001, 8 * unit, 205)).state == "unclaimed", "деньги без заказа — не пропадают, но и ссылки нет")
    ok(refused(sent(7777, unit, 206)) == "нет такого покупателя", "адрес не наш — отказ")
    gone = order(customer=6004, price=3 * unit)
    run(shop.cancel(ShopCancel(payload=packed({"order": gone["id"], "customer": 6004}))))
    ok(run(sent(6004, 3 * unit, 207)).order["id"] == gone["id"], "заказ отменён, но оплачен — засчитан")
    order(customer=6005, price=8 * unit)
    run(sent(6005, 2 * unit, 208))
    again = order(customer=6005, price=8 * unit)
    by_hand = run(shop.pay(ShopPay(payload=packed({"order": again["id"], "tx": "0x" + f"{208:064x}", "log_index": 0, "ip_limit": 3}))))
    ok(by_hand.order["state"] == "paid" and run(sent(6005, 6 * unit, 209)).state == "short", "засчитанный вручную перевод второй раз не считается")
    ok("другой адрес" in str(refused(shop.order(ShopOrder(payload=packed({"customer": 6005, "plan": "1m", "days": 30, "price": PRICE, "start_block": 1, "due_minutes": 30, **home(1)}))))),
       "адрес покупателя не меняется")
    ok({b["customer"]: b["paid"] for b in run(shop.orders(ShopOrders())).buyers}[5000] is True, "видно, кому на адрес что-то приходило")
    run(store.close())
    print(f"\n{PASS} of {PASS + FAIL} checks passed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
