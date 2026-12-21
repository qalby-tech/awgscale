"""Who is allowed: the devices' personal codes, and the addresses those codes were seen from.

A code may be closed by hand or past its end: then its device is answered as by any plain resolver
(nothing is sent through the proxy), and the addresses it admitted to the proxy lose that at once.
A code may also limit how many addresses use it within the admission window (allow_hours): one
more is answered plainly too. Only a code that does not exist is refused.
What each code did is counted by day (requests, and the bytes the proxy carried for its
addresses) and kept for usage_days."""
from __future__ import annotations

import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Callable

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from awgscale.core.clock import utc_now
from awgscale.core.dnshost import host_label

from .settings import DnsgateSettings

log = logging.getLogger("awgscale.dnsgate")

Clock = Callable[[], datetime]
UNNAMED = "?"


class Admit(StrEnum):
    """How a DoH request is answered."""

    FULL = "full"          # a working code (or an address that needs none): listed names go through the proxy
    PLAIN = "plain"        # a code closed, over or past its address limit: every name as the plain resolver has it
    REFUSED = "refused"    # no code, or one that does not exist: 404


class Code(BaseModel):
    """A personal code as the agent writes it into the tokens file; the later fields may be missing."""

    name: str = Field(default=UNNAMED, description="The device it belongs to")
    closed: bool = Field(default=False, description="Closed by hand: refused, its counters kept")
    expires: AwareDatetime | None = Field(default=None, description="Until when it works; none: for ever")
    ip_limit: int | None = Field(default=None, ge=1, description="How many addresses may use it within the admission window; none: any")

    def works(self, now: datetime) -> bool:
        return not self.closed and (self.expires is None or self.expires > now)


class Device(BaseModel):
    """What is known of a device that used its code (shown in the panel)."""

    ip: str = Field(description="The address its last request came from")
    last: datetime = Field(description="When its last request came")
    queries: int = Field(default=0, ge=0, description="How many requests it has made")
    up: int = Field(default=0, ge=0, description="Bytes the proxy sent on for its addresses")
    down: int = Field(default=0, ge=0, description="Bytes the proxy brought back to its addresses")


class Day(BaseModel):
    """One day (UTC) of a device's use."""

    queries: int = Field(default=0, ge=0, description="DNS requests")
    up: int = Field(default=0, ge=0, description="Bytes sent through the proxy")
    down: int = Field(default=0, ge=0, description="Bytes received through the proxy")


class SavedDevice(BaseModel):
    """A device as the state file holds one: the agent reads this shape."""

    ip: str | None = Field(default=None, description="The address its last request came from")
    last: int | None = Field(default=None, description="Unix time of its last request")
    queries: int = Field(default=0, description="How many requests it has made")
    up: int = Field(default=0, description="Bytes the proxy sent on for its addresses")
    down: int = Field(default=0, description="Bytes the proxy brought back to its addresses")
    ips: dict[str, int] = Field(default_factory=dict, description="Address → Unix time it last used the code, within the admission window")
    days: dict[date, Day] = Field(default_factory=dict, description="Day (UTC) → its use that day, for usage_days")


class SavedState(BaseModel):
    """The state file: the agent reads `allowed` and `seen` from it."""

    allowed: dict[str, float] = Field(default_factory=dict, description="Address → Unix time until which the proxy admits it")
    owners: dict[str, str] = Field(default_factory=dict, description="Address → the device whose code admitted it last")
    seen: dict[str, SavedDevice] = Field(default_factory=dict, description="Device name → what is known of it")
    saved: int = Field(default=0, description="Unix time of the save")


