"""DNS-over-TLS (RFC 7858) for clients that take a server's name, Android's Private DNS above all:
<label>.<zone> on port 853. Traefik passes the connection undecrypted, with a PROXY v2 header naming
the client; the gate ends TLS itself with the zone's wildcard certificate (obtained and renewed by
Traefik, read from its store), because the label it was asked for is the personal code. Every query
is admitted on its own, so a code closed or ended stops counting at once, even on a connection
opened before."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import ssl
import struct
from datetime import UTC, datetime

from awgscale.core.files import PRIVATE_FILE_MODE

from .admission import Admission, Admit
from .service import Gate
from .settings import DnsgateSettings
from .tls import read_proxy_header
from .wire import MAX_MESSAGE_BYTES

log = logging.getLogger("awgscale.dnsgate")

PROXY_HEADER_TIMEOUT = 5.0
HANDSHAKE_TIMEOUT = 10.0
IDLE_TIMEOUT = 60.0                      # RFC 7766: an idle connection is closed by the server
LENGTH_BYTES = 2
READ_CHUNK_BYTES = 65536
EXPIRY_WARNING_DAYS = 14


class Certificate:
    """The wildcard of the codes' zone, as Traefik keeps it: written out for the TLS context and read again when Traefik renews it."""

    def __init__(self, settings: DnsgateSettings) -> None:
        self.__settings = settings
        self.__context: ssl.SSLContext | None = None
        self.__names: dict[int, str] = {}         # the TLS connection → the server name it asked for

    @property
    def context(self) -> ssl.SSLContext | None:
        return self.__context

    def server_name(self, ssl_object: object) -> str | None:
        return self.__names.pop(id(ssl_object), None)

    def __remember(self, ssl_object: ssl.SSLObject, server_name: str | None, _context: ssl.SSLContext) -> None:
        if server_name:
            self.__names[id(ssl_object)] = server_name

    def load(self) -> None:
        """Reads Traefik's store again. A store that cannot be read, or has no such certificate yet, leaves things as they were."""
        wildcard = "*." + self.__settings.dot_zone
        try:
            store = json.loads(self.__settings.acme_file.read_text())
            certificates = store.get(self.__settings.acme_resolver, {}).get("Certificates") or []
            found = next((entry for entry in certificates if entry.get("domain", {}).get("main") == wildcard), None)
            if found is None:
                log.warning("DNS-over-TLS: no certificate for %s in Traefik's store yet", wildcard)
                return
            for path, value in ((self.__settings.dot_cert_file, found["certificate"]), (self.__settings.dot_key_file, found["key"])):
                descriptor = os.open(path.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(base64.b64decode(value))
                os.replace(path.with_suffix(".tmp"), path)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(self.__settings.dot_cert_file, self.__settings.dot_key_file)
            context.sni_callback = self.__remember
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ssl.SSLError) as e:
            log.warning("DNS-over-TLS: the certificate cannot be read: %s", repr(e)[:200])
            return
        self.__context = context
        log.info("DNS-over-TLS: certificate for %s loaded", wildcard)
        self.__warn_if_ending()

    def __warn_if_ending(self) -> None:
        try:
            ending = ssl._ssl._test_decode_cert(str(self.__settings.dot_cert_file))["notAfter"]  # type: ignore[attr-defined]
        except (OSError, KeyError, ValueError, AttributeError):
            return
        left = datetime.fromtimestamp(ssl.cert_time_to_seconds(ending), UTC) - datetime.now(UTC)
        if left.days < EXPIRY_WARNING_DAYS:
            log.error("DNS-over-TLS: the certificate ends in %d days (Traefik renews it; is the Cloudflare token still good?)", left.days)


class TlsChannel:
    """TLS over a connection that has already been read from (the PROXY header): the bytes after the header are
    in the reader's buffer, and they are fed, with everything that follows, through memory to the TLS object.
    asyncio's own start_tls would lose them, and Traefik sends the header and the ClientHello in one piece."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, context: ssl.SSLContext) -> None:
        self.__reader = reader
        self.__writer = writer
        self.__incoming = ssl.MemoryBIO()
        self.__outgoing = ssl.MemoryBIO()
        self.__tls = context.wrap_bio(self.__incoming, self.__outgoing, server_side=True)

    @property
    def tls(self) -> ssl.SSLObject:
        return self.__tls

    async def __flush(self) -> None:
        data = self.__outgoing.read()
        if data:
            self.__writer.write(data)
            await self.__writer.drain()

    async def __fill(self, timeout: float) -> None:
        data = await asyncio.wait_for(self.__reader.read(READ_CHUNK_BYTES), timeout)
        if not data:
            raise asyncio.IncompleteReadError(b"", None)
        self.__incoming.write(data)

    async def handshake(self) -> None:
        while True:
            try:
                self.__tls.do_handshake()
                await self.__flush()
                return
            except ssl.SSLWantReadError:
                await self.__flush()
                await self.__fill(HANDSHAKE_TIMEOUT)

    async def read_exactly(self, size: int, timeout: float) -> bytes:
        data = b""
        while len(data) < size:
            try:
                data += self.__tls.read(size - len(data))
            except ssl.SSLWantReadError:
                await self.__flush()
                await self.__fill(timeout)
            except ssl.SSLZeroReturnError:
                raise asyncio.IncompleteReadError(data, size) from None
        return data

    async def write(self, data: bytes) -> None:
        self.__tls.write(data)
        await self.__flush()


class DotServer:
    def __init__(self, settings: DnsgateSettings, admission: Admission, gate: Gate, certificate: Certificate) -> None:
        self.__settings = settings
        self.__admission = admission
        self.__gate = gate
        self.__certificate = certificate
        self.__slots = asyncio.Semaphore(settings.dot_connections)

    async def __queries(self, channel: TlsChannel, ip: str, code: str) -> None:
        """Length-prefixed DNS messages, one after another, until the client is done or idle."""
        while True:
            (length,) = struct.unpack("!H", await channel.read_exactly(LENGTH_BYTES, IDLE_TIMEOUT))
            if not 0 < length <= MAX_MESSAGE_BYTES:
                return
            message = await channel.read_exactly(length, IDLE_TIMEOUT)
            admit = self.__admission.admit(ip, code)
            if admit is Admit.REFUSED:
                return
            reply = await self.__gate.resolve(message, through_proxy=admit is Admit.FULL)
            await channel.write(struct.pack("!H", len(reply)) + reply)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with self.__slots:
            try:
                ip = await asyncio.wait_for(read_proxy_header(reader), PROXY_HEADER_TIMEOUT)
                context = self.__certificate.context
                if not ip or context is None:
                    return
                channel = TlsChannel(reader, writer, context)
                await channel.handshake()
                code = self.__admission.code_of_host(self.__certificate.server_name(channel.tls))
                if code is None:
                    return
                await self.__queries(channel, ip, code)
            except (OSError, asyncio.IncompleteReadError, TimeoutError, ssl.SSLError, struct.error, ValueError):
                pass
            finally:
                try:
                    writer.close()
                except OSError:
                    pass

    async def serve(self) -> None:
        server = await asyncio.start_server(self.handle, str(self.__settings.bind), self.__settings.dot_port)
        async with server:
            await server.serve_forever()
