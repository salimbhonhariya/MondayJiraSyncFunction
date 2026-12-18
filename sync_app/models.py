"""Records held by the two mocked systems, plus timestamp helpers."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional

MONDAY_STATUSES = ("Not Started", "Working on it", "Stuck", "Done")
MONDAY_PRIORITIES = ("Critical", "High", "Medium", "Low")
JIRA_STATUSES = ("To Do", "In Progress", "Blocked", "Done")
JIRA_PRIORITIES = ("Highest", "High", "Medium", "Low")

# Fields that are synced between the systems. Timestamps and links are not
# "business" changes: writing them never triggers a sync on their own.
MONDAY_SYNC_FIELDS = ("name", "status", "priority", "assignee")
JIRA_SYNC_FIELDS = ("summary", "status", "priority", "assignee")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_COMPACT_OFFSET = re.compile(r"([+-]\d{2})(\d{2})$")


def parse_timestamp(value: str) -> datetime:
    """Parse ISO-8601 timestamps, including Jira's "+0000" offset style."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    text = _COMPACT_OFFSET.sub(r"\1:\2", text)
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def is_newer(candidate: str, reference: str) -> bool:
    """True when `candidate` is strictly later than `reference`."""
    return parse_timestamp(candidate) > parse_timestamp(reference)


@dataclass
class MondayWorkItem:
    """A monday.com board item (a "pulse" in monday.com webhook payloads)."""

    item_id: int
    board_id: int
    name: str
    status: str
    priority: str
    assignee: Optional[str]
    updated_at: str
    jira_issue_key: Optional[str] = None  # link column: the synced Jira issue

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class JiraIssue:
    """A Jira issue."""

    issue_id: str
    key: str
    summary: str
    status: str
    priority: str
    assignee: Optional[str]
    updated_at: str
    monday_item_id: Optional[int] = None  # custom field: the synced monday.com item

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
