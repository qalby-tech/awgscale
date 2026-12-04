"""The control service proper: the compiled states, the long poll on them, and the nodes' reports."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from ipaddress import IPv4Address
from typing import Callable

from awgscale.core.ashell import run
from awgscale.core.clock import utc_now
from awgscale.service.errors import Down
from awgscale.service.logs import SaidOnce

from .ca import Authority
from .compile import Compiler, PublicSsh
from .identity import Caller, CallerKind
from .models import Accepted, DnsAnswer, Health, NodeReport, NodeRole, NodesAnswer, NodeState, NodeSummary, ReportedNode, Signed, SignRequest
from .reach import Reach, tcp_reaches
from .reports import Reports
from .settings import ControlSettings

log = logging.getLogger("awgscale.control")

Clock = Callable[[], datetime]


class ControlService:
    def __init__(
        self,
        settings: ControlSettings,
        compiler: Compiler,
        reports: Reports,
        clock: Clock = utc_now,
        reach: Reach = tcp_reaches,
        authority: Authority | None = None,
    ) -> None:
        self.__settings = settings
        self.__compiler = compiler
        self.__reports = reports
        self.__clock = clock
        self.__reach = reach
        self.__authority = authority or Authority(settings, run)
        self.__said = SaidOnce(log, "compile")
        self.__states: dict[int, NodeState] = {}
        self.__errors: dict[int, str] = {}
        self.__roles: dict[int, NodeRole] = {}
        self.__link_addresses: dict[int, IPv4Address] = {}
        self.__public_ssh: dict[int, PublicSsh] = {}
        self.__compiled: datetime | None = None
        self.__dns = DnsAnswer(state=None)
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
        self.__roles = dict(compiled.roles)
        self.__link_addresses = dict(compiled.link_addresses)
        self.__public_ssh = dict(compiled.public_ssh)
        if compiled.dns is None or compiled.home_networks:
            self.__dns = DnsAnswer(state=compiled.dns, home_networks=compiled.home_networks)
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
        """Kept; and when a firewall is on trial, whether the exit's SSH still takes a connection from outside:
        the node keeps the change only on that yes."""
        await self.__reports.put(ReportedNode(index=index, report=report, received=self.__clock()))
        if report.trial is None:
            return Accepted()
        return Accepted(verified=await self.ssh_reachable(index))

    async def ssh_reachable(self, index: int) -> bool:
        """The exit's SSH port answers on its public address, from here. False for an exit whose address is not known."""
        target = self.__public_ssh.get(index)
        if target is None:
            log.info("WARN node %s: a firewall on trial, but its public address is not known — not verified", index)
            return False
        reached = await self.__reach(target.address, target.port, self.__settings.reach_seconds)
        if not reached:
            log.info("WARN node %s: a firewall on trial, and SSH at %s:%s does not answer — not verified", index, target.address, target.port)
        return reached

    # ── what the entry's own services ask ────────────────────────────────────

    def dns(self) -> DnsAnswer:
        """The users' name for the entry's own responder: the last compile that could read the home networks."""
        return self.__dns

    def health(self) -> Health:
        return Health(compiled=self.__compiled)

    async def sign(self, request: SignRequest) -> Signed:
        """A node's certificate, for a request that names that very node. Raises Refused."""
        certificate = await self.__authority.sign(request.request, Caller(CallerKind.NODE, request.index))
        return Signed(certificate=certificate, ca=self.__authority.ca_certificate())

    # ── what the panel asks ──────────────────────────────────────────────────

    def nodes(self) -> NodesAnswer:
        indexes = set(self.__states) | set(self.__errors) | set(self.__link_addresses)
        summaries: list[NodeSummary] = []
        for index in sorted(indexes):
            state = self.__states.get(index)
            reported = self.__reports.last(index)
            summaries.append(NodeSummary(
                index=index,
                role=self.__roles.get(index) or (state.role if state else NodeRole.EXIT),
                version=state.version if state else None,
                error=self.__errors.get(index),
                applied=reported.report.applied if reported else None,
                reported=reported.received if reported else None,
                report=reported.report if reported else None,
            ))
        return NodesAnswer(compiled=self.__compiled, nodes=summaries)
