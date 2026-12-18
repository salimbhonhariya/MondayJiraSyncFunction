"""In-memory stores: the mocked monday.com board, the mocked Jira project, and
bounded logs for the test GUI.

Each store keeps a plain Python list and hands out copies, so callers can't
change stored records by accident.

Swapping to the real systems later: keep these method names and implement them
with API clients instead of lists.
- InMemoryMondayStore -> monday.com GraphQL API (`items` query to read,
  `change_multiple_column_values` / `create_item` mutations to write).
- InMemoryJiraStore   -> Jira Cloud REST API (GET/PUT /rest/api/3/issue/{key},
  POST /rest/api/3/issue, and POST /rest/api/3/issue/{key}/transitions for status).
Note: in-memory data is per process. It is lost on restart, and separate
instances (scale-out) each hold their own copy.
"""

from __future__ import annotations

import re
import threading
from collections import deque
from dataclasses import replace
from typing import Deque, Iterable, List, Optional

from .models import JiraIssue, MondayWorkItem


class InMemoryMondayStore:
    def __init__(self, items: Iterable[MondayWorkItem] = ()) -> None:
        self._items: List[MondayWorkItem] = [replace(i) for i in items]
        self._lock = threading.RLock()

    def list_items(self) -> List[MondayWorkItem]:
        with self._lock:
            return [replace(i) for i in self._items]

    def get(self, item_id: int) -> Optional[MondayWorkItem]:
        with self._lock:
            for item in self._items:
                if item.item_id == item_id:
                    return replace(item)
            return None

    def upsert(self, item: MondayWorkItem) -> MondayWorkItem:
        with self._lock:
            for index, existing in enumerate(self._items):
                if existing.item_id == item.item_id:
                    self._items[index] = replace(item)
                    break
            else:
                self._items.append(replace(item))
            return replace(item)

    def next_item_id(self) -> int:
        with self._lock:
            return max((i.item_id for i in self._items), default=1000) + 1


class InMemoryJiraStore:
    def __init__(self, issues: Iterable[JiraIssue] = ()) -> None:
        self._issues: List[JiraIssue] = [replace(i) for i in issues]
        self._lock = threading.RLock()

    def list_issues(self) -> List[JiraIssue]:
        with self._lock:
            return [replace(i) for i in self._issues]

    def get_by_key(self, key: str) -> Optional[JiraIssue]:
        wanted = key.strip().upper()
        with self._lock:
            for issue in self._issues:
                if issue.key.upper() == wanted:
                    return replace(issue)
            return None

    def upsert(self, issue: JiraIssue) -> JiraIssue:
        with self._lock:
            for index, existing in enumerate(self._issues):
                if existing.key.upper() == issue.key.upper():
                    self._issues[index] = replace(issue)
                    break
            else:
                self._issues.append(replace(issue))
            return replace(issue)

    def next_key(self, project_key: str) -> str:
        pattern = re.compile(rf"^{re.escape(project_key)}-(\d+)$", re.IGNORECASE)
        with self._lock:
            numbers = [int(m.group(1)) for i in self._issues if (m := pattern.match(i.key))]
            return f"{project_key}-{max(numbers, default=100) + 1}"

    def next_issue_id(self) -> str:
        with self._lock:
            numeric = [int(i.issue_id) for i in self._issues if i.issue_id.isdigit()]
            return str(max(numeric, default=10100) + 1)


class RecentLog:
    """Keeps the newest N entries (events, syncs, outbound deliveries)."""

    def __init__(self, size: int = 50) -> None:
        self._entries: Deque[dict] = deque(maxlen=size)
        self._lock = threading.Lock()

    def add(self, entry: dict) -> None:
        with self._lock:
            self._entries.append(entry)

    def newest_first(self) -> List[dict]:
        with self._lock:
            return list(reversed(self._entries))


def seed_monday_items(board_id: int = 5001) -> List[MondayWorkItem]:
    """Sample board: two items already linked to Jira, two not yet linked."""
    return [
        MondayWorkItem(1001, board_id, "Checkout page redesign", "Working on it", "High",
                       "Priya Sharma", "2026-12-01T09:15:00.000Z", jira_issue_key="SYNC-101"),
        MondayWorkItem(1002, board_id, "Payment gateway timeout errors", "Stuck", "Critical",
                       "Daniel Okafor", "2026-12-02T14:40:00.000Z", jira_issue_key="SYNC-102"),
        MondayWorkItem(1003, board_id, "Q1 marketing landing page", "Not Started", "Medium",
                       "Maria Garcia", "2026-12-03T11:05:00.000Z"),
        MondayWorkItem(1004, board_id, "Mobile push notification settings", "Done", "Low",
                       None, "2026-12-04T16:20:00.000Z"),
    ]


def seed_jira_issues() -> List[JiraIssue]:
    """Sample project: two issues linked to monday.com, one not yet linked."""
    return [
        JiraIssue("10101", "SYNC-101", "Checkout page redesign", "In Progress", "High",
                  "Priya Sharma", "2026-12-01T09:15:00.000Z", monday_item_id=1001),
        JiraIssue("10102", "SYNC-102", "Payment gateway timeout errors", "Blocked", "Highest",
                  "Daniel Okafor", "2026-12-02T14:40:00.000Z", monday_item_id=1002),
        JiraIssue("10103", "SYNC-103", "Upgrade API runtime to Python 3.13", "To Do", "Medium",
                  "Chen Wei", "2026-12-05T08:00:00.000Z"),
    ]
