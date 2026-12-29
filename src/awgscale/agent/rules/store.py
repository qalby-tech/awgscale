"""The rules, in the database: one ordered list of every group of sites, whether it goes abroad, directly or is
blocked. «Сайты» and «Блокируется» are two views of it: each reads its part and saves its part back into the same
places, leaving the other part where it stands.

The list joined the store after the groups of sites and the block groups had their own documents. It is made of
them once — by `store-init`, or by the first save that finds it missing — and they are written on beside it for
now: an agent of an earlier version, put back, reads them and finds everything as it was left.

A rule for some groups of people that goes abroad or directly is kept parked (`parked`): an agent of an earlier
version knows no such rule and would send its sites that way for everybody, so on disk it is a block rule that is
switched off, with where it really leads and its switch beside it (`held_route`, `held_on`). This version reads it
back as it is; an earlier one sees a switched-off block rule for those groups (docs/rollback.md)."""
from __future__ import annotations

from enum import StrEnum
from typing import Sequence

from ..block.models import is_allow_group
from ..errors import StoreRefused
from ..labels import new_id
from ..store.documents import Kind, Record
from ..store.store import Store, StoreTransaction, same

RULES_MOVED_KEY = "moved:rules"
ROUTE = "route"
SIDE = "side"               # a group of sites only for the VPN or only for the DNS without VPN; absent: both (sites/models.py Side)
DNS_SIDE = "dns"
VPN_SIDE = "vpn"
GROUPS = "groups"           # the groups of people a rule is for; absent or empty: everybody
RULE_ONLY = (GROUPS,)       # what only the canvas sets: a save of «Сайты» or «Блокируется» does not know it and keeps it
DIRECT = "direct"
BLOCK_KIND = "block"
ON = "on"
HELD_ROUTE = "held_route"   # a parked rule for some groups: where it really leads ("exit" or "direct")
HELD_ON = "held_on"         # and whether it is really switched on
HELD = (HELD_ROUTE, HELD_ON)


class Way(StrEnum):
    """Where a rule leads when it is on (stored with it)."""

    EXIT = "exit"
    DIRECT = "direct"
    BLOCK = "block"


class Part(StrEnum):
    """Which view of the list: the groups of sites (abroad or direct), or the blocked ones."""

    SITES = "sites"
    BLOCK = "block"


ROUTING_WAYS = frozenset({Way.EXIT, Way.DIRECT})


def scope_of(rule: Record) -> list[str]:
    """The groups of people a rule is for; empty: everybody."""
    groups = rule.get(GROUPS)
    return [group for group in groups if isinstance(group, str)] if isinstance(groups, list) else []


def only_dns(rule: Record) -> bool:
    """A group of sites only the DNS without VPN goes by: for the VPN's routing and the blocker it is not there."""
    return rule.get(SIDE) == DNS_SIDE


def as_dns_sees(rules: Sequence[Record]) -> list[Record]:
    """The list as the DNS without VPN goes by it: without what is only the VPN's, the rest as if for both."""
    return [{key: held for key, held in rule.items() if key != SIDE} for rule in rules if rule.get(SIDE) != VPN_SIDE]


def way_of(rule: Record) -> Way:
    try:
        return Way(rule.get(ROUTE))
    except ValueError:
        return Way.EXIT


def rule_of_site(group: Record) -> Record:
    """A group of sites as a rule: its "direct" mark becomes where it leads."""
    rule = {key: held for key, held in group.items() if key != DIRECT}
    rule[ROUTE] = Way.DIRECT.value if group.get(DIRECT) else Way.EXIT.value
    return rule


def rule_of_block(group: Record) -> Record:
    rule = {key: held for key, held in group.items() if key != "kind"}
    rule[ROUTE] = Way.BLOCK.value
    return rule


