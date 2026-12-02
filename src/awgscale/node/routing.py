"""An edge's routing: what its users send home goes into the link with their own source address, everything else out
of the edge's WAN, masqueraded. In the image's iptables (the exit's own flavour, as node.sh checks) and ipset:

  raw     EDGE-RAW      a paused user's packets dropped as they come in (the home entry's cascade_susp, mirrored)
  mangle  EDGE-MARK     home networks (the set edge_home) and the forwards to the home address: mark 0x300 → table 300,
                        whose only route is `default dev awgc`; the connection carries the mark too
          EDGE-MSS      TCP's segment size within the users' tunnel
  nat     EDGE-DNAT     the link down: DNS to the home address goes to a public resolver
          EDGE-SNAT     the users out of the WAN masqueraded (into the link they are not: the source is kept)
  filter  EDGE-FORWARD  the users out, the replies in, no user to another

Two paths for home traffic, switched by the agent: `link` while the link shakes hands and control answers, `direct`
otherwise — then home networks go out of the WAN like the rest, DNS to the resolver, the app API does not answer.
A connection keeps the path it began on in its conntrack mark (0x300 the link, 0x301 direct); at a switch those of
the old path are forgotten, so that none goes on unmasqueraded out of the WAN or masqueraded into the link.

Every chain begins with a comment rule naming the path and a digest of the chain: what the kernel holds is compared by
it, never by the text iptables-save prints back. The sets are filled beside and swapped in at once."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network

from awgscale.control.models import NodeState, Protocol, RoutingState, UsersState
from awgscale.core.ashell import AsyncRunner

from .errors import ApplyFailed
from .link import ERROR_LENGTH, wan_device
from .settings import NodeSettings

HOME_MARK = 0x300               # a packet (and its connection) from the users to home: routed into the link
DIRECT_MARK = 0x301             # a connection to home that began while the link was down (conntrack only)
HOME_TABLE = 300                # its only route: default dev awgc
RULE_PRIORITY = 3000            # `fwmark 0x300 lookup 300`, before the main table
TUNNEL_MSS = 1240               # the link's own (exits/remote/link.sh)
DNS_PORT = 53
HOME_SET = "edge_home"
PAUSED_SET = "edge_susp"
NEW_SUFFIX = "_new"             # the set filled beside, then swapped in
SET_MAX = 262144                # elements of a set: the home zone is ~8700 networks
DIGEST_SHOWN = 12
COMMENT_WORD = "awgscale-edge"
IPTABLES_WAIT = ("-w", "5")
RP_FILTER_STRICT = 1
FORWARDING_ON = "1"
MAX_COPIES = 16                 # copies of a jump or of the rule taken away at most: a tool that never says "no more" cannot hold the node

# The comment rule at the head of an edge chain in `iptables-save`:   -A EDGE-MARK -m comment --comment "awgscale-edge link 0a1b2c3d4e5f"
COMMENT_RE = re.compile(
    r"""
    ^-A\s(?P<chain>EDGE-[A-Z]+)
    \s-m\scomment\s--comment\s"?awgscale-edge\s
    (?P<path>link|direct)\s
    (?P<digest>[0-9a-f]+)"?$
    """,
    re.VERBOSE,
)
# A table's header in `iptables-save`:   *mangle
TABLE_RE = re.compile(
    r"""
    ^\*(?P<table>[a-z]+)$
    """,
    re.VERBOSE,
)
# A chain's declaration in `iptables-save`:   :EDGE-MARK - [0:0]
CHAIN_RE = re.compile(
    r"""
    ^:(?P<chain>\S+)\s
    """,
    re.VERBOSE,
)
# An element of a set in `ipset save`:   add edge_home 2.56.24.0/22    (a /32 has no mask: add edge_home 77.88.8.8)
SET_ENTRY_RE = re.compile(
    r"""
    ^add\s\S+\s
    (?P<entry>[0-9./]+)
    """,
    re.VERBOSE,
)


class Path(StrEnum):
    """Where home traffic goes now."""

    LINK = "link"
    DIRECT = "direct"


class Table(StrEnum):
    RAW = "raw"
    MANGLE = "mangle"
    NAT = "nat"
    FILTER = "filter"


class Chain(StrEnum):
    RAW = "EDGE-RAW"
    MARK = "EDGE-MARK"
    MSS = "EDGE-MSS"
    DNAT = "EDGE-DNAT"
    SNAT = "EDGE-SNAT"
    FORWARD = "EDGE-FORWARD"


@dataclass(frozen=True, slots=True)
class Jump:
    """A jump from a chain of the kernel's into an edge chain, at its head."""

    table: Table
    builtin: str
    chain: Chain


