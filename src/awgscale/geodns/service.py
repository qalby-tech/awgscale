"""The entry's responder: the name as control compiled it (its own door), the edges' health, the listener."""
from __future__ import annotations

import logging
from http import HTTPStatus

import httpx
from pydantic import ValidationError

from awgscale.control.models import DnsAnswer
from awgscale.service.logs import SaidOnce

from .answer import Responder
from .challenge import get_challenges
from .own import OwnZone
from .health import EdgeHealth
from .server import DnsServer
from .settings import GeodnsSettings

log = logging.getLogger("awgscale.geodns")

DNS_PATH = "/v1/dns"
BEARER = "Bearer "
CONTROL_TIMEOUT = 10.0


class EntryResponder:
    def __init__(self, settings: GeodnsSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.__settings = settings
        self.__transport = transport
        self.__health = EdgeHealth(settings.check_timeout_seconds)
        own = OwnZone(settings.own_zone, settings.bind, settings.own_nameserver, get_challenges()) if settings.own_zone else None
        self.__responder = Responder(self.__health.up, own)
        self.__server = DnsServer(self.__responder)
        self.__said = SaidOnce(log, "geodns")

    @property
    def responder(self) -> Responder:
        return self.__responder

    async def __asked(self) -> DnsAnswer | None:
        settings = self.__settings
        try:
            token = settings.control_token_file.read_text().strip()
            async with httpx.AsyncClient(base_url=settings.control_url, timeout=CONTROL_TIMEOUT, transport=self.__transport) as client:
                answer = await client.get(DNS_PATH, headers={"Authorization": BEARER + token})
        except (OSError, httpx.HTTPError) as e:
            self.__said.say(f"WARN control is not reached, the name stays as it was: {type(e).__name__}", "control")
            return None
        if answer.status_code != HTTPStatus.OK:
            self.__said.say(f"WARN control answered {answer.status_code}, the name stays as it was", "control")
            return None
        try:
            found = DnsAnswer.model_validate_json(answer.content)
        except ValidationError:
            self.__said.say("WARN control's answer does not fit its model, the name stays as it was", "control")
            return None
        self.__said.forget("control")
        return found

    async def refresh(self) -> None:
        """The name as control has it now; the listener opened at the first state, closed when there is none."""
        found = await self.__asked()
        if found is None:
            return
        if found.state is not None and found.state != self.__responder.state:
            log.info("the name: %s; home %s; edges %s", " ".join(found.state.zones), found.state.home, " ".join(str(edge.address) for edge in found.state.edges) or "none")
        self.__responder.update(found.state, found.home_networks)
        self.__health.follow(found.state)
        if found.state is None:
            await self.__server.stop()
            return
        try:
            await self.__server.start(self.__settings.bind, self.__settings.port)
            self.__said.forget("bind")
        except OSError as e:
            self.__said.say(f"WARN cannot listen on {self.__settings.bind}:{self.__settings.port}: {e}", "bind")

    async def check(self) -> None:
        await self.__health.check()

    async def stop(self) -> None:
        await self.__server.stop()
