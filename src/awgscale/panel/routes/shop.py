"""The shop's public page, /shop/: what the service is, its setup per device and its plans, with
links into the shop bot. The same page is the bot's Telegram Mini App; inside Telegram its links
go back to the bot's chat. It shows nothing personal, so it needs no login and asks nothing of the
agent: Traefik opens just /shop/ and its pictures to the world, rate-limited."""
from __future__ import annotations

import html
import re
from decimal import Decimal
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from awgscale.core.plans import WrittenPlan, parse_plans

from ..deps import Settings

router = APIRouter()

PICTURES = Path(__file__).resolve().parents[2] / "bot" / "pictures"
PICTURE_RE = re.compile(
    r"""
    ^(?P<name>ios|mac|android|pc|router)\.png\Z     # android.png
    """,
    re.VERBOSE,
)
PLAN_NAMES = {30: "1 месяц", 90: "3 месяца", 180: "6 месяцев", 365: "12 месяцев"}
MONTH_DAYS = 30
# the page may be shown inside Telegram (its web client frames Mini Apps); its fonts and Telegram's script come from outside
SHOP_CSP = (
    "default-src 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; script-src 'unsafe-inline' https://telegram.org; connect-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
)
# a wallet's own script, put into the page by its browser, asks the chain's nodes from the page
TILL_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src https:; img-src data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
CACHE = {"Cache-Control": "public, max-age=300"}


def price_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def plan_card(plan: WrittenPlan, best: bool, base_month: Decimal) -> str:
    name = PLAN_NAMES.get(plan.days, f"{plan.days} дней")
    month = plan.price * MONTH_DAYS / plan.days
    saving = round((1 - month / base_month) * 100) if base_month else 0
    per = f"{price_text(month.quantize(Decimal('0.1')))} USDT в месяц" + (f" · −{saving}%" if saving > 0 else "")
    stars = f'<span class="per">или {plan.stars} ⭐</span>' if plan.stars else ""
    tag = '<span class="tag">Выгодно</span>' if best else ""
    return (
        f'<div class="plan{" best" if best else ""}"><div class="top"><span>{html.escape(name)}</span>{tag}</div>'
        f'<span class="price">{price_text(plan.price)} USDT</span>{stars}<span class="per">{html.escape(per)}</span>'
        f'<a class="ghost" data-buy href="https://t.me/__BOT__?start=buy">Купить</a></div>'
    )


@lru_cache(maxsize=4)
def rendered(page: bytes, bot: str, plans_text: str) -> bytes:
    plans = parse_plans(plans_text)
    base_month = max(plan.price * MONTH_DAYS / plan.days for plan in plans)
    middle = len(plans) // 2 if len(plans) > 2 else -1
    cards = "".join(plan_card(plan, index == middle, base_month) for index, plan in enumerate(plans))
    from_month = min(plan.price * MONTH_DAYS / plan.days for plan in plans)
    text = page.decode().replace("__PLANS__", cards).replace("__FROM__", price_text(from_month.quantize(Decimal("0.1"))))
    return text.replace("__BOT__", bot).encode()


def headers(secure: bool) -> dict[str, str]:
    sent = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": SHOP_CSP, "Referrer-Policy": "no-referrer", **CACHE}
    if secure:
        sent["Strict-Transport-Security"] = "max-age=15552000"
    return sent


@router.get("/shop")
@router.get("/shop/")
async def shop_page(settings: Settings) -> Response:
    if not settings.shop_bot:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    try:
        page = settings.shop_file.read_bytes()
    except OSError:
        raise HTTPException(HTTPStatus.NOT_FOUND) from None
    return Response(rendered(page, settings.shop_bot, settings.shop_plans), media_type="text/html; charset=utf-8", headers=headers(settings.secure))


@router.get("/shop/till")
async def till_page(settings: Settings) -> Response:
    """Where the admin's own wallet signs: publishing the till, collecting what the buyers paid. It holds no
    secret and gives no right: whoever signs, the money goes to the shop's wallet."""
    if not settings.shop_bot or not settings.shop_wallet:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    try:
        page = settings.till_file.read_text()
        code = settings.till_code_file.read_text().strip()
    except OSError:
        raise HTTPException(HTTPStatus.NOT_FOUND) from None
    text = page.replace("__WALLET__", settings.shop_wallet.lower()).replace("__TILL__", settings.shop_till.lower())
    sent = {**headers(settings.secure), "Content-Security-Policy": TILL_CSP, "Cache-Control": "no-store"}
    return Response(text.replace("__CODE__", code if not settings.shop_till else ""), media_type="text/html; charset=utf-8", headers=sent)


@router.get("/shop/pictures/{name}")
async def shop_picture(name: str, settings: Settings) -> Response:
    if not settings.shop_bot or not PICTURE_RE.match(name):
        raise HTTPException(HTTPStatus.NOT_FOUND)
    try:
        picture = (PICTURES / name).read_bytes()
    except OSError:
        raise HTTPException(HTTPStatus.NOT_FOUND) from None
    return Response(picture, media_type="image/png", headers=headers(settings.secure))
