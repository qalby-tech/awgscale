"""What the entry's services and the node agents share about a node, with no package of either imported:
the exits service installs a node in a mode, control and the node speak of it."""
from __future__ import annotations

from enum import StrEnum


class NodeMode(StrEnum):
    """How a node agent treats a state: says what it would change, or changes it."""

    OBSERVE = "observe"
    APPLY = "apply"
