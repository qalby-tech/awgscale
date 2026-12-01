"""An exit's node agent as the panel sees it: the mode recorded here beside what control knows of the node."""
from __future__ import annotations

from datetime import datetime, timedelta

from awgscale.control.models import NodeSummary
from awgscale.core.nodes import NodeMode

from .models import SHORT_VERSION_LENGTH, AgentStatus, ExitAgent, Node


def short(version: str | None) -> str | None:
    return version[:SHORT_VERSION_LENGTH] if version else None


def status_of(summary: NodeSummary | None, now: datetime, silent_after: timedelta) -> AgentStatus:
    """The node in one word; the first that holds of: silent, error, observe, applying, synced."""
    report = summary.report if summary else None
    if summary is None or report is None or summary.reported is None or now - summary.reported > silent_after:
        return AgentStatus.SILENT
    if report.error or summary.error:
        return AgentStatus.ERROR
    if report.mode is NodeMode.OBSERVE:
        return AgentStatus.OBSERVE
    if report.trial is not None or report.applied != summary.version:
        return AgentStatus.APPLYING
    return AgentStatus.SYNCED


def agent_of(index: int, node: Node | None, summary: NodeSummary | None, now: datetime, silent_after: timedelta) -> ExitAgent:
    """One exit's agent. With no record here it is a node control knows of and this service did not make;
    before its first report, only the record and the version compiled for it are known."""
    report = summary.report if summary else None
    # a record from before the per-exit mode names none: the agent's own word then, else observe
    mode = node.node_mode if node and node.node_mode else (report.mode if report else NodeMode.OBSERVE)
    return ExitAgent(
        index=index,
        managed=bool(node and node.managed),
        mode=mode,
        status=status_of(summary, now, silent_after),
        version=short(summary.version if summary else None),
        applied=short(report.applied if report else None),
        reported=summary.reported if summary else None,
        error=(report.error if report else None) or (summary.error if summary else None),
        handshake_age_seconds=report.handshake_age_seconds if report else None,
        received_bytes=report.received_bytes if report else 0,
        sent_bytes=report.sent_bytes if report else 0,
        load=report.load if report else None,
        stats_answers=report.stats_answers if report else None,
        pending=list(report.pending) if report else [],
        trial=report is not None and report.trial is not None,
    )
