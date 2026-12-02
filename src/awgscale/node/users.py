"""The users' interface of an edge (awg0): the home entry's port, masking and peers, with the home entry's private key
that the exits service puts on the edge (awg0.key beside the link's key); the key is never in a state.

The node makes the interface itself — nothing in its container can start awg-quick or a systemd unit — and makes it
again at every start from the state it kept, so it comes back after a reboot with the node. Its file (awg0.conf) is
what `awg setconf` takes, no awg-quick keys; the kernel is changed by `awg syncconf`, peers and all, without a restart.

The interface holds no address. 172.16.17.1 is the home entry's: what the users send there (DNS, the app API) must be
routed into the link, and an address of the edge's own would take it in locally. `172.16.17.0/24 dev awg0` routes the
replies to the users. An interface the node made carries the alias `awgscale-edge`: one without it is someone else's
and is neither changed nor removed."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Network
from pathlib import Path

from awgscale.control.models import UsersState
from awgscale.core.ashell import AsyncRunner

from .errors import ApplyFailed
from .files import read_text, write_atomic
from .link import CONF_SUFFIX, ERROR_LENGTH, KEY_SHOWN, SecretFile, strip
from .settings import NodeSettings

TITLE_COMMENT = "# The users' interface of this edge: written and brought up by the node agent (awgscale-node)."
OWNER_ALIAS = "awgscale-edge"
PEER_SECTION = "[peer]"
INTERFACE_SECTION = "[interface]"
UP_FLAG = "UP"

# A line of `ip -o link show awg0`:
#     9: awg0: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1280 qdisc noqueue state UNKNOWN mode DEFAULT group default qlen 1000\    link/none \    alias awgscale-edge
LINK_LINE_RE = re.compile(
    r"""
    ^\d+:\s\S+?:\s              # 9: awg0:
    <(?P<flags>[A-Z_,]*)>       # <POINTOPOINT,NOARP,UP,LOWER_UP>
    .*?\bmtu\s(?P<mtu>\d+)      # mtu 1280
    (?:.*\balias\s(?P<alias>\S+))?   # alias awgscale-edge
    """,
    re.VERBOSE,
)


class InterfaceKey(StrEnum):
    """Keys of [Interface] whose change a line names (lower case, as compared)."""

    PRIVATE_KEY = "privatekey"
    LISTEN_PORT = "listenport"


class PeerKey(StrEnum):
    """Keys of [Peer] (lower case, as compared)."""

    PUBLIC_KEY = "publickey"
    PRESHARED_KEY = "presharedkey"
    ALLOWED_IPS = "allowedips"


def render(users: UsersState, private_key: str) -> str:
    """The users' file: the server's key and port, the masking parameters word for word, a peer per device."""
    lines = [
        TITLE_COMMENT,
        "[Interface]",
        f"PrivateKey = {private_key}",
        f"ListenPort = {users.listen_port}",
        *(f"{name} = {value}" for name, value in users.masking.model_dump(by_alias=True).items()),
    ]
    for peer in users.peers:
        lines += [
            "",
            "[Peer]",
            f"PublicKey = {peer.public_key}",
            f"PresharedKey = {peer.preshared_key.get_secret_value()}",
            f"AllowedIPs = {', '.join(str(network) for network in peer.allowed_ips)}",
        ]
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class Sections:
    """A users' file read back: its [Interface] keys, and each peer's keys by its public key."""

    interface: dict[str, str]
    peers: dict[str, dict[str, str]]

    @classmethod
    def read(cls, text: str) -> Sections:
        interface: dict[str, str] = {}
        peers: dict[str, dict[str, str]] = {}
        section: dict[str, str] | None = None
        peer_blocks: list[dict[str, str]] = []
        for line in text.splitlines():
            meaning = line.split("#", 1)[0].strip()
            if meaning.lower() == INTERFACE_SECTION:
                section = interface
            elif meaning.lower() == PEER_SECTION:
                section = {}
                peer_blocks.append(section)
            elif "=" in meaning and section is not None:
                key, value = meaning.split("=", 1)
                section[key.strip().lower()] = value.strip()
        for block in peer_blocks:
            peers[block.get(PeerKey.PUBLIC_KEY, "")] = block
        return cls(interface=interface, peers=peers)


def describe(interface: str, current: str | None, text: str, present: bool) -> list[str]:
    """The changes from the file `current` (the interface `present` or not) to `text`, in short words; never a key."""
    changes: list[str] = []
    if not present:
        changes.append(f"пользователи: +интерфейс {interface}")
    after = Sections.read(text)
    before = Sections.read(current) if current is not None else Sections(interface={}, peers={})
    if current is None and present:
        changes.append(f"пользователи: {interface}{CONF_SUFFIX} записан")
    if current is not None:
        if before.interface.get(InterfaceKey.PRIVATE_KEY) != after.interface.get(InterfaceKey.PRIVATE_KEY):
            changes.append("пользователи: ключ сервера изменён")
        if before.interface.get(InterfaceKey.LISTEN_PORT) != after.interface.get(InterfaceKey.LISTEN_PORT):
            changes.append(f"пользователи: порт {before.interface.get(InterfaceKey.LISTEN_PORT, '—')} → {after.interface.get(InterfaceKey.LISTEN_PORT)}")
        masking_before = {key: value for key, value in before.interface.items() if key not in (InterfaceKey.PRIVATE_KEY, InterfaceKey.LISTEN_PORT)}
        masking_after = {key: value for key, value in after.interface.items() if key not in (InterfaceKey.PRIVATE_KEY, InterfaceKey.LISTEN_PORT)}
        if masking_before != masking_after:
            changes.append("пользователи: параметры маскировки изменены")
    added = [key for key in after.peers if key not in before.peers]
    removed = [key for key in before.peers if key not in after.peers]
    changed = [key for key in after.peers if key in before.peers and after.peers[key] != before.peers[key]]
    if added:
        changes.append(f"пиры: +{len(added)}")
    if removed:
        changes.append(f"пиры: −{len(removed)} ({', '.join(key[:KEY_SHOWN] + '…' for key in removed[:3])})")
    if changed:
        changes.append(f"пиры: изменено {len(changed)}")
    return changes


@dataclass(frozen=True, slots=True)
class LinkSeen:
    """The users' interface as `ip -o link show` gives it."""

    up: bool
    mtu: int
    owned: bool


