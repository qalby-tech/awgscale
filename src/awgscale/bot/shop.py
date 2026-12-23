"""The shop: everyone who writes to the bot in a private chat, except the admin, may buy a
smart-DNS code and pay for it in USDT on BNB Smart Chain.

An order gets an amount of its own (the agent picks it); a scheduled look at the chain finds the
transfer of that amount to the shop's address after enough confirmations (or of a slightly different
one, when a single buyer's order fits it; when several do, the admin is asked) and has the agent mark the order paid and issue or extend the buyer's code in one transaction. The last
block looked at is kept by the agent, so an outage of the node delays payments, never loses them."""
from __future__ import annotations

import base64
import json
import logging
import plistlib
import time
import uuid
from pathlib import Path
from collections import deque
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from .agent import Agent, AgentError
from .chain import Chain, ChainError, Transfer
from awgscale.core.dnshost import host_name
from awgscale.service.qr import qr_png

from .format import escaped
from .models import CallbackQuery, Message, PreCheckoutQuery
from .settings import BotSettings, Plan
from .setup import DEVICE_BUTTONS, PROFILE_DEVICES, Device, setup_text
from .telegram import Admin, Attachment, Button, Keyboard, Telegram, TelegramError, WebApp

log = logging.getLogger("awgscale.bot")

PREFIX = "s"
SEPARATOR = ":"
NO_CODE = "-"
CUSTOMER_PREFIX = "tg:"
SOURCE_SHOP = "api"                 # the codes the shop makes are the API's (awgscale.agent.dns.models.DeviceSource.API)
SHOWN_DECIMALS = 4                  # the unique part of an amount is in steps of 0.0001
MINUTE = 60.0
PICTURES = Path(__file__).parent / "pictures"
CAPTION_LIMIT = 1024
PROFILE_NAME = "tut-i-tam.mobileconfig"
PROFILE_TYPE = "com.apple.dnsSettings.managed"
TIME_FORMAT = "%H:%M"
DAY_FORMAT = "%d.%m.%Y"
MOSCOW_OFFSET = 3
FAILED = "Не получилось. Попробуйте позже."
TERMS = (
    "<b>Условия</b>\n"
    "• Вы покупаете личную ссылку DNS на выбранный срок: одно устройство или один роутер.\n"
    "• Через неё открываются сервисы из нашего списка. Ресурсы, ограниченные в России по закону, в него не входят.\n"
    "• Сервисы — чужие: если сервис сам что-то поменяет, мы не всегда сможем это исправить.\n"
    "• Не заработало в первые 24 часа и мы не помогли — вернём оплату. Напишите /paysupport."
)
# what Telegram shows of the bot before /start: in the chat (up to 512) and on its profile and in shares (up to 120)
DESCRIPTION = (
    "Тут и там: банк — тут, ChatGPT — там. Одновременно, без VPN.\n\n"
    "• ChatGPT, Gemini, Claude, Notion, Amazon и другие сервисы, ушедшие из России\n"
    "• Банки, Госуслуги и маркетплейсы работают как обычно\n"
    "• iPhone и Mac — без приложений, Android, браузеры и роутеры — за минуту\n"
    "• Оплата в USDT, ссылка приходит сама\n\n"
    "Нажмите «Старт»."
)
SHORT_DESCRIPTION = "Банк — тут, ChatGPT — там. Одновременно, без VPN. От 3 USDT в месяц."


class Action(StrEnum):
    USDT = "u"
    STARS = "x"
    SETUP = "n"
    DEVICE = "d"
    MENU = "m"
    BUY = "b"
    PLAN = "p"
    LINKS = "l"
    EXTEND = "e"
    IOS = "i"
    HELP = "h"
    CANCEL = "c"


class PaymentMethod(StrEnum):
    USDT = "usdt"
    STARS = "stars"