JUMPS = (
    Jump(Table.RAW, "PREROUTING", Chain.RAW),
    Jump(Table.MANGLE, "PREROUTING", Chain.MARK),
    Jump(Table.MANGLE, "FORWARD", Chain.MSS),
    Jump(Table.NAT, "PREROUTING", Chain.DNAT),
    Jump(Table.NAT, "POSTROUTING", Chain.SNAT),
    Jump(Table.FILTER, "FORWARD", Chain.FORWARD),
)
TABLE_OF = {jump.chain: jump.table for jump in JUMPS}
CHAIN_NAMES = frozenset(chain.value for chain in Chain)


@dataclass(frozen=True, slots=True)
class Rules:
    """The rules of each edge chain, without the comment at its head."""

    chains: dict[Chain, tuple[str, ...]]

    def digest(self, chain: Chain) -> str:
        return hashlib.sha256("\n".join(self.chains[chain]).encode()).hexdigest()[:DIGEST_SHOWN]

    def restore_text(self, path: Path) -> str:
        """What `iptables-restore --noflush` is given: each edge chain declared (emptied) and written again."""
        lines: list[str] = []
        for table in Table:
            chains = [chain for chain in Chain if TABLE_OF[chain] is table]
            lines.append(f"*{table}")
            lines += [f":{chain} - [0:0]" for chain in chains]
            for chain in chains:
                lines.append(f'-A {chain} -m comment --comment "{COMMENT_WORD} {path} {self.digest(chain)}"')
                lines += [f"-A {chain} {rule}" for rule in self.chains[chain]]
            lines.append("COMMIT")
        return "\n".join(lines) + "\n"


