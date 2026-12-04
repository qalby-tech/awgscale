"""The node agent proper: takes each new state control gives, applies it (or, in observe, only says what it would
change), keeps what it applied, and reports. A firewall change is on trial until a report gets through and control answers that it
reached the exit's SSH from outside;
when none does in time, the previous firewall and state are put back and that version is not applied again.

An edge's state brings its users' interface and its routing besides; whether home traffic goes through the link or out
of the edge's own WAN is decided here, on a timer and on the kernel's link events: through the link while it shook hands
lately and control answers."""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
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
from .link import Link, LinkChange, LinkCounters
from awgscale.service.memory import give_back
from .name import Name
from .models import EdgeKept, Rejected, Trial
from .routing import Path as HomePath
from .routing import Routing, RoutingChange
from .settings import NodeSettings
from .users import Users, UsersChange

log = logging.getLogger("awgscale.node")

Clock = Callable[[], datetime]


class Scheduler(Protocol):
    """What the agent asks of APScheduler's AsyncIOScheduler (the process's own, from service.scheduler)."""

    def add_job(self, func: Callable[..., Any], trigger: str, **options: Any) -> Any: ...

    def get_job(self, job_id: str) -> Any: ...

    def remove_job(self, job_id: str) -> None: ...

REPORT_JOB = "report"
UNDO_JOB = "undo-firewall"
PATH_JOB = "home-path"
NAME_JOB = "name-check"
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


@dataclass(frozen=True, slots=True)
class Parts:
    """What a state asks of the link, the users' interface and the routing; for an exit the last two take an edge
    away (or are None: there is none of the node's)."""

    state: NodeState | None
    edge: bool
    link: LinkChange | None
    users: UsersChange | None
    routing: RoutingChange | None

    @property
    def changes(self) -> list[str]:
        return [
            *(self.link.changes if self.link is not None else ()),
            *(self.users.changes if self.users is not None else ()),
            *(self.routing.changes if self.routing is not None else ()),
        ]