def rules_of(sites: Sequence[Record], blocks: Sequence[Record]) -> list[Record]:
    """The list made of the two documents it replaces: the groups of sites in their order, then the block groups.
    A block group whose id a group of sites has already is given a new one (they were made apart)."""
    rules = [rule_of_site(group) for group in sites]
    taken = {str(rule.get("id")) for rule in rules}
    for group in blocks:
        if not isinstance(group, dict) or is_allow_group(group):
            continue
        rule = rule_of_block(group)
        if rule.get("id") in taken:
            rule["id"] = new_id(taken)
        taken.add(str(rule["id"]))
        rules.append(rule)
    return rules


def part_of(rule: Record) -> Part:
    """Which view of the list holds a rule: the blocked ones, or the groups of sites (abroad or directly, for
    everybody or for some groups of people: «Сайты» shows those too, marked)."""
    return Part.BLOCK if way_of(rule) is Way.BLOCK else Part.SITES


def is_scoped_way(rule: Record) -> bool:
    """A rule for some groups of people that goes abroad or directly when it is on (switched on or not)."""
    return bool(scope_of(rule)) and way_of(rule) in ROUTING_WAYS


def parked(rule: Record) -> Record:
    """A rule as the store keeps it: one for some groups that goes abroad or directly is a switched-off block rule on
    disk, with where it leads and its switch beside it (an earlier version never sends it anywhere for everybody)."""
    plain = {key: held for key, held in rule.items() if key not in HELD}
    if not is_scoped_way(rule):
        return plain
    plain[HELD_ROUTE] = way_of(rule).value
    plain[HELD_ON] = bool(rule.get(ON))
    plain[ROUTE] = Way.BLOCK.value
    plain[ON] = False
    return plain


def unparked(rule: Record) -> Record:
    """A rule as it was before the store parked it. One an earlier version changed (switched it on, made it for
    everybody, or saved «Блокируется» over it, which drops what it does not know) is taken as that version left it."""
    plain = {key: held for key, held in rule.items() if key not in HELD}
    held_route = rule.get(HELD_ROUTE)
    held_on = rule.get(HELD_ON)
    intact = rule.get(ROUTE) == Way.BLOCK.value and rule.get(ON) is False and isinstance(held_on, bool) and bool(scope_of(rule))
    if not intact or held_route not in (Way.EXIT.value, Way.DIRECT.value):
        return plain
    plain[ROUTE] = held_route
    plain[ON] = held_on
    return plain


def sites_of(rules: Sequence[Record]) -> list[Record]:
    """The groups of sites as «Сайты» and the routing know them (a rule for some groups keeps its "groups": the
    routing for everybody leaves it out)."""
    groups: list[Record] = []
    for rule in rules:
        if part_of(rule) is not Part.SITES:
            continue
        way = way_of(rule)
        group = {key: held for key, held in rule.items() if key != ROUTE}
        if way is Way.DIRECT:
            group[DIRECT] = True
        groups.append(group)
    return groups


def blocks_of(rules: Sequence[Record]) -> list[Record]:
    """The block groups as «Блокируется» and the blocker know them."""
    return [{**{key: held for key, held in rule.items() if key != ROUTE}, "kind": BLOCK_KIND} for rule in rules if way_of(rule) is Way.BLOCK]


def merged(rules: Sequence[Record], part: Part, records: Sequence[Record]) -> list[Record]:
    """The list with one part replaced: the part's records take the places its rules had, in their own order (one
    more than before goes after the last of them; with none before, at the end). The other part stays where it is.
    Raises StoreRefused when a new record's id is a rule's of the other part (the two are made apart)."""
    convert = rule_of_site if part is Part.SITES else rule_of_block
    held = {str(rule.get("id")): rule for rule in rules}
    incoming = []
    for record in records:
        rule = convert(record)
        before = held.get(str(rule.get("id")), {})
        incoming.append({**{key: before[key] for key in RULE_ONLY if key in before and key not in rule}, **rule})
    others = {str(rule.get("id")) for rule in rules if part_of(rule) is not part}
    clash = next((rule["id"] for rule in incoming if rule.get("id") in others), None)
    if clash is not None:
        raise StoreRefused(f"rules: id {clash} уже у правила другого вида — сохраните ещё раз")
    result: list[Record] = []
    queue = iter(incoming)
    slots = [index for index, rule in enumerate(rules) if part_of(rule) is part]
    for index, rule in enumerate(rules):
        if index not in slots:
            result.append(rule)
            continue
        following = next(queue, None)
        if following is not None:
            result.append(following)
        if index == slots[-1]:
            result.extend(queue)
    if not slots:
        result.extend(queue)
    return result


