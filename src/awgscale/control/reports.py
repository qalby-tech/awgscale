"""The nodes' last reports: in memory for the answers, and in the database (`meta`, key `nodereports`) so that
the panel still sees when a node last spoke after control restarts — a node that is down sends nothing new."""
from __future__ import annotations

import logging

from pydantic import ValidationError

from awgscale.exits.registry import KeyValue
from awgscale.service.errors import Down

from .models import ReportedNode

log = logging.getLogger("awgscale.control")

REPORTS_KEY = "nodereports"


class Reports:
    def __init__(self, store: KeyValue) -> None:
        self.__store = store
        self.__last: dict[int, ReportedNode] = {}

    async def load(self) -> None:
        """At start: what was kept. A database that is away leaves the book empty until the nodes report again."""
        try:
            kept = await self.__store.get(REPORTS_KEY)
        except Down as e:
            log.info("WARN the reports kept before are not read: %s", e)
            return
        for raw in kept.values():
            try:
                reported = ReportedNode.model_validate(raw)
            except ValidationError:
                continue
            self.__last[reported.index] = reported

    def last(self, index: int) -> ReportedNode | None:
        return self.__last.get(index)

    async def put(self, reported: ReportedNode) -> None:
        """Kept in memory at once; written to the database too. A database that is away costs only the copy there:
        the node reports again within a minute."""
        self.__last[reported.index] = reported
        document = {str(index): node.model_dump(mode="json") for index, node in sorted(self.__last.items())}
        try:
            await self.__store.put(REPORTS_KEY, document)
        except Down as e:
            log.info("WARN the report of node %s is not kept in the database: %s", reported.index, e)
