"""Whether an exit's SSH port takes a new connection from the entry, on its public address: what proves that a
firewall on trial still lets the admin in from outside (a report getting through proves only the way out)."""
from __future__ import annotations

import asyncio
from ipaddress import IPv4Address
from typing import Protocol


class Reach(Protocol):
    """Anything that can say whether a TCP port answers. The service takes one in, so the tests can hand it a stand-in."""

    async def __call__(self, address: IPv4Address, port: int, timeout: float) -> bool: ...


async def tcp_reaches(address: IPv4Address, port: int, timeout: float) -> bool:
    """A TCP connection to address:port is made within `timeout`, and closed at once."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(str(address), port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True
