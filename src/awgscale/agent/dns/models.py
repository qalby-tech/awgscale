"""The smart-DNS devices, and what the page is told about them."""
from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

MAX_IP_LIMIT = 100
MAX_EXTEND_DAYS = 3660
# who bought a code, as the shop knows them:   tg:123456789   order-2027-0001
CUSTOMER_RE = re.compile(
    r"""
    ^[A-Za-z0-9_.:@-]{1,64}\Z     # tg:123456789
    """,
    re.VERBOSE,
)


def _customer(value: str) -> str:
    if not CUSTOMER_RE.match(value):
        raise ValueError("покупатель: латиница, цифры и _.:@-, до 64 символов")
    return value


Customer = Annotated[str, AfterValidator(_customer)]
IpLimit = Annotated[int, Field(ge=1, le=MAX_IP_LIMIT)]


class DeviceSource(StrEnum):
    """Who made a code: the admin in the panel, or the shop through the API."""

    PANEL = "panel"
    API = "api"


class DeviceState(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"
    EXPIRED = "expired"


class Device(BaseModel):
    """A device as stored, under its code."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Name of the device")
    created: datetime = Field(description="When its code was made")
    closed: bool = Field(default=False, description="Closed by hand: the gate refuses it, the record and its counters stay")
    expires: AwareDatetime | None = Field(default=None, description="Until when the code works; none: for ever")
    customer: str | None = Field(default=None, description="Who bought it, as the shop knows them")
    ip_limit: int | None = Field(default=None, description="How many addresses may use it within the gate's admission window; none: any")
    source: DeviceSource = Field(default=DeviceSource.PANEL, description="Who made it")

    def state(self, now: datetime) -> DeviceState:
        if self.closed:
            return DeviceState.CLOSED
        if self.expires is not None and self.expires <= now:
            return DeviceState.EXPIRED
        return DeviceState.ACTIVE


class DeviceOptions(BaseModel):
    """What dns-add may be told besides the name (its optional payload)."""

    model_config = ConfigDict(extra="forbid")

    customer: Customer | None = Field(default=None, description="Who bought it")
    expires: AwareDatetime | None = Field(default=None, description="Until when it works; none: for ever")
    ip_limit: IpLimit | None = Field(default=None, description="How many addresses may use it at once; none: any")
    source: DeviceSource = Field(default=DeviceSource.PANEL, description="Who makes it")


class DeviceChanges(BaseModel):
    """What dns-update changes: only the keys that were sent. A null clears a field
    (expires: for ever, customer: nobody, ip_limit: any)."""

    model_config = ConfigDict(extra="forbid")

    closed: bool | None = Field(default=None, description="Close (true) or open again (false)")
    expires: AwareDatetime | None = Field(default=None, description="A new end; null: for ever")
    extend_days: Annotated[int, Field(ge=1, le=MAX_EXTEND_DAYS)] | None = Field(
        default=None, description="Days added to the end, counted from now when it is already over"
    )
    customer: Customer | None = Field(default=None, description="Who bought it; null: nobody")
    ip_limit: IpLimit | None = Field(default=None, description="How many addresses at once; null: any")
    only: DeviceSource | None = Field(default=None, description="Change it only if it was made by this source; otherwise it is not there")


class DeviceScope(BaseModel):
    """The optional payload of dns-remove and dns-usage: the shop sees only its own codes."""

    model_config = ConfigDict(extra="forbid")

    only: DeviceSource | None = Field(default=None, description="Only a code made by this source; otherwise it is not there")


class DeviceShown(BaseModel):
    """A device as the page lists it: what is stored, and what the DNS gate has seen of it."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Name of the device")
    token: str = Field(description="The code in its DNS address")
    created: int = Field(description="When the code was made, Unix seconds")
    last: Any = Field(description="When the device last asked, as the gate noted it")
    ip: Any = Field(description="The address it last asked from")
    queries: Any = Field(description="How many requests it has made")
    admitted: bool = Field(description="Its address is let through the proxy right now")
    state: DeviceState = Field(description="Works, closed by hand, or over")
    closed: bool = Field(description="Closed by hand")
    expires: datetime | None = Field(description="Until when it works; none: for ever")
    customer: str | None = Field(description="Who bought it")
    ip_limit: int | None = Field(description="How many addresses may use it at once; none: any")
    source: DeviceSource = Field(description="Who made it")
    ips: int = Field(description="Addresses it was used from within the gate's admission window")
    up: int = Field(description="Bytes sent to the proxied sites from its addresses (approximate: an address shared by two codes counts for the last one)")
    down: int = Field(description="Bytes received from the proxied sites at its addresses (approximate, as up)")


class DevicesShown(BaseModel):
    """The answer of dns-list."""

    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    devices: list[DeviceShown] = Field(description="The devices, by name")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class DeviceAdded(BaseModel):
    """The answer of dns-add."""

    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    name: str = Field(description="Name of the new device")
    token: str = Field(description="Its code")

    def wire(self) -> dict[str, Any]:
        return self.model_dump()


class DeviceChanged(BaseModel):
    """The answer of dns-update: the device as it is now."""

    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    name: str = Field(description="The device")
    state: DeviceState = Field(description="Works, closed by hand, or over")
    closed: bool = Field(description="Closed by hand")
    expires: datetime | None = Field(description="Until when it works; none: for ever")
    customer: str | None = Field(description="Who bought it")
    ip_limit: int | None = Field(description="How many addresses may use it at once; none: any")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class DeviceRemoved(BaseModel):
    """The answer of dns-remove."""

    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    name: str = Field(description="The device whose code is no more")

    def wire(self) -> dict[str, Any]:
        return self.model_dump()


class UsageDay(BaseModel):
    """One day (UTC) of a device's use, as the gate counted it."""

    day: date = Field(description="The day, UTC")
    queries: int = Field(default=0, ge=0, description="DNS requests")
    up: int = Field(default=0, ge=0, description="Bytes sent through the proxy (approximate)")
    down: int = Field(default=0, ge=0, description="Bytes received through the proxy (approximate)")


class DeviceUsage(BaseModel):
    """The answer of dns-usage."""

    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    name: str = Field(description="The device")
    days: list[UsageDay] = Field(description="Every day the gate keeps, oldest first; a day without use is left out")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
