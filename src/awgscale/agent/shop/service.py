"""The shop's orders. An order asks for an amount of its own: the plan's price and a small part
unique among the orders of the reserve window, so a transfer to the shop's address says which
order it pays (the bot also takes a slightly different amount when only one buyer fits it). A paid order issues the buyer's code, or extends it, in the same transaction."""
from __future__ import annotations

import re
import secrets
import string
from datetime import datetime, timedelta

from awgscale.core.clock import utc_now

from ..commands import (
    DnsAdd,
    DnsList,
    DnsUpdate,
    ShopCancel,
    ShopOrder,
    ShopOrders,
    ShopPay,
    ShopScanned,
)
from ..dns.models import DeviceSource
from ..dns.service import NO_SUCH_DEVICE, DnsDevicesService, opened
from ..errors import Refused
from ..payloads import encode
from ..store.store import Store
from .models import (
    CHAIN_TX_PATTERN,
    CancelRequest,
    Done,
    Order,
    OrderMade,
    OrderRequest,
    OrdersShown,
    OrderState,
    Paid,
    PaymentMethod,
    PaymentRequest,
    ScannedRequest,
)

# an amount stays its order's for this long: a late transfer still pays the right order
RESERVE_DAYS = 7
# the unique part of an amount: 1 … 999 steps (0.0001 … 0.0999 of a token)
UNIQUE_STEPS = 999
UNIQUE_TRIES = 64
MAX_OPEN_ORDERS = 3
ORDER_ID_LENGTH = 8
ORDER_ID_LETTERS = string.ascii_lowercase + string.digits
SCANNED_KEY = "shop:scanned"
CUSTOMER_PREFIX = "tg:"
CODE_PREFIX = "tg"


def customer_tag(customer: int) -> str:
    """How a buyer is written in a code's `customer`."""
    return f"{CUSTOMER_PREFIX}{customer}"


def code_name(customer: int, order_id: str) -> str:
    """The name of a code a paid order makes: the buyer and the order, never anything a buyer typed."""
    return f"{CODE_PREFIX}{customer}_{order_id}"