class NodeAgent:
    def __init__(self, settings: NodeSettings, run: AsyncRunner, control: ControlClient, scheduler: Scheduler, clock: Clock = utc_now) -> None:
        self.__settings = settings
        self.__control = control
        self.__scheduler = scheduler
        self.__clock = clock
        self.__cache = Cache(settings.state_dir)
        self.__link = Link(settings, run)
        self.__firewall = Firewall(settings, run)
        self.__users = Users(settings, run)
        self.__routing = Routing(settings, run)
        self.__name = Name(settings, run)
        self.__contact: datetime | None = None       # when control last answered (at start: the start, so a restart keeps the path)
        self.__path: HomePath | None = None          # an edge: where its home traffic goes now, as applied
        self.__edge: NodeState | None = None         # the edge state whose interface and routing are in the kernel now
        self.__said = SaidOnce(log, "node")
        self.__lock = asyncio.Lock()                 # one apply, undo or snapshot at a time
        self.__latest: NodeState | None = None       # the last state control gave (observe: or the one seen before)
        self.__retry: NodeState | None = None        # apply: a state whose apply failed, tried again
        self.__error: str | None = None
        self.__pending: list[str] = []
        self.__stats_client: httpx.AsyncClient | None = None

    @property
    def mode(self) -> NodeMode:
        return self.__settings.mode

    # ── at start ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Before control is asked: a trial left by the last run is undone (its time is up) or waited for again,
        then the state kept is applied (apply) or described (observe). The scheduler must be running. Control's
        silence is counted from now: a restart of a healthy edge keeps its home traffic in the link."""
        self.__contact = self.__clock()
        self.__scheduler.add_job(self.tick, "interval", seconds=self.__settings.report_seconds, id=REPORT_JOB, max_instances=1, coalesce=True, replace_existing=True)
        self.__scheduler.add_job(
            self.check_path, "interval", seconds=self.__settings.path_check_seconds, id=PATH_JOB, max_instances=1, coalesce=True, replace_existing=True,
        )
        self.__scheduler.add_job(
            self.__name.check, "interval", seconds=self.__settings.dns_check_seconds, id=NAME_JOB, max_instances=1, coalesce=True, replace_existing=True,
        )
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
        if state.role is NodeRole.EDGE and (state.users is None or state.routing is None):
            return "в состоянии edge нет пользователей или маршрутизации — оно не применяется"
        if state.role not in (NodeRole.EXIT, NodeRole.EDGE):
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

    # ── an edge's parts and its home path ────────────────────────────────────

    def __control_fresh(self, now: datetime) -> bool:
        contact = self.__contact
        return contact is not None and (now - contact).total_seconds() <= self.__settings.control_away_seconds

    async def __home_path(self, state: NodeState) -> HomePath:
        """Through the link while control answers and the link shook hands lately; else out of the edge's WAN."""
        now = self.__clock()
        interface = state.link.interface
        if not self.__control_fresh(now) or not await self.__link.there(interface):
            return HomePath.DIRECT
        age = (await self.__link.counters(interface, now)).handshake_age_seconds
        return HomePath.LINK if age is not None and age <= self.__settings.link_fresh_seconds else HomePath.DIRECT

    async def __plan_parts(self, state: NodeState | None) -> Parts:
        """What `state` asks of the link, the users and the routing. None: only an edge of the node's taken away
        (an undone trial with nothing before it). Reads only: every plan is made before anything is changed."""
        if state is not None and state.role is NodeRole.EDGE and state.users is not None:
            link = await self.__link.plan(state.link, edge=True)
            users = await self.__users.plan(state.users)
            routing = await self.__routing.plan(state, await self.__home_path(state))
            return Parts(state=state, edge=True, link=link, users=users, routing=routing)
        link_change = await self.__link.plan(state.link) if state is not None else None
        kept = self.__cache.edge()
        if kept is None:
            return Parts(state=state, edge=False, link=link_change, users=None, routing=None)
        return Parts(state=state, edge=False, link=link_change, users=await self.__users.plan_removal(kept.interface), routing=await self.__routing.plan_removal())

    async def __apply_parts(self, parts: Parts) -> None:
        """An edge: the link in its edge form first (it must take the replies), then the users' interface, then the
        routing. An exit: the edge's routing and interface go first, then the link back in an exit's form."""
        if parts.edge:
            assert parts.users is not None and parts.routing is not None
            if parts.link is not None:
                await self.__link.apply(parts.link)
            if self.__cache.edge() is None:
                self.__cache.set_edge(EdgeKept(interface=parts.users.interface))      # first: a crash in the middle is still cleaned up
            await self.__users.apply(parts.users)
            await self.__routing.apply(parts.routing)
            self.__path = parts.routing.path
            self.__edge = parts.state
            return
        self.__edge = None
        if parts.routing is not None:
            await self.__routing.apply(parts.routing)
        if parts.users is not None:
            await self.__users.apply(parts.users)
        if parts.routing is not None or parts.users is not None:
            self.__cache.set_edge(None)
        self.__path = None
        if parts.link is not None:
            await self.__link.apply(parts.link)

    def __current(self) -> NodeState | None:
        """The state the node runs: on trial, or kept."""
        trial = self.__cache.trial()
        return trial.state if trial is not None else self.__cache.applied()

    async def check_path(self) -> None:
        """On the schedule (and when control answers): an edge's home traffic switched between the link and the WAN
        when the link's health says so — for the edge the kernel holds, even while a newer state fails to apply.
        Apply only; observe says it in its pending."""
        if self.mode is not NodeMode.APPLY:
            return
        async with self.__lock:
            state = self.__edge
            if state is None:
                return
            path = await self.__home_path(state)
            if path is self.__path:
                return
            try:
                await self.__routing.apply(await self.__routing.plan(state, path))
            except ApplyFailed as e:
                self.__said.say(f"WARN home traffic not switched to {path.value}: {e}", "path")
                return
            self.__said.forget("path")
            self.__path = path
            log.info("edge: home traffic goes %s", "through the link" if path is HomePath.LINK else "out of the WAN directly: the link or control is down")

    async def __reached(self) -> None:
        """Control answered. An edge whose home traffic goes directly looks at its path at once, not at the next check."""
        self.__contact = self.__clock()
        if self.__edge is not None and self.__path is not HomePath.LINK:
            await self.check_path()

    # ── observe and apply ────────────────────────────────────────────────────

    async def __describe(self, state: NodeState) -> None:
        """Observe: what applying it would change. Nothing is written."""
        try:
            parts = await self.__plan_parts(state)
            firewall = self.__firewall.plan(state.firewall)
        except ApplyFailed as e:
            self.__error = str(e)
            self.__pending = []
            return
        self.__error = None
        self.__pending = [*parts.changes, *firewall.changes]
        log.info("observe: state %s would change: %s", short(state.version), "; ".join(self.__pending) or "nothing")

    async def __apply(self, state: NodeState, window: bool) -> None:
        """The state made true, change by change. `window`: a firewall change goes on trial (not at start, where
        control being away is the normal case). The applied state is kept only once it holds."""
        try:
            parts = await self.__plan_parts(state)
            firewall = self.__firewall.plan(state.firewall)
            await self.__apply_parts(parts)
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
        self.__pending = [*parts.changes, *firewall.changes]
        if self.__cache.trial() is None:
            self.__cache.set_applied(state)
        await self.__name.follow(state)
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
        previous = trial.previous
        role_changed = previous is None or previous.role is not trial.state.role
        if role_changed or previous is not None and (previous.link, previous.users, previous.routing) != (trial.state.link, trial.state.users, trial.state.routing):
            try:
                await self.__apply_parts(await self.__plan_parts(previous))
                if previous is not None and (role_changed or previous.link != trial.state.link):
                    notes.append("link: rolled back")
                if trial.state.role is NodeRole.EDGE or previous is not None and previous.role is NodeRole.EDGE:
                    notes.append("пользователи и маршруты edge: откатаны")
            except ApplyFailed as e:
                notes.append(f"link: not rolled back: {e}"[:CHANGE_LENGTH])
        self.__cache.set_applied(trial.previous)
        await self.__name.follow(trial.previous)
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
        if self.__stats_client is None:
            # one client for the life of the process, and no certificates: the stats service is plain HTTP
            self.__stats_client = httpx.AsyncClient(verify=False, timeout=self.__settings.stats_timeout_seconds)
        try:
            answer = await self.__stats_client.get(url)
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
        await self.__reached()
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
        give_back()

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
            await self.__reached()
            if state is None:
                continue
            since = state.version
            await self.take(state)

    async def watch_links(self) -> None:
        """The kernel's link events: a state that failed for want of its interface is applied when it appears. An
        edge's link that comes back (awg-quick@awgc restarted: its routes went with it) or its users' interface that
        went away has the state applied again; a link that went away sends home traffic out of the WAN."""
        try:
            async for event in link_events(self.__settings.ip):
                if self.mode is not NodeMode.APPLY:
                    continue
                retry = self.__retry
                if retry is not None:
                    if not event.up or event.name != retry.link.interface:
                        continue
                    async with self.__lock:
                        if self.__retry is not None:
                            await self.__apply(self.__retry, window=True)
                    await self.report()
                    continue
                state = self.__current()
                if state is None or state.role is not NodeRole.EDGE or state.users is None:
                    continue
                if event.name == state.link.interface and event.deleted:
                    await self.check_path()
                elif event.up and event.name == state.link.interface or event.deleted and event.name == state.users.interface:
                    async with self.__lock:
                        state = self.__current()
                        if state is not None and state.role is NodeRole.EDGE and self.__retry is None:
                            await self.__apply(state, window=False)
                    await self.check_path()
        except MonitorEnded as e:
            log.info("WARN link events are not heard (%s): a failed apply is tried again with each report", e)
