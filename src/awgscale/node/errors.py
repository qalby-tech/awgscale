"""How the node agent says something did not work."""
from __future__ import annotations


class ApplyFailed(Exception):
    """A state could not be applied (or described). The text is for the admin and goes into the report."""


class LinkMissing(ApplyFailed):
    """The link's interface is not there: the file is written, the host's awg-quick@awgc brings it up."""


class ControlAway(Exception):
    """Control could not be asked, or answered something that is not an answer."""
