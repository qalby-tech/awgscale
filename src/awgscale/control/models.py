"""The state of a node as control compiles it and the node applies it, and what a node reports back.
Shared with the node agent: both sides read and write these shapes."""
from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, SerializerFunctionWrapHandler, field_serializer, model_serializer

from awgscale.core.links import EXIT_LINK_IFACE, MAX_EXIT_INDEX
from awgscale.core.nodes import ExitRole, NodeMode
from awgscale.exits.entry import KEY_LENGTH

SCHEMA = 1                      # the shape of NodeState; a node refuses a schema it does not know
LINK_MTU = 1280
MAX_PORT = 65535
MAX_IFACE_LENGTH = 15           # the kernel's limit on an interface's name
MIN_MTU = 576
MAX_MTU = 9000
MAX_PENDING = 100
MAX_ERROR_LENGTH = 500
DIGEST_LENGTH = 64              # a sha256 in hex
MAX_REQUEST_LENGTH = 8192       # a certificate request in PEM: an EC one is under a kilobyte
EDGE_PARTS = frozenset({"users", "routing", "dns"})    # what only an edge's state has


class NodeRole(StrEnum):
    """What a server is in the cascade. The exit and the edge are compiled today."""

    EXIT = "exit"
    EDGE = "edge"
    ENTRY_HOME = "entry-home"


ROLE_OF = {ExitRole.EXIT: NodeRole.EXIT, ExitRole.EDGE: NodeRole.EDGE}      # what a server's record says → what control compiles


class Protocol(StrEnum):
    TCP = "tcp"
    UDP = "udp"


# ── the state ────────────────────────────────────────────────────────────────

class LinkPeer(BaseModel):
    model_config = ConfigDict(frozen=True)

    public_key: str = Field(min_length=KEY_LENGTH, max_length=KEY_LENGTH, description="The peer's public key (the entry's side of the link)")
    allowed_ips: list[IPv4Network] = Field(min_length=1, description="What the peer may send from, sorted")


class LinkState(BaseModel):
    """The exit's side of its link to the entry. Its private key, PSK and masking parameters stay on the exit."""

    model_config = ConfigDict(frozen=True)

    interface: str = Field(default=EXIT_LINK_IFACE, min_length=1, max_length=MAX_IFACE_LENGTH, description="The interface on the node")
    address: IPv4Interface = Field(description="The node's address in the link, with the link's mask: 10.77.N.1/30")
    listen_port: int = Field(ge=1, le=MAX_PORT, description="The UDP port the link listens on")
    mtu: int = Field(default=LINK_MTU, ge=MIN_MTU, le=MAX_MTU, description="The link's MTU")
    peers: list[LinkPeer] = Field(min_length=1, description="The peers, sorted by public key")


class FirewallState(BaseModel):
    """What /etc/exit-firewall.conf holds: the default-deny firewall of the server lets these in."""

    model_config = ConfigDict(frozen=True)

    tcp_ports: list[int] = Field(description="TCP ports open to everyone, sorted")
    udp_ports: list[int] = Field(description="UDP ports open to everyone, sorted")
    extra_v4: list[str] = Field(default_factory=list, description="Extra IPv4 iptables matches let in, in order")


class StatsState(BaseModel):
    """Where the exit's stats service listens, inside the link."""

    model_config = ConfigDict(frozen=True)

    address: IPv4Address = Field(description="The address it binds")
    port: int = Field(ge=1, le=MAX_PORT, description="The TCP port it binds")


class Masking(BaseModel):
    """The AmneziaWG masking parameters of the users' interface, word for word as the home entry's awg0.conf has them:
    the same lines go into every user's config. Those the file does not have are None and left out."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, serialize_by_alias=True)

    jc: str | None = Field(default=None, alias="Jc", description="Junk packets before a handshake")
    jmin: str | None = Field(default=None, alias="Jmin", description="The smallest junk packet")
    jmax: str | None = Field(default=None, alias="Jmax", description="The largest junk packet")
    s1: str | None = Field(default=None, alias="S1", description="Padding of a handshake initiation")
    s2: str | None = Field(default=None, alias="S2", description="Padding of a handshake response")
    s3: str | None = Field(default=None, alias="S3", description="Padding of a cookie reply")
    s4: str | None = Field(default=None, alias="S4", description="Padding of a data packet")
    h1: str | None = Field(default=None, alias="H1", description="Header of a handshake initiation (a number or a range)")
    h2: str | None = Field(default=None, alias="H2", description="Header of a handshake response")
    h3: str | None = Field(default=None, alias="H3", description="Header of a cookie reply")
    h4: str | None = Field(default=None, alias="H4", description="Header of a data packet")
    i1: str | None = Field(default=None, alias="I1", description="The first signature packet")
    i2: str | None = Field(default=None, alias="I2", description="The second signature packet")
    i3: str | None = Field(default=None, alias="I3", description="The third signature packet")
    i4: str | None = Field(default=None, alias="I4", description="The fourth signature packet")
    i5: str | None = Field(default=None, alias="I5", description="The fifth signature packet")
    header_protection_key: str | None = Field(default=None, alias="HeaderProtectionKey", description="Shared with every user's config, as the rest")
    content_padding_addition: str | None = Field(default=None, alias="ContentPaddingAddition", description="Shared with every user's config, as the rest")

    @model_serializer(mode="wrap")
    def _without_empty(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Only what the file has."""
        shape: dict[str, Any] = handler(self)
        return {key: value for key, value in shape.items() if value is not None}


