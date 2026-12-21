"""Everything the bot is told from outside (.env, or the container's environment)."""
from __future__ import annotations

import re

from datetime import timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

STATS_FILE_NAME = "stats.json"
# USDT on BNB Smart Chain (BEP-20); its symbol and decimals are read from the contract itself
USDT_BSC = "0x55d398326f99059fF775485246999027B3197955"
# a plan as the setting writes it:   3m:90:8:650   — its id, the days it gives, its price in the token, in Stars (may be left out)
PLAN_RE = re.compile(
    r"""
    ^(?P<id>[a-z0-9]{1,8}):      # 3m
    (?P<days>[1-9][0-9]{0,3}):   # 90
    (?P<price>[0-9]+(?:\.[0-9]{1,2})?)   # 8
    (?::(?P<stars>[1-9][0-9]{0,5}))?\Z   # :650
    """,
    re.VERBOSE,
)
# an address on the chain:   0x1111111111111111111111111111111111111111
CHAIN_ADDRESS_RE = re.compile(
    r"""
    ^0x[0-9a-fA-F]{40}\Z
    """,
    re.VERBOSE,
)


class Plan(BaseModel):
    id: str = Field(description="The plan's id, as the buttons carry it")
    days: int = Field(ge=1, description="Days a purchase gives")
    price: Decimal = Field(gt=0, description="Its price in the token (USDT)")
    stars: int | None = Field(default=None, ge=1, description="Its price in Telegram Stars; none: not sold for Stars")


class BotSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BOT_", env_file=".env", extra="ignore", populate_by_name=True)

    token_file: Path = Field(default=Path("/run/secrets/bot-token"), description="File with the bot's Telegram token")
    admin_id: int = Field(repr=False, description="Telegram id of the admin: the only one the bot answers (required)")
    domain: str = Field(default="", description="The name of the entry server: where the invitation pages live")
    data_dir: Path = Field(default=Path("/data"), description="Where the day's counters are kept between restarts")
    api_url: str = Field(default="https://api.telegram.org", description="The Telegram Bot API")
    agent_socket: Path = Field(default=Path("/run/vpn-panel/agent.sock"), validation_alias="PANEL_AGENT_SOCKET", description="The agent's unix socket")
    report_hour: int = Field(default=9, ge=0, le=23, validation_alias="REPORT_HOUR", description="The hour of the daily summary, local time")
    report_utc_offset: int = Field(default=3, ge=-12, le=14, validation_alias="REPORT_UTC_OFFSET", description="Local time as hours from UTC (3 is Moscow)")
    watch_seconds: float = Field(default=30, gt=0, description="Seconds between two looks at the cascade for the alerts")
    sample_seconds: float = Field(default=60, gt=0, description="Seconds between two samples of the counters")
    poll_seconds: int = Field(default=10, ge=0, description="For how long Telegram may hold a request for updates open")
    retry_seconds: float = Field(default=3, gt=0, description="Seconds to wait before asking Telegram again after a failure")
    # the shop: everyone but the admin who writes to the bot may buy a smart-DNS code; off while no wallet is set
    dot_zone: str = Field(default="", description="The zone of the codes' host names for Android's Private DNS (<label>.<zone>); empty: none, Android uses an app")
    shop_wallet: str = Field(default="", description="The address on BNB Smart Chain that buyers pay to; empty: no shop")
    shop_token: str = Field(default=USDT_BSC, description="The token buyers pay in (a BEP-20 contract)")
    shop_rpc_url: str = Field(default="https://bsc-rpc.publicnode.com", description="A BNB Smart Chain JSON-RPC node that answers eth_getLogs")
    shop_plans: Annotated[tuple[Plan, ...], NoDecode] = Field(
        default=(
            Plan(id="1m", days=30, price=Decimal(3), stars=250),
            Plan(id="3m", days=90, price=Decimal(8), stars=650),
            Plan(id="12m", days=365, price=Decimal(25), stars=2000),
        ),
        description="The plans, comma separated: id:days:price[:stars] (1m:30:3:250,3m:90:8:650,12m:365:25:2000)",
    )
    shop_verify_rpc_url: str = Field(default="https://bsc-dataseed.bnbchain.org", description="A second node, of another operator, that must confirm a transfer before it counts")
    shop_confirmations: int = Field(default=15, ge=1, le=200, description="Blocks after a transfer before it counts")
    shop_scan_seconds: float = Field(default=20, gt=0, description="Seconds between two looks at the chain for payments")
    shop_scan_span: int = Field(default=2000, ge=10, le=10000, description="Blocks asked for in one eth_getLogs")
    shop_order_minutes: int = Field(default=30, ge=5, le=1440, description="For how long an order waits for its payment")
    shop_ip_limit: int = Field(default=3, ge=1, le=100, description="Addresses a bought code may be used from at once (a phone moves between Wi-Fi and LTE)")
    shop_updates_per_minute: int = Field(default=20, ge=1, description="What one buyer may send in a minute; more is left unanswered")

    @field_validator("shop_wallet", "shop_token")
    @classmethod
    def chain_address(cls, value: str) -> str:
        if value and not CHAIN_ADDRESS_RE.match(value):
            raise ValueError("not an address on the chain (0x and 40 hex digits)")
        return value

    @field_validator("shop_plans", mode="before")
    @classmethod
    def plans(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        plans: list[Plan] = []
        for written in value.split(","):
            match = PLAN_RE.match(written.strip())
            if match is None:
                raise ValueError(f"a plan is id:days:price, not {written.strip()!r}")
            stars = int(match["stars"]) if match["stars"] else None
            plans.append(Plan(id=match["id"], days=int(match["days"]), price=Decimal(match["price"]), stars=stars))
        return tuple(plans)

    @property
    def shop_open(self) -> bool:
        return bool(self.shop_wallet)

    @property
    def stats_file(self) -> Path:
        return self.data_dir / STATS_FILE_NAME

    @property
    def local_zone(self) -> timezone:
        return timezone(timedelta(hours=self.report_utc_offset))

    def token(self) -> SecretStr:
        """The token as the file holds it now; never logged or shown in repr."""
        return SecretStr(self.token_file.read_text().strip())


@lru_cache
def get_settings() -> BotSettings:
    """The settings of this process: read once, the same object for everybody."""
    return BotSettings()  # type: ignore[call-arg]
