"""python -m awgscale.geodns — the entry's responder for the users' name."""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from types import FrameType

from awgscale.service.logs import setup_logging
from awgscale.service.scheduler import get_scheduler

from .service import EntryResponder
from .settings import GeodnsSettings, get_settings

log = logging.getLogger("awgscale.geodns")


async def serve(settings: GeodnsSettings) -> None:
    logging.getLogger("apscheduler").setLevel(logging.ERROR)
    scheduler = get_scheduler()
    scheduler.start()
    service = EntryResponder(settings)
    await service.refresh()
    scheduler.add_job(service.refresh, "interval", seconds=settings.refresh_seconds, max_instances=1, coalesce=True)
    scheduler.add_job(service.check, "interval", seconds=settings.check_seconds, max_instances=1, coalesce=True)
    try:
        await asyncio.Event().wait()
    finally:
        scheduler.shutdown(wait=False)
        await service.stop()


def stopped(signal_number: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


def main() -> int:
    setup_logging()
    settings = get_settings()
    log.info("geodns: on %s:%s, control %s", settings.bind, settings.port, settings.control_url)
    signal.signal(signal.SIGTERM, stopped)
    asyncio.run(serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
