"""The node agent proper: takes each new state control gives, applies it (or, in observe, only says what it would
change), keeps what it applied, and reports. A firewall change is on trial until a report gets through and control answers that it
reached the exit's SSH from outside;
when none does in time, the previous firewall and state are put back and that version is not applied again."""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Protocol

import httpx

from awgscale.control.models import MAX_ERROR_LENGTH, MAX_PENDING, SCHEMA, NodeReport, NodeRole, NodeState
from awgscale.core.ashell import AsyncRunner
from awgscale.core.clock import utc_now
from awgscale.core.linkevents import MonitorEnded, link_events
from awgscale.core.links import EXIT_LINK_IFACE
from awgscale.core.nodes import NodeMode
from awgscale.service.logs import SaidOnce

from .cache import Cache
from .client import ControlClient
from .errors import ApplyFailed, ControlAway
from .firewall import Firewall
from .link import Link, LinkCounters
from .models import Rejected, Trial
from .settings import NodeSettings

log = logging.getLogger("awgscale.node")

Clock = Callable[[], datetime]


class Scheduler(Protocol):
    """What the agent asks of APScheduler's AsyncIOScheduler (the process's own, from service.scheduler)."""

    def add_job(self, func: Callable[..., Any], trigger: str, **options: Any) -> Any: ...

    def get_job(self, job_id: str) -> Any: ...

    def remove_job(self, job_id: str) -> None: ...

REPORT_JOB = "report"
UNDO_JOB = "undo-firewall"
LOADAVG = Path("/proc/loadavg")
STATS_PATH = "/v1/system"
VERSION_SHOWN = 12              # characters of a version in a log line or a change
CHANGE_LENGTH = 200             # characters of one change in a report


