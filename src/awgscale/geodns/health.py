"""Whether each edge is up, as this responder sees it: its SSH port's banner, asked a few times a minute.
Down after a few failures in a row, up again after a few answers; an edge not asked yet counts as up."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from ipaddress import IPv4Address

from awgscale.control.models import DnsState, EdgeTarget

log = logging.getLogger("awgscale.geodns")

BANNER = b"SSH-"
BANNER_BYTES = 64
DOWN_AFTER = 3                  # failures in a row
UP_AFTER = 2                    # answers in a row

Probe = Callable[[EdgeTarget, float], Awaitable[bool]]


async def ssh_answers(edge: EdgeTarget, timeout: float) -> bool:
    """The SSH banner within `timeout`: the server is up (the users' UDP cannot be asked this way)."""
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(str(edge.address), edge.ssh_port)
            try:
                return (await reader.read(BANNER_BYTES)).startswith(BANNER)
            finally:
                writer.close()
    except (OSError, TimeoutError):
        return False


@dataclass(slots=True)
class Seen:
    up: bool = True
    failures: int = 0
    answers: int = 0


class EdgeHealth:
    def __init__(self, timeout: float, probe: Probe = ssh_answers) -> None:
        self.__timeout = timeout
        self.__probe = probe
        self.__seen: dict[IPv4Address, Seen] = {}
        self.__edges: list[EdgeTarget] = []

    def follow(self, state: DnsState | None) -> None:
        """The edges to ask: those of the latest state; what was seen of the ones that stay is kept."""
        self.__edges = list(state.edges) if state is not None else []
        kept = {edge.address for edge in self.__edges}
        self.__seen = {address: seen for address, seen in self.__seen.items() if address in kept}

    def up(self, state: DnsState) -> list[IPv4Address]:
        """The edges of `state` that are up; none up: every one (the asker's network is the likelier fault)."""
        addresses = [edge.address for edge in state.edges]
        alive = [address for address in addresses if self.__seen.get(address, Seen()).up]
        return alive or addresses

    async def check(self) -> None:
        """Every edge asked once, side by side."""
        edges = list(self.__edges)
        results = await asyncio.gather(*(self.__probe(edge, self.__timeout) for edge in edges))
        for edge, answered in zip(edges, results, strict=True):
            seen = self.__seen.setdefault(edge.address, Seen())
            if answered:
                seen.failures = 0
                seen.answers += 1
                if not seen.up and seen.answers >= UP_AFTER:
                    seen.up = True
                    log.info("edge %s is up again", edge.address)
            else:
                seen.answers = 0
                seen.failures += 1
                if seen.up and seen.failures >= DOWN_AFTER:
                    seen.up = False
                    log.warning("edge %s does not answer: not given out", edge.address)
