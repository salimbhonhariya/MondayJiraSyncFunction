"""Field mapping between monday.com and Jira, in both directions, plus the
payload shapes used for outbound webhooks.

Assignees are matched by display name. With the real APIs, replace that with a
user directory lookup (monday.com user ID <-> Jira accountId), usually by email.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Optional

from .models import JiraIssue, MondayWorkItem

MONDAY_TO_JIRA_STATUS = {
    "Not Started": "To Do",
    "Working on it": "In Progress",
    "Stuck": "Blocked",
    "Done": "Done",
}
JIRA_TO_MONDAY_STATUS = {jira: monday for monday, jira in MONDAY_TO_JIRA_STATUS.items()}

MONDAY_TO_JIRA_PRIORITY = {
    "Critical": "Highest",
    "High": "High",
    "Medium": "Medium",
    "Low": "Low",
}
JIRA_TO_MONDAY_PRIORITY = {jira: monday for monday, jira in MONDAY_TO_JIRA_PRIORITY.items()}


class MappingError(ValueError):
    pass


def _map(table: Dict[str, str], value: str, what: str) -> str:
    try:
        return table[value]
    except KeyError:
        raise MappingError(f"No mapping for {what} '{value}'.") from None


def monday_to_jira_fields(item: MondayWorkItem) -> Dict[str, Any]:
    return {
        "summary": item.name,
        "status": _map(MONDAY_TO_JIRA_STATUS, item.status, "monday.com status"),
        "priority": _map(MONDAY_TO_JIRA_PRIORITY, item.priority, "monday.com priority"),
        "assignee": item.assignee,
        "updated_at": item.updated_at,
    }


def jira_to_monday_fields(issue: JiraIssue) -> Dict[str, Any]:
    return {
        "name": issue.summary,
        "status": _map(JIRA_TO_MONDAY_STATUS, issue.status, "Jira status"),
        "priority": _map(JIRA_TO_MONDAY_PRIORITY, issue.priority, "Jira priority"),
        "assignee": issue.assignee,
        "updated_at": issue.updated_at,
    }


def _fingerprint(system: str, values: tuple) -> str:
    raw = json.dumps([system, *values], separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def monday_fingerprint(item: MondayWorkItem) -> str:
    """Hash of the synced fields; used to recognise our own writes coming back."""
    return _fingerprint("monday", (item.name, item.status, item.priority, item.assignee))


def jira_fingerprint(issue: JiraIssue) -> str:
    return _fingerprint("jira", (issue.summary, issue.status, issue.priority, issue.assignee))


def to_jira_webhook_payload(issue: Dict[str, Any], sync_metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Outbound payload shaped like a Jira "issue updated" webhook."""
    assignee: Optional[Dict[str, str]] = (
        {"displayName": issue["assignee"]} if issue.get("assignee") else None
    )
    return {
        "webhookEvent": "jira:issue_updated",
        "issue": {
            "id": issue["issue_id"],
            "key": issue["key"],
            "fields": {
                "summary": issue["summary"],
                "status": {"name": issue["status"]},
                "priority": {"name": issue["priority"]},
                "assignee": assignee,
                "updated": issue["updated_at"],
                "mondayItemId": issue.get("monday_item_id"),
            },
        },
        "sync_metadata": sync_metadata,
    }


def to_monday_webhook_payload(item: Dict[str, Any], sync_metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Outbound payload shaped like a monday.com webhook event."""
    return {
        "event": {
            "type": "update_column_value",
            "boardId": item["board_id"],
            "pulseId": item["item_id"],
            "pulseName": item["name"],
            "columnValues": {
                "name": item["name"],
                "status": item["status"],
                "priority": item["priority"],
                "assignee": item["assignee"],
                "jira_issue_key": item.get("jira_issue_key"),
            },
            "triggerUuid": sync_metadata["outbound_event_id"],
            "triggerTime": item["updated_at"],
        },
        "sync_metadata": sync_metadata,
    }