class ShopService:
    def __init__(self, store: Store, devices: DnsDevicesService) -> None:
        self.__store = store
        self.__devices = devices

    async def __buyer_code(self, name: str, customer: int) -> tuple[str, str]:
        """(name, token) of the buyer's own shop code by that name; anyone else's is not there."""
        for device in (await self.__devices.show(DnsList())).devices:
            if device.name == name and device.source is DeviceSource.API and device.customer == customer_tag(customer):
                return device.name, device.token
        raise Refused(NO_SUCH_DEVICE)

    async def order(self, request: ShopOrder) -> OrderMade:
        asked = opened(request.payload, OrderRequest)
        now = utc_now()
        async with self.__store.transaction() as tx:
            recent = [Order.of(record) for record in await tx.shop_orders(now - timedelta(days=RESERVE_DAYS))]
            waiting = [order for order in recent if order.customer == asked.customer and order.state is OrderState.PENDING and order.due_at > now]
            if len(waiting) >= MAX_OPEN_ORDERS:
                raise Refused("слишком много неоплаченных заказов")
            if asked.code is not None:
                await self.__buyer_code(asked.code, asked.customer)
            # USDT: an amount no other order of the window has; Stars: Telegram says which order was paid
            taken = {order.amount for order in recent if order.method is PaymentMethod.USDT}
            amount = asked.price if asked.method is PaymentMethod.STARS else None
            for _ in range(UNIQUE_TRIES if amount is None else 0):
                candidate = asked.price + (secrets.randbelow(UNIQUE_STEPS) + 1) * asked.step
                if candidate not in taken:
                    amount = candidate
                    break
            if amount is None:
                raise Refused("нет свободной суммы, попробуйте позже")
            order = Order(
                id="".join(secrets.choice(ORDER_ID_LETTERS) for _ in range(ORDER_ID_LENGTH)),
                customer=asked.customer,
                plan=asked.plan,
                days=asked.days,
                amount=amount,
                code=asked.code,
                created_at=now,
                due_at=now + timedelta(minutes=asked.due_minutes),
                start_block=asked.start_block,
                state=OrderState.PENDING,
                method=asked.method,
            )
            await tx.shop_put(order.record())
        return OrderMade(order=order.wire())

    async def orders(self, _request: ShopOrders) -> OrdersShown:
        async with self.__store.transaction() as tx:
            recent = [Order.of(record) for record in await tx.shop_orders(utc_now() - timedelta(days=RESERVE_DAYS))]
            scanned = (await tx.meta([SCANNED_KEY])).get(SCANNED_KEY)
        return OrdersShown(orders=[order.wire() for order in recent], scanned=int(scanned) if scanned else None)

    async def scanned(self, request: ShopScanned) -> Done:
        asked = opened(request.payload, ScannedRequest)
        async with self.__store.transaction() as tx:
            await tx.set_meta(SCANNED_KEY, str(asked.block))
        return Done()

    async def pay(self, request: ShopPay) -> Paid:
        asked = opened(request.payload, PaymentRequest)
        now = utc_now()
        async with self.__store.transaction() as tx:
            used_by = await tx.shop_payment_used(asked.tx, asked.log_index)
            if used_by is not None and used_by != asked.order:
                raise Refused("этот перевод уже засчитан другому заказу")
            record = await tx.shop_order(asked.order)
            if record is None:
                raise Refused("нет такого заказа")
            order = Order.of(record)
            if (order.method is PaymentMethod.USDT) != bool(re.match(CHAIN_TX_PATTERN, asked.tx)):
                raise Refused("этот заказ оплачивается другим способом")
            if asked.amount is not None and asked.amount != order.amount:
                raise Refused("оплачено не столько, сколько стоит заказ")
            if order.state is OrderState.PAID:
                if order.tx != asked.tx or order.log_index != asked.log_index or order.issued is None:
                    raise Refused("заказ уже оплачен")
                name, token = await self.__buyer_code(order.issued, order.customer)
                return Paid(order=order.wire(), name=name, token=token, expires=await self.__expires(name), extended=order.code is not None, already=True)
            # a cancelled order that is paid all the same is the buyer's money: it counts
            if order.code is None:
                name = code_name(order.customer, order.id)
                options = {"source": DeviceSource.API.value, "customer": customer_tag(order.customer),
                           "expires": (now + timedelta(days=order.days)).isoformat(), "ip_limit": asked.ip_limit}
                token = (await self.__devices.add(DnsAdd(name=name, payload=encode(options)))).token
            else:
                name, token = await self.__buyer_code(order.code, order.customer)
                await self.__devices.update(DnsUpdate(name=name, payload=encode({"extend_days": order.days, "only": DeviceSource.API.value})))
            order = order.model_copy(update={"state": OrderState.PAID, "paid_at": now, "tx": asked.tx, "log_index": asked.log_index, "issued": name})
            await tx.shop_put(order.record())
        return Paid(order=order.wire(), name=name, token=token, expires=await self.__expires(name), extended=order.code is not None)

    async def __expires(self, name: str) -> datetime | None:
        for device in (await self.__devices.show(DnsList())).devices:
            if device.name == name:
                return device.expires
        return None

    async def cancel(self, request: ShopCancel) -> Done:
        asked = opened(request.payload, CancelRequest)
        async with self.__store.transaction() as tx:
            record = await tx.shop_order(asked.order)
            if record is None or record["customer"] != asked.customer:
                raise Refused("нет такого заказа")
            order = Order.of(record)
            if order.state is OrderState.PAID:
                raise Refused("заказ уже оплачен")
            await tx.shop_put(order.model_copy(update={"state": OrderState.CANCELLED}).record())
        return Done()
