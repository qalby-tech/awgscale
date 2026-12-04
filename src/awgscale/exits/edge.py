"""The edges' name (EXITS_EDGE_HOST) as the panel shows it: where its A records point now. Asked of the resolver
at most once a while, and never for longer than a moment: the panel asks for the servers every few seconds."""
from __future__ import annotations

import asyncio
import logging
import socket
import time
from ipaddress import IPv4Address
from typing import Awaitable, Callable

from .models import EdgeName
from .settings import ExitsSettings

log = logging.getLogger("awgscale.exits")

LOOKUP_TIMEOUT = 2.0

Resolve = Callable[[str], Awaitable[list[IPv4Address]]]


async def resolve(host: str) -> list[IPv4Address]:
    """The name's A records. Raises OSError when it does not resolve."""
    found = await asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_DGRAM)
    return [IPv4Address(entry[4][0]) for entry in found]


class EdgeLookup:
    def __init__(self, settings: ExitsSettings, lookup: Resolve = resolve) -> None:
        self.__settings = settings
        self.__lookup = lookup
        self.__addresses: list[IPv4Address] | None = None
        self.__looked = 0.0                       # time.monotonic() of the last lookup; 0: none yet

    async def __resolved(self, host: str) -> list[IPv4Address] | None:
        if self.__looked and time.monotonic() - self.__looked < self.__settings.edge_lookup_seconds:
            return self.__addresses
        try:
            found = await asyncio.wait_for(self.__lookup(host), LOOKUP_TIMEOUT)
            self.__addresses = list(dict.fromkeys(found))            # in order, each once
        except (OSError, TimeoutError, ValueError) as e:
            log.info("the edges' name %s does not resolve: %s", host, type(e).__name__)
            self.__addresses = None
        self.__looked = time.monotonic()
        return self.__addresses

    async def name(self, port: int | None) -> EdgeName:
        """The name, where it points, and the users' port; no name set: nothing is looked up."""
        host = self.__settings.edge_host
        if not host:
            return EdgeName(port=port)
        return EdgeName(host=host, name=self.__settings.users_name, addresses=await self.__resolved(host), port=port)
