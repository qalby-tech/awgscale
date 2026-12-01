"""python -m awgscale.control [ca-init | sign <csr>]"""
from __future__ import annotations

import asyncio
import logging
import signal
import ssl
import sys
from enum import StrEnum
from pathlib import Path
from types import FrameType

import uvicorn

from awgscale.core.ashell import run
from awgscale.service.errors import Refused
from awgscale.service.logs import setup_logging
from awgscale.service.scheduler import get_scheduler

from .app import app, local_app
from .ca import Authority
from .factory import get_service
from .identity import ClientCertificateProtocol
from .settings import ControlSettings, get_settings

log = logging.getLogger("awgscale.control")

COMPILE_JOB = "compile"
GRACEFUL_STOP_SECONDS = 5           # a stop does not wait out the long polls: the nodes ask again


class Command(StrEnum):
    CA_INIT = "ca-init"
    SIGN = "sign"


def server_config(settings: ControlSettings) -> uvicorn.Config:
    """HTTPS that asks every client for a certificate of control's CA; the client's address is the connection's own
    (no forwarded headers are believed: the address is part of who a node is)."""
    return uvicorn.Config(
        app,
        host=str(settings.bind),
        port=settings.port,
        http=ClientCertificateProtocol,
        ssl_keyfile=settings.server_key,
        ssl_certfile=settings.server_cert,
        ssl_ca_certs=settings.ca_cert,
        ssl_cert_reqs=ssl.CERT_REQUIRED,
        proxy_headers=False,
        timeout_graceful_shutdown=GRACEFUL_STOP_SECONDS,
        access_log=False,
        log_config=None,
    )


def local_config(settings: ControlSettings) -> uvicorn.Config:
    """The entry's own door: plain HTTP on loopback, every request behind the token (the exits service signs the
    nodes' requests here, the deploy asks whether the service works)."""
    return uvicorn.Config(
        local_app,
        host=str(settings.local_bind),
        port=settings.local_port,
        timeout_graceful_shutdown=GRACEFUL_STOP_SECONDS,
        access_log=False,
        log_config=None,
    )


async def serve(settings: ControlSettings) -> None:
    """What this process does side by side: answers the nodes and the entry's own services, and compiles the
    states on a schedule (the first compile at once). A stop is taken by both servers in turn (uvicorn hands a
    signal it took on to the handler it found), then by `stopped`."""
    service = get_service()
    try:
        await service.prepare()
        await service.compile()
    except Exception as e:                                    # the scheduled compiles try again; the API answers 503 until one works
        log.info("WARN at start: %s %s", type(e).__name__, str(e)[:200])
    logging.getLogger("apscheduler").setLevel(logging.ERROR)      # a compile that takes longer than the pause between two is not news
    scheduler = get_scheduler()
    scheduler.add_job(service.compile, "interval", seconds=settings.compile_seconds, id=COMPILE_JOB, max_instances=1, coalesce=True)
    scheduler.start()
    try:
        await asyncio.gather(uvicorn.Server(server_config(settings)).serve(), uvicorn.Server(local_config(settings)).serve())
    finally:
        scheduler.shutdown(wait=False)


def stopped(signal_number: int, frame: FrameType | None) -> None:
    """Asked to stop. While it serves, uvicorn takes the signal itself, shuts down and
    hands the signal back — to here: the stop is done, and it is a clean one."""
    raise SystemExit(0)


async def ca_init(settings: ControlSettings) -> int:
    try:
        await Authority(settings, run).init()
    except Refused as e:
        print(e, file=sys.stderr)
        return 1
    print(f"the CA: {settings.ca_cert}; control's certificate: {settings.server_cert}")
    return 0


async def sign(settings: ControlSettings, request_file: Path) -> int:
    try:
        request = request_file.read_text()
    except OSError as e:
        print(f"the request cannot be read: {e}", file=sys.stderr)
        return 1
    try:
        certificate = await Authority(settings, run).sign(request)
    except Refused as e:
        print(e, file=sys.stderr)
        return 1
    sys.stdout.write(certificate)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    settings = get_settings()
    if argv[:1] == [Command.CA_INIT]:
        return asyncio.run(ca_init(settings))
    if argv[:1] == [Command.SIGN]:
        if len(argv) != 2:
            print("usage: python -m awgscale.control sign <csr>", file=sys.stderr)
            return 2
        return asyncio.run(sign(settings, Path(argv[1])))
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    setup_logging()
    for path in (settings.ca_cert, settings.server_key, settings.server_cert):
        if not path.is_file():                                # no certificates = no start: the API must never be open
            print(f"{path} is not there: python -m awgscale.control ca-init", file=sys.stderr)
            return 1
    log.info("listening on %s:%s (the links), %s:%s (the entry's own services)", settings.bind, settings.port, settings.local_bind, settings.local_port)
    signal.signal(signal.SIGTERM, stopped)
    asyncio.run(serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
