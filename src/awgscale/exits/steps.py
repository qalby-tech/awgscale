"""The steps jobs are made of. Every step can be run again: a job started anew goes on from where the last one stopped."""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Awaitable, Callable, Mapping

from pydantic import SecretStr

from awgscale.agent.commands import Command
from awgscale.core.links import EXIT_LINK_IFACE, LinkPlan
from awgscale.control.models import ROLE_OF, NodeRole
from awgscale.core.nodes import ExitRole, NodeMode

from .agent import Agent
from .agents import status_of
from .control import ControlDoor
from .entry import EntryLinks, ExitSide
from .errors import Failed
from .models import AgentStatus, Job, JobKind, Node, StepKey, StepState
from .registry import Registry
from .settings import ExitsSettings
from .ssh import Ssh, Target

OK_FACTS_MARK = "OK "
REBOOT_MARK = "REBOOT"
IMPATIENT_SECONDS = 0.3                # how long a wait lasts when the settings say not to wait (the tests)
LINK_APPEARS_SECONDS = 40.0
TUNNEL_ANSWERS_SECONDS = 40.0
EXIT_UP_SECONDS = 150.0
SERVER_RETURNS_SECONDS = 420.0
GOING_DOWN_SECONDS = 20.0              # after a reboot is asked for: a login that still works is the old boot
PREPARE_TIMEOUT = 1500.0
LINK_TIMEOUT = 180.0
ARM_TIMEOUT = 90.0
KEEP_TIMEOUT = 60.0
STATS_TIMEOUT = 600.0
PACKAGES_TIMEOUT = 2400.0
CLEAN_TIMEOUT = 120.0
REBOOT_COMMAND_TIMEOUT = 30.0
STATE_TIMEOUT = 40.0
NODE_TIMEOUT = 120.0
IMAGE_TIMEOUT = 1200.0                 # an image of about 130 MB over SSH
EXIT_UP = "up"
NODE_IMAGE_PREFIX = "awgscale-node"
LOAD_COMMAND = "gunzip | docker load -q >/dev/null && echo @@OK"
EDGE_KEY_PATH = "/etc/amnezia/amneziawg/awg0.key"      # where the node agent of an edge reads the users' server key
EDGE_KEY_GONE_COMMAND = f"rm -f {EDGE_KEY_PATH} && echo @@OK"

# The release an exit says it runs (/etc/os-release VERSION_ID):   24.04
RELEASE_RE = re.compile(
    r"""
    ^(?P<release>[0-9]{2}\.[0-9]{2})$
    """,
    re.VERBOSE,
)


class NodeMark(StrEnum):
    """What node.sh prints after "@@"."""

    RELEASE = "RELEASE "
    IPTABLES = "IPTABLES "
    PRINT = "PRINT "
    CSR = "CSR "


class NodeAction(StrEnum):
    FACTS = "facts"
    REQUEST = "request"
    INSTALL = "install"


@dataclass(slots=True)
class Work:
    """A job in progress: the record the panel sees, and what the steps need but the record must not hold."""

    job: Job
    node: Node
    secret: SecretStr | None = None

    @property
    def plan(self) -> LinkPlan:
        return LinkPlan(self.job.index)

    @property
    def target(self) -> Target:
        return Target(str(self.node.address), self.node.ssh_port)


StepRun = Callable[[Work], Awaitable[StepState | None]]


def mark_of(marks: list[str], mark: NodeMark) -> str | None:
    """What follows the first line with this mark; None without one."""
    return next((found[len(mark):].strip() for found in marks if found.startswith(mark)), None)


@dataclass(frozen=True, slots=True)
class NodeImage:
    """The node agent's image for one Ubuntu release, as the deploy put it on the entry: the saved image, its
    fingerprint (layers and environment) and the iptables in it."""

    release: str
    directory: Path

    @property
    def tag(self) -> str:
        return f"{NODE_IMAGE_PREFIX}:ubuntu-{self.release}"

    @property
    def __stem(self) -> str:
        return f"{NODE_IMAGE_PREFIX}-{self.release}"

    @property
    def archive(self) -> Path:
        return self.directory / f"{self.__stem}.tar.gz"

    def __read(self, suffix: str) -> str | None:
        try:
            return (self.directory / f"{self.__stem}.{suffix}").read_text().strip() or None
        except OSError:
            return None

    @property
    def print(self) -> str | None:
        return self.__read("print")

    @property
    def iptables(self) -> str | None:
        return self.__read("iptables")


@dataclass(frozen=True, slots=True)
class StepPlan:
    key: StepKey
    title: str


