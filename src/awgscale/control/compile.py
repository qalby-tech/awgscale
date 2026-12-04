"""The state of each exit, compiled from what the stack keeps today: the exits' servers (`exitnodes`, the exits
service's registry), the cascade's EXITS (cascade.conf, as the watch service reads it) and the entry's link
files (awgk<N>.conf, as the links service reads them). An edge has besides the entry's users' interface (awg0.conf,
as the users service writes it), the paused users' addresses and the home country's networks (as the watch service
loads them). Nothing here writes anything."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Interface, IPv4Network, collapse_addresses
from pathlib import Path

from pydantic import ValidationError

from awgscale.core.ashell import AsyncRunner
from awgscale.core.links import LinkPlan
from awgscale.core.net import HOST_SUFFIX
from awgscale.exits.entry import public_key
from awgscale.exits.errors import Failed
from awgscale.exits.models import Node
from awgscale.exits.registry import Registry
from awgscale.exits.steps import stats_firewall_rule
from awgscale.service.errors import Down, Refused
from awgscale.tunnel.conf import Refused as LinkFileRefused
from awgscale.tunnel.conf import read_interface_file
from awgscale.tunnel.settings import Role
from awgscale.users.conf import parse as parse_users_file
from awgscale.users.device import SHARED_FIELDS
from awgscale.watch.conf import CascadeConf, ExitSpec, conf_read
from awgscale.watch.lists import NET_RE
from awgscale.watch.places import DEFAULT_RUN, Places, read_text

from .models import (
    DnsState,
    EdgeTarget,
    FirewallState,
    Forward,
    LinkPeer,
    LinkState,
    Masking,
    ROLE_OF,
    NodeRole,
    NodeState,
    Protocol,
    RoutingState,
    StatsState,
    UserPeer,
    UsersState,
)
from .settings import ControlSettings

log = logging.getLogger("awgscale.control")

EXITS_KEY = "EXITS"
CONF_NAME = "cascade.conf"
LINK_PREFIX = 30                # a link is a /30: the exit is .1, the entry .2
HOST_PREFIX = 32
EXIT_HOST = 1                   # the exit's address is the first of the link's network
DNS_PORT = 53
WEB_PORTS = (80, 443)           # what an edge answering the users' name passes home: Let's Encrypt's check, then HTTPS
ADDRESS_KEY = "Address"         # the users' file's [Interface]:   Address = 172.16.17.1/24
LISTEN_PORT_KEY = "ListenPort"  #                                   ListenPort = 51820
SUSPENDED_FILE = "suspended.ips"    # the paused users' addresses, one a line, as the agent compiles them into the cascade's directory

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


@dataclass(frozen=True, slots=True)
class EdgeParts:
    """What every edge's state has besides an exit's: the same for all edges, read once a compile."""

    users: UsersState
    routing: RoutingState


@dataclass(slots=True)
class Compiled:
    """One compile: the states that could be made, why the others could not, each exit's role, link address and SSH."""

    states: dict[int, NodeState] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)
    roles: dict[int, NodeRole] = field(default_factory=dict)
    link_addresses: dict[int, IPv4Address] = field(default_factory=dict)
    public_ssh: dict[int, PublicSsh] = field(default_factory=dict)
    dns: DnsState | None = None
    home_networks: list[IPv4Network] = field(default_factory=list)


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

    def __users(self, conf: CascadeConf) -> UsersState:
        """The entry's users' interface as its file has it, but for the private key; and who of the users is paused.
        Raises Failed."""
        path = self.__settings.users_conf or self.__settings.links_dir / f"{conf.client_if}.conf"
        try:
            block, peers = parse_users_file(path.read_text())
        except OSError:
            raise Failed(f"файла пользователей {path.name} нет или он не читается") from None
        except ValueError as e:
            raise Failed(f"файл пользователей {path.name} не читается: {e}") from None
        values = block.values()
        try:
            address = IPv4Interface(values.get(ADDRESS_KEY, ""))
        except ValueError:
            raise Failed(f"в файле пользователей {path.name} адрес интерфейса — не IPv4-адрес с маской") from None
        listen_port = values.get(LISTEN_PORT_KEY, "")
        if not listen_port.isdigit():
            raise Failed(f"в файле пользователей {path.name} нет порта (ListenPort)")
        user_peers = [
            UserPeer(public_key=peer.public_key, preshared_key=peer.preshared_key, allowed_ips=[IPv4Network(f"{peer.ip}{HOST_SUFFIX}")])
            for peer in sorted(peers, key=lambda peer: peer.public_key)
        ]
        return UsersState(
            interface=conf.client_if,
            address=address,
            listen_port=int(listen_port),
            masking=Masking.model_validate({key: values[key] for key in SHARED_FIELDS if key in values}),
            peers=user_peers,
            suspended=self.__suspended(),
        )

    def __suspended(self) -> list[IPv4Address]:
        """The paused users' addresses the agent last compiled; none when the file is not there."""
        found: set[IPv4Address] = set()
        for line in read_text(self.__settings.cascade_dir / SUSPENDED_FILE).splitlines():
            try:
                found.add(IPv4Address(line.strip()))
            except ValueError:
                continue
        return sorted(found)

    def __home_networks(self, places: Places, conf: CascadeConf) -> list[IPv4Network]:
        """The networks the watch service loads into the set `ru`: the home country's list and the cascade's extra ones.
        Raises Failed for an empty list: with it everything would go abroad, and watch refuses it too."""
        zone = read_text(places.home_zone(conf.home_country))
        if not zone.strip():
            raise Failed(f"список сетей страны {conf.home_country} пуст или его нет")
        texts = [line for line in zone.splitlines() if NET_RE.match(line)] + list(conf.extra_ru_nets)
        networks: list[IPv4Network] = []
        for text in texts:
            try:
                networks.append(IPv4Network(text, strict=False))
            except ValueError:
                continue
        return list(collapse_addresses(networks))

    def __edge_parts(self) -> EdgeParts:
        """Raises Failed."""
        places = Places(self.__settings.cascade_dir, Path(DEFAULT_RUN))
        try:
            conf = CascadeConf.load(places)
        except OSError:
            raise Failed("cascade.conf нет или он не читается") from None
        except (Refused, KeyError, ValueError, IndexError) as e:
            raise Failed(f"cascade.conf не годится: {e}") from None
        users = self.__users(conf)
        forwards = [
            Forward(protocol=Protocol.TCP, port=DNS_PORT),
            Forward(protocol=Protocol.UDP, port=DNS_PORT),
            Forward(protocol=Protocol.TCP, port=self.__settings.app_api_port),
        ]
        routing = RoutingState(
            home_networks=self.__home_networks(places, conf),
            home_address=users.address.ip,
            forwards=sorted(forwards, key=lambda forward: (forward.protocol, forward.port)),
        )
        return EdgeParts(users=users, routing=routing)

    def dns_state(self, nodes: dict[int, Node]) -> DnsState | None:
        """The users' name as every responder answers it; None without GEODNS_ZONES, GEODNS_HOME and GEODNS_NAMESERVERS."""
        settings = self.__settings
        if not settings.zones or settings.dns_home is None or not settings.nameservers:
            return None
        edges = [EdgeTarget(address=node.address, ssh_port=node.ssh_port) for node in nodes.values() if ROLE_OF[node.exit_role] is NodeRole.EDGE]
        return DnsState(zones=settings.zones, home=settings.dns_home, edges=sorted(edges, key=lambda edge: edge.address), nameservers=settings.nameservers)

    async def exit_state(self, index: int, node: Node, link: ExitLink, edge: EdgeParts | None = None, dns: DnsState | None = None) -> NodeState:
        """One exit's state; with `edge`, an edge's. Raises Failed when the entry's side of its link cannot be read.
        The port the exit listens on is the one the entry dials (its link file's Endpoint): the registry's may be a
        computed one (an adopted exit); without an Endpoint, the registry's, then the plan's."""
        entry = await self.__entry_side(link.iface)
        listen_port = entry.exit_port or node.port or LinkPlan(index).udp_port
        peer = LinkPeer(public_key=entry.public_key, allowed_ips=[IPv4Network(f"{link.entry_address}/{HOST_PREFIX}")])
        state_link = LinkState(address=IPv4Interface(f"{link.exit_address}/{LINK_PREFIX}"), listen_port=listen_port, peers=[peer])
        firewall = self.__firewall(node, listen_port, link)
        stats = StatsState(address=link.exit_address, port=self.__settings.stats_port)
        if edge is None:
            return NodeState.sealed(role=NodeRole.EXIT, link=state_link, firewall=firewall, stats=stats)
        udp_ports = {*firewall.udp_ports, edge.users.listen_port}
        tcp_ports = set(firewall.tcp_ports)
        if dns is not None:
            udp_ports.add(DNS_PORT)
            tcp_ports.update({DNS_PORT, *WEB_PORTS})
        edge_firewall = firewall.model_copy(update={"udp_ports": sorted(udp_ports), "tcp_ports": sorted(tcp_ports)})
        return NodeState.sealed(role=NodeRole.EDGE, link=state_link, firewall=edge_firewall, stats=stats, users=edge.users, routing=edge.routing, dns=dns)

    async def __read_edge_parts(self) -> EdgeParts | Failed:
        """The edges' parts, or why they cannot be read: every edge of this compile gets the same answer."""
        try:
            return await asyncio.to_thread(self.__edge_parts)
        except Failed as e:
            return e
        except ValidationError as e:
            return Failed(f"пользователи или сети не годятся для состояния: {e.errors()[0]['loc']} {e.errors()[0]['msg']}")

    async def compile(self) -> Compiled:
        """Every exit the registry knows. Raises Down when the database cannot be asked: then nothing is compiled."""
        try:
            nodes = await self.__registry.nodes()
        except ValidationError as e:
            raise Down(f"exitnodes cannot be read: {e.error_count()} errors") from None
        specs = self.__specs()
        compiled = Compiled(dns=self.dns_state(nodes))
        edge: EdgeParts | Failed | None = None          # read at the first edge, once
        if compiled.dns is not None:
            edge = await self.__read_edge_parts()       # the entry's responder needs the home networks, edges or not
            if isinstance(edge, EdgeParts):
                compiled.home_networks = edge.routing.home_networks
        for index in sorted(nodes):
            role = ROLE_OF[nodes[index].exit_role]
            compiled.roles[index] = role
            try:
                link = ExitLink.of(index, nodes[index], specs.get(index))
            except ValueError:
                compiled.errors[index] = "в cascade.conf адрес туннеля этого выхода — не IPv4-адрес"
                continue
            compiled.link_addresses[index] = link.exit_address
            compiled.public_ssh[index] = PublicSsh(address=nodes[index].address, port=nodes[index].ssh_port)
            try:
                parts: EdgeParts | None = None
                if role is NodeRole.EDGE:
                    if edge is None:
                        edge = await self.__read_edge_parts()
                    if isinstance(edge, Failed):
                        raise Failed(str(edge))
                    parts = edge
                compiled.states[index] = await self.exit_state(index, nodes[index], link, parts, compiled.dns if parts is not None else None)
            except Failed as e:
                compiled.errors[index] = str(e)
            except ValidationError as e:
                compiled.errors[index] = f"запись выхода не годится для состояния: {e.errors()[0]['loc']} {e.errors()[0]['msg']}"
        return compiled
