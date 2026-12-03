"""Control, as the node asks it: over the exit's own link, with mutual TLS — the node shows its certificate
(CN = the exit's number) and believes only a server whose certificate control's CA signed for the name `control`."""
from __future__ import annotations

import ssl
from http import HTTPStatus
from typing import Callable

import httpx
from pydantic import ValidationError

from awgscale.control.models import Accepted, NodeReport, NodeState

from .errors import ControlAway
from .settings import NodeSettings

STATE_PATH = "/v1/state"
REPORT_PATH = "/v1/report"
SINCE_PARAMETER = "since"
SNI_EXTENSION = "sni_hostname"
CONNECT_SECONDS = 10.0
REPORT_SECONDS = 15.0
ERROR_LENGTH = 200

TransportMaker = Callable[[ssl.SSLContext], httpx.AsyncBaseTransport]


def tls_transport(context: ssl.SSLContext) -> httpx.AsyncBaseTransport:
    return httpx.AsyncHTTPTransport(verify=context)


class ControlClient:
    def __init__(self, settings: NodeSettings, transport: TransportMaker = tls_transport) -> None:
        self.__settings = settings
        self.__transport = transport
        self.__poller: httpx.AsyncClient | None = None
        self.__made: ssl.SSLContext | None = None
        self.__stamp: tuple[int, ...] = ()           # the files' st_mtime_ns when __made was made

    def __context(self) -> ssl.SSLContext:
        """Read anew when one of its files changed: a renewed certificate is taken without a restart. Made once
        otherwise: a context made for every report leaves the heap of an older glibc ever more fragmented."""
        settings = self.__settings
        files = (settings.ca_cert, settings.cert, settings.key)
        try:
            stamp = tuple(path.stat().st_mtime_ns for path in files)
            if self.__made is not None and self.__stamp == stamp:
                return self.__made
            context = ssl.create_default_context(cafile=str(settings.ca_cert))
            context.load_cert_chain(str(settings.cert), str(settings.key))
        except (OSError, ssl.SSLError) as e:
            raise ControlAway(f"the certificates cannot be read: {e}") from None
        self.__made = context
        self.__stamp = stamp
        return context

    def __client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.__transport(self.__context()), base_url=self.__settings.control_url, timeout=timeout)

    @property
    def __extensions(self) -> dict[str, str]:
        return {SNI_EXTENSION: self.__settings.server_name}       # the name checked in control's certificate

    async def forget(self) -> None:
        """The long poll's connection closed: the next one is opened anew (after a failure, or for the tests)."""
        if self.__poller is not None:
            await self.__poller.aclose()
            self.__poller = None

    async def state(self, since: str | None) -> NodeState | None:
        """The node's state as soon as its version is not `since`; None when it did not change within control's wait.
        Raises ControlAway."""
        if self.__poller is None:
            self.__poller = self.__client(httpx.Timeout(self.__settings.poll_timeout_seconds, connect=CONNECT_SECONDS))
        parameters = {SINCE_PARAMETER: since} if since else {}
        try:
            answer = await self.__poller.get(STATE_PATH, params=parameters, extensions=self.__extensions)
        except (httpx.HTTPError, ssl.SSLError, OSError) as e:
            await self.forget()
            raise ControlAway(f"{type(e).__name__}: {str(e)[:ERROR_LENGTH]}") from None
        if answer.status_code == HTTPStatus.NOT_MODIFIED:
            return None
        if answer.status_code != HTTPStatus.OK:
            raise ControlAway(f"control answered {answer.status_code}: {answer.text[:ERROR_LENGTH]}")
        try:
            return NodeState.model_validate_json(answer.content)
        except ValidationError as e:
            raise ControlAway(f"control's state does not fit its model: {e.error_count()} errors") from None

    async def report(self, report: NodeReport) -> Accepted:
        """Sent on a connection of its own, opened now. → control's answer: with a firewall on trial, whether control
        reached the exit's SSH from outside (getting through proves only the way out). Raises ControlAway."""
        try:
            async with self.__client(httpx.Timeout(REPORT_SECONDS, connect=CONNECT_SECONDS)) as client:
                answer = await client.post(REPORT_PATH, content=report.model_dump_json(), headers={"content-type": "application/json"}, extensions=self.__extensions)
        except (httpx.HTTPError, ssl.SSLError, OSError) as e:
            raise ControlAway(f"{type(e).__name__}: {str(e)[:ERROR_LENGTH]}") from None
        if answer.status_code != HTTPStatus.OK:
            raise ControlAway(f"control answered {answer.status_code}: {answer.text[:ERROR_LENGTH]}")
        try:
            return Accepted.model_validate_json(answer.content)
        except ValidationError as e:
            raise ControlAway(f"control's answer to the report does not fit its model: {e.error_count()} errors") from None
