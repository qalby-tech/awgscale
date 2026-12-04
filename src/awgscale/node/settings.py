"""Everything the node agent is told from outside (.env, or the container's environment)."""
from __future__ import annotations

from functools import lru_cache
from ipaddress import IPv4Address
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from awgscale.control.identity import SERVER_NAME
from awgscale.core.nodes import NodeMode


class NodeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NODE_", env_file=".env", extra="ignore")

    control_url: str = Field(
        pattern=r"^https://[^/]+$",
        description="Where control answers, over this exit's own link: https://10.77.<N>.2:8794 (written when the node is installed)",
    )
    server_name: str = Field(default=SERVER_NAME, min_length=1, description="The name control's certificate must carry (and the TLS server name asked for)")
    ca_cert: Path = Field(default=Path("/etc/awgscale-node/ca.crt"), description="Control's CA: control's certificate is checked against it")
    cert: Path = Field(default=Path("/etc/awgscale-node/node.crt"), description="This node's certificate, signed by control's CA (CN = the exit's number)")
    key: Path = Field(default=Path("/etc/awgscale-node/node.key"), description="This node's private key")
    state_dir: Path = Field(default=Path("/var/lib/awgscale-node"), description="Where the node keeps the state it applied, the one it saw, and a firewall change on trial")
    mode: NodeMode = Field(default=NodeMode.OBSERVE, description="observe: says what it would change, changes nothing; apply: changes it")
    amneziawg_dir: Path = Field(default=Path("/etc/amnezia/amneziawg"), description="Where the link's file and its key, PSK and masking parameters are (awgc.conf, awgc.key, …)")
    firewall_conf: Path = Field(
        default=Path("/etc/exit-firewall.conf"),
        description="The firewall's settings. The firewall script reads /etc/exit-firewall.conf itself: on a server this is that path",
    )
    firewall_script: Path = Field(default=Path("/usr/local/sbin/exit-firewall.sh"), description="The exit's firewall script: `apply` and `remove`")
    rollback_seconds: float = Field(default=120, gt=0, description="A firewall change is kept only if a report reaches control within this time and control reaches SSH from outside; else the previous one is put back")
    poll_timeout_seconds: float = Field(default=90, gt=0, description="How long one long poll may take before it counts as lost (longer than control's own wait)")
    report_seconds: float = Field(default=60, gt=0, description="Seconds between two reports, so control sees the node is alive")
    backoff_seconds: float = Field(default=1, gt=0, description="The first pause after control could not be asked; it doubles on each failure in a row")
    backoff_max_seconds: float = Field(default=60, gt=0, description="The longest pause between two tries")
    stats_timeout_seconds: float = Field(default=3, gt=0, description="How long the stats service has to answer")
    awg: str = Field(default="/usr/bin/awg", min_length=1, description="The awg tool (the host's, mounted): syncconf and the link's counters")
    ip: str = Field(default="ip", min_length=1, description="The ip tool: the default route's device, the link's presence and MTU, its events")
    iptables: str = Field(default="iptables", min_length=1, description="The iptables tool of the image (the exit's own flavour): an edge's jumps into its chains")
    iptables_save: str = Field(default="iptables-save", min_length=1, description="What an edge's chains are now")
    iptables_restore: str = Field(default="iptables-restore", min_length=1, description="An edge's chains written in one go, table by table")
    ipset: str = Field(default="ipset", min_length=1, description="The ipset tool: an edge's home networks and paused users")
    conntrack: str = Field(default="conntrack", min_length=1, description="The conntrack tool: an edge's connections of the other path forgotten when home traffic switches")
    proc_sys: Path = Field(default=Path("/proc/sys"), description="The kernel's settings: an edge checks forwarding and rp_filter, it cannot change them")
    users_kind: str = Field(default="amneziawg", min_length=1, description="The kind of link an edge's users' interface is made as (`ip link add awg0 type …`)")
    users_mtu: int = Field(default=1280, ge=576, le=9000, description="The MTU of an edge's users' interface: the home entry's awg0 has 1280")
    link_fresh_seconds: float = Field(
        default=300, gt=0, description="An edge sends home through the link only while its latest handshake is newer than this (it is renewed every two minutes while control is asked)",
    )
    control_away_seconds: float = Field(default=150, gt=0, description="An edge sends home directly once control has not answered for this long")
    path_check_seconds: float = Field(default=15, gt=0, description="How often an edge looks whether its home traffic must switch between the link and its own WAN")
    fallback_resolver: IPv4Address = Field(default=IPv4Address("1.1.1.1"), description="Where an edge sends its users' DNS while the link is down")
    dns_port: int = Field(default=53, ge=1, le=65535, description="An edge answering the users' name listens here, UDP and TCP, on its own address")
    web_ports: list[int] = Field(default=[80, 443], description="What an edge answering the users' name passes home, TCP, the same port on both sides")
    dns_check_seconds: float = Field(default=20, gt=0, description="Seconds between two looks at the edges' SSH ports (an edge answering the users' name)")
    dns_check_timeout_seconds: float = Field(default=5, gt=0, description="How long an edge's SSH banner may take")


@lru_cache
def get_settings() -> NodeSettings:
    """The settings of this process: read once, the same object for everybody."""
    return NodeSettings()  # type: ignore[call-arg]   # control_url comes from the environment