class UserPeer(BaseModel):
    """One user's device on the users' interface: what the home entry's awg0.conf says of it. No private key: the edge
    never has a user's."""

    model_config = ConfigDict(frozen=True)

    public_key: str = Field(min_length=KEY_LENGTH, max_length=KEY_LENGTH, description="The device's public key")
    preshared_key: SecretStr = Field(min_length=KEY_LENGTH, max_length=KEY_LENGTH, description="The peer's preshared key: in the JSON, never in a repr or a log")
    allowed_ips: list[IPv4Network] = Field(min_length=1, description="The user's address in the tunnel, a /32")

    @field_serializer("preshared_key", when_used="json")
    def _preshared_key_text(self, value: SecretStr) -> str:
        return value.get_secret_value()


class UsersState(BaseModel):
    """The users' interface of an edge: the home entry's own, but for its private key, which `exits` puts on the
    edge once and which never travels in a state."""

    model_config = ConfigDict(frozen=True)

    interface: str = Field(min_length=1, max_length=MAX_IFACE_LENGTH, description="The interface on the node: awg0")
    address: IPv4Interface = Field(description="The interface's address with the users' mask: 172.16.17.1/24")
    listen_port: int = Field(ge=1, le=MAX_PORT, description="The UDP port the users dial")
    masking: Masking = Field(description="The masking parameters, the home entry's")
    peers: list[UserPeer] = Field(description="The users' devices, sorted by public key")
    suspended: list[IPv4Address] = Field(
        default_factory=list,
        description="The addresses of paused users, sorted: their peers stay, and nothing they send passes (the home entry's cascade_susp)",
    )


class Forward(BaseModel):
    """A service of the home entry on the users' address that the edge forwards into the link, the user's source kept."""

    model_config = ConfigDict(frozen=True)

    protocol: Protocol = Field(description="TCP or UDP")
    port: int = Field(ge=1, le=MAX_PORT, description="The port, the same on both sides")


class RoutingState(BaseModel):
    """What the edge sends home through the link rather than out of its own WAN."""

    model_config = ConfigDict(frozen=True)

    home_networks: list[IPv4Network] = Field(description="The home country's networks with the cascade's extra ones, collapsed and sorted")
    home_address: IPv4Address = Field(description="The home entry's address on the users' network: DNS and the app API answer there")
    forwards: list[Forward] = Field(description="What on the home address is forwarded into the link: DNS and the app API, sorted")


class EdgeTarget(BaseModel):
    """An edge as the users' name gives it out: its public address, and the SSH port asked whether it is up."""

    model_config = ConfigDict(frozen=True)

    address: IPv4Address = Field(description="The edge's public address: what the name answers")
    ssh_port: int = Field(ge=1, le=MAX_PORT, description="Its SSH port: a banner there means the server is up")


class DnsState(BaseModel):
    """The users' name, answered by country by the entry and by every edge (docs/multi-entry.md, stage 2b)."""

    model_config = ConfigDict(frozen=True)

    zones: list[str] = Field(min_length=1, description="The names answered, lower case, no final dot: the users' name first, then any test zone")
    home: IPv4Address = Field(description="The home entry's public address: the answer at home, and abroad when no edge is up")
    edges: list[EdgeTarget] = Field(description="The edges, sorted by address: the answer abroad")
    nameservers: list[str] = Field(min_length=1, description="The names of the servers the zones are delegated to, in order: NS and SOA")


