"""The control service proper: the compiled states, the long poll on them, and the nodes' reports."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from ipaddress import IPv4Address
from typing import Callable

from awgscale.core.clock import utc_now
from awgscale.service.errors import Down
from awgscale.service.logs import SaidOnce

from .compile import Compiler
from .models import Accepted, NodeReport, NodeRole, NodesAnswer, NodeState, NodeSummary, ReportedNode
from .reports import Reports
from .settings import ControlSettings

log = logging.getLogger("awgscale.control")

Clock = Callable[[], datetime]


class ControlService:
    def __init__(self, settings: ControlSettings, compiler: Compiler, reports: Reports, clock: Clock = utc_now) -> None:
        self.__settings = settings
        self.__compiler = compiler
        self.__reports = reports
        self.__clock = clock
        self.__said = SaidOnce(log, "compile")
        self.__states: dict[int, NodeState] = {}
        self.__errors: dict[int, str] = {}
        self.__link_addresses: dict[int, IPv4Address] = {}
        self.__compiled: datetime | None = None
        self.__changed = asyncio.Event()          # set, and replaced by a fresh one, when any version changes

    # ── the compile ──────────────────────────────────────────────────────────

    async def prepare(self) -> None:
        """At start: the reports kept before."""
        await self.__reports.load()

    async def compile(self) -> None:
        """The states compiled anew. A database that is away changes nothing; an exit whose state cannot be
        made keeps the last good one, with the reason beside it."""
        try:
            compiled = await self.__compiler.compile()
        except Down as e:
            self.__said.say(f"WARN nothing compiled, the last states stay: {e}", "down")
            return
        self.__said.forget("down")
        known = set(compiled.link_addresses) | set(compiled.errors)
        states = dict(compiled.states)
        for index, error in compiled.errors.items():
            self.__said.say(f"WARN exit {index}: {error}", index)
            if index in self.__states:
                states[index] = self.__states[index]
        for index in compiled.states:
            self.__said.forget(index)
        before = {index: state.version for index, state in self.__states.items()}
        after = {index: state.version for index, state in states.items() if index in known}
        self.__states = {index: states[index] for index in after}
        self.__errors = dict(compiled.errors)
        self.__link_addresses = dict(compiled.link_addresses)
        self.__compiled = self.__clock()
        if before != after:
            for index in sorted(set(before) | set(after)):
                if before.get(index) != after.get(index):
                    log.info("node %s: version %s", index, (after.get(index) or "none")[:12])
            changed = self.__changed
            self.__changed = asyncio.Event()
            changed.set()

    # ── what the nodes ask ───────────────────────────────────────────────────

    def link_address(self, index: int) -> IPv4Address | None:
        """The address node `index` asks from: the exit's end of its own link. None for a node not known."""
        return self.__link_addresses.get(index)

    def state(self, index: int) -> NodeState:
        """The state of node `index` now. Down while there is none to give."""
        if self.__compiled is None:
            raise Down("the states are not compiled yet")
        found = self.__states.get(index)
        if found is None:
            raise Down(self.__errors.get(index) or f"no state for node {index}")
        return found

    async def state_since(self, index: int, since: str | None) -> NodeState | None:
        """The state of node `index` as soon as its version is not `since`: at once when it differs already,
        else when a compile changes it. None when it did not change within the poll's time (304)."""
        deadline = asyncio.get_running_loop().time() + self.__settings.poll_seconds
        while True:
            changed = self.__changed                  # taken before the look: a change after it still wakes us
            state = self.state(index)
            if state.version != since:
                return state
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(changed.wait(), remaining)
            except TimeoutError:
                return None

    async def report(self, index: int, report: NodeReport) -> Accepted:
        await self.__reports.put(ReportedNode(index=index, report=report, received=self.__clock()))
        return Accepted()

    # ── what the panel asks ──────────────────────────────────────────────────

    def nodes(self) -> NodesAnswer:
        indexes = set(self.__states) | set(self.__errors) | set(self.__link_addresses)
        summaries: list[NodeSummary] = []
        for index in sorted(indexes):
            state = self.__states.get(index)
            reported = self.__reports.last(index)
            summaries.append(NodeSummary(
                index=index,
                role=NodeRole.EXIT,
                version=state.version if state else None,
                error=self.__errors.get(index),
                applied=reported.report.applied if reported else None,
                reported=reported.received if reported else None,
                report=reported.report if reported else None,
            ))
        return NodesAnswer(compiled=self.__compiled, nodes=summaries)
