"""Documents as the tables hold them: the lowest level of the store.

A record is JSON as it came. A field goes to its column only when it has
exactly the column's type; anything else (and an explicit null) is kept as it
is in `extra`, so what is read back is what was stored.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Mapping

from ..errors import StoreRefused

Record = dict[str, Any]            # one stored record, as JSON
Document = list[Record]            # an ordered kind
Mapped = dict[str, Any]            # a kind that is a mapping (pauses, DNS codes)


class Kind(StrEnum):
    RULES = "rules"
    SITES = "sites"
    BLOCK = "block"
    SPACES = "spaces"
    USER_GROUPS = "ugroups"
    INVITES = "invites"
    SUSPENDED = "suspended"
    DNS = "dns"


@dataclass(frozen=True, slots=True)
class Column:
    field: str
    name: str
    type: type


@dataclass(frozen=True, slots=True)
class Table:
    """Where an ordered kind lives: its records, and the list each record carries."""

    name: str
    columns: tuple[Column, ...]
    list_field: str
    list_table: str


TABLES: Mapping[Kind, Table] = {
    Kind.RULES: Table(
        "rules", (Column("name", "name", str), Column("on", "enabled", bool), Column("route", "route", str)), "items", "rule_items"
    ),
    Kind.SITES: Table("site_groups", (Column("name", "name", str), Column("on", "enabled", bool)), "items", "site_group_items"),
    Kind.BLOCK: Table("block_groups", (Column("name", "name", str), Column("on", "enabled", bool)), "items", "block_group_items"),
    Kind.SPACES: Table("spaces", (Column("name", "name", str),), "members", "space_members"),
    Kind.USER_GROUPS: Table(
        "user_groups",
        (Column("name", "name", str), Column("space", "is_space", bool), Column("exit", "exit_pin", int), Column("filter", "filter", str)),
        "members",
        "user_group_members",
    ),
    Kind.INVITES: Table(
        "invites",
        (
            Column("hash", "token_hash", str),
            Column("group", "group_id", str),
            Column("left", "uses_left", int),
            Column("total", "uses_total", int),
            Column("expires_at", "expires_at", int),
            Column("created", "created_at", int),
        ),
        "used",
        "invite_uses",
    ),
}
SQL_TYPES: Mapping[type, str] = {str: "text", bool: "boolean", int: "bigint"}
MAPPED_KINDS = (Kind.SUSPENDED, Kind.DNS)
DNS_DEFAULT_SOURCE = "panel"
# the fields of a DNS code beyond {name, created}; a record holds one only when it is not the default
DNS_OPTIONAL: Mapping[str, type] = {"closed": bool, "expires": datetime, "customer": str, "ip_limit": int, "source": str}


def schema() -> list[str]:
    """Every table of the store; made by `store-init`."""
    statements = [
        "CREATE TABLE IF NOT EXISTS meta (key text PRIMARY KEY, value text NOT NULL)",
        "CREATE TABLE IF NOT EXISTS suspended (user_name text PRIMARY KEY, since bigint NOT NULL)",
        # devices that use the DNS without the VPN: the code each one presents
        "CREATE TABLE IF NOT EXISTS dns_devices (token text PRIMARY KEY, name text NOT NULL UNIQUE, created_at bigint NOT NULL)",
        # what came later: a code closed without being removed, until when it works, who bought it, how many addresses
        # may use it at once, and who made it (the admin's panel, or the shop through the API)
        "ALTER TABLE dns_devices ADD COLUMN IF NOT EXISTS closed boolean NOT NULL DEFAULT false",
        "ALTER TABLE dns_devices ADD COLUMN IF NOT EXISTS expires_at timestamptz",
        "ALTER TABLE dns_devices ADD COLUMN IF NOT EXISTS customer text",
        "ALTER TABLE dns_devices ADD COLUMN IF NOT EXISTS ip_limit integer",
        f"ALTER TABLE dns_devices ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT '{DNS_DEFAULT_SOURCE}'",
        # the shop's orders: what a buyer asked for, the amount that pays it, and what paid it
        "CREATE TABLE IF NOT EXISTS shop_orders (id text PRIMARY KEY, customer bigint NOT NULL, plan text NOT NULL, days integer NOT NULL, "
        "amount numeric(78, 0) NOT NULL, code text, created_at timestamptz NOT NULL, due_at timestamptz NOT NULL, start_block bigint NOT NULL, "
        "state text NOT NULL, paid_at timestamptz, tx text, log_index integer, issued text, UNIQUE (tx, log_index))",
        "CREATE INDEX IF NOT EXISTS shop_orders_created ON shop_orders (created_at)",
        # how an order is paid: USDT on the chain, or Telegram Stars
        "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS method text NOT NULL DEFAULT 'usdt'",
        # every buyer's own address on the chain, and the salt the till contract makes it from
        "CREATE TABLE IF NOT EXISTS shop_buyers (customer bigint PRIMARY KEY, address text NOT NULL UNIQUE, salt text NOT NULL UNIQUE)",
        # every transfer to those addresses, and the order it went to (none: not yet enough for one, or no order)
        "CREATE TABLE IF NOT EXISTS shop_transfers (tx text NOT NULL, log_index integer NOT NULL, customer bigint NOT NULL REFERENCES shop_buyers(customer), "
        "amount numeric(78, 0) NOT NULL, seen_at timestamptz NOT NULL, order_id text REFERENCES shop_orders(id), PRIMARY KEY (tx, log_index))",
        "CREATE INDEX IF NOT EXISTS shop_transfers_customer ON shop_transfers (customer)",
    ]
    for table in TABLES.values():
        typed = "".join(f", {column.name} {SQL_TYPES[column.type]}" for column in table.columns)
        statements.append(f"CREATE TABLE IF NOT EXISTS {table.name} (id text PRIMARY KEY, pos integer NOT NULL{typed}, listed boolean NOT NULL, extra jsonb NOT NULL)")
        statements.append(
            f"CREATE TABLE IF NOT EXISTS {table.list_table} (parent_id text NOT NULL REFERENCES {table.name}(id) ON DELETE CASCADE, "
            "pos integer NOT NULL, value text NOT NULL, PRIMARY KEY (parent_id, pos))"
        )
    return statements


@dataclass(frozen=True, slots=True)
class Row:
    """A record taken apart for its table."""

    id: str
    position: int
    typed: tuple[Any, ...]          # one value per column; None where the record's value is not of the column's type
    listed: bool                    # the record's list is a list of strings, and is kept in the list table
    extra: Record                   # everything that has no column of its own
    entries: tuple[str, ...]


def rows_of(kind: Kind, value: object) -> list[Row]:
    """A document as rows. Raises StoreRefused for what the store does not take."""
    table = TABLES[kind]
    if not isinstance(value, list):
        raise StoreRefused(f"{kind.value}: не список")
    column_types = {column.field: column.type for column in table.columns}
    rows: list[Row] = []
    seen: set[str] = set()
    for position, record in enumerate(value):
        if not isinstance(record, dict) or not isinstance(record.get("id"), str) or not record["id"] or record["id"] in seen:
            raise StoreRefused(f"{kind.value}: запись без своего id")
        seen.add(record["id"])
        typed = tuple(record[column.field] if column.field in record and type(record[column.field]) is column.type else None for column in table.columns)
        entries = record.get(table.list_field)
        listed = isinstance(entries, list) and all(type(entry) is str for entry in entries)
        extra = {
            field: held
            for field, held in record.items()
            if field != "id" and not (field == table.list_field and listed) and not (field in column_types and type(held) is column_types[field])
        }
        rows.append(Row(record["id"], position, typed, listed, extra, tuple(entries) if listed else ()))
    return rows


def _dns_field_fits(kind: type, value: object) -> bool:
    if kind is datetime:
        return isinstance(value, datetime) and value.tzinfo is not None
    return type(value) is kind


def _dns_record_fits(device: object) -> bool:
    """{name, created} and, only where they are not the default, the later fields (DNS_OPTIONAL)."""
    if not isinstance(device, dict) or not {"name", "created"} <= set(device) <= {"name", "created", *DNS_OPTIONAL}:
        return False
    if type(device["name"]) is not str or type(device["created"]) is not int:
        return False
    return all(_dns_field_fits(kind, device[key]) for key, kind in DNS_OPTIONAL.items() if key in device)


def check(kind: Kind, value: object) -> None:
    """Raises StoreRefused for what the store would refuse. Asked before anything
    outside the store is changed for a save (the blocker, the kernel)."""
    if kind is Kind.SUSPENDED:
        if not isinstance(value, dict) or not all(type(name) is str and type(since) is int for name, since in value.items()):
            raise StoreRefused("suspended: не {имя: время}")
        return
    if kind is Kind.DNS:
        fits = isinstance(value, dict) and all(type(token) is str and token and _dns_record_fits(device) for token, device in value.items())
        if not fits or len({device["name"] for device in value.values()}) != len(value):
            raise StoreRefused("dns: не {код: {name, created}} с разными именами")
        return
    rows_of(kind, value)
