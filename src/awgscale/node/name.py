"""An edge's part of the users' one name: it answers the name by country (the geo DNS responder) and passes the
web of that name home. Started from the state the node runs, stopped when that state has no `dns`."""
from __future__ import annotations

import logging
import re
from ipaddress import IPv4Address

from awgscale.control.models import NodeState
from awgscale.core.ashell import AsyncRunner
from awgscale.geodns.answer import Responder
from awgscale.geodns.health import EdgeHealth
from awgscale.geodns.server import DnsServer
from awgscale.service.logs import SaidOnce

from .settings import NodeSettings
from .webpass import WebPass

log = logging.getLogger("awgscale.node")

ANYWHERE_PROBE = "1.0.0.0"      # any address abroad: the route to it says which address is the server's own

# The source of the route out in `ip -4 route get 1.0.0.0`:   1.0.0.0 via 203.0.113.1 dev eth0 src 203.0.113.40 uid 0
SOURCE_RE = re.compile(
    r"""
    \bsrc\s
    (?P<address>\d+\.\d+\.\d+\.\d+)     # 203.0.113.40
    """,
    re.VERBOSE,
)


class Name:
    def __init__(self, settings: NodeSettings, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__run = run
        self.__health = EdgeHealth(settings.dns_check_timeout_seconds)
        self.__responder = Responder(self.__health.up)
        self.__dns = DnsServer(self.__responder)
        self.__web = WebPass()
        self.__said = SaidOnce(log, "name")
        self.__state: NodeState | None = None       # the state followed last: a listener that could not start is retried

    @property
    def answering(self) -> bool:
        return self.__dns.bound is not None

    async def __own_address(self) -> IPv4Address | None:
        found = await self.__run([self.__settings.ip, "-4", "route", "get", ANYWHERE_PROBE])
        match = SOURCE_RE.search(found.out) if found.ok else None
        return IPv4Address(match["address"]) if match else None

    async def follow(self, state: NodeState | None) -> None:
        """The responder and the web pass as `state` asks: on with its `dns` (on the server's own address), off
        without. A port that cannot be taken is said, and tried again at the next state or check."""
        self.__state = state
        dns = state.dns if state is not None else None
        if dns is None or state is None or state.routing is None:
            if self.answering:
                log.info("the users' name is no longer answered here")
            self.__responder.update(None, [])
            self.__health.follow(None)
            await self.__dns.stop()
            await self.__web.stop()
            return
        self.__responder.update(dns, state.routing.home_networks)
        self.__health.follow(dns)
        own = await self.__own_address()
        if own is None:
            self.__said.say("WARN the server's own address is not known (no route out): the name is not answered here", "address")
            return
        self.__said.forget("address")
        try:
            await self.__dns.start(own, self.__settings.dns_port)
            await self.__web.start(own, dns.home, tuple(self.__settings.web_ports))
            self.__said.forget("bind")
        except OSError as e:
            self.__said.say(f"WARN the name is not answered here: a port on {own} cannot be taken: {e}", "bind")

    async def check(self) -> None:
        """The edges asked (a job of the scheduler); a listener that could not start is tried again."""
        await self.__health.check()
        state = self.__state
        if state is not None and state.dns is not None and not self.answering:
            await self.follow(state)

    async def stop(self) -> None:
        await self.__dns.stop()
        await self.__web.stop()
