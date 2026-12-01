"""Everything the node agent is told from outside (.env, or the container's environment)."""
from __future__ import annotations

from functools import lru_cache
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


@lru_cache
def get_settings() -> NodeSettings:
    """The settings of this process: read once, the same object for everybody."""
    return NodeSettings()  # type: ignore[call-arg]   # control_url comes from the environment
