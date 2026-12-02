"""The exit's side of its link (awgc): its file rendered exactly as exits/remote/link.sh renders it, and changed
in the kernel by `awg syncconf` — no restart, no dropped link. The private key, the PSK and the masking
parameters are the exit's own, read from its disk; they are never in a state.

The node never brings the interface up itself: awg-quick@awgc on the host does (at boot, from the same file),
and its PostUp rules (forwarding, NAT into the server's WAN) belong to that unit. With the interface missing
the file is still written and the error reported; the node tries again when the interface appears.

On an edge the entry's peer may send from anywhere (the replies of the home networks, of its DNS and app API to
the users): `AllowedIPs = 0.0.0.0/0`, with `Table = off` so that awg-quick never makes it the server's default
route — the edge's own rules send only what they mark into the link. An exit's file is what link.sh writes."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from ipaddress import IPv4Network
from pathlib import Path

from awgscale.control.models import LinkState
from awgscale.core.ashell import AsyncRunner
from awgscale.tunnel.conf import QUICK_KEYS

from .errors import ApplyFailed, LinkMissing
from .files import read_text, write_atomic
from .settings import NodeSettings

TITLE_COMMENT = "# Dedicated cascade tunnel: the entry server is the only peer."
FORWARD_COMMENT = "# Docker sets the FORWARD policy to DROP, so this traffic is accepted explicitly."
TUNNEL_MSS = 1240
ERROR_LENGTH = 200
KEY_SHOWN = 8                   # characters of a public key shown in a change
INTERFACE_SECTION = "[interface]"
NEVER = 0                       # `awg show … latest-handshakes` of a peer that never shook hands
CONF_SUFFIX = ".conf"
PEER_FIELDS = 2                 # `awg show … latest-handshakes`: key, moment
TRANSFER_FIELDS = 3             # `awg show … transfer`: key, received, sent
TABLE_OFF = "Table = off"       # an edge's link: awg-quick makes no route of its AllowedIPs
ANYWHERE = IPv4Network("0.0.0.0/0")

# The device of the default route in `ip -4 route show default`:   default via 203.0.113.1 dev eth0 proto static
WAN_RE = re.compile(
    r"""
    \bdev\s
    (?P<device>\S+)             # eth0
    """,
    re.VERBOSE,
)


class SecretFile(StrEnum):
    """The exit's own files beside the link's (link.sh makes them once)."""

    KEY = ".key"
    PRESHARED = ".psk"
    PARAMS = ".params"


class ConfKey(StrEnum):
    """Keys of the link's file whose values a change may show (lower case, as compared)."""

    ADDRESS = "address"
    LISTEN_PORT = "listenport"
    MTU = "mtu"
    TABLE = "table"
    PUBLIC_KEY = "publickey"
    ALLOWED_IPS = "allowedips"
    POST_UP = "postup"
    POST_DOWN = "postdown"


SHOWN = frozenset({ConfKey.ADDRESS, ConfKey.LISTEN_PORT, ConfKey.MTU, ConfKey.TABLE, ConfKey.ALLOWED_IPS})
NOT_LIVE = frozenset({ConfKey.ADDRESS, ConfKey.TABLE, ConfKey.POST_UP, ConfKey.POST_DOWN})      # syncconf does not touch them


@dataclass(frozen=True, slots=True)
class LinkSecrets:
    """The texts link.sh puts into the file, as `$(cat …)` gives them: without the newlines at the end."""

    private_key: str
    preshared_key: str
    params: str

    @classmethod
    def read(cls, directory: Path, interface: str) -> LinkSecrets:
        """Raises ApplyFailed when one is missing: the exits service's link step makes them, never the node."""
        texts: dict[SecretFile, str] = {}
        for secret in SecretFile:
            path = directory / f"{interface}{secret.value}"
            try:
                text = path.read_text().rstrip("\n")
            except OSError:
                text = ""
            if not text.strip():
                raise ApplyFailed(f"{path.name} нет или он пуст: его делает шаг «Туннель» сервиса выходов")
            texts[secret] = text
        return cls(private_key=texts[SecretFile.KEY], preshared_key=texts[SecretFile.PRESHARED], params=texts[SecretFile.PARAMS])


class Hook(StrEnum):
    """Which of link.sh's two lines of rules: put in when the interface comes up, or taken out when it goes."""

    UP = "up"
    DOWN = "down"


