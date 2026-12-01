"""The exit's firewall: /etc/exit-firewall.conf in exactly the format `firewall.sh arm` writes it, then
`exit-firewall.sh apply`. The file is sourced by root's bash, so a rule that could do more than one iptables
match is refused before anything is written."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from awgscale.control.models import FirewallState
from awgscale.core.ashell import AsyncRunner

from .errors import ApplyFailed
from .files import read_text, write_in_place
from .settings import NodeSettings

log = logging.getLogger("awgscale.node")

ERROR_LENGTH = 200
SCRIPT_TIMEOUT = 60.0
QUOTE = '"'
NOTHING = "—"

# A character that means something to bash inside "…": a rule holding one is refused.   -i awgc -p tcp "$(reboot)"
UNSAFE_RE = re.compile(
    r"""
    (?P<unsafe>["$`\\\n])
    """,
    re.VERBOSE,
)
# A line of exit-firewall.conf this module writes:   TCP_PORTS="22"   UDP_PORTS="47211"   EXTRA_V4=("-i awgc …")
CONF_LINE_RE = re.compile(
    r"""
    ^(?P<name>TCP_PORTS|UDP_PORTS|EXTRA_V4)
    =(?P<value>.*)$
    """,
    re.MULTILINE | re.VERBOSE,
)


class ScriptAction(StrEnum):
    APPLY = "apply"
    REMOVE = "remove"


class ConfName(StrEnum):
    TCP = "TCP_PORTS"
    UDP = "UDP_PORTS"
    EXTRA = "EXTRA_V4"


def render(firewall: FirewallState) -> str:
    """firewall.sh's `printf 'TCP_PORTS="%s"\\nUDP_PORTS="%s"\\nEXTRA_V4=(%s)\\n'`; several ports apart by spaces
    (the script splits on them), each extra rule in its own quotes. Raises ApplyFailed for an unsafe rule."""
    for rule in firewall.extra_v4:
        if not rule.strip() or UNSAFE_RE.search(rule):
            raise ApplyFailed(f"правило файрвола не годится для exit-firewall.conf: {rule[:ERROR_LENGTH]!r}")
    tcp = " ".join(str(port) for port in firewall.tcp_ports)
    udp = " ".join(str(port) for port in firewall.udp_ports)
    extra = " ".join(f'"{rule}"' for rule in firewall.extra_v4)
    return f'{ConfName.TCP}="{tcp}"\n{ConfName.UDP}="{udp}"\n{ConfName.EXTRA}=({extra})\n'


def shown(value: str | None) -> str:
    """A value of the file without its quotes; a dash for none."""
    return (value or "").strip(QUOTE) or NOTHING


def describe(current: str | None, text: str) -> list[str]:
    """The changes from `current` to `text` in short words: `firewall: tcp 22 → 2222`."""
    if current == text:
        return []
    if current is None:
        return ["firewall: exit-firewall.conf written"]
    before = {found["name"]: found["value"] for found in CONF_LINE_RE.finditer(current)}
    after = {found["name"]: found["value"] for found in CONF_LINE_RE.finditer(text)}
    changes: list[str] = []
    for name, word in ((ConfName.TCP, "tcp"), (ConfName.UDP, "udp")):
        if before.get(name) != after.get(name):
            changes.append(f"firewall: {word} {shown(before.get(name))} → {shown(after.get(name))}")
    if before.get(ConfName.EXTRA) != after.get(ConfName.EXTRA):
        changes.append("firewall: extra rules changed")
    return changes or ["firewall: exit-firewall.conf differs"]


@dataclass(frozen=True, slots=True)
class FirewallChange:
    text: str
    current: str | None
    changes: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return self.text != self.current


class Firewall:
    def __init__(self, settings: NodeSettings, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__run = run

    @property
    def __conf(self) -> Path:
        return self.__settings.firewall_conf

    def current(self) -> str | None:
        """The settings file as it is now; None when there is none. Raises ApplyFailed when it cannot be read."""
        try:
            return read_text(self.__conf)
        except OSError as e:
            raise ApplyFailed(f"{self.__conf.name} не читается: {e}") from None

    def plan(self, firewall: FirewallState) -> FirewallChange:
        """What applying `firewall` would change. Reads only. Raises ApplyFailed."""
        text = render(firewall)
        current = self.current()
        return FirewallChange(text=text, current=current, changes=tuple(describe(current, text)))

    async def __script(self, action: ScriptAction) -> None:
        done = await self.__run(["bash", str(self.__settings.firewall_script), action.value], None, SCRIPT_TIMEOUT)
        if not done.ok:
            raise ApplyFailed(f"exit-firewall.sh {action.value}: {(done.err or done.out)[:ERROR_LENGTH]}")

    async def put(self, text: str | None) -> None:
        """These settings, and the rules made from them. None: no settings file and no rules — what the server had
        before its firewall was ever armed (`apply` without a file would keep only SSH on 22). Raises ApplyFailed."""
        if text is None:
            await self.__script(ScriptAction.REMOVE)          # the rules first: a file that cannot go must not keep them
            self.__drop()
            return
        try:
            write_in_place(self.__conf, text)
        except OSError as e:
            raise ApplyFailed(f"{self.__conf.name} не записан: {e}") from None
        await self.__script(ScriptAction.APPLY)

    def __drop(self) -> None:
        """No settings file. One mounted by itself cannot be removed (EBUSY): it is emptied instead."""
        try:
            self.__conf.unlink(missing_ok=True)
        except OSError:
            try:
                write_in_place(self.__conf, "")
            except OSError as e:
                log.info("WARN %s is neither removed nor emptied: %s", self.__conf, e)
