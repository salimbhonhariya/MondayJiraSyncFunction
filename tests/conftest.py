from __future__ import annotations

import json
from typing import Dict, List, Optional

import pytest

from sync_app.config import Settings
from sync_app.dispatcher import TransportResult
from sync_app.handlers import SyncHttpHandlers
from sync_app.service import Container, build_container

SECRET = "test-signing-secret"
JIRA_URL = "https://jira.example.test/hooks/sync"
MONDAY_URL = "https://monday.example.test/hooks/sync"


class FakeTransport:
    """Captures outbound webhooks instead of sending them."""

    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code
        self.calls: List[dict] = []

    def post(self, url: str, body: bytes, headers: Dict[str, str], timeout: float) -> TransportResult:
        self.calls.append({"url": url, "body": body, "headers": headers, "payload": json.loads(body)})
        return TransportResult(self.status_code)


@pytest.fixture
def settings() -> Settings:
    return Settings(signing_secret=SECRET, jira_callback_url=JIRA_URL, monday_callback_url=MONDAY_URL)


@pytest.fixture
def transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def container(settings: Settings, transport: FakeTransport) -> Container:
    return build_container(settings, transport)


@pytest.fixture
def handlers(container: Container) -> SyncHttpHandlers:
    return SyncHttpHandlers(container)


def as_bytes(payload) -> bytes:
    return payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")


def monday_event(item_id: Optional[int], trigger_uuid: Optional[str] = None, **columns) -> dict:
    event: dict = {"type": "update_column_value", "boardId": 5001, "columnValues": columns}
    if item_id is not None:
        event["pulseId"] = item_id
    if trigger_uuid:
        event["triggerUuid"] = trigger_uuid
    return {"event": event}


def jira_event(key: Optional[str], **fields) -> dict:
    shaped = {}
    for name, value in fields.items():
        if name in ("status", "priority"):
            shaped[name] = {"name": value}
        elif name == "assignee":
            shaped[name] = {"displayName": value} if value else None
        else:
            shaped[name] = value
    issue: dict = {"fields": shaped}
    if key is not None:
        issue["key"] = key
    return {"webhookEvent": "jira:issue_updated", "issue": issue}