@dataclass(frozen=True, slots=True)
class UsersChange:
    """What making the users' interface true means: `text` None — it is to go (an exit)."""

    interface: str
    path: Path
    text: str | None
    current: str | None
    seen: LinkSeen | None
    network: IPv4Network | None
    routed: bool
    changes: tuple[str, ...]

    @property
    def removing(self) -> bool:
        return self.text is None


class Users:
    def __init__(self, settings: NodeSettings, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__run = run
        self.__unsynced = True          # the kernel is not known to have the file: the first apply syncs it

    def __path(self, interface: str) -> Path:
        return self.__settings.amneziawg_dir / f"{interface}{CONF_SUFFIX}"

    def __private_key(self, interface: str) -> str:
        """The home entry's key, as the exits service put it on the edge. Raises ApplyFailed."""
        path = self.__settings.amneziawg_dir / f"{interface}{SecretFile.KEY.value}"
        try:
            text = path.read_text().strip()
        except OSError:
            text = ""
        if not text:
            raise ApplyFailed(f"{path.name} нет или он пуст: ключ сервера пользователей кладёт на edge сервис выходов — ничего не применено")
        return text

    def __current(self, path: Path) -> str | None:
        try:
            return read_text(path)
        except OSError as e:
            raise ApplyFailed(f"{path.name} не читается: {e}") from None

    async def __seen(self, interface: str) -> LinkSeen | None:
        found = await self.__run([self.__settings.ip, "-o", "link", "show", interface])
        if not found.ok:
            return None
        match = LINK_LINE_RE.match(found.out.strip())
        if match is None:
            raise ApplyFailed(f"ip link show {interface}: ответ не разобран: {found.out[:ERROR_LENGTH]!r}")
        return LinkSeen(up=UP_FLAG in match["flags"].split(","), mtu=int(match["mtu"]), owned=match["alias"] == OWNER_ALIAS)

    async def __routed(self, interface: str, network: IPv4Network) -> bool:
        found = await self.__run([self.__settings.ip, "-4", "route", "show", "exact", str(network)])
        return found.ok and f"dev {interface}" in found.out

    async def plan(self, users: UsersState) -> UsersChange:
        """What making `users` true would change. Reads only. Raises ApplyFailed (the key missing, an awg0 of someone else)."""
        path = self.__path(users.interface)
        text = render(users, self.__private_key(users.interface))
        current = self.__current(path)
        seen = await self.__seen(users.interface)
        if seen is not None and not seen.owned:
            raise ApplyFailed(f"на сервере уже есть {users.interface}, и его сделал не узел (нет alias {OWNER_ALIAS}): он не трогается")
        network = users.address.network
        routed = seen is not None and await self.__routed(users.interface, network)
        changes = describe(users.interface, current, text, seen is not None)
        if seen is not None and seen.mtu != self.__settings.users_mtu:
            changes.append(f"пользователи: MTU {seen.mtu} → {self.__settings.users_mtu}")
        if seen is not None and not seen.up:
            changes.append(f"пользователи: {users.interface} включён")
        if not routed:
            changes.append(f"маршруты: +{network} → {users.interface}")
        return UsersChange(
            interface=users.interface, path=path, text=text, current=current, seen=seen, network=network, routed=routed, changes=tuple(changes),
        )

    async def plan_removal(self, interface: str) -> UsersChange:
        """What taking the users' interface away would change (an edge that becomes an exit). Reads only."""
        path = self.__path(interface)
        current = self.__current(path)
        if current is not None and not current.startswith(TITLE_COMMENT):
            current = None                                          # not the node's file: it stays
        seen = await self.__seen(interface)
        if seen is not None and not seen.owned:
            seen = None                                             # not the node's interface: it stays
        changes = [f"пользователи: −интерфейс {interface}"] if seen is not None else []
        if current is not None:
            changes.append(f"пользователи: −{interface}{CONF_SUFFIX}")
        return UsersChange(interface=interface, path=path, text=None, current=current, seen=seen, network=None, routed=False, changes=tuple(changes))

    async def __ip(self, *arguments: str) -> None:
        done = await self.__run([self.__settings.ip, *arguments])
        if not done.ok:
            raise ApplyFailed(f"ip {' '.join(arguments)}: {done.err[:ERROR_LENGTH]}")

    async def apply(self, change: UsersChange) -> None:
        """The interface made, synced, switched on and routed — or taken away. Raises ApplyFailed."""
        if change.removing:
            await self.__remove(change)
            return
        assert change.text is not None and change.network is not None
        if change.text != change.current:
            try:
                write_atomic(change.path, change.text)
            except OSError as e:
                raise ApplyFailed(f"{change.path.name} не записан: {e}") from None
            self.__unsynced = True
        seen = change.seen
        if seen is None:
            await self.__ip("link", "add", change.interface, "type", self.__settings.users_kind)
            await self.__ip("link", "set", "dev", change.interface, "alias", OWNER_ALIAS)
            self.__unsynced = True
        if self.__unsynced:
            synced = await self.__run([self.__settings.awg, "syncconf", change.interface, "/dev/stdin"], strip(change.text))   # through stdin, never a file
            if not synced.ok:
                raise ApplyFailed(f"awg syncconf {change.interface}: {synced.err[:ERROR_LENGTH]}")
            self.__unsynced = False
        if seen is None or seen.mtu != self.__settings.users_mtu or not seen.up:
            await self.__ip("link", "set", "dev", change.interface, "mtu", str(self.__settings.users_mtu), "up")
        if seen is None or not change.routed:
            await self.__ip("-4", "route", "replace", str(change.network), "dev", change.interface)

    async def __remove(self, change: UsersChange) -> None:
        if change.seen is not None:
            await self.__ip("link", "del", "dev", change.interface)
        if change.current is not None:
            try:
                change.path.unlink(missing_ok=True)
            except OSError as e:
                raise ApplyFailed(f"{change.path.name} не удалён: {e}") from None
        self.__unsynced = True