def load_average() -> float:
    """The server's load over one minute (/proc/loadavg is the host's in any container)."""
    try:
        return max(0.0, float(LOADAVG.read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return 0.0


def short(version: str | None) -> str:
    return version[:VERSION_SHOWN] if version else "none"


class NodeAgent:
    def __init__(self, settings: NodeSettings, run: AsyncRunner, control: ControlClient, scheduler: Scheduler, clock: Clock = utc_now) -> None:
        self.__settings = settings
        self.__control = control
        self.__scheduler = scheduler
        self.__clock = clock
        self.__cache = Cache(settings.state_dir)
        self.__link = Link(settings, run)
        self.__firewall = Firewall(settings, run)
        self.__said = SaidOnce(log, "node")
        self.__lock = asyncio.Lock()                 # one apply, undo or snapshot at a time
        self.__latest: NodeState | None = None       # the last state control gave (observe: or the one seen before)
        self.__retry: NodeState | None = None        # apply: a state whose apply failed, tried again
        self.__error: str | None = None
        self.__pending: list[str] = []

    @property
    def mode(self) -> NodeMode:
        return self.__settings.mode

    # ── at start ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Before control is asked: a trial left by the last run is undone (its time is up) or waited for again,
        then the state kept is applied (apply) or described (observe). The scheduler must be running."""
        self.__scheduler.add_job(self.tick, "interval", seconds=self.__settings.report_seconds, id=REPORT_JOB, max_instances=1, coalesce=True, replace_existing=True)
        async with self.__lock:
            trial = self.__cache.trial()
            if trial is not None and trial.deadline <= self.__clock():
                await self.__undo(trial)
            elif trial is not None:
                self.__arm(trial.deadline)
            trial = self.__cache.trial()
            if self.mode is NodeMode.APPLY:
                kept = trial.state if trial is not None else self.__cache.applied()
                if kept is not None:
                    log.info("at start: the kept state %s is applied before control is asked", short(kept.version))
                    await self.__apply(kept, window=False)
            else:
                seen = self.__cache.seen()
                if seen is not None:
                    self.__latest = seen
                    await self.__describe(seen)

    # ── a state from control ─────────────────────────────────────────────────

    @staticmethod
    def __refusal(state: NodeState) -> str | None:
        if state.schema_version != SCHEMA:
            return f"схема состояния {state.schema_version} этому узлу неизвестна (знает {SCHEMA})"
        if state.digest() != state.version:
            return "версия состояния не сходится с его содержимым — оно не применяется"
        if state.role is not NodeRole.EXIT:
            return f"роль {state.role.value} этот узел не применяет"
        return None

    async def take(self, state: NodeState) -> None:
        """A new state from control: applied or described, then reported."""
        refusal = self.__refusal(state)
        if refusal is not None:
            self.__error = refusal
            log.info("WARN state %s refused: %s", short(state.version), refusal)
        else:
            self.__latest = state
            async with self.__lock:
                if self.mode is NodeMode.OBSERVE:
                    await self.__describe(state)
                    self.__cache.set_seen(state)
                else:
                    rejected = self.__cache.rejected()
                    if rejected is not None and rejected.version == state.version:
                        self.__retry = None
                        self.__pending = []
                        self.__error = f"версия {short(state.version)} не применяется: её файрвол откатан, control его не подтвердил; ждём новую версию"
                    else:
                        await self.__apply(state, window=True)
        await self.report()

    async def __describe(self, state: NodeState) -> None:
        """Observe: what applying it would change. Nothing is written."""
        try:
            link = await self.__link.plan(state.link)
            firewall = self.__firewall.plan(state.firewall)
        except ApplyFailed as e:
            self.__error = str(e)
            self.__pending = []
            return
        self.__error = None
        self.__pending = [*link.changes, *firewall.changes]
        log.info("observe: state %s would change: %s", short(state.version), "; ".join(self.__pending) or "nothing")

    async def __apply(self, state: NodeState, window: bool) -> None:
        """The state made true, change by change. `window`: a firewall change goes on trial (not at start, where
        control being away is the normal case). The applied state is kept only once it holds."""
        try:
            link = await self.__link.plan(state.link)
            firewall = self.__firewall.plan(state.firewall)
            await self.__link.apply(link)
            before = self.__cache.trial()
            if firewall.changed:
                if window:
                    trial = Trial(
                        state=state,
                        deadline=self.__clock() + timedelta(seconds=self.__settings.rollback_seconds),
                        previous_firewall=before.previous_firewall if before is not None else firewall.current,
                        previous=before.previous if before is not None else self.__cache.applied(),
                    )
                    self.__cache.set_trial(trial)                   # first: a restart in the middle still undoes it
                    self.__arm(trial.deadline)
                try:
                    await self.__firewall.put(firewall.text)
                except ApplyFailed:
                    await self.__put_back(firewall.current, before)
                    raise
            elif before is not None and before.state.version != state.version:
                self.__cache.set_trial(before.model_copy(update={"state": state}))
        except ApplyFailed as e:
            self.__error = str(e)
            self.__retry = state
            self.__pending = []
            log.info("WARN state %s not applied: %s", short(state.version), e)
            return
        self.__error = None
        self.__retry = None
        self.__pending = [*link.changes, *firewall.changes]
        if self.__cache.trial() is None:
            self.__cache.set_applied(state)
        if self.__pending:
            log.info("state %s applied: %s", short(state.version), "; ".join(self.__pending))

    async def __put_back(self, text: str | None, trial: Trial | None) -> None:
        """A firewall the script refused: the file as it was, and the trial as it was."""
        self.__cache.set_trial(trial)
        if trial is None:
            self.__disarm()
        else:
            self.__arm(trial.deadline)
        try:
            await self.__firewall.put(text)
        except ApplyFailed as e:
            log.info("WARN the firewall could not be put back after a failed apply: %s", e)

    # ── the trial of a firewall change ───────────────────────────────────────

    def __arm(self, deadline: datetime) -> None:
        self.__scheduler.add_job(self.undo_trial, "date", run_date=deadline, id=UNDO_JOB, replace_existing=True)

    def __disarm(self) -> None:
        if self.__scheduler.get_job(UNDO_JOB) is not None:
            self.__scheduler.remove_job(UNDO_JOB)

    async def undo_trial(self) -> None:
        """The trial's time is up and no report was verified: the previous firewall and state are put back."""
        async with self.__lock:
            trial = self.__cache.trial()
            if trial is None:
                return
            if trial.deadline > self.__clock():
                self.__arm(trial.deadline)
                return
            await self.__undo(trial)
        await self.report()

    async def __undo(self, trial: Trial) -> None:
        version = trial.state.version
        try:
            await self.__firewall.put(trial.previous_firewall)
        except ApplyFailed as e:
            self.__error = f"файрвол версии {short(version)} не откатан: {e}"
            self.__arm(self.__clock() + timedelta(seconds=self.__settings.report_seconds))
            log.info("WARN %s; tried again later", self.__error)
            return
        notes = [f"firewall: rolled back to {short(trial.previous.version if trial.previous else None)}"]
        if trial.previous is not None and trial.previous.link != trial.state.link:
            try:
                await self.__link.apply(await self.__link.plan(trial.previous.link))
                notes.append("link: rolled back")
            except ApplyFailed as e:
                notes.append(f"link: not rolled back: {e}"[:CHANGE_LENGTH])
        self.__cache.set_applied(trial.previous)
        self.__cache.set_rejected(Rejected(version=version, at=self.__clock()))
        self.__cache.set_trial(None)
        self.__retry = None
        self.__pending = notes
        self.__error = f"файрвол версии {short(version)} откатан: за {self.__settings.rollback_seconds:g} с отчёт не дошёл до control или control не достучался до SSH сервера снаружи"
        log.info("WARN %s", self.__error)

    def __confirm(self, trial: Trial) -> None:
        self.__cache.set_applied(trial.state)
        self.__cache.set_trial(None)
        self.__disarm()
        log.info("state %s: a report got through and control reached SSH from outside, the firewall is kept", short(trial.state.version))

    # ── the report ───────────────────────────────────────────────────────────

    async def __stats(self, state: NodeState | None) -> bool | None:
        """Does the stats service answer where the state says it listens."""
        if state is None:
            return None
        url = f"http://{state.stats.address}:{state.stats.port}{STATS_PATH}"
        try:
            async with httpx.AsyncClient(timeout=self.__settings.stats_timeout_seconds) as client:
                answer = await client.get(url)
        except httpx.HTTPError:
            return False
        return answer.is_success

    async def __counters(self, state: NodeState | None) -> LinkCounters:
        interface = state.link.interface if state is not None else EXIT_LINK_IFACE
        if not await self.__link.there(interface):
            return LinkCounters(handshake_age_seconds=None, received_bytes=0, sent_bytes=0)
        return await self.__link.counters(interface, self.__clock())

    async def build_report(self) -> tuple[NodeReport, Trial | None]:
        """What the node says now, and the trial it proves when it gets through (taken after any apply in progress)."""
        async with self.__lock:
            trial = self.__cache.trial()
            applied = trial.state if trial is not None else self.__cache.applied()
            pending = [change[:CHANGE_LENGTH] for change in self.__pending[:MAX_PENDING]]
            error = self.__error[:MAX_ERROR_LENGTH] if self.__error else None
        described = self.__latest or applied
        stats_answers = await self.__stats(described)
        counters = await self.__counters(described)
        report = NodeReport(
            applied=applied.version if applied is not None else None,
            mode=self.mode,
            error=error,
            pending=pending,
            handshake_age_seconds=counters.handshake_age_seconds,
            received_bytes=counters.received_bytes,
            sent_bytes=counters.sent_bytes,
            load=load_average(),
            stats_answers=stats_answers,
            trial=trial.state.version if trial is not None else None,
        )
        return report, trial

    async def report(self) -> bool:
        """Sent to control. A firewall on trial is kept only when control answers that it reached the exit's SSH from
        outside (`verified`): the report getting through proves the way out, not the way in. → it got through."""
        report, trial = await self.build_report()
        try:
            accepted = await self.__control.report(report)
        except ControlAway as e:
            self.__said.say(f"WARN the report did not get through: {e}", "report")
            return False
        self.__said.forget("report")
        if trial is not None and accepted.verified is not True:
            self.__said.say(f"WARN state {short(trial.state.version)}: control did not reach SSH from outside — the firewall stays on trial", "verified")
            return True
        self.__said.forget("verified")
        if trial is not None:
            async with self.__lock:
                now = self.__cache.trial()
                if now is not None and now.state.version == trial.state.version:
                    self.__confirm(now)
        return True

    async def tick(self) -> None:
        """On the schedule: a failed apply tried again, observe's look renewed, and a report."""
        async with self.__lock:
            if self.mode is NodeMode.APPLY and self.__retry is not None:
                await self.__apply(self.__retry, window=True)
            elif self.mode is NodeMode.OBSERVE and self.__latest is not None:
                await self.__describe(self.__latest)
        await self.report()

    # ── what runs for the life of the process ───────────────────────────────

    def __pause(self, failures: int) -> float:
        """Doubling with each failure in a row, up to the longest; jittered so the nodes do not ask together."""
        settings = self.__settings
        longest = min(settings.backoff_max_seconds, settings.backoff_seconds * 2 ** min(failures - 1, 30))
        return random.uniform(longest / 2, longest)

    async def follow(self) -> None:
        """Control's long poll, for the life of the process: each new version is taken as it comes."""
        since: str | None = None
        failures = 0
        while True:
            try:
                state = await self.__control.state(since)
            except ControlAway as e:
                failures += 1
                self.__said.say(f"WARN control is not reached: {e}", "poll")
                await asyncio.sleep(self.__pause(failures))
                continue
            if failures:
                self.__said.forget("poll")
                log.info("control is reached again")
            failures = 0
            if state is None:
                continue
            since = state.version
            await self.take(state)

    async def watch_links(self) -> None:
        """The kernel's link events: a state that failed for want of its interface is applied when it appears."""
        try:
            async for event in link_events(self.__settings.ip):
                retry = self.__retry
                if not event.up or retry is None or event.name != retry.link.interface or self.mode is not NodeMode.APPLY:
                    continue
                async with self.__lock:
                    if self.__retry is not None:
                        await self.__apply(self.__retry, window=True)
                await self.report()
        except MonitorEnded as e:
            log.info("WARN link events are not heard (%s): a failed apply is tried again with each report", e)
