"""What a query gets. Pure: the state, the home networks and the edges that are up come from outside."""
from __future__ import annotations

import bisect
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from ipaddress import IPv4Address, IPv4Network, collapse_addresses

from dnslib import (
    EDNS0,
    NS,
    QTYPE,
    RCODE,
    RR,
    SOA,
    A,
    DNSError,
    DNSHeader,
    DNSRecord,
    EDNSOption,
)

from awgscale.control.models import DnsState

from .own import OwnZone

TTL_SECONDS = 60
EDNS_PAYLOAD = 1232             # what this server says it takes and sends over UDP (the DNS flag day's size)
PLAIN_PAYLOAD = 512             # UDP without EDNS
ECS_OPTION = 8                  # EDNS client subnet (RFC 7871)
ECS_FAMILY_V4 = 1
ECS_HEADER_LENGTH = 4           # family (2), source prefix (1), scope prefix (1); the address follows
IPV4_BITS = 32
IPV4_BYTES = 4
QUERY_OPCODE = 0
EDGES_LABEL = "eu"              # the configs abroad handed out before the one name: eu.<the users' name> → the edges
HOSTMASTER = "hostmaster"
SOA_SERIAL = 1                  # the answers follow the edges' health, not a serial: no secondary copies the zone
SOA_REFRESH = 3600
SOA_RETRY = 600
SOA_EXPIRE = 86400
HOME_PREFIX = 24                # the home entry's own network: its resolvers and the users' DNS on it ask as home


class Transport(Enum):
    UDP = "udp"
    TCP = "tcp"


class Networks:
    """IPv4 networks asked by address: collapsed, sorted bounds, found by bisection (the home list has thousands)."""

    def __init__(self, networks: Sequence[IPv4Network]) -> None:
        collapsed = list(collapse_addresses(networks))
        self.__starts = [int(network.network_address) for network in collapsed]
        self.__ends = [int(network.broadcast_address) for network in collapsed]

    def __contains__(self, address: object) -> bool:
        if not isinstance(address, IPv4Address):
            return False
        value = int(address)
        place = bisect.bisect_right(self.__starts, value) - 1
        return place >= 0 and value <= self.__ends[place]


@dataclass(frozen=True, slots=True)
class ClientSubnet:
    """An EDNS client subnet as the resolver sent it: echoed back with the scope the answer was made for."""

    family: int
    source_prefix: int
    address: bytes

    def echoed(self, scope_prefix: int) -> EDNSOption:
        head = self.family.to_bytes(2, "big") + bytes([self.source_prefix, scope_prefix])
        return EDNSOption(ECS_OPTION, head + self.address)

    @property
    def ipv4(self) -> IPv4Address | None:
        if self.family != ECS_FAMILY_V4 or self.source_prefix > IPV4_BITS or len(self.address) > IPV4_BYTES:
            return None
        return IPv4Address(self.address.ljust(IPV4_BYTES, b"\0"))

    @classmethod
    def of(cls, request: DNSRecord) -> ClientSubnet | None:
        for record in request.ar:
            if record.rtype != QTYPE.OPT:
                continue
            for option in record.rdata:
                data = bytes(option.data)
                if option.code == ECS_OPTION and len(data) >= ECS_HEADER_LENGTH:
                    return cls(family=int.from_bytes(data[:2], "big"), source_prefix=data[2], address=data[ECS_HEADER_LENGTH:])
        return None


UpEdges = Callable[[DnsState], list[IPv4Address]]


def every_edge(state: DnsState) -> list[IPv4Address]:
    return [edge.address for edge in state.edges]