async def put_parked(tx: StoreTransaction, rules: Sequence[Record]) -> None:
    """The list stored as the store keeps it (`parked`), and the two documents of the earlier version as that version
    makes them of it: an earlier `store-init` then finds nothing to gather again."""
    stored = [parked(rule) for rule in rules]
    await tx.put(Kind.RULES, stored)
    await tx.put(Kind.SITES, sites_of(stored))
    await tx.put(Kind.BLOCK, blocks_of(stored))


async def ensure_moved(tx: StoreTransaction) -> list[Record]:
    """The list as stored (parked), made of the two documents first if it is not there yet (inside the caller's
    transaction). → the list."""
    if await tx.marked(RULES_MOVED_KEY):
        rules: list[Record] = await tx.get(Kind.RULES)
        return rules
    rules = rules_of(await tx.get(Kind.SITES), await tx.get(Kind.BLOCK))
    await tx.put(Kind.RULES, rules)
    await tx.mark(RULES_MOVED_KEY, "1")
    return rules


async def reconcile(tx: StoreTransaction) -> bool:
    """`store-init`, on every deploy: an agent of an earlier version, put back for a while, saved into the two old
    documents only. When they no longer say what the list says, each part is taken from them into its places in the
    list (the order of an earlier version has no rule between parts, so the list's own order is kept). All of it as
    stored: a parked rule is a block rule here, as for that version. → whether it was."""
    if not await tx.marked(RULES_MOVED_KEY):
        return False
    await tx.hold(Kind.RULES)
    rules = list(await tx.get(Kind.RULES))
    sites = await tx.get(Kind.SITES)
    blocks = [group for group in await tx.get(Kind.BLOCK) if isinstance(group, dict) and not is_allow_group(group)]
    if same(sites_of(rules), sites) and same(blocks_of(rules), blocks):
        return False
    # each part put back into its places: the order of the list is kept as far as the parts allow
    await tx.put(Kind.RULES, merged(merged(rules, Part.SITES, sites), Part.BLOCK, blocks))
    return True


class StoredRules:
    def __init__(self, store: Store) -> None:
        self.__store = store

    async def read(self) -> list[Record]:
        """The list. Before it was made (`store-init` not yet run), it is what the two documents make, not stored."""
        async with self.__store.transaction() as tx:
            await tx.ready()
            if await tx.marked(RULES_MOVED_KEY):
                return [unparked(rule) for rule in await tx.get(Kind.RULES)]
            return [unparked(rule) for rule in rules_of(await tx.get(Kind.SITES), await tx.get(Kind.BLOCK))]

    async def preview(self, part: Part, records: Sequence[Record]) -> list[Record]:
        """The list as it would be with this part saved: what a save is applied from before it is stored."""
        return merged(await self.read(), part, records)

    async def read_part(self, part: Part) -> list[Record]:
        rules = await self.read()
        return sites_of(rules) if part is Part.SITES else blocks_of(rules)

    async def save_all(self, rules: Sequence[Record]) -> None:
        """The whole list (a change of routes or order); the two documents of the earlier version are written beside it."""
        async with self.__store.transaction() as tx:
            await tx.hold(Kind.RULES)
            await ensure_moved(tx)
            await put_parked(tx, rules)

    async def save_part(self, part: Part, records: Sequence[Record]) -> None:
        """One part saved into its places; the two documents of the earlier version are written beside it."""
        async with self.__store.transaction() as tx:
            await tx.hold(Kind.RULES)           # «Сайты», «Блокируется» and the nightly refresh each rewrite the whole list
            rules = merged([unparked(rule) for rule in await ensure_moved(tx)], part, records)
            await put_parked(tx, rules)
