"""The commands about the smart-DNS devices: dns-list, dns-add, dns-update, dns-usage, dns-remove."""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from awgscale.core.clock import utc_now

from ..commands import DnsAdd, DnsList, DnsRemove, DnsUpdate, DnsUsage
from ..errors import Refused
from ..files import write_file
from ..locks import file_lock
from ..payloads import decode
from ..ports import DevicesStore
from .models import (
    Device,
    DeviceAdded,
    DeviceChanged,
    DeviceChanges,
    DeviceOptions,
    DeviceRemoved,
    DeviceScope,
    DeviceShown,
    DeviceSource,
    DevicesShown,
    DeviceState,
    DeviceUsage,
    UsageDay,
)
from .store import unix

TOKEN_BYTES = 18
LOCK_SUFFIX = ".lock"
NO_SUCH_DEVICE = "нет такого устройства"

def opened[PayloadT: BaseModel](payload: str | None, model: type[PayloadT]) -> PayloadT:
    """A command's optional payload as its model; none sent: the model's defaults."""
    try:
        return model.model_validate(decode(payload) if payload else {})
    except ValidationError as error:
        raise Refused("некорректные данные: " + "; ".join(str(problem["msg"]) for problem in error.errors())) from None


def gate_state(path: Path) -> Mapping[str, Any]:
    """What the DNS gate keeps about the devices it has seen; nothing when its file is not there or cannot be read."""
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def gate_record(device: Device) -> dict[str, Any]:
    """What the gate needs of a code. A closed one stays in the file, marked, so the gate keeps its counters;
    a field at its default is left out, so a code without the later fields is written as it always was."""
    record: dict[str, Any] = {"name": device.name, "created": unix(device.created)}
    if device.closed:
        record["closed"] = True
    if device.expires is not None:
        record["expires"] = device.expires.isoformat()
    if device.ip_limit is not None:
        record["ip_limit"] = device.ip_limit
    return record


def tokens_file_text(devices: Mapping[str, Device]) -> str:
    """The file the DNS gate reads: the codes, and nothing else."""
    tokens = {token: gate_record(device) for token, device in devices.items()}
    return json.dumps({"tokens": tokens}, indent=1)


