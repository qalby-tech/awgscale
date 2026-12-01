"""The state of a node as control compiles it and the node applies it, and what a node reports back.
Shared with the node agent: both sides read and write these shapes."""
from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Interface, IPv4Network

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from awgscale.core.links import EXIT_LINK_IFACE, MAX_EXIT_INDEX
from awgscale.core.nodes import NodeMode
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


class NodeRole(StrEnum):
    """What a server is in the cascade. Only the exit is compiled today."""

    EXIT = "exit"
    EDGE = "edge"
    ENTRY_HOME = "entry-home"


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

    @classmethod
    def sealed(cls, role: NodeRole, link: LinkState, firewall: FirewallState, stats: StatsState) -> NodeState:
        """The state with its version computed."""
        body = {"schema": SCHEMA, "role": role, "link": link, "firewall": firewall, "stats": stats}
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
