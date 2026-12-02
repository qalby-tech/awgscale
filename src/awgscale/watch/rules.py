"""The rules themselves, as text and as numbers: what is marked, which table it leaves through,
who is pinned where. Pure — nothing here touches the kernel. Standard library only."""
from __future__ import annotations

from dataclasses import replace
from enum import IntEnum
from typing import Collection, Iterable, Mapping, Sequence

from .conf import CascadeConf, RouteMode
from .tools import IP_RE

CHAIN = "CASCADE"
SCOPED_CHAIN = "CASCADE-SCOPED"      # the rules for some groups (watch/scoped.py): loaded by itself, never flushed here
DIRECT_CHAIN = "CASCADE-DIRECT"      # sent directly by such a rule: a mark of its own, kept with the connection
NAT_CHAIN = "CASCADE-NAT"
EDGE_CHAIN = "CASCADE-EDGE"          # mangle: a user's connection that came in on an exit link keeps that link (connmark)
EDGE_BACK_CHAIN = "CASCADE-EDGE-BACK"        # mangle: its replies take the link's mark, so they are routed back into it
EDGE_FORWARD_CHAIN = "CASCADE-EDGE-FWD"      # filter: what such a connection may reach through this server
EDGE_INPUT_CHAIN = "CASCADE-EDGE-IN"         # filter: what of this server such a connection may reach
LINK_IFACES = "awgk+"        # every link to an exit, as the links service names them
DNS_PORT = 53
APP_API_PORT = 8088
# what a user of an edge reaches on this server's tunnel address, as a user of its own tunnel does: DNS, the app API
EDGE_LOCAL_SERVICES = (("udp", DNS_PORT), ("tcp", DNS_PORT), ("tcp", APP_API_PORT))
PEER_CHAIN = "CASCADE-PEERS"
TUNNEL_MSS = 1240            # exit tunnels have MTU 1280
BLACKHOLE_METRIC = "1000"
EXIT_METRIC = "10"
PRIVATE_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")


class Mark(IntEnum):
    EXIT_BASE = 0x100        # exit N → fwmark 0x100+N
    FALLBACK = 0x1FF         # clients not pinned yet + local DNS
    DIRECT = 0x200           # sent directly by a rule for some groups: no table of its own, the main one
    EDGE_BASE = 0x300        # a user's connection that came in on exit N's link (an edge) → connmark 0x300+N
    EDGE_MASK = 0xF00        # every edge mark: 0x300/0xf00 (indexes up to 99 stay inside it)


class Table(IntEnum):
    EXIT_BASE = 200          # exit N → table 200+N
    SERVICE = 298            # local service subnets (VIA_EXIT_SUBNETS) → a healthy exit
    FALLBACK = 299


class Priority(IntEnum):
    EDGE = 8000              # fwmark <edge mark> to <client subnet> (replies back into the link)
    FROM_EXIT = 9000         # from <exit tunnel ip>  (health probes)
    DNS = 9500               # local DNS upstreams
    SERVICE_INSIDE = 9590    # traffic inside a service subnet stays
    SERVICE = 9600
    MARK = 10000
    FALLBACK = 10099


def mark_of(index: int) -> str:
    return "0x%x" % (Mark.EXIT_BASE + index)


def table_of(index: int) -> str:
    return str(Table.EXIT_BASE + index)


def edge_mark_of(index: int) -> str:
    return "0x%x" % (Mark.EDGE_BASE + index)


FALLBACK_MARK = "0x%x" % Mark.FALLBACK
EDGE_MARKS = "0x%x/0x%x" % (Mark.EDGE_BASE, Mark.EDGE_MASK)
DIRECT_MARK = "0x%x" % Mark.DIRECT
FALLBACK_TABLE = str(int(Table.FALLBACK))
SERVICE_TABLE = str(int(Table.SERVICE))


def exit_set(index: int) -> str:
    """The ipset of the clients pinned to that exit."""
    return f"cx_{index}"