STARS_CURRENCY = "XTR"
CHAIN_PREFIX = "0x"
NEAR_WINDOW = timedelta(hours=24)    # an order this young may be paid by a slightly different amount
MAX_NEAR_SHOWN = 5
WORTH_TELLING = 1                   # tokens: a smaller transfer that pays nothing is not worth a message (dust, spam)
UNCONFIRMED_WAIT = 600.0            # seconds a transfer may stay unconfirmed by the second node before the admin is told
STARS = "⭐"
QR_NAME = "wallet.png"


class OrderState(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


class LinkState(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    EXPIRED = "expired"


class Topic(StrEnum):
    PAY = "pay"
    QUESTIONS = "faq"


TOPIC_BUTTONS = {**{device.value: text for device, text in DEVICE_BUTTONS.items()}, Topic.PAY.value: "Как оплатить", Topic.QUESTIONS.value: "Вопросы"}
TOPICS = {
    Topic.PAY: (
        "<b>Как оплатить</b>\n"
        "1. Купите USDT на бирже или через P2P.\n"
        "2. Выберите вывод USDT, сеть <b>BNB Smart Chain (BEP-20)</b>.\n"
        "3. Вставьте адрес из бота.\n"
        "4. Сумма к зачислению — как в боте. Комиссию биржи добавьте сверху. Адрес можно отсканировать с QR-кода.\n"
        "5. Ссылка придёт сама, обычно за 1–5 минут.\n\n"
        "Другая сеть (TRC-20, TON, ERC-20) — деньги не дойдут.\n"
        "Оплатили, а ссылки нет? Напишите сюда номер транзакции.\n\n"
        "<b>Звёздами</b>: выберите «⭐» — оплата прямо в Telegram, ссылка придёт сразу."
    ),
    Topic.QUESTIONS: (
        "<b>Вопросы</b>\n"
        "<b>Это VPN?</b> Нет. Через нас идут только сервисы из списка. Остальной интернет — напрямую, на вашей скорости.\n"
        "<b>Что откроется?</b> ИИ: ChatGPT, Gemini, Claude, Copilot, Midjourney, Cursor. Работа: Notion, Canva, Docker, JetBrains. "
        "Загрузки Microsoft и NVIDIA. Магазины: Amazon, eBay, IKEA.\n"
        "<b>А YouTube и Instagram?</b> Нет. Ресурсы, ограниченные в России по закону, мы не открываем.\n"
        "<b>Сколько устройств?</b> Одна ссылка — одно устройство или один роутер (тогда весь дом). Для второго купите ещё одну.\n"
        "<b>Срок закончился?</b> Интернет работает, сервисы из списка — нет. «Мои ссылки» → Продлить — ссылка останется прежней.\n"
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
        "PayloadDisplayName": "Тут и там",
        "PayloadIdentifier": f"smartdns.{name}.dns",
        "PayloadType": PROFILE_TYPE,
        "PayloadUUID": str(uuid.uuid5(uuid.NAMESPACE_URL, url + "#dns")).upper(),
        "PayloadVersion": 1,
    }
    profile = {
        "PayloadContent": [payload],
        "PayloadDisplayName": "Тут и там",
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
        self.__unconfirmed: dict[str, float] = {}          # transfer → when the second node first did not confirm it
        self.__told: set[str] = set()                      # transfers the admin was told about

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

    def __zone_name(self) -> str:
        """The server's zone in words, for what a Telegram too old for tg-time shows."""
        hours = self.__settings.report_utc_offset
        return "МСК" if hours == MOSCOW_OFFSET else f"UTC{hours:+d}"

    def __time(self, moment: datetime) -> str:
        """The time on the reader's own clock: Telegram fills it in by their zone (the bot is never told it)."""
        shown = f"{self.__local(moment).strftime(TIME_FORMAT)} {self.__zone_name()}"
        return f'<tg-time unix="{int(moment.timestamp())}" format="t">{shown}</tg-time>'

    def __day(self, moment: datetime) -> str:
        """The day on the reader's own calendar, as __time."""
        return f'<tg-time unix="{int(moment.timestamp())}" format="d">{self.__local(moment).strftime(DAY_FORMAT)}</tg-time>'

    def __url(self, token: str) -> str:
        return f"https://{self.__settings.domain}/dns-query/{token}"

    def __host(self, token: str) -> str | None:
        """The code's name for Android's Private DNS; none while the server has no such names."""
        return host_name(token, self.__settings.dot_zone) if self.__settings.dot_zone else None

    async def __steps(self, chat: int, device: Device, text: str, keyboard: Keyboard | None = None) -> None:
        """The steps under the device's picture; a text past a caption's limit comes on its own after it."""
        picture = PICTURES / f"{device.value}.png"
        try:
            content = picture.read_bytes()
        except OSError:
            await self.__send(chat, text, keyboard)
            return
        try:
            if len(text) <= CAPTION_LIMIT:
                await self.__telegram.send_photo(chat, Attachment(name=picture.name, content=content), text, keyboard)
                return
            await self.__telegram.send_photo(chat, Attachment(name=picture.name, content=content), "")
        except TelegramError as e:
            log.warning("cannot send a picture: %s", e)
        await self.__send(chat, text, keyboard)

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
        if text.startswith("/paysupport"):
            await self.__send(message.chat.id, "<b>Помощь с оплатой</b>\nНапишите сюда, что случилось, и номер заказа или транзакции — ответим здесь.")
            return
        if text.startswith("/terms"):
            await self.__send(message.chat.id, TERMS)
            return
        if text == "/start buy":                 # the page's "Подключить" leads here
            await self.__plans(message.chat.id, None)
            return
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
            await self.__methods(chat, user, arguments[0], arguments[1])
        elif action == Action.USDT and len(arguments) == 2:
            await self.__order(chat, user, arguments[0], None if arguments[1] == NO_CODE else arguments[1])
        elif action == Action.STARS and len(arguments) == 2:
            await self.__stars_order(chat, user, arguments[0], None if arguments[1] == NO_CODE else arguments[1])
        elif action == Action.LINKS:
            await self.__links(chat, user)
        elif action == Action.IOS and len(arguments) == 1:          # the button under older messages
            await self.__device(chat, user, arguments[0], Device.IPHONE.value)
        elif action == Action.SETUP and len(arguments) == 1:
            await self.__devices(chat, arguments[0])
        elif action == Action.DEVICE and len(arguments) == 2:
            await self.__device(chat, user, arguments[0], arguments[1])
        elif action == Action.HELP:
            await self.__help(chat, arguments[0] if arguments else None)
        elif action == Action.CANCEL and len(arguments) == 1:
            await self.__cancel(chat, user, arguments[0])

    # ── the screens ──────────────────────────────────────────────────────────

    def __menu_keyboard(self) -> Keyboard:
        page = self.__settings.shop_page
        return Keyboard(inline_keyboard=[
            *([[Button(text="Открыть приложение", web_app=WebApp(url=page))]] if page else []),
            [Button(text="Купить", callback_data=callback(Action.BUY)), Button(text="Мои ссылки", callback_data=callback(Action.LINKS))],
            [Button(text="Инструкция", callback_data=callback(Action.HELP)), Button(text="Вопросы", callback_data=callback(Action.HELP, Topic.QUESTIONS))],
        ])

    async def menu(self, chat: int) -> None:
        cheapest = min(self.__settings.shop_plans, key=lambda plan: plan.price)
        await self.__send(
            chat,
            "<b>Тут и там</b>\n"
            "Банк — тут. ChatGPT — там. Одновременно, без VPN.\n"
            "Gemini, Claude, Notion и Amazon открываются, Госуслуги и маркетплейсы работают как обычно.\n"
            "Телефон, компьютер или сразу весь дом через роутер.\n\n"
            f"От {format(cheapest.price.normalize(), 'f')} USDT в месяц.",
            self.__menu_keyboard(),
        )

    async def __plans(self, chat: int, code: str | None) -> None:
        lines = [
            f"{plan_name(plan)} — {format(plan.price.normalize(), 'f')} USDT" + (f" или {plan.stars} {STARS}" if plan.stars else "")
            for plan in self.__settings.shop_plans
        ]
        buttons = [Button(text=short_name(plan), callback_data=callback(Action.PLAN, plan.id, code or NO_CODE)) for plan in self.__settings.shop_plans]
        title = "Продление" if code else "Тарифы"
        await self.__send(chat, f"<b>{title}</b>\n" + "\n".join(lines), Keyboard(inline_keyboard=[buttons]))

    async def __methods(self, chat: int, user: int, plan_id: str, code: str) -> None:
        """How to pay for the plan: USDT, or Stars where the plan has a Stars price."""
        plan = self.__plan(plan_id)
        if plan is None or len(code) > 32:
            return
        if plan.stars is None:
            await self.__order(chat, user, plan_id, None if code == NO_CODE else code)
            return
        await self.__send(chat, f"<b>Оплата</b>\nТариф: {plan_name(plan)}", Keyboard(inline_keyboard=[[
            Button(text=f"{format(plan.price.normalize(), 'f')} USDT", callback_data=callback(Action.USDT, plan.id, code)),
            Button(text=f"{plan.stars} {STARS}", callback_data=callback(Action.STARS, plan.id, code)),
        ]]))

    async def __stars_order(self, chat: int, user: int, plan_id: str, code: str | None) -> None:
        """An order paid in Telegram Stars: an invoice in the chat; Telegram asks before it takes the Stars."""
        plan = self.__plan(plan_id)
        if plan is None or plan.stars is None or (code is not None and len(code) > 32):
            return
        asked: dict[str, Any] = {"customer": user, "plan": plan.id, "days": plan.days, "price": plan.stars, "step": 1, "start_block": 0,
                                 "due_minutes": self.__settings.shop_order_minutes, "method": PaymentMethod.STARS.value}
        if code is not None:
            asked["code"] = code
        try:
            order = (await self.__agent.ask("shop-order", packed(asked)))["order"]
            await self.__telegram.send_invoice(chat, f"Тут и там — {plan_name(plan)}", "Личная ссылка DNS: сервисы, ушедшие из России, без VPN.",
                                               str(order["id"]), plan_name(plan), plan.stars)
        except AgentError as e:
            await self.__send(chat, sentence(escaped(e.reason(FAILED))))
        except TelegramError as e:
            log.warning("cannot send an invoice: %s", e)
            await self.__send(chat, FAILED)

    async def __order_of(self, order_id: str) -> dict[str, Any] | None:
        orders = (await self.__agent.ask("shop-orders")).get("orders", [])
        return next((order for order in orders if order.get("id") == order_id), None)

    async def on_pre_checkout(self, query: PreCheckoutQuery) -> None:
        """Telegram asks before it takes the Stars: yes only for the buyer's own order, waiting, of that very amount."""
        error: str | None = "Заказ устарел. Оформите новый."
        try:
            order = await self.__order_of(query.invoice_payload)
        except AgentError:
            order = None
            error = FAILED
        if (order is not None and order.get("method") == PaymentMethod.STARS and order.get("state") == OrderState.PENDING
                and int(order["customer"]) == query.from_user.id and int(order["amount"]) == query.total_amount and query.currency == STARS_CURRENCY):
            error = None
        try:
            await self.__telegram.answer_pre_checkout_query(query.id, error)
        except TelegramError as e:
            log.warning("cannot answer a pre-checkout question: %s", e)

    async def on_successful_payment(self, message: Message) -> None:
        """Stars taken: the code is issued, as for a transfer on the chain."""
        payment = message.successful_payment
        if payment is None or payment.currency != STARS_CURRENCY:
            return
        try:
            order = await self.__order_of(payment.invoice_payload)
        except AgentError:
            order = None
        if order is None:
            await self.__admin.notify(f"Магазин: оплата {payment.total_amount} {STARS} без заказа (<code>{escaped(payment.invoice_payload)}</code>) — "
                                      f"проверьте и верните: <code>{escaped(payment.telegram_payment_charge_id)}</code>")
            return
        await self.__paid(order, payment.telegram_payment_charge_id, 0, payment.total_amount, f"{payment.total_amount} {STARS}")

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
        due = self.__time(datetime.fromisoformat(order["due_at"]))
        text = (
            "<b>Оплата</b>\n"
            f"Тариф: {plan_name(plan)}\n"
            "Сеть: BNB Smart Chain (BEP-20)\n"
            "Монета: USDT\n"
            f"Сумма: <code>{token_amount(int(order['amount']), decimals)}</code>\n"
            f"Адрес: <code>{self.__settings.shop_wallet}</code>\n"
            f"До: {due}\n\n"
            "Комиссию сети добавьте сверху."
        )
        keyboard = Keyboard(inline_keyboard=[[
            Button(text="Как оплатить", callback_data=callback(Action.HELP, Topic.PAY)),
            Button(text="Отменить", callback_data=callback(Action.CANCEL, order["id"])),
        ]])
        # the address as a QR code too: a wallet's camera reads it; the amount is typed
        picture = Attachment(name=QR_NAME, content=base64.b64decode(qr_png(self.__settings.shop_wallet)))
        try:
            await self.__telegram.send_photo(chat, picture, text, keyboard)
        except TelegramError as e:
            log.warning("cannot send the payment's QR code: %s", e)
            await self.__send(chat, text, keyboard)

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
            until = self.__day(datetime.fromisoformat(expires)) if expires else "—"
            state = LINK_STATES.get(LinkState(link["state"]), "") if link.get("state") in tuple(LinkState) else ""
            await self.__send(
                chat,
                f"<b>Ссылка {number}</b>\nСтатус: {state}\nДо: {until}\nЗапросы: {link.get('queries', 0)}\n<code>{self.__url(str(link['token']))}</code>"
                + (f"\nAndroid: <code>{self.__host(str(link['token']))}</code>" if self.__host(str(link["token"])) else ""),
                Keyboard(inline_keyboard=[[
                    Button(text="Настроить", callback_data=callback(Action.SETUP, str(link["name"]))),
                    Button(text="Продлить", callback_data=callback(Action.EXTEND, str(link["name"]))),
                ]]),
            )

    async def __devices(self, chat: int, name: str) -> None:
        buttons = [Button(text=text, callback_data=callback(Action.DEVICE, name, device.value)) for device, text in DEVICE_BUTTONS.items()]
        rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
        await self.__send(chat, "<b>Устройство</b>", Keyboard(inline_keyboard=rows))

    async def __device(self, chat: int, user: int, name: str, kind: str) -> None:
        """The steps for one device, with the buyer's own link in them; for iPhone and Mac the profile first."""
        if kind not in tuple(Device):
            return
        device = Device(kind)
        try:
            link = next((link for link in await self.__own_links(user) if link.get("name") == name), None)
        except AgentError:
            await self.__send(chat, FAILED)
            return
        if link is None:
            return
        url = self.__url(str(link["token"]))
        if device in PROFILE_DEVICES:
            try:
                await self.__telegram.send_document(chat, Attachment(name=PROFILE_NAME, content=ios_profile(name, url)), "Профиль «Тут и там»")
            except TelegramError as e:
                log.warning("cannot send a profile: %s", e)
        await self.__steps(chat, device, setup_text(device, url, self.__host(str(link["token"]))))

    def __topics_keyboard(self) -> Keyboard:
        buttons = [Button(text=text, callback_data=callback(Action.HELP, topic)) for topic, text in TOPIC_BUTTONS.items()]
        rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
        return Keyboard(inline_keyboard=[*rows, [Button(text="Меню", callback_data=callback(Action.MENU))]])

    async def __help(self, chat: int, topic: str | None) -> None:
        if topic in tuple(Topic):
            await self.__send(chat, TOPICS[Topic(topic)], self.__topics_keyboard())
            return
        if topic in tuple(Device):
            await self.__steps(chat, Device(topic), setup_text(Device(topic), None), self.__topics_keyboard())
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

    async def __paid(self, order: dict[str, Any], tx: str, log_index: int, amount: int, shown: str) -> bool:
        """The order is paid (a transfer on the chain, or Stars): the agent issues or extends the code, the buyer
        and the admin are told. → False when the agent said no."""
        try:
            paid = await self.__agent.ask("shop-pay", packed({"order": order["id"], "tx": tx, "log_index": log_index,
                                                              "ip_limit": self.__settings.shop_ip_limit, "amount": amount}))
        except AgentError as e:
            log.warning("the order %s is paid but the agent says no: %s", order["id"], e.reason("?"))
            await self.__admin.notify(
                f"Магазин: заказ <code>{order['id']}</code> оплачен ({shown}), но код не выдан: {escaped(e.reason('ошибка'))}\n"
                f"Засчитать ещё раз: <code>/paid {order['id']} {escaped(tx)}</code>"
            )
            return False
        if paid.get("already"):
            return True
        expires = paid.get("expires")
        until = self.__day(datetime.fromisoformat(expires)) if expires else "—"
        title = "Продлено" if paid.get("extended") else "Оплачено"
        await self.__send(
            int(order["customer"]),
            f"<b>{title}</b>\nДо: {until}\nСсылка: <code>{self.__url(str(paid['token']))}</code>"
            + (f"\nAndroid: <code>{self.__host(str(paid['token']))}</code>" if self.__host(str(paid["token"])) else ""),
            Keyboard(inline_keyboard=[[
                Button(text="Настроить", callback_data=callback(Action.SETUP, str(paid["name"]))),
                Button(text="Вопросы", callback_data=callback(Action.HELP, Topic.QUESTIONS)),
            ]]),
        )
        await self.__admin.notify(
            f"Магазин: {'продление' if paid.get('extended') else 'продажа'} — {escaped(order['plan'])}, "
            f"{shown}, покупатель <code>{order['customer']}</code>, код «{escaped(paid['name'])}»"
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
            open_orders = [order for order in shown.get("orders", []) if order.get("state") in (OrderState.PENDING, OrderState.CANCELLED)
                           and order.get("method", PaymentMethod.USDT) == PaymentMethod.USDT]
            scanned = shown.get("scanned")
            if not open_orders:
                if scanned is None or scanned < last:
                    await self.__agent.ask("shop-scanned", packed({"block": last}))
                return
            first = min(int(order["start_block"]) for order in open_orders)
            if scanned is not None:
                first = max(first, int(scanned) + 1)
            by_amount = {int(order["amount"]): order for order in open_orders}
            # what has paid an order already: a look repeated after a failure must not count it again
            used = {(order.get("tx"), order.get("log_index")) for order in shown.get("orders", []) if order.get("tx")}
            settled = {int(order["amount"]) for order in shown.get("orders", []) if order.get("state") == OrderState.PAID}
            unit = 10 ** await self.__chain.decimals()
            while first <= last:
                upto = min(last, first + self.__settings.shop_scan_span - 1)
                for transfer in await self.__chain.transfers(first, upto):
                    if (transfer.tx, transfer.log_index) in used:
                        continue
                    young = [order for order in by_amount.values() if self.__young(order, transfer)]
                    order = by_amount.get(transfer.amount)
                    if order is not None and transfer.block < int(order["start_block"]):
                        continue
                    near: list[dict[str, Any]] = []
                    if order is None and transfer.amount not in settled:
                        near = [other for other in young if abs(int(other["amount"]) - transfer.amount) <= self.__settings.shop_tolerance * unit]
                        order = self.__only(near)
                    if order is None:
                        if young and transfer.amount >= WORTH_TELLING * unit:
                            await self.__unmatched(transfer, near)
                        continue
                    if not await self.__chain.confirmed(transfer):
                        key = f"{transfer.tx}:{transfer.log_index}"
                        since = self.__unconfirmed.setdefault(key, time.monotonic())
                        if time.monotonic() - since < UNCONFIRMED_WAIT:
                            # not seen there (yet): nothing counts, and this block is looked at again
                            log.warning("the transfer %s for order %s is not confirmed by the second node", transfer.tx, order["id"])
                            return
                        if key not in self.__told:
                            self.__told.add(key)
                            await self.__admin.notify(
                                f"Магазин: перевод для заказа <code>{order['id']}</code> не подтверждает второй узел уже 10 минут. "
                                f"Проверьте в обозревателе сети и засчитайте вручную: <code>/paid {order['id']} {transfer.tx}</code>"
                            )
                        continue
                    if await self.__paid(order, transfer.tx, transfer.log_index, int(order["amount"]), await self.__usdt(transfer.amount)):
                        del by_amount[int(order["amount"])]
                await self.__agent.ask("shop-scanned", packed({"block": upto}))
                first = upto + 1
        except ChainError as e:
            log.warning("the chain cannot be looked at: %s", e)
        except AgentError as e:
            log.warning("the agent cannot be asked about the orders: %s", e.reason("?"))

    @staticmethod
    def __young(order: dict[str, Any], transfer: Transfer) -> bool:
        """May this order be paid by an amount that is not exactly its own?"""
        return transfer.block >= int(order["start_block"]) and datetime.now(UTC) - datetime.fromisoformat(order["created_at"]) <= NEAR_WINDOW

    @staticmethod
    def __only(near: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The order an inexact transfer pays: the buyer's latest, one still waiting before a cancelled one.
        None when nobody fits, or more than one buyer does."""
        if len({order["customer"] for order in near}) != 1:
            return None
        return max(near, key=lambda order: (order.get("state") == OrderState.PENDING, datetime.fromisoformat(order["created_at"])))

    async def __unmatched(self, transfer: Transfer, near: list[dict[str, Any]]) -> None:
        """Money that pays no order by itself: the admin decides whose it is."""
        key = f"{transfer.tx}:{transfer.log_index}"
        if key in self.__told:
            return
        self.__told.add(key)
        shown = await self.__usdt(transfer.amount)
        if not near:
            await self.__admin.notify(f"Магазин: пришло {shown}, но заказа на эту сумму нет.\nТранзакция: <code>{transfer.tx}</code>\nЗасчитать: <code>/paid заказ {transfer.tx}</code>")
            return
        lines = [f"{await self.__usdt(int(order['amount']))}, покупатель <code>{order['customer']}</code>\n<code>/paid {order['id']} {transfer.tx}</code>" for order in near[:MAX_NEAR_SHOWN]]
        await self.__admin.notify(f"Магазин: пришло {shown}, подходят заказы разных покупателей. Засчитать:\n\n" + "\n\n".join(lines))

    async def __usdt(self, units: int) -> str:
        return f"{token_amount(units, await self.__chain.decimals())} USDT"

    async def credit(self, order_id: str, tx: str) -> str:
        """The admin's /paid: an order paid by a transfer the look did not match (a wrong amount, say),
        or a Stars payment whose code was not issued (tx: Telegram's charge id)."""
        if not tx.startswith(CHAIN_PREFIX):
            try:
                order = await self.__order_of(order_id)
            except AgentError as e:
                return escaped(e.reason("ошибка"))
            if order is None or order.get("method") != PaymentMethod.STARS:
                return "Нет такого заказа за звёзды (или он старше недели)."
            paid = await self.__paid(order, tx, 0, int(order["amount"]), f"{order['amount']} {STARS}")
            return "Готово." if paid else "Агент отказал — подробности выше."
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
        if order.get("method", PaymentMethod.USDT) != PaymentMethod.USDT:
            return "Этот заказ оплачивается звёздами."
        transfer = transfers[0]
        # the admin decides that it pays the order, whatever its amount: the order's own amount is what the agent checks
        paid = await self.__paid(order, transfer.tx, transfer.log_index, int(order["amount"]), await self.__usdt(transfer.amount))
        return "Готово." if paid else "Агент отказал — подробности выше."
