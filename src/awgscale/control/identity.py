"""Who is asking: the name in the client's certificate (checked by the TLS handshake against control's CA),
and, for a node, the address it asks from.

uvicorn verifies the certificate but does not hand it to the application, so the connection's protocol puts
its name into the request the way the ASGI TLS extension does (`scope["extensions"]["tls"]["client_cert_name"]`)."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from awgscale.core.links import MAX_EXIT_INDEX

PANEL_NAME = "panel"            # the certificate of the panel: it may list the nodes
SERVER_NAME = "control"         # control's own certificate: the name the nodes check
CA_NAME = "awgscale-control-ca"
COMMON_NAME_FIELD = "commonName"
SUBJECT_FIELD = "subject"       # of a certificate as Python's ssl module decodes it
EXTENSIONS_KEY = "extensions"   # of an ASGI scope
HTTP_SCOPE = "http"
TLS_EXTENSION = "tls"
CLIENT_NAME_KEY = "client_cert_name"

# A certificate's name as the ASGI TLS extension gives it (RFC 4514), the part this service reads:   CN=3
CLIENT_NAME_RE = re.compile(
    r"""
    ^CN=(?P<common_name>[^,]+)$
    """,
    re.VERBOSE,
)
# The name of a node's certificate: the number of its exit, no leading zero:   3   12
NODE_NAME_RE = re.compile(
    r"""
    ^(?P<index>[1-9][0-9]?)$
    """,
    re.VERBOSE,
)


class CallerKind(StrEnum):
    NODE = "node"
    PANEL = "panel"


@dataclass(frozen=True, slots=True)
class Caller:
    """Who a certificate names: a node by its number, or the panel."""

    kind: CallerKind
    index: int | None = None

    @classmethod
    def named(cls, common_name: str) -> Caller | None:
        """None for a name that is neither."""
        if common_name == PANEL_NAME:
            return cls(CallerKind.PANEL)
        found = NODE_NAME_RE.match(common_name)
        if found and 1 <= int(found["index"]) <= MAX_EXIT_INDEX:
            return cls(CallerKind.NODE, int(found["index"]))
        return None

    @classmethod
    def of_scope(cls, scope: Scope) -> Caller | None:
        """The caller the connection's certificate names; None without one."""
        tls = (scope.get(EXTENSIONS_KEY) or {}).get(TLS_EXTENSION) or {}
        found = CLIENT_NAME_RE.match(str(tls.get(CLIENT_NAME_KEY) or ""))
        return cls.named(found["common_name"]) if found else None


def common_name(peer_certificate: dict[str, Any] | None) -> str | None:
    """The commonName of a certificate as Python's ssl module decodes it: ((("commonName", "3"),),)."""
    for relative_name in (peer_certificate or {}).get(SUBJECT_FIELD, ()):
        for key, value in relative_name:
            if key == COMMON_NAME_FIELD:
                return str(value)
    return None


@dataclass(frozen=True, slots=True)
class WithClientName:
    """The application, given every request of one connection with the name of that connection's certificate."""

    app: ASGIApp
    client_name: str | None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == HTTP_SCOPE and self.client_name is not None:
            extensions = dict(scope.get(EXTENSIONS_KEY) or {})
            extensions[TLS_EXTENSION] = {CLIENT_NAME_KEY: self.client_name}
            scope = {**scope, EXTENSIONS_KEY: extensions}
        await self.app(scope, receive, send)


class ClientCertificateProtocol(H11Protocol):
    """uvicorn's HTTP/1.1 protocol that also tells the application whose certificate opened the connection."""

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        name = common_name(transport.get_extra_info("peercert"))
        self.app = WithClientName(self.app, f"CN={name}" if name else None)
