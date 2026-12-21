"""python -m awgscale.bot"""
from __future__ import annotations

import asyncio
import logging
import signal
import sys
from types import FrameType

from awgscale.service.logs import setup_logging
from awgscale.service.scheduler import get_scheduler

from .commands import MENU, SHOP_MENU
from .factory import get_admin, get_commands, get_listener, get_sampler, get_shop, get_telegram, get_watch
from .settings import BotSettings, get_settings
from .shop import DESCRIPTION, SHORT_DESCRIPTION
from .telegram import TelegramError

log = logging.getLogger("awgscale.bot")


async def serve(settings: BotSettings) -> None:
    """What this process does side by side: listens to the admin, looks at the
    cascade for the alerts and samples the counters (two scheduled jobs)."""
    telegram = get_telegram()
    me = await telegram.get_me()
    log.info("started as @%s", me.username)
    get_commands().named(me.username)
    # the admin's commands in the admin's chat only; everyone else sees the shop (or nothing, while it is closed)
    await telegram.set_my_commands(SHOP_MENU if settings.shop_open else [])
    await telegram.set_my_commands(MENU, chat_id=settings.admin_id)
    if settings.shop_open:
        try:
            await telegram.set_my_description(DESCRIPTION, SHORT_DESCRIPTION)
            await telegram.set_name(settings.shop_name)
            if settings.shop_page:
                await telegram.set_menu_app("Открыть", settings.shop_page, settings.admin_id)
        except TelegramError as e:
            log.warning("cannot set the bot's profile: %s", e)
    scheduler = get_scheduler()
    # a look that could not start on time is made late, not skipped
    scheduler.add_job(get_watch().look, "interval", seconds=settings.watch_seconds, max_instances=1, coalesce=True, misfire_grace_time=None)
    scheduler.add_job(get_sampler().sample, "interval", seconds=settings.sample_seconds, max_instances=1, coalesce=True, misfire_grace_time=None)
    if settings.shop_open:
        scheduler.add_job(get_shop().scan, "interval", seconds=settings.shop_scan_seconds, max_instances=1, coalesce=True, misfire_grace_time=None)
    scheduler.start()
    await get_admin().notify("Бот VPN-каскада запущен. /help — список команд.")
    try:
        await get_listener().listen()
    finally:
        scheduler.shutdown(wait=False)


def stopped(signal_number: int, frame: FrameType | None) -> None:
    """Asked to stop: a clean end."""
    raise SystemExit(0)


def main() -> int:
    settings = get_settings()
    setup_logging()
    try:
        settings.token()
    except OSError as e:
        print(f"the token cannot be read: {e}", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, stopped)
    asyncio.run(serve(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
