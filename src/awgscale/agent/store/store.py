"""The store, asked asynchronously: a transaction per piece of work, on a connection kept open between them."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Iterable

import psycopg
from psycopg.types.json import Jsonb

from awgscale.service.db import Database
from awgscale.service.errors import Down

from ..errors import StoreDown
from .documents import (
    DNS_DEFAULT_SOURCE,
    TABLES,
    Document,
    Kind,
    Mapped,
    Record,
    check,
    rows_of,
    schema,
)

# a statement or a row lock that does not come is an error, not a wait without end
CONNECTION_OPTIONS = "-c lock_timeout=20000 -c statement_timeout=60000"
READY_KEY = "ready"
DNS_MOVED_KEY = "moved:dns"
SHOP_FIELDS = ("id", "customer", "plan", "days", "amount", "code", "created_at", "due_at", "start_block", "state", "paid_at", "tx", "log_index", "issued", "method")
SHOP_COLUMNS = ", ".join(SHOP_FIELDS)
ERROR_LENGTH = 200
KEPT_CONNECTIONS = 4          # connections kept open for the next pieces of work, at most


class StoreTransaction:
    """The settings inside one transaction: whatever is read and written through
    it is stored whole or not at all, also across kinds (a removed user leaves
    the spaces and the groups)."""

    def __init__(self, cursor: psycopg.AsyncCursor[tuple[Any, ...]]) -> None:
        self.__cursor = cursor
        self.__ready = False
        self.__dns_moved = False

    async def ready(self) -> None:
        """Raises StoreDown for a database the settings were never moved into: it is not "no settings"."""
        if not self.__ready:
            await self.__cursor.execute("SELECT to_regclass('meta') IS NOT NULL")
            there = await self.__cursor.fetchone()
            if there and there[0]:
                await self.__cursor.execute("SELECT 1 FROM meta WHERE key = %s", (READY_KEY,))
                self.__ready = await self.__cursor.fetchone() is not None
        if not self.__ready:
            raise StoreDown("база пуста: настройки в неё не перенесены (store-init)")

    async def __dns_ready(self) -> None:
        """The DNS codes joined the store later than the rest: until `store-init`
        has moved them, they are not "none" — they are not readable."""
        if not self.__dns_moved:
            await self.__cursor.execute("SELECT 1 FROM meta WHERE key = %s", (DNS_MOVED_KEY,))
            self.__dns_moved = await self.__cursor.fetchone() is not None
        if not self.__dns_moved:
            raise StoreDown("коды DNS ещё не перенесены в базу (store-init)")

    # ── kinds that are mappings ──────────────────────────────────────────────

    async def suspended(self) -> dict[str, int]:
        """Who is paused, and since when (Unix seconds, as the table holds them)."""
        await self.ready()
        await self.__cursor.execute("SELECT user_name, since FROM suspended")
        return {name: since for name, since in await self.__cursor.fetchall()}

    async def dns_devices(self) -> Mapped:
        await self.ready()
        await self.__dns_ready()
        await self.__cursor.execute(
            "SELECT token, name, created_at, closed, expires_at, customer, ip_limit, source FROM dns_devices ORDER BY created_at, name"
        )
        devices: Mapped = {}
        for token, name, created, closed, expires, customer, ip_limit, source in await self.__cursor.fetchall():
            record: Record = {"name": name, "created": created}
            # a field at its default is left out: a code made before these fields reads back as it was written
            later = {"closed": closed or None, "expires": expires, "customer": customer, "ip_limit": ip_limit}
            record.update({key: held for key, held in later.items() if held is not None})
            if source != DNS_DEFAULT_SOURCE:
                record["source"] = source
            devices[token] = record
        return devices

    # ── the shop's orders ────────────────────────────────────────────────────

    async def shop_orders(self, since: datetime) -> list[Record]:
        """Every order made since then, oldest first."""
        await self.ready()
        await self.__cursor.execute(f"SELECT {SHOP_COLUMNS} FROM shop_orders WHERE created_at >= %s ORDER BY created_at, id", (since,))
        return [dict(zip(SHOP_FIELDS, row)) for row in await self.__cursor.fetchall()]

    async def shop_order(self, order_id: str) -> Record | None:
        """One order, its row locked until the transaction ends."""
        await self.ready()
        await self.__cursor.execute(f"SELECT {SHOP_COLUMNS} FROM shop_orders WHERE id = %s FOR UPDATE", (order_id,))
        row = await self.__cursor.fetchone()
        return dict(zip(SHOP_FIELDS, row)) if row else None

    async def shop_payment_used(self, tx: str, log_index: int) -> str | None:
        """The order this transfer already paid, if any."""
        await self.ready()
        await self.__cursor.execute("SELECT id FROM shop_orders WHERE tx = %s AND log_index = %s", (tx, log_index))
        row = await self.__cursor.fetchone()
        return row[0] if row else None

    async def shop_put(self, order: Record) -> None:
        """An order written whole: a new one, or one changed."""
        await self.ready()
        marks = ", ".join(["%s"] * len(SHOP_FIELDS))
        updates = ", ".join(f"{column} = EXCLUDED.{column}" for column in SHOP_FIELDS[1:])
        await self.__cursor.execute(
            f"INSERT INTO shop_orders ({SHOP_COLUMNS}) VALUES ({marks}) ON CONFLICT (id) DO UPDATE SET {updates}",
            tuple(order.get(field) for field in SHOP_FIELDS),
        )

    async def shop_buyers(self) -> list[Record]:
        """Every buyer with an address, and whether anything ever came to it."""
        await self.ready()
        await self.__cursor.execute(
            "SELECT customer, address, salt, EXISTS (SELECT 1 FROM shop_transfers t WHERE t.customer = b.customer) FROM shop_buyers b ORDER BY customer"
        )
        return [dict(zip(("customer", "address", "salt", "paid"), row)) for row in await self.__cursor.fetchall()]

    async def shop_buyer(self, customer: int) -> Record | None:
        """One buyer's address, its row locked: a buyer's transfers are counted one after another."""
        await self.ready()
        await self.__cursor.execute("SELECT customer, address, salt FROM shop_buyers WHERE customer = %s FOR UPDATE", (customer,))
        row = await self.__cursor.fetchone()
        return dict(zip(("customer", "address", "salt"), row)) if row else None

    async def shop_buyer_put(self, customer: int, address: str, salt: str) -> None:
        await self.ready()
        await self.__cursor.execute("INSERT INTO shop_buyers (customer, address, salt) VALUES (%s, %s, %s)", (customer, address, salt))

    async def shop_transfer_put(self, tx: str, log_index: int, customer: int, amount: int, seen_at: datetime) -> bool:
        """→ False when this transfer was counted already."""
        await self.ready()
        await self.__cursor.execute(
            "INSERT INTO shop_transfers (tx, log_index, customer, amount, seen_at) VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (tx, log_index, customer, amount, seen_at),
        )
        return self.__cursor.rowcount == 1

    async def shop_unspent(self, customer: int) -> int:
        """What the buyer sent that has paid no order yet."""
        await self.ready()
        await self.__cursor.execute("SELECT COALESCE(sum(amount), 0) FROM shop_transfers WHERE customer = %s AND order_id IS NULL", (customer,))
        row = await self.__cursor.fetchone()
        return int(row[0]) if row else 0

    async def shop_spend(self, customer: int, order_id: str) -> None:
        """All the buyer sent so far went to this order."""
        await self.ready()
        await self.__cursor.execute("UPDATE shop_transfers SET order_id = %s WHERE customer = %s AND order_id IS NULL", (order_id, customer))

    async def shop_transfer_spend(self, tx: str, log_index: int, order_id: str) -> str | None:
        """This one transfer went to the order. → The order it had gone to before, if any (then nothing changes)."""
        await self.ready()
        await self.__cursor.execute("SELECT order_id FROM shop_transfers WHERE tx = %s AND log_index = %s FOR UPDATE", (tx, log_index))
        row = await self.__cursor.fetchone()
        if row is not None and row[0] is not None:
            return str(row[0])
        await self.__cursor.execute("UPDATE shop_transfers SET order_id = %s WHERE tx = %s AND log_index = %s", (order_id, tx, log_index))
        return None

    # ── ordered kinds ────────────────────────────────────────────────────────

    async def document(self, kind: Kind) -> Document:
        """An ordered kind, whole, as it was stored."""
        await self.ready()
        table = TABLES[kind]
        await self.__cursor.execute(f"SELECT parent_id, value FROM {table.list_table} ORDER BY parent_id, pos")
        entries: dict[str, list[str]] = {}
        for parent, entry in await self.__cursor.fetchall():
            entries.setdefault(parent, []).append(entry)
        columns = "".join(", " + column.name for column in table.columns)
        await self.__cursor.execute(f"SELECT id, listed, extra{columns} FROM {table.name} ORDER BY pos")
        records: Document = []
        for row in await self.__cursor.fetchall():
            record: Record = {"id": row[0]}
            if isinstance(row[2], dict):
                record.update(row[2])
            for column, held in zip(table.columns, row[3:]):
                if held is not None:
                    record[column.field] = held
            if row[1]:
                record[table.list_field] = entries.get(row[0], [])
            records.append(record)
        return records

    async def get(self, kind: Kind) -> Any:
        """Any kind, whole: a mapping for the kinds that are one, a list of records for the rest."""
        if kind is Kind.SUSPENDED:
            return await self.suspended()
        if kind is Kind.DNS:
            return await self.dns_devices()
        return await self.document(kind)

    async def put(self, kind: Kind, value: object) -> None:
        """Replaces a kind whole. Raises StoreRefused for what the store does not take."""
        await self.ready()
        if kind is Kind.DNS:
            await self.__dns_ready()
        check(kind, value)
        if kind is Kind.DNS:
            assert isinstance(value, dict)
            await self.__cursor.execute("DELETE FROM dns_devices")
            if value:
                devices = [
                    (token, device["name"], device["created"], device.get("closed", False), device.get("expires"), device.get("customer"),
                     device.get("ip_limit"), device.get("source", DNS_DEFAULT_SOURCE))
                    for token, device in value.items()
                ]
                await self.__cursor.executemany(
                    "INSERT INTO dns_devices (token, name, created_at, closed, expires_at, customer, ip_limit, source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    devices,
                )
            return
        if kind is Kind.SUSPENDED:
            assert isinstance(value, dict)
            await self.__cursor.execute("DELETE FROM suspended")
            if value:
                await self.__cursor.executemany("INSERT INTO suspended (user_name, since) VALUES (%s, %s)", list(value.items()))
            return
        table = TABLES[kind]
        rows = rows_of(kind, value)
        await self.__cursor.execute(f"DELETE FROM {table.name}")          # its entries go with it (ON DELETE CASCADE)
        columns = "".join(", " + column.name for column in table.columns)
        marks = ", %s" * len(table.columns)
        if rows:
            await self.__cursor.executemany(
                f"INSERT INTO {table.name} (id, pos, listed, extra{columns}) VALUES (%s, %s, %s, %s{marks})",
                [(row.id, row.position, row.listed, Jsonb(row.extra), *row.typed) for row in rows],
            )
        children = [(row.id, position, entry) for row in rows for position, entry in enumerate(row.entries)]
        if children:
            await self.__cursor.executemany(f"INSERT INTO {table.list_table} (parent_id, pos, value) VALUES (%s, %s, %s)", children)

    async def hold(self, kind: Kind) -> None:
        """Nobody else writes this kind until this transaction ends (readers still read): for a change that reads
        the whole kind, alters a part and writes it back."""
        await self.ready()
        await self.__cursor.execute(f"LOCK TABLE {TABLES[kind].name} IN EXCLUSIVE MODE")

    # ── single values ────────────────────────────────────────────────────────

    async def meta(self, keys: Iterable[str]) -> dict[str, str]:
        """The values kept under these keys; a key that is not there is not in the answer."""
        await self.ready()
        await self.__cursor.execute("SELECT key, value FROM meta WHERE key = ANY(%s)", (list(keys),))
        return {key: held for key, held in await self.__cursor.fetchall()}

    async def set_meta(self, key: str, value: str) -> None:
        await self.ready()
        await self.__cursor.execute("INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, value))

    async def mark(self, key: str, value: str) -> None:
        """A mark that is set once and then left as it is."""
        await self.ready()
        await self.__cursor.execute("INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT DO NOTHING", (key, value))

    async def create_schema(self) -> None:
        for statement in schema():
            await self.__cursor.execute(statement)

    # ── for `store-init` alone: the store before it is ready ─────────────────

    async def marked(self, key: str) -> bool:
        """Is this mark set. Asked without the "ready" check: the tables must exist."""
        await self.__cursor.execute("SELECT 1 FROM meta WHERE key = %s", (key,))
        return await self.__cursor.fetchone() is not None

    def trust(self) -> None:
        """Whoever is moving the settings in writes before the "ready" mark is set, inside the very transaction that sets it."""
        self.__ready = True

    def trust_dns(self) -> None:
        """…and the DNS codes before theirs."""
        self.__dns_moved = True


class Store:
    def __init__(self, dsn: str, password_file: Path, kept: int = KEPT_CONNECTIONS) -> None:
        self.__database = Database(dsn, password_file, CONNECTION_OPTIONS, kept)
        # the transaction this piece of work (this task) has open, if any
        self.__open: ContextVar[StoreTransaction | None] = ContextVar("open_store_transaction", default=None)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[StoreTransaction]:
        """A transaction. Asked for inside another one of the same piece of work, it
        joins that one: a change that touches several kinds (a removed user leaves
        the pauses, the spaces and the groups) is stored whole or not at all, and
        what was written is read back before it is committed."""
        joined = self.__open.get()
        if joined is not None:
            try:
                yield joined
            except psycopg.Error as e:
                raise StoreDown(str(e).strip()[:ERROR_LENGTH]) from None
            return
        try:
            async with self.__database.transaction() as cursor:
                opened = StoreTransaction(cursor)
                token = self.__open.set(opened)
                try:
                    yield opened
                finally:
                    self.__open.reset(token)
        except Down as e:
            raise StoreDown(str(e).removeprefix("database: ")[:ERROR_LENGTH]) from None

    async def close(self) -> None:
        """The connections kept to the database closed: the end of the process."""
        await self.__database.close()

    @asynccontextmanager
    async def whole(self) -> AsyncIterator[None]:
        """Everything stored inside the block is stored together (ports.Together)."""
        async with self.transaction():
            yield

    async def ping(self) -> None:
        """Raises StoreDown now rather than halfway: asked before a command that
        changes something else first (a user made or removed by the users service)."""
        async with self.transaction() as tx:
            await tx.ready()

    async def get(self, kind: Kind) -> Any:
        async with self.transaction() as tx:
            return await tx.get(kind)

    async def put(self, kind: Kind, value: object) -> None:
        async with self.transaction() as tx:
            await tx.put(kind, value)


def same(first: object, second: object) -> bool:
    """Do two documents say the same, whatever the order of their keys."""
    return json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(second, sort_keys=True, ensure_ascii=False)