PLANS: Mapping[JobKind, tuple[StepPlan, ...]] = {
    JobKind.ADD: (
        StepPlan(StepKey.LOGIN, "Вход на сервер"),
        StepPlan(StepKey.PREPARE, "Проверка и установка пакетов"),
        StepPlan(StepKey.LINK, "Туннель"),
        StepPlan(StepKey.TUNNEL, "Проверка туннеля"),
        StepPlan(StepKey.FIREWALL, "Файрвол"),
        StepPlan(StepKey.STATS, "Мониторинг"),
        StepPlan(StepKey.ATTACH, "Подключение к каскаду"),
        StepPlan(StepKey.UP, "Проверка выхода"),
        # last: the entry answers a node over the link only once the exit is in the cascade (watch's rule from the link's address)
        StepPlan(StepKey.NODE, "Агент узла"),
    ),
    JobKind.UPDATE: (
        StepPlan(StepKey.LOGIN, "Вход на сервер"),
        StepPlan(StepKey.PACKAGES, "Обновление пакетов"),
        StepPlan(StepKey.PREPARE, "Модуль туннеля"),
        StepPlan(StepKey.REBOOT, "Перезагрузка"),
        StepPlan(StepKey.FIREWALL, "Файрвол"),
        StepPlan(StepKey.STATS, "Мониторинг"),
        StepPlan(StepKey.TUNNEL, "Проверка туннеля"),
        StepPlan(StepKey.NODE, "Агент узла"),
        # after the agent: a new agent may be the only one that reads what control now compiles (a new part of the state)
        StepPlan(StepKey.APPLIED, "Состояние"),
    ),
    JobKind.CLEAN: (
        StepPlan(StepKey.LOGIN, "Вход на сервер"),
        StepPlan(StepKey.CLEAN, "Уборка на сервере"),
    ),
    # the agent alone, installed anew in the exit's mode: its container is recreated with the new settings
    JobKind.MODE: (
        StepPlan(StepKey.LOGIN, "Вход на сервер"),
        StepPlan(StepKey.NODE, "Агент узла"),
    ),
    # either way: the key goes onto a new edge before its role, and off an old one only once the agent runs it as an exit
    JobKind.ROLE: (
        StepPlan(StepKey.LOGIN, "Вход на сервер"),
        StepPlan(StepKey.EDGE_KEY, "Ключ сервера"),
        StepPlan(StepKey.ROLE, "Роль"),
        StepPlan(StepKey.SYNC, "Агент узла"),
        StepPlan(StepKey.EDGE_KEY_GONE, "Удаление ключа"),
    ),
}


def stats_firewall_rule(entry_address: str, exit_address: str, port: int) -> str:
    """The one iptables match that lets the entry ask the exit's stats service, inside the tunnel."""
    return f"-i {EXIT_LINK_IFACE} -p tcp -s {entry_address} -d {exit_address} --dport {port}"


