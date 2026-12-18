"""Event types and topics used on the pub/sub broker.

Every event carries:
- event_id: unique per event; the broker drops a second event with the same ID.
- origin: who caused it ("monday_webhook", "jira_webhook", "sync:monday->jira", ...).
- correlation_id: shared by every event in one chain (webhook -> sync -> outbound).
- causation_id: the event_id of the event that directly caused this one.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar, Dict, Optional, Tuple

from .models import utc_now_iso

TOPIC_MONDAY_WORKITEM_CHANGED = "monday.workitem.changed"
TOPIC_JIRA_ISSUE_CHANGED = "jira.issue.changed"
TOPIC_SYNC_COMPLETED = "sync.completed"

ORIGIN_MONDAY_WEBHOOK = "monday_webhook"
ORIGIN_JIRA_WEBHOOK = "jira_webhook"
ORIGIN_SYNC_MONDAY_TO_JIRA = "sync:monday->jira"
ORIGIN_SYNC_JIRA_TO_MONDAY = "sync:jira->monday"
SYNC_ORIGIN_PREFIX = "sync:"

DIRECTION_MONDAY_TO_JIRA = "monday->jira"
DIRECTION_JIRA_TO_MONDAY = "jira->monday"

# Sync outcomes. Only "created" and "updated" fire an outbound webhook.
ACTION_CREATED = "created"
ACTION_UPDATED = "updated"
ACTION_UNCHANGED = "unchanged"
ACTION_SKIPPED_STALE = "skipped_stale"


def new_id() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, kw_only=True)
class SyncEvent:
    TOPIC: ClassVar[str] = ""

    event_id: str = field(default_factory=new_id)
    origin: str
    correlation_id: str
    causation_id: Optional[str] = None
    occurred_at: str = field(default_factory=utc_now_iso)

    @property
    def topic(self) -> str:
        return self.TOPIC

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["topic"] = self.topic
        data["type"] = type(self).__name__
        return data


@dataclass(frozen=True, kw_only=True)
class MondayWorkItemChangedEvent(SyncEvent):
    """A monday.com item changed because monday.com sent us a webhook."""

    TOPIC: ClassVar[str] = TOPIC_MONDAY_WORKITEM_CHANGED

    item_id: int
    changed_fields: Tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class JiraIssueChangedEvent(SyncEvent):
    """A Jira issue changed because Jira sent us a webhook."""

    TOPIC: ClassVar[str] = TOPIC_JIRA_ISSUE_CHANGED

    issue_key: str
    changed_fields: Tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class SyncCompletedEvent(SyncEvent):
    """A consumer finished copying a change to the other system."""

    TOPIC: ClassVar[str] = TOPIC_SYNC_COMPLETED

    direction: str
    target_system: str  # "jira" or "monday"
    source_id: str
    target_id: Optional[str]
    action: str
    target_snapshot: Optional[Dict[str, Any]] = None
