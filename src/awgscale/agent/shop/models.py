"""An order of the shop, what the bot sends to make and pay one, and the answers."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ..dns.models import MAX_IP_LIMIT

MAX_DAYS = 3660
MAX_DUE_MINUTES = 24 * 60
# what paid an order: a transaction's hash on the chain (0x5c50…2060), or Telegram's charge id of a Stars payment
TX_PATTERN = r"^(?:0x[0-9a-f]{64}|[A-Za-z0-9_.:-]{1,128})$"
CHAIN_TX_PATTERN = r"^0x[0-9a-f]{64}$"
PLAN_PATTERN = r"^[a-z0-9]{1,8}$"
ORDER_ID_PATTERN = r"^[a-z0-9]{8}$"
CODE_NAME_PATTERN = r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,31}$"
Units = Annotated[int, Field(ge=1, lt=10**40)]


class PaymentMethod(StrEnum):
    USDT = "usdt"          # a transfer on BNB Smart Chain of the order's exact amount
    STARS = "stars"        # Telegram Stars, paid inside Telegram


class OrderState(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


class Order(BaseModel):
    """An order as it is stored."""

    id: str = Field(description="The order's id, eight lower-case letters and digits")
    customer: int = Field(description="The buyer's Telegram id")
    plan: str = Field(description="The plan bought")
    days: int = Field(description="Days the code works for (a new one) or is extended by")
    amount: int = Field(description="The exact amount that pays it, in the token's smallest units")
    code: str | None = Field(default=None, description="The code it extends; none: a new code")
    created_at: AwareDatetime = Field(description="When it was made")
    due_at: AwareDatetime = Field(description="Until when the bot shows it as waiting for payment")
    start_block: int = Field(description="The chain's block when it was made: earlier transfers do not pay it")
    state: OrderState = Field(description="Waiting, paid or cancelled")
    paid_at: AwareDatetime | None = Field(default=None, description="When it was paid")
    tx: str | None = Field(default=None, description="The transfer that paid it")
    log_index: int | None = Field(default=None, description="The transfer's place in its transaction")
    issued: str | None = Field(default=None, description="The code issued or extended for it")
    method: PaymentMethod = Field(default=PaymentMethod.USDT, description="How it is paid")

    @classmethod
    def of(cls, record: dict[str, Any]) -> Order:
        amount = record["amount"]
        return cls.model_validate({**record, "amount": int(amount) if isinstance(amount, Decimal) else amount})

    def record(self) -> dict[str, Any]:
        record = self.model_dump()
        record["amount"] = Decimal(self.amount)
        record["state"] = self.state.value
        record["method"] = self.method.value
        return record

    def wire(self) -> dict[str, Any]:
        shown = self.model_dump(mode="json")
        shown["amount"] = str(self.amount)          # past what a JSON number holds exactly
        return shown


class OrderRequest(BaseModel):
    """What shop-order is told (its payload)."""

    model_config = ConfigDict(extra="forbid")

    customer: int = Field(ge=1, description="The buyer's Telegram id")
    plan: Annotated[str, Field(pattern=PLAN_PATTERN)] = Field(description="The plan bought")
    days: int = Field(ge=1, le=MAX_DAYS, description="Days it gives")
    price: Units = Field(description="The plan's price in the token's smallest units; a small unique part is added to it")
    step: Units = Field(description="The unit of that unique part (10**14 for 0.0001 of an 18-decimal token)")
    start_block: int = Field(ge=0, description="The chain's latest block now")
    due_minutes: int = Field(ge=1, le=MAX_DUE_MINUTES, description="For how long the order waits")
    code: Annotated[str, Field(pattern=CODE_NAME_PATTERN)] | None = Field(default=None, description="The buyer's code to extend; none: a new one")
    method: PaymentMethod = Field(default=PaymentMethod.USDT, description="How it is paid; Stars: the price exactly, no unique part")


class PaymentRequest(BaseModel):
    """What shop-pay is told: the transfer that pays an order, and the terms of the code."""

    model_config = ConfigDict(extra="forbid")

    order: Annotated[str, Field(pattern=ORDER_ID_PATTERN)] = Field(description="The order paid")
    tx: Annotated[str, Field(pattern=TX_PATTERN)] = Field(description="The transfer's transaction")
    log_index: int = Field(ge=0, description="The transfer's place in it")
    ip_limit: int = Field(ge=1, le=MAX_IP_LIMIT, description="How many addresses a new code may be used from at once")
    amount: Units | None = Field(default=None, description="What was paid (Stars: the total Telegram reports); must be the order's amount when sent")


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: Annotated[str, Field(pattern=ORDER_ID_PATTERN)] = Field(description="The order to cancel")
    customer: int = Field(ge=1, description="Only the buyer's own order")


class ScannedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block: int = Field(ge=0, description="The last block whose transfers were looked at")


class OrderMade(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    order: dict[str, Any] = Field(description="The new order")

    def wire(self) -> dict[str, Any]:
        return self.model_dump()


class OrdersShown(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    orders: list[dict[str, Any]] = Field(description="The orders of the reserve window, oldest first")
    scanned: int | None = Field(description="The last block whose transfers were looked at; none: never")

    def wire(self) -> dict[str, Any]:
        return self.model_dump()


class Paid(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    order: dict[str, Any] = Field(description="The order as it is now")
    name: str = Field(description="The code issued or extended")
    token: str = Field(description="Its personal code")
    expires: datetime | None = Field(description="Until when it works now")
    extended: bool = Field(description="An existing code extended (not a new one)")
    already: bool = Field(default=False, description="This transfer had paid it already: nothing changed")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class Done(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")

    def wire(self) -> dict[str, Any]:
        return self.model_dump()
