"""Parsing and validation of inbound webhook payloads.

monday.com payloads follow its webhook shape:
    {"challenge": "..."}                          (subscription handshake)
    {"event": {"pulseId": 1001, "boardId": 5001, "triggerUuid": "...",
               "columnId": "status", "value": {"label": {"text": "Done"}}}}
For testing, `event.columnValues` may carry several fields at once:
    {"event": {"pulseId": 1001, "columnValues": {"status": "Done", "priority": "High"}}}

Jira payloads follow its webhook shape:
    {"webhookEvent": "jira:issue_updated",
     "issue": {"key": "SYNC-101", "fields": {"summary": "...", "status": {"name": "Done"},
               "priority": {"name": "High"}, "assignee": {"displayName": "..."}}}}
The event ID comes from the X-Atlassian-Webhook-Identifier header when present.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional

from .models import MONDAY_SYNC_FIELDS


class WebhookValidationError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class InboundChange:
    record_id: str
    event_id: str
    changes: Dict[str, Optional[str]] = field(default_factory=dict)
    correlation_id: Optional[str] = None
    sync_origin: Optional[str] = None


def header(headers: Mapping[str, str], name: str) -> Optional[str]:
    """Case-insensitive header lookup."""
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def parse_json(body: bytes) -> Dict[str, Any]:
    if not body or not body.strip():
        raise WebhookValidationError("empty_body", "Request body is empty.")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise WebhookValidationError("malformed_json", "Request body is not valid JSON.") from None
    if not isinstance(payload, dict):
        raise WebhookValidationError("invalid_payload", "Request body must be a JSON object.")
    return payload


def monday_challenge(payload: Dict[str, Any]) -> Optional[str]:
    challenge = payload.get("challenge")
    if challenge is None:
        return None
    if not isinstance(challenge, str) or not challenge:
        raise WebhookValidationError("invalid_challenge", "'challenge' must be a non-empty string.")
    return challenge


def _derived_event_id(body: bytes) -> str:
    # Same body => same ID, so an exact replay without an ID is still deduplicated.
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _text(value: Any) -> Optional[str]:
    """Reduce monday.com / Jira field values to plain text."""
    if value is None:
        return None
    if isinstance(value, dict):
        for path in (("label", "text"), ("text",), ("name",), ("displayName",), ("value",)):
            current: Any = value
            for part in path:
                current = current.get(part) if isinstance(current, dict) else None
            if current is not None:
                return _text(current)
        return None
    text = str(value).strip()
    return text or None


def _metadata(payload: Dict[str, Any], headers: Mapping[str, str]) -> tuple:
    metadata = payload.get("sync_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    origin = metadata.get("origin") or header(headers, "X-Sync-Origin")
    correlation_id = header(headers, "X-Correlation-Id") or metadata.get("correlation_id")
    return origin, correlation_id


def parse_monday_webhook(payload: Dict[str, Any], headers: Mapping[str, str], body: bytes) -> InboundChange:
    event = payload.get("event")
    if not isinstance(event, dict):
        raise WebhookValidationError("missing_event", "Payload must contain an 'event' object.")

    raw_id = event.get("pulseId", event.get("itemId"))
    try:
        item_id = int(raw_id)
    except (TypeError, ValueError):
        raise WebhookValidationError("missing_item_id", "event.pulseId (the monday.com item ID) is required.") from None

    changes: Dict[str, Optional[str]] = {}
    column_values = event.get("columnValues")
    if isinstance(column_values, dict):
        for name in MONDAY_SYNC_FIELDS:
            if name in column_values:
                changes[name] = _text(column_values[name])
    column_id = event.get("columnId")
    if column_id in MONDAY_SYNC_FIELDS and "value" in event:
        changes[column_id] = _text(event["value"])
    if "name" not in changes and event.get("pulseName") is not None:
        changes["name"] = _text(event["pulseName"])

    origin, correlation_id = _metadata(payload, headers)
    event_id = _text(event.get("triggerUuid")) or header(headers, "X-Event-Id") or _derived_event_id(body)
    return InboundChange(str(item_id), event_id, changes, correlation_id, origin)


def parse_jira_webhook(payload: Dict[str, Any], headers: Mapping[str, str], body: bytes) -> InboundChange:
    issue = payload.get("issue")
    if not isinstance(issue, dict):
        raise WebhookValidationError("missing_issue_id", "Payload must contain an 'issue' object with a 'key'.")
    key = _text(issue.get("key"))
    if not key:
        raise WebhookValidationError("missing_issue_id", "issue.key (the Jira issue key) is required.")
    fields = issue.get("fields") or {}
    if not isinstance(fields, dict):
        raise WebhookValidationError("invalid_payload", "issue.fields must be an object.")

    changes: Dict[str, Optional[str]] = {}
    for name in ("summary", "status", "priority", "assignee"):
        if name in fields:
            changes[name] = _text(fields[name])

    origin, correlation_id = _metadata(payload, headers)
    event_id = (
        header(headers, "X-Atlassian-Webhook-Identifier")
        or _text(payload.get("webhookEventId"))
        or header(headers, "X-Event-Id")
        or _derived_event_id(body)
    )
    return InboundChange(key.upper(), event_id, changes, correlation_id, origin)