WHOLE_SET = "all_exit"       # the clients that send everything through their exit (chosen in the app)
WHOLE_WORD = "all"           # their line in the pins file: "address all"


def whole_wanted(ips: Iterable[str], pins_text: str) -> set[str]:
    """→ the addresses, of those connected, whose user sends everything through their exit."""
    chose = {parts[0] for parts in (line.split() for line in pins_text.splitlines()) if len(parts) >= 2 and parts[1] == WHOLE_WORD and IP_RE.match(parts[0])}
    return chose & set(ips)


def mangle_rules(conf: CascadeConf) -> str:
    """The marking, as one iptables-restore payload (clients are live: a
    flush-then-append would let packets through unmarked for a moment).
      tunnel subnet            → untouched
      private / CGNAT dst      → dropped (never forwarded into an exit)
      a rule for some groups   → as it says, for its people's new connections (CASCADE-SCOPED, loaded apart)
      domain forced direct     → unmarked (leaves from this server)
      a client that chose all  → marked, whatever the address (Russian too)
      listed domain / network  → marked (sent through an exit)
      list mode                → nothing else is marked (but UDP for calls, if switched on)
      everything foreign       → RU list unmarked, everything else marked
    "Marked" = fallback mark, then the mark of the exit the client is pinned to.
    A single server (no exits): nothing is marked, everything leaves from this server."""
    lines = ["*mangle", f":{CHAIN} - [0:0]", f":{CHAIN}-MARK - [0:0]", f":{CHAIN}-MSS - [0:0]", f"-F {CHAIN}", f"-F {CHAIN}-MARK", f"-F {CHAIN}-MSS"]
    if not conf.single_server:
        lines += [f":{DIRECT_CHAIN} - [0:0]", f"-F {DIRECT_CHAIN}"]
    if conf.single_server:
        lines.append(f"-A {CHAIN} -d {conf.client_subnet} -j RETURN")
        lines += [f"-A {CHAIN} -d {net} -j DROP" for net in PRIVATE_NETS]
        lines.append("COMMIT")
        return "\n".join(lines) + "\n"
    for e in conf.exits:
        lines.append(f"-A {CHAIN}-MSS -o {e.iface} -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss {TUNNEL_MSS}")
        lines.append(f"-A {CHAIN}-MSS -i {e.iface} -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss {TUNNEL_MSS}")
    lines.append(f"-A {CHAIN} -d {conf.client_subnet} -j RETURN")
    lines += [f"-A {CHAIN} -d {net} -j DROP" for net in PRIVATE_NETS]
    # a connection keeps the exit it started on: the mark is stored with it and restored here
    lines.append(f"-A {CHAIN} -m connmark ! --mark 0 -j CONNMARK --restore-mark")
    lines.append(f"-A {CHAIN} -m mark ! --mark 0 -j RETURN")
    # the rules for some groups, first: their people's new connections go as those rules say
    lines.append(f"-A {CHAIN} -m conntrack --ctstate NEW -j {SCOPED_CHAIN}")
    lines.append(f"-A {CHAIN} -m mark ! --mark 0 -j RETURN")
    lines.append(f"-A {CHAIN} -m set --match-set force_direct dst -j RETURN")
    # only new connections: one already going from this server keeps going from it (no mark to restore)
    lines.append(f"-A {CHAIN} -m set --match-set {WHOLE_SET} src -m conntrack --ctstate NEW -g {CHAIN}-MARK")
    lines.append(f"-A {CHAIN} -m set --match-set force_exit dst -g {CHAIN}-MARK")
    lines.append(f"-A {CHAIN} -m set --match-set force_exit_net dst -g {CHAIN}-MARK")
    if conf.mode is RouteMode.LIST:
        if conf.udp_via_exit:     # calls: UDP to non-Russian addresses, except QUIC
            lines.append(f"-A {CHAIN} -p udp -m udp ! --dport 443 -m set ! --match-set ru dst -g {CHAIN}-MARK")
    else:
        lines.append(f"-A {CHAIN} -m set --match-set ru dst -j RETURN")
        lines.append(f"-A {CHAIN} -g {CHAIN}-MARK")
    lines.append(f"-A {CHAIN}-MARK -j MARK --set-mark {FALLBACK_MARK}")
    for e in conf.exits:
        lines.append(f"-A {CHAIN}-MARK -m set --match-set {exit_set(e.index)} src -j MARK --set-mark {mark_of(e.index)}")
    lines.append(f"-A {CHAIN}-MARK -j CONNMARK --save-mark")
    lines.append(f"-A {DIRECT_CHAIN} -j MARK --set-mark {DIRECT_MARK}")
    lines.append(f"-A {DIRECT_CHAIN} -j CONNMARK --save-mark")
    lines.append("COMMIT")
    return "\n".join(lines) + "\n"


