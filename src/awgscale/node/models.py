"""What the node agent keeps on its disk besides the states themselves."""
from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, Field

from awgscale.control.models import DIGEST_LENGTH, NodeState


class Trial(BaseModel):
    """A firewall change on trial: kept only when a report reaches control before `deadline` and control verifies SSH from outside; else the previous
    firewall (and the state applied before) is put back. Written before the new firewall is."""

    state: NodeState = Field(description="The state applied on trial: becomes the applied one when a report is verified")
    deadline: AwareDatetime = Field(description="When the change is undone unless a report was verified")
    previous_firewall: str | None = Field(description="The firewall's settings file as it was before the trial; None: there was none")
    previous: NodeState | None = Field(description="The state applied before the trial; None: none was")


class Rejected(BaseModel):
    """A version whose firewall was undone: it is not applied again; a newer version is."""

    version: str = Field(min_length=DIGEST_LENGTH, max_length=DIGEST_LENGTH, description="The version undone")
    at: AwareDatetime = Field(description="When it was undone")
