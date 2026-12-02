"""What the node keeps in its state directory, so that it comes back without control:
the state it applied, the one it last saw (observe), a firewall change on trial, a version undone, the edge it made.
An edge's state holds its users' preshared keys: every file is the owner's only (0600) in a directory of its own (0700)."""
from __future__ import annotations

import logging
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from awgscale.control.models import NodeState

from .files import read_text, write_atomic
from .models import EdgeKept, Rejected, Trial

log = logging.getLogger("awgscale.node")

PRIVATE_DIR_MODE = 0o700

Kept = TypeVar("Kept", bound=BaseModel)


class CacheFile(StrEnum):
    APPLIED = "state.json"          # the state the node runs: applied, and kept (a firewall on trial only once kept)
    SEEN = "seen.json"              # observe: the last state control gave; never taken for an applied one
    TRIAL = "trial.json"            # a firewall change waiting for a report to get through
    REJECTED = "rejected.json"      # the last version whose firewall was undone
    EDGE = "edge.json"              # the node made an edge's interface, chains and sets


class Cache:
    def __init__(self, directory: Path) -> None:
        self.__directory = directory

    def __read(self, name: CacheFile, shape: type[Kept]) -> Kept | None:
        text = read_text(self.__directory / name)
        if text is None:
            return None
        try:
            return shape.model_validate_json(text)
        except ValidationError:
            log.info("WARN %s cannot be read: it is not taken", self.__directory / name)
            return None

    def __write(self, name: CacheFile, value: BaseModel) -> None:
        self.__directory.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
        write_atomic(self.__directory / name, value.model_dump_json(by_alias=True) + "\n")    # JSON mode: a preshared key as its text, PRIVATE_FILE_MODE

    def __drop(self, name: CacheFile) -> None:
        (self.__directory / name).unlink(missing_ok=True)

    @staticmethod
    def __sound(state: NodeState | None) -> NodeState | None:
        """A kept state whose version is not its own content is not believed."""
        return state if state is not None and state.digest() == state.version else None

    def applied(self) -> NodeState | None:
        return self.__sound(self.__read(CacheFile.APPLIED, NodeState))

    def set_applied(self, state: NodeState | None) -> None:
        if state is None:
            self.__drop(CacheFile.APPLIED)
        else:
            self.__write(CacheFile.APPLIED, state)

    def seen(self) -> NodeState | None:
        return self.__sound(self.__read(CacheFile.SEEN, NodeState))

    def set_seen(self, state: NodeState) -> None:
        self.__write(CacheFile.SEEN, state)

    def trial(self) -> Trial | None:
        return self.__read(CacheFile.TRIAL, Trial)

    def set_trial(self, trial: Trial | None) -> None:
        if trial is None:
            self.__drop(CacheFile.TRIAL)
        else:
            self.__write(CacheFile.TRIAL, trial)

    def rejected(self) -> Rejected | None:
        return self.__read(CacheFile.REJECTED, Rejected)

    def set_rejected(self, rejected: Rejected) -> None:
        self.__write(CacheFile.REJECTED, rejected)

    def edge(self) -> EdgeKept | None:
        return self.__read(CacheFile.EDGE, EdgeKept)

    def set_edge(self, edge: EdgeKept | None) -> None:
        if edge is None:
            self.__drop(CacheFile.EDGE)
        else:
            self.__write(CacheFile.EDGE, edge)
