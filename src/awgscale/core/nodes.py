"""What the entry's services and the node agents share about a node, with no package of either imported:
the exits service installs a node in a mode, control and the node speak of it."""
from __future__ import annotations

from enum import StrEnum


class NodeMode(StrEnum):
    """How a node agent treats a state: says what it would change, or changes it."""

    OBSERVE = "observe"
    APPLY = "apply"


class ExitRole(StrEnum):
    """What a server behind an exit is, as its record says: an exit only, or an exit that is also an entry
    for people abroad. None in a record (one from before the roles) is an exit."""

    EXIT = "exit"
    EDGE = "edge"


class UserEntry(StrEnum):
    """Where a user's device connects: the home entry, or the edges abroad (the same config, another endpoint)."""

    RU = "ru"
    EU = "eu"