class Admission:
    def __init__(self, settings: DnsgateSettings, clock: Clock = utc_now) -> None:
        self.__settings = settings
        self.__clock = clock
        self.__codes: dict[str, Code] = {}                     # personal code → what it allows
        self.__by_name: dict[str, Code] = {}                   # device name → its code's terms
        self.__by_label: dict[str, str] = {}                   # host label (Private DNS) → personal code
        self.__allowed: dict[str, datetime] = {}               # client address → until when the proxy admits it
        self.__owners: dict[str, str] = {}                     # client address → the device that admitted it last
        self.__seen: dict[str, Device] = {}                    # device name → what is known of it
        self.__ips: dict[str, dict[str, datetime]] = {}        # device name → address → when it last used the code
        self.__days: dict[str, dict[date, Day]] = {}           # device name → day → its use

    # ── the codes ────────────────────────────────────────────────────────────

    def load_codes(self) -> None:
        """Reads the codes again. A file that cannot be read leaves them as they were; a code that does not fit is skipped."""
        try:
            tokens = json.loads(self.__settings.tokens_file.read_text()).get("tokens", {})
            codes: dict[str, Code] = {}
            for code, entry in tokens.items():
                try:
                    codes[code] = Code.model_validate(entry)
                except ValidationError:
                    log.warning("a code of device %s does not fit and is skipped", entry.get("name", UNNAMED) if isinstance(entry, dict) else UNNAMED)
        except (OSError, ValueError, AttributeError):
            return
        self.__codes = codes
        self.__by_name = {entry.name: entry for entry in codes.values()}
        self.__by_label = {host_label(code): code for code in codes}
        log.info("codes loaded: %d", len(self.__codes))

    def code_of_host(self, host: str | None) -> str | None:
        """The personal code a host name of the codes' zone stands for (<label>.<zone>); None for any other name."""
        zone = self.__settings.dot_zone
        if not host or not zone:
            return None
        label, dot, rest = host.lower().rstrip(".").partition(".")
        if not dot or rest != zone:
            return None
        return self.__by_label.get(label)

    def __works(self, name: str | None) -> bool:
        entry = self.__by_name.get(name) if name else None
        return entry is not None and entry.works(self.__clock())

    def __within_limit(self, name: str, entry: Code, ip: str, now: datetime) -> bool:
        """Notes the address; false when it is one more than the code allows within the window."""
        recent = {address: moment for address, moment in self.__ips.get(name, {}).items() if moment + self.__settings.allow_for > now}
        if entry.ip_limit is not None and ip not in recent and len(recent) >= entry.ip_limit:
            self.__ips[name] = recent
            return False
        recent[ip] = now
        self.__ips[name] = recent
        return True

    def __today(self, name: str) -> Day:
        return self.__days.setdefault(name, {}).setdefault(self.__clock().date(), Day())

    # ── asking ───────────────────────────────────────────────────────────────

    def admit(self, ip: str, code: str | None) -> Admit:
        """How this DoH request is answered; a working code also (re)admits its address to the proxy."""
        entry = self.__codes.get(code) if code else None
        now = self.__clock()
        if ip in self.__settings.static_allow and (entry is None or not entry.works(now)):
            return Admit.FULL
        if entry is None:
            return Admit.REFUSED
        if not entry.works(now) or not self.__within_limit(entry.name, entry, ip, now):
            return Admit.PLAIN
        name = entry.name
        self.__allowed[ip] = now + self.__settings.allow_for
        self.__owners[ip] = name
        known = self.__seen.get(name)
        self.__seen[name] = Device(
            ip=ip, last=now, queries=(known.queries if known else 0) + 1, up=known.up if known else 0, down=known.down if known else 0
        )
        self.__today(name).queries += 1
        return Admit.FULL

    def proxy_admits(self, ip: str) -> bool:
        if ip in self.__settings.static_allow:
            return True
        until = self.__allowed.get(ip)
        if until is None or until <= self.__clock():
            return False
        owner = self.__owners.get(ip)
        # an admission saved before owners were kept has none: it stands until it lapses
        return owner is None or self.__works(owner)

    def carried(self, ip: str, up: int, down: int) -> None:
        """Bytes the proxy carried for this address, counted to the device that admitted it last."""
        name = self.__owners.get(ip)
        known = self.__seen.get(name) if name else None
        if name is None or known is None:
            return
        self.__seen[name] = known.model_copy(update={"up": known.up + up, "down": known.down + down})
        today = self.__today(name)
        today.up += up
        today.down += down

    # ── between restarts ─────────────────────────────────────────────────────

    def load_state(self) -> None:
        try:
            saved = SavedState.model_validate_json(self.__settings.state_file.read_text())
        except (OSError, ValidationError):
            return
        now = self.__clock()
        for ip, until_seconds in saved.allowed.items():
            until = datetime.fromtimestamp(until_seconds, UTC)
            if until > now:
                self.__allowed[ip] = until
        self.__owners = {ip: name for ip, name in saved.owners.items() if ip in self.__allowed}
        for name, device in saved.seen.items():
            if device.ip is not None and device.last is not None:
                self.__seen[name] = Device(
                    ip=device.ip, last=datetime.fromtimestamp(device.last, UTC), queries=device.queries, up=device.up, down=device.down
                )
            self.__ips[name] = {ip: datetime.fromtimestamp(moment, UTC) for ip, moment in device.ips.items()}
            self.__days[name] = dict(device.days)

    def __forget_stale(self) -> None:
        now = self.__clock()
        names = set(self.__by_name)
        # what is over, and what a closed, expired or revoked code had admitted
        self.__allowed = {ip: until for ip, until in self.__allowed.items() if until > now and (ip not in self.__owners or self.__works(self.__owners[ip]))}
        self.__owners = {ip: name for ip, name in self.__owners.items() if ip in self.__allowed}
        for gone in [name for name in self.__seen if name not in names]:
            # a revoked code also loses the proxy admission it earned
            self.__allowed.pop(self.__seen[gone].ip, None)
            del self.__seen[gone]
        oldest = now.date() - timedelta(days=self.__settings.usage_days)
        self.__days = {name: {day: use for day, use in days.items() if day > oldest} for name, days in self.__days.items() if name in names}
        self.__ips = {
            name: {ip: moment for ip, moment in ips.items() if moment + self.__settings.allow_for > now}
            for name, ips in self.__ips.items() if name in names
        }

    async def save_state(self) -> None:
        """Forgets what is over or revoked and writes the rest (beside, then moved into place).
        A coroutine, so the scheduler runs it on the event loop, where the admissions are made."""
        self.__forget_stale()
        names = set(self.__seen) | set(self.__days) | set(self.__ips)
        seen: dict[str, SavedDevice] = {}
        for name in names:
            device = self.__seen.get(name)
            seen[name] = SavedDevice(
                ip=device.ip if device else None,
                last=int(device.last.timestamp()) if device else None,
                queries=device.queries if device else 0,
                up=device.up if device else 0,
                down=device.down if device else 0,
                ips={ip: int(moment.timestamp()) for ip, moment in self.__ips.get(name, {}).items()},
                days=self.__days.get(name, {}),
            )
        state = SavedState(
            allowed={ip: until.timestamp() for ip, until in self.__allowed.items()},
            owners=self.__owners,
            seen=seen,
            saved=int(self.__clock().timestamp()),
        )
        path = self.__settings.state_file
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(state.model_dump_json())
            os.replace(temporary, path)
        except OSError:
            pass
