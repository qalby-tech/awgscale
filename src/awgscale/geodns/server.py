"""The responder on UDP and TCP (two-byte length before each message, several on one connection)."""
from __future__ import annotations

import asyncio
import logging
from ipaddress import IPv4Address, ip_address

from .answer import Responder, Transport

log = logging.getLogger("awgscale.geodns")

DNS_PORT = 53
LENGTH_BYTES = 2
TCP_IDLE_SECONDS = 10.0
MAX_MESSAGE = 65535


def source_of(peer: object) -> IPv4Address | None:
    """The asker's IPv4 address from a socket's peer; None for anything else."""
    if not isinstance(peer, tuple) or not peer:
        return None
    try:
        found = ip_address(peer[0])
    except ValueError:
        return None
    return found if isinstance(found, IPv4Address) else None


class Datagrams(asyncio.DatagramProtocol):
    def __init__(self, responder: Responder) -> None:
        self.__responder = responder
        self.__transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if isinstance(transport, asyncio.DatagramTransport):
            self.__transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str | object, int]) -> None:
        reply = self.__responder.answer(data, source_of(addr), Transport.UDP)
        if reply is not None and self.__transport is not None:
            self.__transport.sendto(reply, addr)


class DnsServer:
    def __init__(self, responder: Responder) -> None:
        self.__responder = responder
        self.__udp: asyncio.DatagramTransport | None = None
        self.__tcp: asyncio.Server | None = None
        self.__bound: IPv4Address | None = None

    @property
    def bound(self) -> IPv4Address | None:
        return self.__bound

    async def __stream(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        source = source_of(writer.get_extra_info("peername"))
        try:
            while True:
                async with asyncio.timeout(TCP_IDLE_SECONDS):
                    length = int.from_bytes(await reader.readexactly(LENGTH_BYTES), "big")
                    message = await reader.readexactly(length)
                reply = self.__responder.answer(message, source, Transport.TCP)
                if reply is None or len(reply) > MAX_MESSAGE:
                    break
                writer.write(len(reply).to_bytes(LENGTH_BYTES, "big") + reply)
                await writer.drain()
        except (asyncio.IncompleteReadError, TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self, bind: IPv4Address, port: int = DNS_PORT) -> None:
        """Listening on `bind`; already on it: nothing; on another address: moved. Raises OSError when it cannot bind."""
        if self.__bound == bind:
            return
        await self.stop()
        loop = asyncio.get_running_loop()
        udp, _ = await loop.create_datagram_endpoint(lambda: Datagrams(self.__responder), local_addr=(str(bind), port))
        try:
            self.__tcp = await asyncio.start_server(self.__stream, str(bind), port)
        except OSError:
            udp.close()
            raise
        self.__udp = udp
        self.__bound = bind
        log.info("answering DNS on %s:%s", bind, port)

    async def stop(self) -> None:
        if self.__udp is not None:
            self.__udp.close()
            self.__udp = None
        if self.__tcp is not None:
            self.__tcp.close()
            await self.__tcp.wait_closed()
            self.__tcp = None
        self.__bound = None
