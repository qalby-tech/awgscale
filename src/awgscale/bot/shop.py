"""The shop: everyone who writes to the bot in a private chat, except the admin, may buy a
smart-DNS code and pay for it in USDT on BNB Smart Chain.

An order gets an exact amount of its own (the agent picks it); a scheduled look at the chain
finds the transfer of that amount to the shop's address after enough confirmations and has the
agent mark the order paid and issue or extend the buyer's code in one transaction. The last
block looked at is kept by the agent, so an outage of the node delays payments, never loses them."""
from __future__ import annotations

import base64
import json
import logging
import plistlib
import time
import uuid
from collections import deque
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from .agent import Agent, AgentError
from .chain import Chain, ChainError, Transfer
from .format import escaped
from .models import CallbackQuery, Message
from .settings import BotSettings, Plan
from .telegram import Admin, Attachment, Button, Keyboard, Telegram, TelegramError

log = logging.getLogger("awgscale.bot")

PREFIX = "s"
SEPARATOR = ":"
NO_CODE = "-"
CUSTOMER_PREFIX = "tg:"
SOURCE_SHOP = "api"                 # the codes the shop makes are the API's (awgscale.agent.dns.models.DeviceSource.API)
SHOWN_DECIMALS = 4                  # the unique part of an amount is in steps of 0.0001
MINUTE = 60.0
PROFILE_NAME = "smart-dns.mobileconfig"
PROFILE_TYPE = "com.apple.dnsSettings.managed"
WHEN_FORMAT = "%d.%m.%Y %H:%M"
DAY_FORMAT = "%d.%m.%Y"
FAILED = "Не получилось. Попробуйте позже."
# what Telegram shows of the bot before /start: in the chat (up to 512) and on its profile and in shares (up to 120)
DESCRIPTION = (
    "Smart DNS: ChatGPT, Claude, Gemini, Copilot и Midjourney без VPN.\n\n"
    "• Банки, Госуслуги и маркетплейсы работают как обычно\n"
    "• Через нас идут только эти сервисы, остальное — напрямую, на полной скорости\n"
    "• iPhone и Mac — без приложений, Android и браузеры — за минуту\n"
    "• Оплата в USDT, ссылка приходит сама\n\n"
    "Нажмите «Старт»."
)
SHORT_DESCRIPTION = "ChatGPT, Claude, Gemini без VPN. Банки и Госуслуги работают как обычно. Оплата в USDT."


class Action(StrEnum):
    MENU = "m"
    BUY = "b"
    PLAN = "p"
    LINKS = "l"
    EXTEND = "e"
    IOS = "i"
    HELP = "h"
    CANCEL = "c"


