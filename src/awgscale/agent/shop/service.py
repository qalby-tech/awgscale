"""The shop's orders. Every buyer pays to an address of their own on the chain, so a transfer says by
itself whose it is, whatever its amount: any number of buyers may pay the same sum at once. What a
buyer sends adds up until it is enough for the order. A paid order issues the buyer's code, or extends it, in the same transaction."""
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
    ShopTransfer,
)
from ..dns.models import DeviceSource
from ..dns.service import NO_SUCH_DEVICE, DnsDevicesService, opened
from ..errors import Refused
from ..payloads import encode
from ..store.store import Store, StoreTransaction
from .models import (
    CHAIN_TX_PATTERN,
    CancelRequest,
    Credit,
    CreditState,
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
    TransferRequest,
)

# an order may be paid for this long, however late
ORDERS_DAYS = 7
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
            recent = [Order.of(record) for record in await tx.shop_orders(now - timedelta(days=ORDERS_DAYS))]
            waiting = [order for order in recent if order.customer == asked.customer and order.state is OrderState.PENDING and order.due_at > now]
            if len(waiting) >= MAX_OPEN_ORDERS:
                raise Refused("слишком много неоплаченных заказов")
            if asked.code is not None:
                await self.__buyer_code(asked.code, asked.customer)
            if asked.method is PaymentMethod.USDT and asked.address is not None and asked.salt is not None:
                buyer = await tx.shop_buyer(asked.customer)
                if buyer is None:
                    await tx.shop_buyer_put(asked.customer, asked.address, asked.salt)
                elif buyer["address"] != asked.address:
                    # money sent to the address the buyer was given before would be looked for nowhere
                    raise Refused("у покупателя другой адрес")
            order = Order(
                id="".join(secrets.choice(ORDER_ID_LETTERS) for _ in range(ORDER_ID_LENGTH)),
                customer=asked.customer,
                plan=asked.plan,
                days=asked.days,
                amount=asked.price,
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
            recent = [Order.of(record) for record in await tx.shop_orders(utc_now() - timedelta(days=ORDERS_DAYS))]
            buyers = await tx.shop_buyers()
            scanned = (await tx.meta([SCANNED_KEY])).get(SCANNED_KEY)
        return OrdersShown(orders=[order.wire() for order in recent], buyers=buyers, scanned=int(scanned) if scanned else None)

    async def scanned(self, request: ShopScanned) -> Done:
        asked = opened(request.payload, ScannedRequest)
        async with self.__store.transaction() as tx:
            await tx.set_meta(SCANNED_KEY, str(asked.block))
        return Done()

    async def pay(self, request: ShopPay) -> Paid:
        asked = opened(request.payload, PaymentRequest)
        # the codes stay locked until the payment is committed, or two payments at once would write over each other's codes
        async with self.__devices.alone(), self.__store.transaction() as tx:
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
            if order.method is PaymentMethod.USDT:
                before = await tx.shop_transfer_spend(asked.tx, asked.log_index, order.id)
                if before is not None and before != order.id:
                    raise Refused("этот перевод уже засчитан другому заказу")
            return await self.__issue(tx, order, asked.tx, asked.log_index, asked.ip_limit)

    async def __issue(self, tx: StoreTransaction, order: Order, paid_by: str, log_index: int, ip_limit: int) -> Paid:
        """The order is paid: the buyer's code is made or extended, in the transaction given."""
        now = utc_now()
        if order.code is None:
            name = code_name(order.customer, order.id)
            options = {"source": DeviceSource.API.value, "customer": customer_tag(order.customer),
                       "expires": (now + timedelta(days=order.days)).isoformat(), "ip_limit": ip_limit}
            token = (await self.__devices.add(DnsAdd(name=name, payload=encode(options)))).token
        else:
            name, token = await self.__buyer_code(order.code, order.customer)
            await self.__devices.update(DnsUpdate(name=name, payload=encode({"extend_days": order.days, "only": DeviceSource.API.value})))
        order = order.model_copy(update={"state": OrderState.PAID, "paid_at": now, "tx": paid_by, "log_index": log_index, "issued": name})
        await tx.shop_put(order.record())
        return Paid(order=order.wire(), name=name, token=token, expires=await self.__expires(name), extended=order.code is not None)

    async def transfer(self, request: ShopTransfer) -> Credit:
        """Money came to a buyer's own address: it is written down once, and with what the buyer sent
        before it pays the order it fits best."""
        asked = opened(request.payload, TransferRequest)
        now = utc_now()
        # the codes stay locked until the payment is committed, or two payments at once would write over each other's codes
        async with self.__devices.alone(), self.__store.transaction() as tx:
            if await tx.shop_buyer(asked.customer) is None:
                raise Refused("нет такого покупателя")
            if not await tx.shop_transfer_put(asked.tx, asked.log_index, asked.customer, asked.amount, now):
                return Credit(state=CreditState.ALREADY)
            held = await tx.shop_unspent(asked.customer)
            recent = [Order.of(record) for record in await tx.shop_orders(now - timedelta(days=ORDERS_DAYS))]
            waiting = [order for order in recent if order.customer == asked.customer and order.method is PaymentMethod.USDT and order.state is not OrderState.PAID]
            if not waiting:
                return Credit(state=CreditState.UNCLAIMED)
            enough = [order for order in waiting if order.amount <= held + asked.tolerance]
            if not enough:
                # a cancelled order does not ask for more money while another one waits
                order = max(waiting, key=lambda order: (order.state is OrderState.PENDING, order.created_at))
                return Credit(state=CreditState.SHORT, order=order.wire(), missing=str(order.amount - held))
            # a cancelled order that is paid all the same is the buyer's money: it counts, after those that wait
            order = max(enough, key=lambda order: (order.state is OrderState.PENDING, -abs(order.amount - held), order.created_at))
            paid = await self.__issue(tx, order, asked.tx, asked.log_index, asked.ip_limit)
            await tx.shop_spend(asked.customer, order.id)
        return Credit(state=CreditState.PAID, order=paid.order, extra=str(max(held - order.amount, 0)), paid=paid)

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