def rules(users: UsersState, routing: RoutingState, wan: str, path: Path, resolver: IPv4Address) -> Rules:
    """The edge chains for this path."""
    interface = users.interface
    home = f"{routing.home_address}/32"
    mark: list[str] = []
    dnat: list[str] = []
    if path is Path.LINK:
        mark.append(f"-i {interface} -m set --match-set {HOME_SET} dst -j MARK --set-mark {HOME_MARK:#x}")
        for forward in routing.forwards:
            mark.append(f"-i {interface} -d {home} -p {forward.protocol} -m {forward.protocol} --dport {forward.port} -j MARK --set-mark {HOME_MARK:#x}")
        mark.append(f"-m mark --mark {HOME_MARK:#x} -j CONNMARK --save-mark")
    else:
        mark.append(f"-i {interface} -m set --match-set {HOME_SET} dst -j CONNMARK --set-mark {DIRECT_MARK:#x}")
        for forward in routing.forwards:
            if forward.port != DNS_PORT:
                continue
            mark.append(f"-i {interface} -d {home} -p {forward.protocol} -m {forward.protocol} --dport {forward.port} -j CONNMARK --set-mark {DIRECT_MARK:#x}")
            dnat.append(f"-i {interface} -d {home} -p {forward.protocol} -m {forward.protocol} --dport {forward.port} -j DNAT --to-destination {resolver}")
    clamp = f"-p tcp -m tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss {TUNNEL_MSS}"
    return Rules(chains={
        Chain.RAW: (f"-i {interface} -m set --match-set {PAUSED_SET} src -j DROP",),
        Chain.MARK: tuple(mark),
        Chain.MSS: (f"-o {interface} {clamp}", f"-i {interface} {clamp}"),
        Chain.DNAT: tuple(dnat),
        Chain.SNAT: (f"-s {users.address.network} -o {wan} -j MASQUERADE",),
        Chain.FORWARD: (
            f"-i {interface} -o {interface} -j DROP",
            f"-i {interface} -j ACCEPT",
            f"-o {interface} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        ),
    })


@dataclass(frozen=True, slots=True)
class Kernel:
    """The edge's part of the kernel as it is."""

    comments: dict[Chain, tuple[Path, str]]          # each edge chain there: the path and digest of its comment
    jumps: frozenset[Jump]                            # the jumps there
    home: frozenset[IPv4Network] | None               # the set's networks; None: no set
    paused: frozenset[IPv4Network] | None
    rule: bool                                        # `fwmark 0x300 lookup 300`
    route: str                                        # what table 300 holds

    @property
    def path(self) -> Path | None:
        """The path the kernel's chains are for; None without them."""
        found = {path for path, _ in self.comments.values()}
        return found.pop() if len(found) == 1 else None

    @property
    def anything(self) -> bool:
        return bool(self.comments or self.jumps or self.home is not None or self.paused is not None or self.rule or self.route)


@dataclass(frozen=True, slots=True)
class RoutingChange:
    """What making an edge's routing true means; `rules` None — it is all to go (an exit)."""

    rules: Rules | None
    path: Path | None
    kernel: Kernel
    home: frozenset[IPv4Network]
    paused: frozenset[IPv4Network]
    link: str
    changes: tuple[str, ...]

    @property
    def removing(self) -> bool:
        return self.rules is None


def route_text(link: str) -> str:
    """Table 300 as `ip -4 route show table 300` prints it."""
    return f"default dev {link} scope link"


def set_lines(name: str, kind: str, entries: frozenset[IPv4Network]) -> str:
    """What `ipset restore` is given: the set filled beside it, swapped in, the old one dropped — one step for readers."""
    temporary = name + NEW_SUFFIX
    lines = [
        f"create {temporary} {kind} family inet maxelem {SET_MAX} -exist",
        f"flush {temporary}",
        *(f"add {temporary} {entry}" for entry in sorted(entries)),
        f"create {name} {kind} family inet maxelem {SET_MAX} -exist",
        f"swap {temporary} {name}",
        f"destroy {temporary}",
    ]
    return "\n".join(lines) + "\n"


def counted(prefix: str, before: frozenset[IPv4Network] | None, after: frozenset[IPv4Network]) -> list[str]:
    """`маршруты: +домашние сети (8700)` for a new set, `маршруты: домашние сети +15 −3` for a changed one."""
    if before is None:
        return [f"{prefix} ({len(after)})".replace(": ", ": +", 1)]
    added = len(after - before)
    removed = len(before - after)
    if not added and not removed:
        return []
    return [f"{prefix} +{added} −{removed}"]


class Routing:
    def __init__(self, settings: NodeSettings, run: AsyncRunner) -> None:
        self.__settings = settings
        self.__run = run

    async def __iptables(self, table: Table, *arguments: str) -> bool:
        return (await self.__run([self.__settings.iptables, *IPTABLES_WAIT, "-t", table.value, *arguments])).ok

    async def __set(self, name: str) -> frozenset[IPv4Network] | None:
        found = await self.__run([self.__settings.ipset, "save", name])
        if not found.ok:
            return None
        entries: set[IPv4Network] = set()
        for line in found.out.splitlines():
            match = SET_ENTRY_RE.match(line)
            if match is not None:
                entries.add(IPv4Network(match["entry"]))
        return frozenset(entries)

    async def kernel(self) -> Kernel:
        """The edge's chains, jumps, sets, rule and table as the kernel has them. Raises ApplyFailed."""
        saved = await self.__run([self.__settings.iptables_save])
        if not saved.ok:
            raise ApplyFailed(f"iptables-save: {saved.err[:ERROR_LENGTH]}")
        comments: dict[Chain, tuple[Path, str]] = {}
        jumps: set[Jump] = set()
        wanted = {(jump.table.value, f"-A {jump.builtin} -j {jump.chain}"): jump for jump in JUMPS}
        table = ""
        for line in saved.out.splitlines():
            header = TABLE_RE.match(line)
            if header is not None:
                table = header["table"]
                continue
            comment = COMMENT_RE.match(line)
            if comment is not None and comment["chain"] in CHAIN_NAMES:
                comments[Chain(comment["chain"])] = (Path(comment["path"]), comment["digest"])
                continue
            declared = CHAIN_RE.match(line)
            if declared is not None and declared["chain"] in CHAIN_NAMES:
                comments.setdefault(Chain(declared["chain"]), (Path.LINK, ""))       # declared before its rules: the comment, when there, follows
            jump = wanted.get((table, line.strip()))
            if jump is not None:
                jumps.add(jump)
        rules_found = await self.__run([self.__settings.ip, "-4", "rule", "show"])
        rule = rules_found.ok and any(f"fwmark {HOME_MARK:#x} lookup {HOME_TABLE}" in line for line in rules_found.out.splitlines())
        route = await self.__run([self.__settings.ip, "-4", "route", "show", "table", str(HOME_TABLE)])
        return Kernel(
            comments=comments, jumps=frozenset(jumps), home=await self.__set(HOME_SET), paused=await self.__set(PAUSED_SET), rule=rule,
            route=route.out.strip() if route.ok else "",
        )

    def __kernel_settings(self, link: str) -> None:
        """Forwarding on, and replies from anywhere taken in on the link: the container cannot change either. Raises ApplyFailed."""
        root = self.__settings.proc_sys / "net" / "ipv4"
        try:
            forwarding = (root / "ip_forward").read_text().strip()
        except OSError:
            forwarding = FORWARDING_ON                  # not to be read: not refused for it
        if forwarding != FORWARDING_ON:
            raise ApplyFailed("на сервере выключена пересылка пакетов (net.ipv4.ip_forward = 0): edge не может направлять трафик пользователей")
        strictness: list[int] = []
        for interface in ("all", link):
            try:
                strictness.append(int((root / "conf" / interface / "rp_filter").read_text().strip()))
            except (OSError, ValueError):
                continue
        if max(strictness, default=0) == RP_FILTER_STRICT:
            raise ApplyFailed(f"rp_filter = 1 (строгий) на {link}: ответы из дома пользователям будут отброшены — нужен 2 (net.ipv4.conf.{link}.rp_filter)")

    async def plan(self, state: NodeState, path: Path) -> RoutingChange:
        """What making an edge's routing true for this path would change. Reads only. Raises ApplyFailed."""
        users = state.users
        routing = state.routing
        if users is None or routing is None:
            raise ApplyFailed("у edge в состоянии нет пользователей или маршрутизации")
        link = state.link.interface
        self.__kernel_settings(link)
        wan = await wan_device(self.__run, self.__settings.ip)
        wanted = rules(users, routing, wan, path, self.__settings.fallback_resolver)
        kernel = await self.kernel()
        home = frozenset(routing.home_networks)
        paused = frozenset(IPv4Network(address) for address in users.suspended)
        changes: list[str] = []
        if not kernel.comments:
            changes.append("маршруты: +правила edge")
        else:
            if kernel.path is not path:
                changes.append("маршруты: дом через связь" if path is Path.LINK else "маршруты: дом напрямую (связь недоступна)")
            before = rules(users, routing, wan, kernel.path or path, self.__settings.fallback_resolver)
            if any(kernel.comments.get(chain, (path, ""))[1] != before.digest(chain) for chain in Chain):
                changes.append("маршруты: правила изменены")
        missing = len(JUMPS) - len(kernel.jumps)
        if kernel.comments and missing:
            changes.append(f"маршруты: +переходы в цепочки edge ({missing})")
        changes += counted("маршруты: домашние сети", kernel.home, home)
        changes += counted("пауза: адреса", kernel.paused, paused)
        if not kernel.rule:
            changes.append(f"маршруты: +правило fwmark {HOME_MARK:#x} → таблица {HOME_TABLE}")
        if kernel.route != route_text(link):
            changes.append(f"маршруты: таблица {HOME_TABLE} → {link}")
        return RoutingChange(rules=wanted, path=path, kernel=kernel, home=home, paused=paused, link=link, changes=tuple(changes))

    async def plan_removal(self) -> RoutingChange:
        """What taking an edge's routing away would change (it becomes an exit). Reads only. Raises ApplyFailed."""
        kernel = await self.kernel()
        changes: list[str] = []
        if kernel.comments or kernel.jumps:
            changes.append("маршруты: −правила edge")
        if kernel.home is not None or kernel.paused is not None:
            changes.append("маршруты: −наборы edge")
        if kernel.rule or kernel.route:
            changes.append(f"маршруты: −правило и таблица {HOME_TABLE}")
        return RoutingChange(rules=None, path=None, kernel=kernel, home=frozenset(), paused=frozenset(), link="", changes=tuple(changes))

    async def __restore_sets(self, change: RoutingChange) -> None:
        text = ""
        if change.kernel.home != change.home:
            text += set_lines(HOME_SET, "hash:net", change.home)
        if change.kernel.paused != change.paused:
            text += set_lines(PAUSED_SET, "hash:net", change.paused)
        if not text:
            return
        done = await self.__run([self.__settings.ipset, "restore"], text)
        if not done.ok:
            raise ApplyFailed(f"ipset restore: {done.err[:ERROR_LENGTH]}")

    async def apply(self, change: RoutingChange) -> None:
        """The sets, then the chains (each table in one go), the jumps, the rule and the table — or all taken away.
        At a switch of the path the connections of the old one are forgotten. Raises ApplyFailed."""
        if change.removing:
            await self.__remove(change.kernel)
            return
        assert change.rules is not None and change.path is not None
        await self.__restore_sets(change)
        rules_now = change.rules
        if any(change.kernel.comments.get(chain) != (change.path, rules_now.digest(chain)) for chain in Chain):
            done = await self.__run([self.__settings.iptables_restore, *IPTABLES_WAIT, "--noflush"], rules_now.restore_text(change.path))
            if not done.ok:
                raise ApplyFailed(f"iptables-restore: {done.err[:ERROR_LENGTH]}")
        old = change.kernel.path
        if old is not None and old is not change.path:
            await self.forget(DIRECT_MARK if change.path is Path.LINK else HOME_MARK)
        for jump in JUMPS:
            if jump not in change.kernel.jumps and not await self.__iptables(jump.table, "-I", jump.builtin, "1", "-j", jump.chain):
                raise ApplyFailed(f"iptables -t {jump.table} -I {jump.builtin} -j {jump.chain} не поставлен")
        if not change.kernel.rule:
            done = await self.__run([self.__settings.ip, "-4", "rule", "add", "fwmark", f"{HOME_MARK:#x}", "lookup", str(HOME_TABLE), "priority", str(RULE_PRIORITY)])
            if not done.ok:
                raise ApplyFailed(f"ip rule fwmark {HOME_MARK:#x}: {done.err[:ERROR_LENGTH]}")
        if change.kernel.route != route_text(change.link):
            done = await self.__run([self.__settings.ip, "-4", "route", "replace", "default", "dev", change.link, "table", str(HOME_TABLE)])
            if not done.ok and change.path is Path.LINK:          # direct (the link gone with awg-quick@awgc): nothing is marked into it
                raise ApplyFailed(f"ip route table {HOME_TABLE}: {done.err[:ERROR_LENGTH]}")

    async def forget(self, mark: int) -> None:
        """The connections of a path dropped from conntrack: their next packet takes the path of now (`-D` with none
        to drop is not an error)."""
        await self.__run([self.__settings.conntrack, "-D", "--mark", f"{mark:#x}"])

    async def __remove(self, kernel: Kernel) -> None:
        for jump in JUMPS:
            for _ in range(MAX_COPIES):
                if not await self.__iptables(jump.table, "-D", jump.builtin, "-j", jump.chain):
                    break
        for chain in kernel.comments:
            table = TABLE_OF[chain]
            await self.__iptables(table, "-F", chain)
            if not await self.__iptables(table, "-X", chain):
                raise ApplyFailed(f"цепочка {chain} не удалена")
        for _ in range(MAX_COPIES):
            if not (await self.__run([self.__settings.ip, "-4", "rule", "del", "fwmark", f"{HOME_MARK:#x}", "lookup", str(HOME_TABLE)])).ok:
                break
        await self.__run([self.__settings.ip, "-4", "route", "flush", "table", str(HOME_TABLE)])
        for name in (HOME_SET, PAUSED_SET, HOME_SET + NEW_SUFFIX, PAUSED_SET + NEW_SUFFIX):
            await self.__run([self.__settings.ipset, "destroy", name])
        await self.forget(HOME_MARK)
        await self.forget(DIRECT_MARK)