class JobSteps:
    def __init__(self, settings: ExitsSettings, ssh: Ssh, entry: EntryLinks, registry: Registry, agent: Agent, control: ControlDoor) -> None:
        self.__settings = settings
        self.__ssh = ssh
        self.__entry = entry
        self.__registry = registry
        self.__agent = agent
        self.__control = control
        self.__runs: Mapping[StepKey, StepRun] = {
            StepKey.LOGIN: self.login,
            StepKey.PREPARE: self.prepare,
            StepKey.LINK: self.link,
            StepKey.TUNNEL: self.tunnel,
            StepKey.FIREWALL: self.firewall,
            StepKey.STATS: self.stats,
            StepKey.ATTACH: self.attach,
            StepKey.UP: self.up,
            StepKey.PACKAGES: self.packages,
            StepKey.REBOOT: self.reboot,
            StepKey.CLEAN: self.clean,
            StepKey.NODE: self.node,
            StepKey.EDGE_KEY: self.edge_key,
            StepKey.ROLE: self.role,
            StepKey.SYNC: self.sync,
            StepKey.EDGE_KEY_GONE: self.edge_key_gone,
            StepKey.APPLIED: self.applied,
        }

    async def run(self, key: StepKey, work: Work) -> StepState | None:
        """One step of a job. → how it ended when that is not plainly "done"; raises Failed with words for the admin."""
        return await self.__runs[key](work)

    @property
    def __patient(self) -> bool:
        return self.__settings.wait > 0

    async def __wait_for(self, check: Callable[[], Awaitable[bool]], seconds: float) -> bool:
        """Asks until the answer is yes, for at most that long. → was it yes."""
        end = time.monotonic() + (seconds if self.__patient else IMPATIENT_SECONDS)
        while True:
            if await check():
                return True
            if time.monotonic() >= end:
                return False
            await asyncio.sleep(self.__settings.wait)

    # ── on the server ────────────────────────────────────────────────────────

    async def login(self, work: Work) -> None:
        if work.secret:
            await self.__ssh.install_key(work.target, work.secret)
        if not await self.__ssh.can_login(work.target, strict=False):
            raise Failed("вход по ключу не удался" + ("" if work.secret else ": пароль не указан, а ключа этого сервера на нём нет"))

    async def prepare(self, work: Work) -> None:
        await self.__ssh.send_file(work.target, self.__settings.ppa_key, "/etc/apt/keyrings/amnezia-ppa.gpg")
        marks = await self.__ssh.script(work.target, "prepare.sh", timeout=PREPARE_TIMEOUT)
        work.job.facts = next((mark[len(OK_FACTS_MARK):] for mark in marks if mark.startswith(OK_FACTS_MARK)), "")

    async def link(self, work: Work) -> None:
        plan = work.plan
        private, public = await self.__entry.keypair(plan)
        marks = await self.__ssh.script(work.target, "link.sh", env={"ENTRY_PUB": public, "PORT": plan.udp_port, "NET": plan.net}, timeout=LINK_TIMEOUT)
        changed = self.__entry.write(plan, self.__entry.render(plan, str(work.node.address), private, ExitSide.from_marks(marks)))
        await self.__registry.set_node(
            plan.index,
            address=work.node.address,
            ssh_port=work.node.ssh_port,
            managed=True,
            port=plan.udp_port,
            added=work.node.added or datetime.now(UTC),
        )
        if changed and await self.__entry.there(plan.iface):
            await self.__entry.delete(plan.iface)          # an old link with other settings: the links service makes the new one

        async def link_is_there() -> bool:
            return await self.__entry.there(plan.iface)

        if not await self.__wait_for(link_is_there, LINK_APPEARS_SECONDS):
            raise Failed(f"интерфейс {plan.iface} не появился — сервис связей (vpn-links) не работает?")

    async def tunnel(self, work: Work) -> None:
        async def tunnel_answers() -> bool:
            return await self.__entry.answers(work.plan)

        if not await self.__wait_for(tunnel_answers, TUNNEL_ANSWERS_SECONDS):
            raise Failed("туннель до сервера не отвечает: возможно, его порт закрыт у провайдера или адрес недоступен со входного сервера")

    async def firewall(self, work: Work) -> None:
        """The script is sent either way. The rules: on an exit whose node agent applies, by the agent from the state
        control compiled (it tries a change and keeps it only while control still reaches the exit's SSH: the step
        «Состояние», once the agent is new too); else by SSH."""
        plan = work.plan
        settings = self.__settings
        await self.__ssh.send_file(work.target, settings.remote / "exit-firewall.sh", "/usr/local/sbin/exit-firewall.sh", "755")
        if self.__agent_applies(work):
            return
        stats_rule = stats_firewall_rule(plan.entry_address, plan.exit_address, settings.stats_port)
        await self.__ssh.script(
            work.target, "firewall.sh", args="arm", timeout=ARM_TIMEOUT,
            env={"SSH_PORT": work.node.ssh_port, "UDP_PORT": work.node.port or plan.udp_port, "STATS_RULE": stats_rule},
        )
        # a NEW login: the one that armed the rules would pass as "established"
        if not await self.__ssh.can_login(work.target):
            raise Failed("после включения файрвола сервер не пускает по SSH — правила сами снимутся через две минуты")
        await self.__ssh.script(work.target, "firewall.sh", args="keep", timeout=KEEP_TIMEOUT)

    @staticmethod
    def __agent_applies(work: Work) -> bool:
        return work.job.kind is JobKind.UPDATE and work.node.mode is NodeMode.APPLY

    async def applied(self, work: Work) -> StepState | None:
        """An updated exit whose agent applies runs the state control compiled for it: its firewall too."""
        if not self.__agent_applies(work):
            return StepState.SKIP
        await self.__state_applied(work, "агент узла не применил состояние")
        return None

    async def __state_applied(self, work: Work, failure: str, role: NodeRole | None = None) -> None:
        """Waits for a report made after this moment that says the node runs the version control compiled for it;
        with a role, one compiled after this moment for that role (control compiles on its own schedule)."""
        settings = self.__settings
        index = work.job.index
        started = datetime.now(UTC)
        silent_after = timedelta(seconds=settings.node_silent_seconds)
        said: list[str] = []

        async def synced() -> bool:
            answer = await self.__control.nodes()
            summary = next((node for node in answer.nodes if node.index == index), None)
            if summary is None or summary.reported is None or summary.reported < started:
                return False
            if role is not None and (summary.role is not role or answer.compiled is None or answer.compiled < started):
                return False
            status = status_of(summary, datetime.now(UTC), silent_after)
            error = (summary.report.error if summary.report else None) or summary.error
            said[:] = [error] if error else []
            return status is AgentStatus.SYNCED

        if not await self.__wait_for(synced, settings.node_sync_seconds):
            raise Failed(failure + (f": {said[0]}" if said else " — он молчит или ещё пробует изменение"))

    async def stats(self, work: Work) -> None:
        for name in ("server.py", "Dockerfile"):
            await self.__ssh.send_file(work.target, self.__settings.remote / "stats" / name, f"/opt/vpn-exit-stats/{name}")
        await self.__ssh.script(work.target, "stats.sh", env={"ADDR": work.plan.exit_address, "PORT": self.__settings.stats_port}, timeout=STATS_TIMEOUT)

    async def node(self, work: Work) -> None:
        """The node agent: its image for the exit's release (sent only when the exit lacks it), a certificate control
        signs for the exit's own key, the container — then the first report it makes to control over the link."""
        settings = self.__settings
        started = datetime.now(UTC)
        facts = await self.__ssh.script(work.target, "node.sh", args=NodeAction.FACTS, timeout=NODE_TIMEOUT)
        found = RELEASE_RE.match(mark_of(facts, NodeMark.RELEASE) or "")
        if found is None:
            raise Failed(f"сервер не назвал свой выпуск Ubuntu ({mark_of(facts, NodeMark.RELEASE)!r})")
        image = NodeImage(found["release"], settings.node_images)
        if image.print is None or not image.archive.is_file():
            raise Failed(f"образа агента узла для Ubuntu {image.release} на входе нет: добавьте {image.release} в NODE_RELEASES (site.env) и выложите стек (stack/deploy.sh)")
        host_iptables = mark_of(facts, NodeMark.IPTABLES)
        if image.iptables != host_iptables:
            raise Failed(f"iptables в образе агента узла ({image.iptables}) не тот, что на сервере ({host_iptables}): соберите образ заново (stack/deploy.sh) "
                         "или обновите пакеты сервера")
        await self.__ship(work, image)
        marks = await self.__ssh.script(work.target, "node.sh", env={"INDEX": work.job.index}, args=NodeAction.REQUEST, timeout=NODE_TIMEOUT)
        request = mark_of(marks, NodeMark.CSR)
        if not request:
            raise Failed("сервер не прислал запрос сертификата узла")
        try:
            request_text = base64.b64decode(request, validate=True).decode()
        except ValueError:
            raise Failed("запрос сертификата узла с сервера не читается") from None
        signed = await self.__control.sign(work.job.index, request_text)
        await self.__ssh.script(
            work.target, "node.sh", args=NodeAction.INSTALL, timeout=NODE_TIMEOUT,
            env={
                "IMAGE": image.tag,
                "CERT_B64": base64.b64encode(signed.certificate.encode()).decode(),
                "CA_B64": base64.b64encode(signed.ca.encode()).decode(),
                "CONTROL_URL": f"https://{work.plan.entry_address}:{settings.control_port}",
                "MODE": work.node.mode.value,
            },
        )

        async def node_reported() -> bool:
            reported = await self.__control.reported(work.job.index)
            return reported is not None and reported >= started

        if not await self.__wait_for(node_reported, settings.node_report_seconds):
            raise Failed("агент узла запущен, но не отчитался control через туннель — открыт ли порт control на связях (ufw, stack/deploy.sh)?")

    async def __ship(self, work: Work, image: NodeImage) -> None:
        """The image onto the exit, unless it has that very one already."""
        facts = await self.__ssh.script(work.target, "node.sh", env={"IMAGE": image.tag}, args=NodeAction.FACTS, timeout=NODE_TIMEOUT)
        if mark_of(facts, NodeMark.PRINT) == image.print:
            return
        loaded = await self.__ssh.stream(work.target, image.archive, LOAD_COMMAND, IMAGE_TIMEOUT)
        if not loaded.ok:
            raise Failed(f"образ агента узла не загрузился на сервер: {(loaded.err.splitlines() or [str(loaded.code)])[-1][:200]}")
        facts = await self.__ssh.script(work.target, "node.sh", env={"IMAGE": image.tag}, args=NodeAction.FACTS, timeout=NODE_TIMEOUT)
        if mark_of(facts, NodeMark.PRINT) != image.print:
            raise Failed("на сервере после загрузки не тот образ агента узла")

    async def packages(self, work: Work) -> None:
        marks = await self.__ssh.script(work.target, "update.sh", timeout=PACKAGES_TIMEOUT)
        work.job.facts = next((mark[len(OK_FACTS_MARK):] for mark in marks if mark.startswith(OK_FACTS_MARK)), "")
        work.job.reboot_needed = any(mark.startswith(REBOOT_MARK) for mark in marks)

    async def reboot(self, work: Work) -> StepState | None:
        if not work.job.reboot:
            return StepState.SKIP
        await self.__ssh.command(work.target, "(sleep 1; systemctl reboot) >/dev/null 2>&1 &", timeout=REBOOT_COMMAND_TIMEOUT)
        await asyncio.sleep(GOING_DOWN_SECONDS if self.__patient else 0)

        async def server_is_back() -> bool:
            return await self.__ssh.can_login(work.target)

        if not await self.__wait_for(server_is_back, SERVER_RETURNS_SECONDS):
            raise Failed("сервер не вернулся после перезагрузки за семь минут")
        answer = await self.__ssh.command(work.target, "lsmod | grep -c '^amneziawg'; systemctl is-active awg-quick@awgc")
        if answer.out.split() != ["1", "active"]:
            raise Failed("после перезагрузки туннель на сервере не поднялся сам")
        work.job.reboot_needed = False
        return None

    async def clean(self, work: Work) -> None:
        await self.__ssh.script(work.target, "clean.sh", timeout=CLEAN_TIMEOUT)

    def __role(self, work: Work) -> ExitRole:
        """What a role job makes the server."""
        if work.job.role is None:
            raise Failed("в записи операции нет роли")
        return work.job.role

    async def edge_key(self, work: Work) -> StepState | None:
        """The users' server key onto a server that becomes an edge, where its node agent reads it (root only, 0600).
        Read here, at the moment it is sent: it is never in the job, its record or the log."""
        if self.__role(work) is not ExitRole.EDGE:
            return StepState.SKIP
        await self.__ssh.send_secret(work.target, self.__entry.users_private_key(), EDGE_KEY_PATH)
        return None

    async def sync(self, work: Work) -> None:
        """The node agent runs the state control compiled for the new role."""
        await self.__state_applied(work, "агент узла не применил роль из состояния", ROLE_OF[self.__role(work)])

    async def edge_key_gone(self, work: Work) -> StepState | None:
        """The users' server key off a server that is an exit again: only now, when its agent no longer needs it."""
        if self.__role(work) is not ExitRole.EXIT:
            return StepState.SKIP
        answer = await self.__ssh.command(work.target, EDGE_KEY_GONE_COMMAND)
        if not answer.ok:
            raise Failed("ключ сервера пользователей с сервера не удалён")
        return None

    # ── in the cascade ───────────────────────────────────────────────────────

    async def role(self, work: Work) -> None:
        """The role into the record (control compiles the node's state from it) and into the cascade's settings
        (the watch service puts the entry's rules for an edge's link in from them)."""
        role = self.__role(work)
        await self.__registry.set_node(work.job.index, role=role)
        answer = await self.__agent([Command.EXIT_ROLE_SET, str(work.job.index), role.value])
        if not answer.get("ok"):
            raise Failed("роль не записана в настройки каскада: " + str(answer.get("error", ""))[:200])

    async def attach(self, work: Work) -> None:
        document = {"index": work.job.index, "name": work.job.name, "weight": work.job.weight or 1}
        answer = await self.__agent([Command.EXIT_ATTACH, base64.b64encode(json.dumps(document).encode()).decode()])
        if not answer.get("ok"):
            raise Failed("выход не добавлен в настройки каскада: " + str(answer.get("error", ""))[:200])

    async def __exit_state(self, index: int) -> str | None:
        for found in (await self.__agent([Command.STATE], timeout=STATE_TIMEOUT)).get("exits") or []:
            if found.get("index") == index:
                state: str | None = found.get("state")
                return state
        return None

    async def up(self, work: Work) -> None:
        async def exit_is_up() -> bool:
            return await self.__exit_state(work.job.index) == EXIT_UP

        if not await self.__wait_for(exit_is_up, EXIT_UP_SECONDS):
            raise Failed("выход добавлен, но сторож маршрутов пока не считает его рабочим — пользователи на него не идут; посмотрите его состояние через несколько минут")
