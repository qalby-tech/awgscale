"""python -m awgscale.node"""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from types import FrameType

from awgscale.core.ashell import run
from awgscale.service.logs import setup_logging
from awgscale.service.scheduler import get_scheduler

from .agent import NodeAgent
from .client import ControlClient
from .settings import NodeSettings, get_settings

log = logging.getLogger("awgscale.node")


async def serve(settings: NodeSettings) -> None:
    """The kept state first, then control's long poll and the kernel's link events side by side;
    the reports and the end of a firewall's trial are scheduled."""
    logging.getLogger("apscheduler").setLevel(logging.ERROR)
    scheduler = get_scheduler()
    scheduler.start()
    agent = NodeAgent(settings, run, ControlClient(settings), scheduler)
    try:
        await agent.start()
        await asyncio.gather(agent.follow(), agent.watch_links())
    finally:
        scheduler.shutdown(wait=False)


def stopped(signal_number: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


def main() -> int:
    setup_logging()
    settings = get_settings()
    log.info("node: mode %s, control %s", settings.mode.value, settings.control_url)
    signal.signal(signal.SIGTERM, stopped)
    asyncio.run(serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
