"""Everything the control service is told from outside (.env, or the container's environment)."""
from __future__ import annotations

from functools import lru_cache
from ipaddress import IPv4Address
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from awgscale.watch.places import DEFAULT_DIR


class ControlSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONTROL_", env_file=".env", extra="ignore")

    bind: IPv4Address = Field(default=IPv4Address("0.0.0.0"), description="Address the service listens on (the firewall opens its port on the links only)")
    port: int = Field(default=8794, ge=1, le=65535, description="Port the service listens on")
    local_bind: IPv4Address = Field(default=IPv4Address("127.0.0.1"), description="Address of the entry's own door: the exits service signs nodes there, the deploy asks it")
    local_port: int = Field(default=8795, ge=1, le=65535, description="Port of the entry's own door (plain HTTP with a token, loopback)")
    token_file: Path = Field(default=Path("/run/secrets/control-token"), description="File with the bearer token the entry's own door asks for")
    reach_seconds: float = Field(
        default=3,
        gt=0,
        description="How long a connection to an exit's SSH port may take when a report says a firewall is on trial (well under the node's report timeout)",
    )
    links_dir: Path = Field(default=Path("/etc/amnezia/amneziawg"), description="Where the entry's link files live (awgk<N>.conf)")
    cascade_dir: Path = Field(
        default=Path(DEFAULT_DIR),
        validation_alias="CASCADE_DIR",
        description="What the agent compiles: cascade.conf with the EXITS (the same setting as the watch service's)",
    )
    awg: str = Field(default="/usr/bin/awg", min_length=1, description="The awg tool: it derives the entry's public key of a link")
    openssl: str = Field(default="openssl", min_length=1, description="The openssl tool: it makes the CA and signs the nodes' requests")
    dsn: str = Field(default="host=127.0.0.1 port=5432 dbname=vpn user=vpn connect_timeout=3", description="Where the database is, without the password")
    db_password_file: Path = Field(default=Path("/run/secrets/db-password"), description="File with the database password")
    state_file: Path | None = Field(default=None, description="Keep the exits and the reports in this file instead of the database (the tests)")
    stats_port: int = Field(
        default=9101,
        ge=1,
        le=65535,
        validation_alias="EXITS_STATS_PORT",
        description="Where an exit's stats service listens, inside its link: the exits service's own setting, so the two never differ",
    )
    users_conf: Path | None = Field(
        default=None,
        validation_alias="EXITS_CLIENT_CONF",
        description="The users' tunnel file an edge's users' interface is compiled from; by default <CLIENT_IF>.conf in the links' directory "
        "(the exits service's own setting, so the two never differ)",
    )
    app_api_port: int = Field(default=8088, ge=1, le=65535, description="Where the app API answers on the entry's users' address (Traefik's entrypoint): an edge forwards it home")
    ca_key: Path = Field(default=Path("/pki/ca.key"), description="The CA's private key (made by ca-init; mounted in no other container)")
    ca_cert: Path = Field(default=Path("/pki/ca.crt"), description="The CA's certificate: the nodes' certificates are checked against it")
    server_key: Path = Field(default=Path("/pki/control.key"), description="The service's own private key (made by ca-init)")
    server_cert: Path = Field(default=Path("/pki/control.crt"), description="The service's own certificate, signed by the CA (made by ca-init)")
    ca_days: int = Field(default=3650, ge=1, description="Days the CA's certificate is valid")
    cert_days: int = Field(default=825, ge=1, description="Days a certificate signed by the CA is valid")
    dns_zones: str = Field(
        default="",
        validation_alias="GEODNS_ZONES",
        description="The names the geo DNS answers, space separated, the users' name (DOMAIN) first; empty: no geo DNS",
    )
    dns_home: IPv4Address | None = Field(default=None, validation_alias="GEODNS_HOME", description="The home entry's public address the name answers")
    dns_nameservers: str = Field(
        default="",
        validation_alias="GEODNS_NAMESERVERS",
        description="The names of the servers the zones are delegated to, space separated (their A records live in the parent zone)",
    )
    poll_seconds: float = Field(default=60, gt=0, description="How long GET /v1/state waits for a new version before it answers 304")
    compile_seconds: float = Field(default=15, gt=0, description="Seconds between two compiles of the nodes' states")


    @property
    def zones(self) -> list[str]:
        return [name.strip(".").lower() for name in self.dns_zones.split()]

    @property
    def nameservers(self) -> list[str]:
        return [name.strip(".").lower() for name in self.dns_nameservers.split()]

    @field_validator("dns_home", mode="before")
    @classmethod
    def _no_home_when_empty(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("users_conf", mode="before")
    @classmethod
    def _unset_when_empty(cls, value: object) -> object:
        """EXITS_CLIENT_CONF= (as .env.example has it) is not the current directory: it is the default."""
        return None if value == "" else value


@lru_cache
def get_settings() -> ControlSettings:
    """The settings of this process: read once, the same object for everybody."""
    return ControlSettings()