def forwarding(hook: Hook, link: LinkState, wan: str) -> str:
    """link.sh's PostUp (`-I … 1`, `-A`) or PostDown (`-D`) rules, word for word."""
    insert = "-I" if hook is Hook.UP else "-D"
    insert_first = " 1" if hook is Hook.UP else ""
    append = "-A" if hook is Hook.UP else "-D"
    network = link.address.network
    return "; ".join((
        f"iptables {insert} FORWARD{insert_first} -i %i -j ACCEPT",
        f"iptables {insert} FORWARD{insert_first} -o %i -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        f"iptables -t nat {append} POSTROUTING -s {network} -o {wan} -j MASQUERADE",
        f"iptables -t mangle {append} FORWARD -o %i -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss {TUNNEL_MSS}",
        f"iptables -t mangle {append} FORWARD -i %i -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss {TUNNEL_MSS}",
    ))


def edge_form(link: LinkState) -> LinkState:
    """The link of an edge: its peer, the entry, may send from anywhere."""
    peers = [peer.model_copy(update={"allowed_ips": [ANYWHERE]}) for peer in link.peers]
    return link.model_copy(update={"peers": peers})


def render(link: LinkState, secrets: LinkSecrets, wan: str, edge: bool = False) -> str:
    """The link's file, byte for byte what link.sh writes for the same key, PSK, parameters, port and WAN. An edge's
    (`edge`): its peer's AllowedIPs 0.0.0.0/0 and `Table = off` after the MTU, the rest the same."""
    if edge:
        link = edge_form(link)
    lines = [
        TITLE_COMMENT,
        "[Interface]",
        f"PrivateKey = {secrets.private_key}",
        f"Address = {link.address}",
        f"ListenPort = {link.listen_port}",
        f"MTU = {link.mtu}",
        *([TABLE_OFF] if edge else []),
        secrets.params,
        FORWARD_COMMENT,
        f"PostUp = {forwarding(Hook.UP, link, wan)}",
        f"PostDown = {forwarding(Hook.DOWN, link, wan)}",
    ]
    for peer in link.peers:
        lines += [
            "",
            "[Peer]",
            f"PublicKey = {peer.public_key}",
            f"PresharedKey = {secrets.preshared_key}",
            f"AllowedIPs = {', '.join(str(network) for network in peer.allowed_ips)}",
        ]
    return "\n".join(lines) + "\n"


def strip(text: str) -> str:
    """What `awg-quick strip` gives: every line but awg-quick's own keys of [Interface] (what syncconf is given)."""
    kept: list[str] = []
    section = None
    for line in text.splitlines():
        meaning = line.split("#", 1)[0].strip()
        if meaning.startswith("[") and meaning.endswith("]"):
            section = meaning.lower()
        key = meaning.split("=", 1)[0].strip().lower() if "=" in meaning else ""
        if section == INTERFACE_SECTION and key in QUICK_KEYS:
            continue
        kept.append(line)
    return "\n".join(kept) + "\n"


def values(text: str) -> dict[str, list[str]]:
    """Every key of the file (lower case) with its values, in order; comments do not count."""
    found: dict[str, list[str]] = {}
    for line in text.splitlines():
        meaning = line.split("#", 1)[0].strip()
        if "=" in meaning:
            key, value = meaning.split("=", 1)
            found.setdefault(key.strip().lower(), []).append(value.strip())
    return found


def names(text: str) -> dict[str, str]:
    """Each key of the file as it is written, by its lower case."""
    written: dict[str, str] = {}
    for line in text.splitlines():
        meaning = line.split("#", 1)[0]
        if "=" in meaning:
            key = meaning.split("=", 1)[0].strip()
            written[key.lower()] = key
    return written


@dataclass(frozen=True, slots=True)
class LinkChange:
    """What applying a link means here: the file it must be, what it is, and the changes in short words."""

    interface: str
    path: Path
    text: str
    current: str | None
    changes: tuple[str, ...]
    mtu: int
    mtu_changed: bool

    @property
    def changed(self) -> bool:
        return self.text != self.current


def describe(interface: str, current: str | None, text: str) -> tuple[list[str], bool]:
    """The changes from `current` to `text`, in short words (never a secret's value), and whether the MTU is one."""
    if current is None:
        return [f"link: {interface}{CONF_SUFFIX} written"], False
    if current == text:
        return [], False
    before = values(current)
    after = values(text)
    written = names(text) | names(current)
    changes: list[str] = []
    for key in [*after, *(name for name in before if name not in after)]:           # in the order of the new file
        if before.get(key) == after.get(key):
            continue
        late = " (after awg-quick@awgc restarts)" if key in NOT_LIVE else ""
        if key in SHOWN:
            changes.append(f"link: {written.get(key, key)} {', '.join(before.get(key, [])) or '—'} → {', '.join(after.get(key, [])) or '—'}{late}")
        elif key == ConfKey.PUBLIC_KEY:
            old = ", ".join(value[:KEY_SHOWN] + "…" for value in before.get(key, [])) or "—"
            new = ", ".join(value[:KEY_SHOWN] + "…" for value in after.get(key, [])) or "—"
            changes.append(f"link: peer {old} → {new}")
        else:
            changes.append(f"link: {written.get(key, key)} changed{late}")
    if not changes:
        changes.append(f"link: {interface}{CONF_SUFFIX} differs")
    return changes, before.get(ConfKey.MTU) != after.get(ConfKey.MTU)