def edge_rules(conf: CascadeConf) -> str:
    """What an exit link may bring in. The link of an edge (an exit that takes the same users, `:edge` in
    cascade.conf) brings its users' home traffic, DNS and app API with their own tunnel address, not
    masqueraded; any other link never may. One restore of mangle and filter.
      from the subnet, in on edge N    → connmark 0x300+N (the connection only: the packet itself stays
                                         unmarked, so it leaves through the WAN or is answered here)
      from the subnet, in on any other → dropped, before routing: a plain exit cannot speak as a user
      link
      from the subnet, in on the users' → an edge's connection that moved home: kept direct (DIRECT_MARK),
      own interface, edge-marked        so its replies stop going into the link
      a reply of an edge's connection  → the connmark restored to the packet mark: the rule of that mark
                                         routes it back into link N, not to the users' own interface
      to this server                   → DNS and the app API on its tunnel address only
      forwarded                        → its replies; never to a private address; everything else (the WAN)
    These packets never reach CASCADE (hooked on the users' own interface only): no exit, no lists."""
    lines = ["*mangle", f":{EDGE_CHAIN} - [0:0]", f":{EDGE_BACK_CHAIN} - [0:0]", f"-F {EDGE_CHAIN}", f"-F {EDGE_BACK_CHAIN}"]
    lines.append(f"-A {EDGE_CHAIN} -i {conf.client_if} -m connmark --mark {EDGE_MARKS} -j CONNMARK --set-mark {DIRECT_MARK}")
    for e in conf.exits:
        if e.edge:
            lines.append(f"-A {EDGE_CHAIN} -i {e.iface} -m conntrack --ctdir ORIGINAL -j CONNMARK --set-mark {edge_mark_of(e.index)}")
            lines.append(f"-A {EDGE_CHAIN} -i {e.iface} -j RETURN")
        else:
            lines.append(f"-A {EDGE_CHAIN} -i {e.iface} -j DROP")
    lines.append(f"-A {EDGE_CHAIN} -i {LINK_IFACES} -j DROP")      # a link the settings do not name (yet, or any more)
    lines.append(f"-A {EDGE_BACK_CHAIN} -m conntrack --ctdir REPLY -m connmark --mark {EDGE_MARKS} -j CONNMARK --restore-mark")
    lines += ["COMMIT", "*filter", f":{EDGE_INPUT_CHAIN} - [0:0]", f":{EDGE_FORWARD_CHAIN} - [0:0]", f"-F {EDGE_INPUT_CHAIN}", f"-F {EDGE_FORWARD_CHAIN}"]
    for protocol, port in EDGE_LOCAL_SERVICES:
        lines.append(f"-A {EDGE_INPUT_CHAIN} -d {conf.client_subnet} -p {protocol} -m {protocol} --dport {port} -j ACCEPT")
    lines.append(f"-A {EDGE_FORWARD_CHAIN} -m conntrack --ctdir REPLY -j ACCEPT")
    lines += [f"-A {EDGE_FORWARD_CHAIN} -d {net} -j DROP" for net in PRIVATE_NETS]
    lines.append(f"-A {EDGE_FORWARD_CHAIN} -j ACCEPT")
    lines.append("COMMIT")
    return "\n".join(lines) + "\n"


