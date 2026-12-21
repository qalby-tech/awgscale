"""python -m awgscale.geodns — the entry's responder for the users' name."""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from types import FrameType

import uvicorn

from awgscale.service.logs import setup_logging
from awgscale.service.scheduler import get_scheduler

from .challenge import app as challenge_app
from .service import EntryResponder
from .settings import GeodnsSettings, get_settings

log = logging.getLogger("awgscale.geodns")

LOOPBACK = "127.0.0.1"


async def serve(settings: GeodnsSettings) -> None:
    logging.getLogger("apscheduler").setLevel(logging.ERROR)
    scheduler = get_scheduler()
    scheduler.start()
    service = EntryResponder(settings)
    await service.refresh()
    scheduler.add_job(service.refresh, "interval", seconds=settings.refresh_seconds, max_instances=1, coalesce=True)
    scheduler.add_job(service.check, "interval", seconds=settings.check_seconds, max_instances=1, coalesce=True)
    if settings.own_zone:
        # Traefik's ACME DNS-01 values for the own zone's wildcard come in here (loopback only). Optional:
        # a door that cannot open is said, and the users' name is answered all the same.
        asyncio.create_task(open_door(settings))
    try:
        await asyncio.Event().wait()
    finally:
        scheduler.shutdown(wait=False)
        await service.stop()


async def open_door(settings: GeodnsSettings) -> None:
    door = uvicorn.Server(uvicorn.Config(challenge_app, host=LOOPBACK, port=settings.challenge_port, access_log=False, log_config=None))
    door.install_signal_handlers = lambda: None        # SIGTERM is the process's, not the door's
    try:
        await door.serve()
    except (OSError, SystemExit) as e:
        log.error("the ACME door on %s:%s cannot open (%s): the codes' certificate will not renew", LOOPBACK, settings.challenge_port, e)


def stopped(signal_number: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


def main() -> int:
    setup_logging()
    settings = get_settings()
    log.info("geodns: on %s:%s, control %s; own zone %s", settings.bind, settings.port, settings.control_url, settings.own_zone or "none")
    signal.signal(signal.SIGTERM, stopped)
    asyncio.run(serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
