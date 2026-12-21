"""Everything the entry's responder is told from outside (.env, or the container's environment)."""
from __future__ import annotations

from functools import lru_cache
from ipaddress import IPv4Address
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GeodnsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GEODNS_", env_file=".env", extra="ignore")

    bind: IPv4Address = Field(description="The entry's public address: the responder listens there only (AdGuard and resolved hold other :53)")
    port: int = Field(default=53, ge=1, le=65535, description="The port it listens on, UDP and TCP")
    control_url: str = Field(default="http://127.0.0.1:8795", pattern=r"^http://[^/]+$", description="Control's own door on the entry (loopback)")
    control_token_file: Path = Field(default=Path("/run/secrets/control-token"), description="File with the bearer token control's own door asks for")
    refresh_seconds: float = Field(default=60, gt=0, description="Seconds between two looks at the name as control compiled it")
    check_seconds: float = Field(default=20, gt=0, description="Seconds between two looks at the edges' SSH ports")
    check_timeout_seconds: float = Field(default=5, gt=0, description="How long an edge's SSH banner may take")
    own_zone: str = Field(default="", description="A zone delegated to this entry alone: the smart-DNS codes' host names (DOT_ZONE); empty: none")
    own_nameserver: str = Field(default="", description="The name the own zone is delegated to (this entry's), for its NS and SOA")
    challenge_port: int = Field(default=8796, ge=1, le=65535, description="Loopback port of the door Traefik hands its ACME DNS-01 values in at")


@lru_cache
def get_settings() -> GeodnsSettings:
    """The settings of this process: read once, the same object for everybody."""
    return GeodnsSettings()  # type: ignore[call-arg]       # bind comes from the environment