class OrderState(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


class LinkState(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    EXPIRED = "expired"


class Topic(StrEnum):
    IPHONE = "ios"
    MAC = "mac"
    ANDROID = "android"
    COMPUTER = "pc"
    PAY = "pay"
    QUESTIONS = "faq"


TOPIC_BUTTONS = {
    Topic.IPHONE: "iPhone, iPad",
    Topic.MAC: "Mac",
    Topic.ANDROID: "Android",
    Topic.COMPUTER: "Компьютер",
    Topic.PAY: "Как оплатить",
    Topic.QUESTIONS: "Вопросы",
}
TOPICS = {
    Topic.IPHONE: (
        "<b>iPhone, iPad</b>\n"
        "1. «Мои ссылки» → «iOS»: бот пришлёт файл профиля.\n"
        "2. Откройте файл → «Сохранить в Файлы» → откройте его в «Файлах».\n"
        "3. Настройки → «Профиль загружен» → Установить.\n"
        "4. Если не заработало: Настройки → Основные → VPN и управление устройством → DNS → Smart DNS.\n\n"
        "Удалить: Настройки → Основные → VPN и управление устройством → профиль → Удалить."
    ),
    Topic.MAC: (
        "<b>Mac</b>\n"
        "1. «Мои ссылки» → «iOS»: тот же профиль подходит для Mac.\n"
        "2. Откройте файл.\n"
        "3. Системные настройки → Конфиденциальность и безопасность → Профили → Smart DNS → Установить."
    ),
    Topic.ANDROID: (
        "<b>Android</b>\n"
        "Встроенный «Частный DNS» ссылку не принимает — нужно приложение.\n\n"
        "<b>Для всего телефона</b>: приложение Intra или Rethink → свой DNS-сервер (DoH) → вставьте ссылку → Включить.\n"
        "<b>Только Chrome</b>: Настройки → Конфиденциальность и безопасность → Безопасный DNS → Выбрать поставщика → вставьте ссылку."
    ),
    Topic.COMPUTER: (
        "<b>Компьютер</b> — в браузере\n"
        "<b>Chrome, Edge</b>: Настройки → Конфиденциальность и безопасность → Безопасность → Использовать безопасный DNS → "
        "Выбрать поставщика → Другой → вставьте ссылку.\n"
        "<b>Firefox</b>: Настройки → Приватность и защита → DNS через HTTPS → Максимальная защита → Свой → вставьте ссылку.\n"
        "<b>Mac</b>: профиль, как на iPhone — для всех программ."
    ),
    Topic.PAY: (
        "<b>Как оплатить</b>\n"
        "1. Купите USDT на бирже или через P2P.\n"
        "2. Выберите вывод USDT, сеть <b>BNB Smart Chain (BEP-20)</b>.\n"
        "3. Вставьте адрес из бота.\n"
        "4. Сумма к зачислению — <b>ровно</b> как в боте. Комиссию биржи добавьте сверху.\n"
        "5. Ссылка придёт сама, обычно за 1–5 минут.\n\n"
        "Другая сеть (TRC-20, TON, ERC-20) — деньги не дойдут.\n"
        "Пришло не ровно? Напишите сюда номер транзакции — проверим вручную."
    ),
    Topic.QUESTIONS: (
        "<b>Вопросы</b>\n"
        "<b>Это VPN?</b> Нет. Меняется только DNS: сервисы, которые не пускают из России, открываются, остальное идёт напрямую — "
        "банки, Госуслуги и маркетплейсы работают как обычно и на полной скорости.\n"
        "<b>Что откроется?</b> ChatGPT, Claude, Gemini, Copilot, Midjourney, Perplexity, Cursor и другие ИИ-сервисы.\n"
        "<b>А YouTube, Instagram?</b> Нет: их блокирует провайдер, и DNS тут не поможет. Для них нужен VPN.\n"
        "<b>Сколько устройств?</b> Одна ссылка — одно устройство. Для второго купите ещё одну.\n"
        "<b>Срок закончился?</b> Интернет работает, ИИ-сервисы — нет. «Мои ссылки» → Продлить — ссылка та же.\n"
        "<b>Не работает?</b> Напишите сюда — ответим."
    ),
}
LINK_STATES = {LinkState.ACTIVE: "Активна", LinkState.CLOSED: "Закрыта", LinkState.EXPIRED: "Срок вышел"}
PLAN_NAMES = {30: "1 месяц", 90: "3 месяца", 180: "6 месяцев", 365: "12 месяцев"}


def callback(action: Action, *arguments: str) -> str:
    return SEPARATOR.join((PREFIX, action.value, *arguments))


def is_shop_callback(data: str | None) -> bool:
    return bool(data) and (data or "").startswith(PREFIX + SEPARATOR)


def sentence(text: str) -> str:
    """The agent's words with a capital first letter."""
    return text[:1].upper() + text[1:]


def packed(data: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(data).encode()).decode()


def plan_name(plan: Plan) -> str:
    return PLAN_NAMES.get(plan.days, f"{plan.days} дн.")


def short_name(plan: Plan) -> str:
    return plan_name(plan).replace("месяцев", "мес").replace("месяца", "мес").replace("месяц", "мес")


def token_amount(units: int, decimals: int) -> str:
    """5013700000000000000 at 18 decimals → 5.0137"""
    shown = (Decimal(units) / (Decimal(10) ** decimals)).quantize(Decimal(1) / (Decimal(10) ** SHOWN_DECIMALS))
    return format(shown.normalize(), "f")


def ios_profile(name: str, url: str) -> bytes:
    """A configuration profile that sets the device's DNS to this DoH address (iPhone, iPad, Mac)."""
    payload = {
        "DNSSettings": {"DNSProtocol": "HTTPS", "ServerURL": url},
        "PayloadDisplayName": "Smart DNS",
        "PayloadIdentifier": f"smartdns.{name}.dns",
        "PayloadType": PROFILE_TYPE,
        "PayloadUUID": str(uuid.uuid5(uuid.NAMESPACE_URL, url + "#dns")).upper(),
        "PayloadVersion": 1,
    }
    profile = {
        "PayloadContent": [payload],
        "PayloadDisplayName": "Smart DNS",
        "PayloadIdentifier": f"smartdns.{name}",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": str(uuid.uuid5(uuid.NAMESPACE_URL, url)).upper(),
        "PayloadVersion": 1,
    }
    return plistlib.dumps(profile)


class Shop:
    def __init__(self, settings: BotSettings, telegram: Telegram, admin: Admin, agent: Agent, chain: Chain) -> None:
        self.__settings = settings
        self.__telegram = telegram
        self.__admin = admin
        self.__agent = agent
        self.__chain = chain
        self.__recent: dict[int, deque[float]] = {}

    # ── who may ask how often ────────────────────────────────────────────────

    def __allowed(self, user: int) -> bool:
        """At most shop_updates_per_minute from one buyer; the rest is left unanswered."""
        now = time.monotonic()
        recent = self.__recent.setdefault(user, deque())
        while recent and recent[0] < now - MINUTE:
            recent.popleft()
        if len(recent) >= self.__settings.shop_updates_per_minute:
            return False
        recent.append(now)
        return True

    def __plan(self, plan_id: str) -> Plan | None:
        return next((plan for plan in self.__settings.shop_plans if plan.id == plan_id), None)

    def __local(self, moment: datetime) -> datetime:
        return moment.astimezone(self.__settings.local_zone)

    def __url(self, token: str) -> str:
        return f"https://{self.__settings.domain}/dns-query/{token}"

    async def __send(self, chat: int, text: str, keyboard: Keyboard | None = None) -> None:
        try:
            await self.__telegram.send_message(chat, text, keyboard)
        except TelegramError as e:
            log.warning("cannot answer a buyer: %s", e)

    # ── what a buyer writes or presses ───────────────────────────────────────

    async def on_message(self, message: Message) -> None:
        if message.from_user is None or not self.__allowed(message.from_user.id):
            return
        text = (message.text or "").strip()
        if text and not text.startswith("/"):
            await self.__admin.notify(f"<b>Покупатель</b> <code>{message.from_user.id}</code>\n{escaped(text)}")
            await self.__send(message.chat.id, "Передано в поддержку — ответим здесь.", self.__menu_keyboard())
            return
        await self.menu(message.chat.id)

    async def on_callback(self, query: CallbackQuery) -> None:
        user = query.from_user.id
        if query.message is None or not self.__allowed(user):
            return
        try:
            await self.__telegram.answer_callback_query(query.id)
        except TelegramError:
            pass
        chat = query.message.chat.id
        parts = (query.data or "").split(SEPARATOR)
        action = parts[1] if len(parts) > 1 else ""
        arguments = parts[2:]
        if action == Action.MENU:
            await self.menu(chat)
        elif action == Action.BUY:
            await self.__plans(chat, None)
        elif action == Action.EXTEND and len(arguments) == 1:
            await self.__plans(chat, arguments[0])
        elif action == Action.PLAN and len(arguments) == 2:
            await self.__order(chat, user, arguments[0], None if arguments[1] == NO_CODE else arguments[1])
        elif action == Action.LINKS:
            await self.__links(chat, user)
        elif action == Action.IOS and len(arguments) == 1:
            await self.__ios(chat, user, arguments[0])
        elif action == Action.HELP:
            await self.__help(chat, arguments[0] if arguments else None)
        elif action == Action.CANCEL and len(arguments) == 1:
            await self.__cancel(chat, user, arguments[0])

    # ── the screens ──────────────────────────────────────────────────────────

    def __menu_keyboard(self) -> Keyboard:
        return Keyboard(inline_keyboard=[
            [Button(text="Купить", callback_data=callback(Action.BUY)), Button(text="Мои ссылки", callback_data=callback(Action.LINKS))],
            [Button(text="Инструкция", callback_data=callback(Action.HELP)), Button(text="Вопросы", callback_data=callback(Action.HELP, Topic.QUESTIONS))],
        ])

    async def menu(self, chat: int) -> None:
        cheapest = min(self.__settings.shop_plans, key=lambda plan: plan.price)
        await self.__send(
            chat,
            "<b>Smart DNS</b>\n"
            "ChatGPT, Claude, Gemini и другие ИИ — без VPN.\n"
            "Банки и Госуслуги работают как обычно, остальной интернет — напрямую.\n"
            "Настройка за минуту, без приложений на iPhone и Mac.\n\n"
            f"От {format(cheapest.price.normalize(), 'f')} USDT в месяц.",
            self.__menu_keyboard(),
        )

    async def __plans(self, chat: int, code: str | None) -> None:
        lines = [f"{plan_name(plan)} — {format(plan.price.normalize(), 'f')} USDT" for plan in self.__settings.shop_plans]
        buttons = [Button(text=short_name(plan), callback_data=callback(Action.PLAN, plan.id, code or NO_CODE)) for plan in self.__settings.shop_plans]
        title = "Продление" if code else "Тарифы"
        await self.__send(chat, f"<b>{title}</b>\n" + "\n".join(lines), Keyboard(inline_keyboard=[buttons]))

    async def __order(self, chat: int, user: int, plan_id: str, code: str | None) -> None:
        plan = self.__plan(plan_id)
        if plan is None or (code is not None and len(code) > 32):
            return
        try:
            decimals = await self.__chain.decimals()
            head = await self.__chain.head()
            asked: dict[str, Any] = {
                "customer": user, "plan": plan.id, "days": plan.days, "price": int(plan.price * (Decimal(10) ** decimals)),
                "step": 10 ** (decimals - SHOWN_DECIMALS), "start_block": head, "due_minutes": self.__settings.shop_order_minutes,
            }
            if code is not None:
                asked["code"] = code
            order = (await self.__agent.ask("shop-order", packed(asked)))["order"]
        except ChainError as e:
            log.warning("the chain cannot be asked for an order: %s", e)
            await self.__send(chat, FAILED)
            return
        except AgentError as e:
            await self.__send(chat, sentence(escaped(e.reason(FAILED))))
            return
        due = self.__local(datetime.fromisoformat(order["due_at"])).strftime("%H:%M")
        await self.__send(
            chat,
            "<b>Оплата</b>\n"
            f"Тариф: {plan_name(plan)}\n"
            "Сеть: BNB Smart Chain (BEP-20)\n"
            "Монета: USDT\n"
            f"Сумма: <code>{token_amount(int(order['amount']), decimals)}</code>\n"
            f"Адрес: <code>{self.__settings.shop_wallet}</code>\n"
            f"До: {due}\n\n"
            "Дойти должно ровно столько. Комиссию добавьте сверху.",
            Keyboard(inline_keyboard=[[
                Button(text="Как оплатить", callback_data=callback(Action.HELP, Topic.PAY)),
                Button(text="Отменить", callback_data=callback(Action.CANCEL, order["id"])),
            ]]),
        )

    async def __own_links(self, user: int) -> list[dict[str, Any]]:
        listed = await self.__agent.ask("dns-list")
        return [device for device in listed.get("devices", []) if device.get("source") == SOURCE_SHOP and device.get("customer") == CUSTOMER_PREFIX + str(user)]

    async def __links(self, chat: int, user: int) -> None:
        try:
            links = await self.__own_links(user)
        except AgentError:
            await self.__send(chat, FAILED)
            return
        if not links:
            await self.__send(chat, "Ссылок нет", Keyboard(inline_keyboard=[[Button(text="Купить", callback_data=callback(Action.BUY))]]))
            return
        for number, link in enumerate(links, start=1):
            expires = link.get("expires")
            until = self.__local(datetime.fromisoformat(expires)).strftime(DAY_FORMAT) if expires else "—"
            state = LINK_STATES.get(LinkState(link["state"]), "") if link.get("state") in tuple(LinkState) else ""
            await self.__send(
                chat,
                f"<b>Ссылка {number}</b>\nСтатус: {state}\nДо: {until}\nЗапросы: {link.get('queries', 0)}\n<code>{self.__url(str(link['token']))}</code>",
                Keyboard(inline_keyboard=[[
                    Button(text="Продлить", callback_data=callback(Action.EXTEND, str(link["name"]))),
                    Button(text="iOS", callback_data=callback(Action.IOS, str(link["name"]))),
                ]]),
            )

    async def __ios(self, chat: int, user: int, name: str) -> None:
        try:
            link = next((link for link in await self.__own_links(user) if link.get("name") == name), None)
        except AgentError:
            await self.__send(chat, FAILED)
            return
        if link is None:
            return
        profile = ios_profile(name, self.__url(str(link["token"])))
        try:
            await self.__telegram.send_document(chat, Attachment(name=PROFILE_NAME, content=profile), "Профиль iOS и macOS")
        except TelegramError as e:
            log.warning("cannot send a profile: %s", e)

    def __topics_keyboard(self) -> Keyboard:
        buttons = [Button(text=text, callback_data=callback(Action.HELP, topic.value)) for topic, text in TOPIC_BUTTONS.items()]
        rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
        return Keyboard(inline_keyboard=[*rows, [Button(text="Меню", callback_data=callback(Action.MENU))]])

    async def __help(self, chat: int, topic: str | None) -> None:
        if topic in tuple(Topic):
            await self.__send(chat, TOPICS[Topic(topic)], self.__topics_keyboard())
            return
        await self.__send(chat, "<b>Инструкция</b>", self.__topics_keyboard())

    async def __cancel(self, chat: int, user: int, order_id: str) -> None:
        try:
            await self.__agent.ask("shop-cancel", packed({"order": order_id, "customer": user}))
        except AgentError as e:
            await self.__send(chat, sentence(escaped(e.reason(FAILED))))
            return
        await self.__send(chat, "Заказ отменён.", self.__menu_keyboard())

    # ── payments ─────────────────────────────────────────────────────────────

    async def __paid(self, order: dict[str, Any], transfer: Transfer) -> bool:
        """The order is paid: the agent issues or extends the code, the buyer and the admin are told. → False when the agent said no."""
        try:
            paid = await self.__agent.ask("shop-pay", packed({"order": order["id"], "tx": transfer.tx, "log_index": transfer.log_index,
                                                              "ip_limit": self.__settings.shop_ip_limit}))
        except AgentError as e:
            log.warning("the order %s is paid but the agent says no: %s", order["id"], e.reason("?"))
            await self.__admin.notify(f"Магазин: заказ <code>{order['id']}</code> оплачен, но код не выдан: {escaped(e.reason('ошибка'))}")
            return False
        if paid.get("already"):
            return True
        expires = paid.get("expires")
        until = self.__local(datetime.fromisoformat(expires)).strftime(DAY_FORMAT) if expires else "—"
        title = "Продлено" if paid.get("extended") else "Оплачено"
        await self.__send(
            int(order["customer"]),
            f"<b>{title}</b>\nДо: {until}\nСсылка: <code>{self.__url(str(paid['token']))}</code>",
            Keyboard(inline_keyboard=[[
                Button(text="iOS", callback_data=callback(Action.IOS, str(paid["name"]))),
                Button(text="Инструкция", callback_data=callback(Action.HELP)),
            ]]),
        )
        decimals = await self.__chain.decimals()
        await self.__admin.notify(
            f"Магазин: {'продление' if paid.get('extended') else 'продажа'} — {escaped(order['plan'])}, "
            f"{token_amount(transfer.amount, decimals)} USDT, покупатель <code>{order['customer']}</code>, код «{escaped(paid['name'])}»"
        )
        return True

    async def scan(self) -> None:
        """One look at the chain: the transfers to the shop's address since the last block looked at
        that pay an order. A job of the scheduler; a failure is retried at the next look."""
        if not self.__settings.shop_open:
            return
        try:
            shown = await self.__agent.ask("shop-orders")
            last = await self.__chain.head() - self.__settings.shop_confirmations
            open_orders = [order for order in shown.get("orders", []) if order.get("state") in (OrderState.PENDING, OrderState.CANCELLED)]
            scanned = shown.get("scanned")
            if not open_orders:
                if scanned is None or scanned < last:
                    await self.__agent.ask("shop-scanned", packed({"block": last}))
                return
            first = min(int(order["start_block"]) for order in open_orders)
            if scanned is not None:
                first = max(first, int(scanned) + 1)
            by_amount = {int(order["amount"]): order for order in open_orders}
            while first <= last:
                upto = min(last, first + self.__settings.shop_scan_span - 1)
                for transfer in await self.__chain.transfers(first, upto):
                    order = by_amount.get(transfer.amount)
                    if order is not None and transfer.block >= int(order["start_block"]) and await self.__paid(order, transfer):
                        del by_amount[transfer.amount]
                await self.__agent.ask("shop-scanned", packed({"block": upto}))
                first = upto + 1
        except ChainError as e:
            log.warning("the chain cannot be looked at: %s", e)
        except AgentError as e:
            log.warning("the agent cannot be asked about the orders: %s", e.reason("?"))

    async def credit(self, order_id: str, tx: str) -> str:
        """The admin's /paid: an order paid by a transfer the look did not match (a wrong amount, say)."""
        try:
            transfers = await self.__chain.receipt(tx)
        except ChainError as e:
            return f"Сеть недоступна: {escaped(str(e))}"
        if not transfers:
            return "В этой транзакции нет перевода USDT на адрес магазина."
        try:
            orders = (await self.__agent.ask("shop-orders")).get("orders", [])
        except AgentError as e:
            return escaped(e.reason("ошибка"))
        order = next((order for order in orders if order.get("id") == order_id), None)
        if order is None:
            return "Нет такого заказа (или он старше недели)."
        return "Готово." if await self.__paid(order, transfers[0]) else "Агент отказал — подробности выше."