@dataclass(frozen=True, slots=True)
class LinkCounters:
    """How the link is doing: since its latest handshake, and the bytes it carried."""

    handshake_age_seconds: float | None
    received_bytes: int
    sent_bytes: int


async def wan_device(run: AsyncRunner, ip: str) -> str:
    """The device of the default route: link.sh's `ip -4 route show default | grep -oP 'dev \\K\\S+' | head -1`.
    Raises ApplyFailed."""
    found = await run([ip, "-4", "route", "show", "default"])
    match = WAN_RE.search(found.out) if found.ok else None
    if match is None:
        raise ApplyFailed("на сервере нет маршрута по умолчанию: трафик связи некуда выпускать")
    return match["device"]


class Link:
    def __init__(self, settings: NodeSettings, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__run = run
        self.__unsynced = True          # the kernel is not known to have the file: the first apply syncs it

    async def plan(self, link: LinkState, edge: bool = False) -> LinkChange:
        """What applying `link` would change (`edge`: in an edge's form). Reads only. Raises ApplyFailed."""
        directory = self.__settings.amneziawg_dir
        secrets = LinkSecrets.read(directory, link.interface)
        text = render(link, secrets, await wan_device(self.__run, self.__settings.ip), edge)
        path = directory / f"{link.interface}{CONF_SUFFIX}"
        try:
            current = read_text(path)
        except OSError as e:
            raise ApplyFailed(f"{path.name} не читается: {e}") from None
        changes, mtu_changed = describe(link.interface, current, text)
        return LinkChange(
            interface=link.interface, path=path, text=text, current=current, changes=tuple(changes), mtu=link.mtu, mtu_changed=mtu_changed,
        )

    async def there(self, interface: str) -> bool:
        return (await self.__run([self.__settings.ip, "link", "show", interface])).ok

    async def apply(self, change: LinkChange) -> None:
        """The file written when it differs, then the kernel given it. Raises ApplyFailed (LinkMissing: the file
        is written, the interface is not there)."""
        if change.changed:
            try:
                write_atomic(change.path, change.text)
            except OSError as e:
                raise ApplyFailed(f"{change.path.name} не записан: {e}") from None
            self.__unsynced = True
        if not await self.there(change.interface):
            raise LinkMissing(f"интерфейса {change.interface} нет: его поднимает awg-quick@{change.interface} на сервере; файл записан")
        if not self.__unsynced:
            return
        synced = await self.__run([self.__settings.awg, "syncconf", change.interface, "/dev/stdin"], strip(change.text))    # through stdin, never a file
        if not synced.ok:
            raise ApplyFailed(f"awg syncconf {change.interface}: {synced.err[:ERROR_LENGTH]}")
        if change.mtu_changed:
            resized = await self.__run([self.__settings.ip, "link", "set", "dev", change.interface, "mtu", str(change.mtu)])
            if not resized.ok:
                raise ApplyFailed(f"MTU {change.interface}: {resized.err[:ERROR_LENGTH]}")
        self.__unsynced = False

    async def counters(self, interface: str, now: datetime) -> LinkCounters:
        """The link's counters as the kernel has them; nothing when it is not there."""
        handshakes = await self.__run([self.__settings.awg, "show", interface, "latest-handshakes"])
        transfer = await self.__run([self.__settings.awg, "show", interface, "transfer"])
        moments = [int(fields[1]) for fields in (line.split() for line in handshakes.out.splitlines()) if len(fields) == PEER_FIELDS and fields[1].isdigit()]
        latest = max(moments, default=NEVER) if handshakes.ok else NEVER
        received = 0
        sent = 0
        for fields in (line.split() for line in transfer.out.splitlines() if transfer.ok):
            if len(fields) == TRANSFER_FIELDS and fields[1].isdigit() and fields[2].isdigit():
                received += int(fields[1])
                sent += int(fields[2])
        return LinkCounters(
            handshake_age_seconds=max(0.0, now.timestamp() - latest) if latest != NEVER else None,
            received_bytes=received,
            sent_bytes=sent,
        )