class Responder:
    def __init__(self, up_edges: UpEdges = every_edge, own: OwnZone | None = None) -> None:
        self.__up_edges = up_edges
        self.__own = own                    # a zone this responder answers alone (the entry's: the codes' host names)
        self.__state: DnsState | None = None
        self.__home_networks = Networks([])

    @property
    def state(self) -> DnsState | None:
        return self.__state

    def update(self, state: DnsState | None, home_networks: Sequence[IPv4Network]) -> None:
        self.__state = state
        self.__home_networks = Networks(home_networks)

    def is_home(self, asker: IPv4Address | None) -> bool:
        """Not known counts as home: the home entry works from abroad, an edge may not work from home. The home
        entry's own network counts as home even when the country's list leaves it out (a hosting's new block)."""
        if asker is None or asker in self.__home_networks:
            return True
        return self.__state is not None and asker in IPv4Network(f"{self.__state.home}/{HOME_PREFIX}", strict=False)

    def __soa(self, state: DnsState, zone: str) -> RR:
        times = (SOA_SERIAL, SOA_REFRESH, SOA_RETRY, SOA_EXPIRE, TTL_SECONDS)
        return RR(zone, QTYPE.SOA, ttl=TTL_SECONDS, rdata=SOA(state.nameservers[0], f"{HOSTMASTER}.{zone}", times))

    def __addresses(self, state: DnsState, label: str, asker: IPv4Address | None, rotation: int) -> list[IPv4Address]:
        edges = self.__up_edges(state) or [state.home]
        chosen = edges if label == EDGES_LABEL or not self.is_home(asker) else [state.home]
        shift = rotation % len(chosen)
        return chosen[shift:] + chosen[:shift]

    def answer(self, packet: bytes, source: IPv4Address | None, transport: Transport) -> bytes | None:
        """The reply to one query; None for what is not a query at all (dropped, as a resolver would retry)."""
        try:
            request = DNSRecord.parse(packet)
        except (DNSError, ValueError, IndexError):
            return None
        if request.header.qr:
            return None
        reply = DNSRecord(DNSHeader(id=request.header.id, qr=1, aa=1, ra=0, rd=request.header.rd, opcode=request.header.opcode))
        subnet = ClientSubnet.of(request)
        has_edns = any(record.rtype == QTYPE.OPT for record in request.ar)
        scope = 0
        if request.header.opcode != QUERY_OPCODE or len(request.questions) != 1:
            reply.header.aa = 0
            reply.header.rcode = RCODE.NOTIMP if request.header.opcode != QUERY_OPCODE else RCODE.FORMERR
        else:
            question = request.q
            reply.add_question(question)
            scope = self.__fill(reply, question.qname, question.qtype, subnet, source, request.header.id)
        if has_edns:
            options = [subnet.echoed(scope)] if subnet is not None else []
            reply.add_ar(EDNS0(udp_len=EDNS_PAYLOAD, opts=options))
        return self.__packed(reply, request, transport, has_edns)

    def __fill(self, reply: DNSRecord, qname: object, qtype: int, subnet: ClientSubnet | None, source: IPv4Address | None, rotation: int) -> int:
        """Puts the answer in `reply`; → the client subnet's scope the answer depends on (0: on nothing)."""
        state = self.__state
        name = str(qname).rstrip(".").lower()
        if self.__own is not None and self.__own.covers(name):
            self.__own.fill(reply, name, qname, qtype)
            return 0
        zone = next((zone for zone in state.zones if name == zone or name.endswith("." + zone)), None) if state else None
        if state is None or zone is None:
            reply.header.aa = 0
            reply.header.rcode = RCODE.REFUSED
            return 0
        label = name[: -len(zone)].rstrip(".")
        if label not in ("", EDGES_LABEL):
            reply.header.rcode = RCODE.NXDOMAIN
            reply.add_auth(self.__soa(state, zone))
            return 0
        if qtype in (QTYPE.A, QTYPE.ANY):
            asker = subnet.ipv4 if subnet is not None and subnet.ipv4 is not None else source
            for address in self.__addresses(state, label, asker, rotation):
                reply.add_answer(RR(qname, QTYPE.A, ttl=TTL_SECONDS, rdata=A(str(address))))
            return subnet.source_prefix if subnet is not None and subnet.ipv4 is not None and label == "" else 0
        if label == "" and qtype == QTYPE.NS:
            for server in state.nameservers:
                reply.add_answer(RR(qname, QTYPE.NS, ttl=TTL_SECONDS, rdata=NS(server)))
            return 0
        if label == "" and qtype == QTYPE.SOA:
            reply.add_answer(self.__soa(state, zone))
            return 0
        reply.add_auth(self.__soa(state, zone))          # the name is there, not this type: NOERROR, nothing
        return 0

    @staticmethod
    def __packed(reply: DNSRecord, request: DNSRecord, transport: Transport, has_edns: bool) -> bytes:
        packed: bytes = reply.pack()
        if transport is Transport.TCP:
            return packed
        asked = next((record.edns_len for record in request.ar if record.rtype == QTYPE.OPT), PLAIN_PAYLOAD) if has_edns else PLAIN_PAYLOAD
        limit = max(PLAIN_PAYLOAD, min(asked, EDNS_PAYLOAD))
        if len(packed) <= limit:
            return packed
        reply.rr = []
        reply.auth = []
        reply.header.tc = 1
        truncated: bytes = reply.pack()
        return truncated