def counted(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def usage_days(noted: Mapping[str, Any]) -> list[UsageDay]:
    days = noted.get("days")
    if not isinstance(days, dict):
        return []
    kept: list[UsageDay] = []
    for day, counts in days.items():
        if not isinstance(counts, dict):
            continue
        try:
            kept.append(UsageDay(day=day, queries=counted(counts.get("queries")), up=counted(counts.get("up")), down=counted(counts.get("down"))))
        except ValidationError:
            continue
    return sorted(kept, key=lambda usage: usage.day)


def extended(expires: datetime | None, days: int, now: datetime) -> datetime:
    """The end moved on by days; an end already over (or none) counts from now."""
    start = expires if expires is not None and expires > now else now
    return start + timedelta(days=days)


def token_of(devices: Mapping[str, Device], name: str, only: DeviceSource | None) -> str:
    """The code of the device by this name; one of another source than `only` is not there."""
    for token, device in devices.items():
        if device.name == name and (only is None or device.source is only):
            return token
    raise Refused(NO_SUCH_DEVICE)


class DnsDevicesService:
    def __init__(self, devices: DevicesStore, tokens_file: Path, state_file: Path) -> None:
        self.__devices = devices
        self.__tokens_file = tokens_file
        self.__state_file = state_file
        # does this piece of work (this task) hold the lock already?
        self.__held: ContextVar[bool] = ContextVar("dns_devices_held", default=False)

    def __compile(self, devices: Mapping[str, Device]) -> None:
        self.__tokens_file.parent.mkdir(parents=True, exist_ok=True)
        write_file(self.__tokens_file, tokens_file_text(devices))

    async def __save(self, devices: dict[str, Device]) -> None:
        """Stored in the database; the file is compiled from it for the DNS gate, which reads nothing else."""
        await self.__devices.save(devices)
        await asyncio.to_thread(self.__compile, devices)

    @asynccontextmanager
    async def alone(self) -> AsyncIterator[None]:
        """One change of the codes at a time: they are read and stored whole. A caller that stores them inside
        a longer transaction takes this first and leaves it after the commit; asked for inside itself, it joins."""
        if self.__held.get():
            yield
            return
        async with file_lock(self.__lock()):
            mark = self.__held.set(True)
            try:
                yield
            finally:
                self.__held.reset(mark)

    def __lock(self) -> Path:
        return self.__tokens_file.with_name(self.__tokens_file.name + LOCK_SUFFIX)

    async def show(self, _request: DnsList) -> DevicesShown:
        state = await asyncio.to_thread(gate_state, self.__state_file)
        seen = state.get("seen", {})
        allowed = state.get("allowed", {})
        now = time.time()
        moment = utc_now()
        shown: list[DeviceShown] = []
        for token, device in (await self.__devices.read()).items():
            noted = seen.get(device.name, {})
            address = noted.get("ip")
            ips = noted.get("ips")
            shown.append(
                DeviceShown(
                    name=device.name,
                    token=token,
                    created=unix(device.created),
                    last=noted.get("last"),
                    ip=address,
                    queries=noted.get("queries", 0),
                    admitted=bool(address) and allowed.get(address, 0) > now and device.state(moment) is DeviceState.ACTIVE,
                    state=device.state(moment),
                    closed=device.closed,
                    expires=device.expires,
                    customer=device.customer,
                    ip_limit=device.ip_limit,
                    source=device.source,
                    ips=len(ips) if isinstance(ips, dict) else 0,
                    up=counted(noted.get("up")),
                    down=counted(noted.get("down")),
                )
            )
        return DevicesShown(devices=sorted(shown, key=lambda device: device.name or ""))

    async def add(self, request: DnsAdd) -> DeviceAdded:
        options = opened(request.payload, DeviceOptions)
        async with self.alone():      # read, change, save: one at a time, or two devices added at once lose one
            devices = await self.__devices.read()
            if any(device.name == request.name for device in devices.values()):
                raise Refused("устройство с таким именем уже есть")
            token = secrets.token_urlsafe(TOKEN_BYTES)
            devices[token] = Device(
                name=request.name,
                created=datetime.fromtimestamp(int(time.time()), UTC),
                expires=options.expires,
                customer=options.customer,
                ip_limit=options.ip_limit,
                source=options.source,
            )
            await self.__save(devices)
        return DeviceAdded(name=request.name, token=token)

    async def update(self, request: DnsUpdate) -> DeviceChanged:
        changes = opened(request.payload, DeviceChanges)
        sent = changes.model_fields_set - {"only"}
        if not sent:
            raise Refused("нечего менять")
        if {"expires", "extend_days"} <= sent:
            raise Refused("либо новый срок, либо продление")
        async with self.alone():
            devices = await self.__devices.read()
            token = token_of(devices, request.name, changes.only)
            device = devices[token]
            now = utc_now()
            fields: dict[str, Any] = {key: getattr(changes, key) for key in sent & {"closed", "expires", "customer", "ip_limit"}}
            if fields.get("closed") is None:
                fields.pop("closed", None)
            if changes.extend_days is not None:
                fields["expires"] = extended(device.expires, changes.extend_days, now)
            device = device.model_copy(update=fields)
            devices[token] = device
            await self.__save(devices)
        return DeviceChanged(
            name=device.name,
            state=device.state(now),
            closed=device.closed,
            expires=device.expires,
            customer=device.customer,
            ip_limit=device.ip_limit,
        )

    async def usage(self, request: DnsUsage) -> DeviceUsage:
        scope = opened(request.payload, DeviceScope)
        token_of(await self.__devices.read(), request.name, scope.only)
        state = await asyncio.to_thread(gate_state, self.__state_file)
        noted = state.get("seen", {}).get(request.name, {})
        return DeviceUsage(name=request.name, days=usage_days(noted if isinstance(noted, dict) else {}))

    async def remove(self, request: DnsRemove) -> DeviceRemoved:
        scope = opened(request.payload, DeviceScope)
        async with self.alone():
            devices = await self.__devices.read()
            token = token_of(devices, request.name, scope.only)
            del devices[token]
            await self.__save(devices)
        return DeviceRemoved(name=request.name)
