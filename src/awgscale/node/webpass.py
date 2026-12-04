"""An edge passes the web of the users' name home: TCP 80 and 443 on its public address go to the home entry's
public address as they are, after a PROXY protocol v1 line that names the asker (Traefik trusts it from the edges
only, so the panel's allow-list still sees who asks)."""
from __future__ import annotations

import asyncio
import logging
from functools import partial
from ipaddress import IPv4Address

log = logging.getLogger("awgscale.node")

PROXY_V1 = "PROXY TCP4 {source} {target} {source_port} {target_port}\r\n"
CONNECT_SECONDS = 10.0
CHUNK = 65536
MAX_CONNECTIONS = 256           # at once: the node's container has a hard memory limit


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """One direction until its end; the other side is told the end (half-close), not cut."""
    try:
        while chunk := await reader.read(CHUNK):
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError):
        pass


class WebPass:
    def __init__(self) -> None:
        self.__servers: list[asyncio.Server] = []
        self.__bound: tuple[IPv4Address, IPv4Address] | None = None     # (this edge's address, home)
        self.__slots = asyncio.Semaphore(MAX_CONNECTIONS)

    @property
    def bound(self) -> tuple[IPv4Address, IPv4Address] | None:
        return self.__bound

    async def __pass(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, home: IPv4Address, port: int) -> None:
        peer = writer.get_extra_info("peername")
        local = writer.get_extra_info("sockname")
        if self.__slots.locked():
            writer.close()
            return
        async with self.__slots:
            try:
                async with asyncio.timeout(CONNECT_SECONDS):
                    home_reader, home_writer = await asyncio.open_connection(str(home), port)
            except (OSError, TimeoutError):
                writer.close()
                return
            home_writer.write(PROXY_V1.format(source=peer[0], target=local[0], source_port=peer[1], target_port=local[1]).encode())
            try:
                await asyncio.gather(pipe(reader, home_writer), pipe(home_reader, writer))
            finally:
                home_writer.close()
                writer.close()

    async def start(self, bind: IPv4Address, home: IPv4Address, ports: tuple[int, ...]) -> None:
        """Listening on `bind`, passing to `home`; the same already: nothing. Raises OSError when a port is taken."""
        if self.__bound == (bind, home):
            return
        await self.stop()
        try:
            for port in ports:
                self.__servers.append(await asyncio.start_server(partial(self.__pass, home=home, port=port), str(bind), port))
        except OSError:
            await self.stop()
            raise
        self.__bound = (bind, home)
        log.info("passing TCP %s on %s to the home entry %s", " ".join(map(str, ports)), bind, home)

    async def stop(self) -> None:
        for server in self.__servers:
            server.close()
        for server in self.__servers:
            await server.wait_closed()
        self.__servers = []
        self.__bound = None
