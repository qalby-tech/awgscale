"""How control says no to a caller it does not believe."""
from __future__ import annotations


class Forbidden(Exception):
    """The certificate or the address does not name a caller allowed to ask this. Answered 403."""