def nat_rules(conf: CascadeConf) -> str:
    """NAT towards each exit (the exit only accepts our single tunnel address);
    one restore, so there is no moment without it."""
    lines = ["*nat", f":{NAT_CHAIN} - [0:0]", f"-F {NAT_CHAIN}"]
    lines += [f"-A {NAT_CHAIN} -o {e.iface} -j MASQUERADE" for e in conf.exits]
    lines.append("COMMIT")
    return "\n".join(lines) + "\n"


def ip_key(ip: str) -> tuple[int, ...]:
    return tuple(int(part) for part in ip.split("."))


def interleaved(weights: Sequence[tuple[int, int]]) -> list[int]:
    """[(exit index, weight), …] → the exits' slots, each exit as many times as its weight, spread evenly (smooth
    weighted round robin): 45:22:33 gives 1 4 3 1 1 4 3 1 …, not 45 ones in a row. Consecutive addresses take
    consecutive slots, so the first users already go to every exit in proportion. Ties go to the earlier exit."""
    total = sum(weight for _, weight in weights)
    credit = [0] * len(weights)
    slots: list[int] = []
    for _ in range(total):
        for position, (_, weight) in enumerate(weights):
            credit[position] += weight
        best = max(range(len(weights)), key=lambda position: (credit[position], -position))
        credit[best] -= total
        slots.append(weights[best][0])
    return slots


def pins_wanted(conf: CascadeConf, ips: Iterable[str], up: Collection[int], pins_text: str,
                current: Mapping[str, int] | None = None) -> dict[str, int]:
    """→ {client address: exit index}. Pure: the whole pinning rule is here.
    Every client has a preferred exit (stable: its address position over the
    weighted slots, interleaved, or the admin's pin). If that exit is down, a healthy one;
    nothing healthy → it stays on the exit it is on now (blackhole, fail closed):
    no exit works, so moving it to another dead one only churns; one not on any
    exit yet goes to its preferred one.
    An exit of weight 0 is switched off: it has no slots and a pin to it does not
    count, so nobody is sent there while an exit that is on works. It is the last
    resort only: when every exit that is on is down, a working one that is off
    takes their clients rather than nobody. Should every exit be off (the settings
    refuse that), each counts once, as if all were equal."""
    switched_on = [e for e in conf.exits if e.weight > 0] or [replace(e, weight=1) for e in conf.exits]
    # an exit with weight W takes W slots, spread among the others'
    slots = interleaved([(e.index, e.weight) for e in switched_on])
    healthy_slots = interleaved([(e.index, e.weight) for e in switched_on if e.index in up])
    if not healthy_slots:      # the last resort: the working exits that are off, once each
        healthy_slots = [e.index for e in conf.exits if e.weight == 0 and e.index in up]
    known = {e.index for e in switched_on}
    pinned: dict[str, int] = {}
    for line in pins_text.splitlines():      # "address index"; only a configured exit counts
        parts = line.split()
        if len(parts) >= 2 and IP_RE.match(parts[0]) and parts[1].isdigit() and int(parts[1]) in known:
            pinned[parts[0]] = int(parts[1])
    wanted: dict[str, int] = {}
    for ip in ips:
        position = (int(ip.rsplit(".", 1)[1]) + 254) % 256      # .2 → 0, .3 → 1, ...
        preferred = pinned.get(ip, slots[position % len(slots)])
        if preferred in up:
            wanted[ip] = preferred
        elif healthy_slots:
            wanted[ip] = healthy_slots[position % len(healthy_slots)]
        else:
            wanted[ip] = (current or {}).get(ip, preferred)
    return wanted