class NodeState(BaseModel):
    """Everything a node is to be. `version` is the sha256 of the canonical JSON of the rest:
    the same inputs give the same version, any changed input a new one."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, serialize_by_alias=True)

    version: str = Field(min_length=DIGEST_LENGTH, max_length=DIGEST_LENGTH, description="sha256 of the canonical JSON of every other field")
    schema_version: int = Field(default=SCHEMA, ge=1, alias="schema", description="The shape of this state")
    role: NodeRole = Field(description="What the node is")
    link: LinkState = Field(description="Its link to the entry")
    firewall: FirewallState = Field(description="Its firewall")
    stats: StatsState = Field(description="Its stats service")
    users: UsersState | None = Field(default=None, description="An edge's users' interface; None (and left out) on an exit")
    routing: RoutingState | None = Field(default=None, description="What an edge sends home; None (and left out) on an exit")
    dns: DnsState | None = Field(default=None, description="An edge answers the users' name, and passes the web home; None (and left out) without geo DNS")

    @model_serializer(mode="wrap")
    def _without_edge_parts(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An exit's state has no users, routing or dns, not even as null: its JSON and its version are what they were
        before the edge existed."""
        shape: dict[str, Any] = handler(self)
        return {key: value for key, value in shape.items() if key not in EDGE_PARTS or value is not None}

    @classmethod
    def sealed(
        cls,
        role: NodeRole,
        link: LinkState,
        firewall: FirewallState,
        stats: StatsState,
        *,
        users: UsersState | None = None,
        routing: RoutingState | None = None,
        dns: DnsState | None = None,
    ) -> NodeState:
        """The state with its version computed."""
        body = {"schema": SCHEMA, "role": role, "link": link, "firewall": firewall, "stats": stats, "users": users, "routing": routing, "dns": dns}
        unsealed = cls.model_validate({"version": "0" * DIGEST_LENGTH, **body})
        return unsealed.model_copy(update={"version": unsealed.digest()})

    def canonical(self) -> str:
        """The canonical JSON of everything but the version: sorted keys, no spaces."""
        shape = self.model_dump(mode="json", by_alias=True, exclude={"version"})
        return json.dumps(shape, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def digest(self) -> str:
        return hashlib.sha256(self.canonical().encode()).hexdigest()


# ── the report ───────────────────────────────────────────────────────────────

class NodeReport(BaseModel):
    """What a node says about itself after a look or an apply."""

    model_config = ConfigDict(extra="forbid")

    applied: str | None = Field(default=None, min_length=DIGEST_LENGTH, max_length=DIGEST_LENGTH, description="The version it runs now; None before its first apply")
    mode: NodeMode = Field(description="Observe or apply")
    error: str | None = Field(default=None, max_length=MAX_ERROR_LENGTH, description="Why the last apply failed")
    pending: list[str] = Field(
        default_factory=list,
        max_length=MAX_PENDING,
        description="What the last state asks to change, in short words: observe — what it would change; apply — what it changed",
    )
    handshake_age_seconds: float | None = Field(default=None, ge=0, description="Seconds since the link's latest handshake; None before the first")
    received_bytes: int = Field(default=0, ge=0, description="Bytes the link received")
    sent_bytes: int = Field(default=0, ge=0, description="Bytes the link sent")
    load: float = Field(default=0, ge=0, description="The server's load average over one minute")
    stats_answers: bool | None = Field(default=None, description="The stats service answered at its address in the state; None before the node asked")
    trial: str | None = Field(
        default=None,
        min_length=DIGEST_LENGTH,
        max_length=DIGEST_LENGTH,
        description="The version whose firewall is on trial: control answers whether the exit's SSH is reachable from outside; None without a trial",
    )


class ReportedNode(BaseModel):
    """A node's last report, as control keeps it."""

    index: int = Field(ge=1, description="The node's number")
    report: NodeReport = Field(description="What it said")
    received: AwareDatetime = Field(description="When control got it")


class NodeSummary(BaseModel):
    """One node as the panel will see it."""

    index: int = Field(ge=1, description="The node's number")
    role: NodeRole = Field(description="What it is")
    version: str | None = Field(description="The version compiled for it; None when none could be")
    error: str | None = Field(default=None, description="Why its state could not be compiled")
    applied: str | None = Field(default=None, description="The version it last said it runs")
    reported: AwareDatetime | None = Field(default=None, description="When it last reported")
    report: NodeReport | None = Field(default=None, description="Its last report")


class NodesAnswer(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    compiled: AwareDatetime | None = Field(description="When the states were last compiled well; None before the first")
    nodes: list[NodeSummary] = Field(description="Every node, by number")


class Accepted(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    verified: bool | None = Field(
        default=None,
        description="A report with a firewall on trial: the exit's SSH port answered from the entry on its public address (the node keeps the change only "
        "on true); None: nothing was on trial",
    )


# ── what the entry's own services ask (loopback, with a token) ───────────────

class SignRequest(BaseModel):
    """A node's certificate request, sent by the exits service that made it on the exit."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1, le=MAX_EXIT_INDEX, description="The exit the request must name (CN = this number)")
    request: str = Field(min_length=1, max_length=MAX_REQUEST_LENGTH, description="The certificate request (PEM)")


class Signed(BaseModel):
    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    certificate: str = Field(description="The node's certificate, signed by control's CA (PEM)")
    ca: str = Field(description="Control's CA certificate (PEM): the node checks control against it")


class Health(BaseModel):
    ok: bool = Field(default=True, description="Always true: a service that cannot answer does not")
    compiled: AwareDatetime | None = Field(description="When the states were last compiled well; None before the first")


class DnsAnswer(BaseModel):
    """What the entry's own responder asks: the users' name as compiled, and the home networks it answers home."""

    ok: bool = Field(default=True, description="Always true: a refusal has another shape")
    state: DnsState | None = Field(description="None: geo DNS is not set (GEODNS_*), or nothing is compiled yet")
    home_networks: list[IPv4Network] = Field(default_factory=list, description="The home country's networks, as an edge's routing has them")
