"""The state of each exit, compiled from what the stack keeps today: the exits' servers (`exitnodes`, the exits
service's registry), the cascade's EXITS (cascade.conf, as the watch service reads it) and the entry's link
files (awgk<N>.conf, as the links service reads them). Nothing here writes anything."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path

from pydantic import ValidationError

from awgscale.core.ashell import AsyncRunner
from awgscale.core.links import LinkPlan
from awgscale.exits.entry import public_key
from awgscale.exits.errors import Failed
from awgscale.exits.models import Node
from awgscale.exits.registry import Registry
from awgscale.exits.steps import stats_firewall_rule
from awgscale.service.errors import Down
from awgscale.tunnel.conf import Refused as LinkFileRefused
from awgscale.tunnel.conf import read_interface_file
from awgscale.tunnel.settings import Role
from awgscale.watch.conf import ExitSpec, conf_read

from .models import FirewallState, LinkPeer, LinkState, NodeRole, NodeState, StatsState
from .settings import ControlSettings

log = logging.getLogger("awgscale.control")

EXITS_KEY = "EXITS"
CONF_NAME = "cascade.conf"
LINK_PREFIX = 30                # a link is a /30: the exit is .1, the entry .2
HOST_PREFIX = 32
EXIT_HOST = 1                   # the exit's address is the first of the link's network

# The line of an entry's link file that says where the exit listens:   Endpoint = 203.0.113.10:47211
ENDPOINT_RE = re.compile(
    r"""
    ^\s*Endpoint\s*=\s*
    (?P<host>\S+)                # 203.0.113.10, or [2001:db8::1]
    :(?P<port>\d+)               # :47211
    \s*(?:\#.*)?$                # a comment after it, if any
    """,
    re.IGNORECASE | re.MULTILINE | re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class ExitLink:
    """Where an exit's link is, as the stack has it: the entry's interface and the two ends' addresses."""

    iface: str
    entry_address: IPv4Address
    exit_address: IPv4Address

    @classmethod
    def of(cls, index: int, node: Node, spec: ExitSpec | None) -> ExitLink:
        """What exists is asked, never recomputed: the cascade's line first (an exit 3 may sit on awgk2),
        then what the registry wrote down, then the plan of a new exit."""
        plan = LinkPlan(index)
        if spec is not None:
            entry_address = IPv4Address(spec.tip)
            network = IPv4Interface(f"{entry_address}/{LINK_PREFIX}").network
            return cls(iface=spec.iface, entry_address=entry_address, exit_address=network[EXIT_HOST])
        return cls(iface=node.iface or plan.iface, entry_address=IPv4Address(plan.entry_address), exit_address=IPv4Address(plan.exit_address))


@dataclass(frozen=True, slots=True)
class EntrySide:
    """What the entry's link file says: its public key, and the port of the exit it dials (None without an Endpoint)."""

    public_key: str
    exit_port: int | None


@dataclass(frozen=True, slots=True)
class PublicSsh:
    """Where an exit's SSH answers from outside: its public address and port, as the registry has them."""

    address: IPv4Address
    port: int


@dataclass(slots=True)
class Compiled:
    """One compile: the states that could be made, why the others could not, each exit's link address and its SSH."""

    states: dict[int, NodeState] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)
    link_addresses: dict[int, IPv4Address] = field(default_factory=dict)
    public_ssh: dict[int, PublicSsh] = field(default_factory=dict)


class Compiler:
    def __init__(self, settings: ControlSettings, registry: Registry, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__registry = registry
        self.__run = run

    def __specs(self) -> dict[int, ExitSpec]:
        """The cascade's EXITS by number; none when the file is not there yet."""
        path: Path = self.__settings.cascade_dir / CONF_NAME
        try:
            values = conf_read(path)
        except OSError:
            return {}
        found = values.get(EXITS_KEY) or []
        specs: dict[int, ExitSpec] = {}
        for text in found if isinstance(found, list) else []:
            try:
                spec = ExitSpec.parse(text)
            except (ValueError, IndexError):
                log.info("cascade.conf: an EXITS line that cannot be read is skipped")
                continue
            specs[spec.index] = spec
        return specs

    async def __entry_side(self, iface: str) -> EntrySide:
        """The entry's side of this link, from its file: the public key of its private key, and the exit's port it
        dials. Raises Failed."""
        try:
            link_file = read_interface_file(self.__settings.links_dir / f"{iface}.conf", Role.EXIT_LINKS)
        except OSError:
            raise Failed(f"файла связи {iface}.conf нет или он не читается") from None
        except LinkFileRefused as e:
            raise Failed(str(e)) from None
        endpoint = ENDPOINT_RE.search(link_file.setconf.get_secret_value())
        return EntrySide(
            public_key=await public_key(self.__run, self.__settings.awg, link_file.private_key.get_secret_value()),
            exit_port=int(endpoint["port"]) if endpoint else None,
        )

    def __firewall(self, node: Node, listen_port: int, link: ExitLink) -> FirewallState:
        """What firewall.sh arm writes to /etc/exit-firewall.conf today."""
        return FirewallState(
            tcp_ports=[node.ssh_port],
            udp_ports=[listen_port],
            extra_v4=[stats_firewall_rule(str(link.entry_address), str(link.exit_address), self.__settings.stats_port)],
        )

    async def exit_state(self, index: int, node: Node, link: ExitLink) -> NodeState:
        """One exit's state. Raises Failed when the entry's side of its link cannot be read.
        The port the exit listens on is the one the entry dials (its link file's Endpoint): the registry's may be a
        computed one (an adopted exit); without an Endpoint, the registry's, then the plan's."""
        entry = await self.__entry_side(link.iface)
        listen_port = entry.exit_port or node.port or LinkPlan(index).udp_port
        peer = LinkPeer(public_key=entry.public_key, allowed_ips=[IPv4Network(f"{link.entry_address}/{HOST_PREFIX}")])
        state_link = LinkState(address=IPv4Interface(f"{link.exit_address}/{LINK_PREFIX}"), listen_port=listen_port, peers=[peer])
        return NodeState.sealed(
            role=NodeRole.EXIT,
            link=state_link,
            firewall=self.__firewall(node, listen_port, link),
            stats=StatsState(address=link.exit_address, port=self.__settings.stats_port),
        )

    async def compile(self) -> Compiled:
        """Every exit the registry knows. Raises Down when the database cannot be asked: then nothing is compiled."""
        try:
            nodes = await self.__registry.nodes()
        except ValidationError as e:
            raise Down(f"exitnodes cannot be read: {e.error_count()} errors") from None
        specs = self.__specs()
        compiled = Compiled()
        for index in sorted(nodes):
            try:
                link = ExitLink.of(index, nodes[index], specs.get(index))
            except ValueError:
                compiled.errors[index] = "в cascade.conf адрес туннеля этого выхода — не IPv4-адрес"
                continue
            compiled.link_addresses[index] = link.exit_address
            compiled.public_ssh[index] = PublicSsh(address=nodes[index].address, port=nodes[index].ssh_port)
            try:
                compiled.states[index] = await self.exit_state(index, nodes[index], link)
            except Failed as e:
                compiled.errors[index] = str(e)
            except ValidationError as e:
                compiled.errors[index] = f"запись выхода не годится для состояния: {e.errors()[0]['loc']} {e.errors()[0]['msg']}"
        return compiled
