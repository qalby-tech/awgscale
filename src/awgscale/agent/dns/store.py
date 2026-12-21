"""The devices' codes in the database; the table holds the moment of making as Unix seconds."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..store.documents import Kind
from ..store.store import Store
from .models import Device, DeviceSource


def unix(moment: datetime) -> int:
    return int(moment.timestamp())


def record_of(device: Device) -> dict[str, Any]:
    """The store's record: {name, created}, and a later field only where it is not the default."""
    record: dict[str, Any] = {"name": device.name, "created": unix(device.created)}
    if device.closed:
        record["closed"] = True
    if device.expires is not None:
        record["expires"] = device.expires
    if device.customer is not None:
        record["customer"] = device.customer
    if device.ip_limit is not None:
        record["ip_limit"] = device.ip_limit
    if device.source is not DeviceSource.PANEL:
        record["source"] = device.source.value
    return record


def device_of(record: dict[str, Any]) -> Device:
    return Device(
        name=record["name"],
        created=datetime.fromtimestamp(record["created"], UTC),
        closed=record.get("closed", False),
        expires=record.get("expires"),
        customer=record.get("customer"),
        ip_limit=record.get("ip_limit"),
        source=DeviceSource(record.get("source", DeviceSource.PANEL.value)),
    )


class StoredDevices:
    def __init__(self, store: Store) -> None:
        self.__store = store

    async def read(self) -> dict[str, Device]:
        held = await self.__store.get(Kind.DNS)
        if not isinstance(held, dict):
            return {}
        return {token: device_of(record) for token, record in held.items()}

    async def save(self, devices: dict[str, Device]) -> None:
        await self.__store.put(Kind.DNS, {token: record_of(device) for token, device in devices.items()})
