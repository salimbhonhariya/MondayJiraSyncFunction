"""Unit and integration tests for the monday.com <-> Jira sync pipeline."""

from __future__ import annotations

import json
from dataclasses import replace

import azure.functions as func
import pytest

from conftest import JIRA_URL, MONDAY_URL, SECRET, FakeTransport, as_bytes, jira_event, monday_event
from sync_app.broker import PubSubBroker
from sync_app.dispatcher import SIGNATURE_HEADER, sign_payload, verify_signature
from sync_app.echo_guard import EchoGuard
from sync_app.events import (
    TOPIC_JIRA_ISSUE_CHANGED,
    TOPIC_MONDAY_WORKITEM_CHANGED,
    TOPIC_SYNC_COMPLETED,
    MondayWorkItemChangedEvent,
)
from sync_app.handlers import SyncHttpHandlers
from sync_app.mappers import jira_to_monday_fields, monday_to_jira_fields
from sync_app.service import set_container


def post_monday(handlers: SyncHttpHandlers, payload, headers=None):
    return handlers.handle_monday_webhook(as_bytes(payload), headers or {})


def post_jira(handlers: SyncHttpHandlers, payload, headers=None):
    return handlers.handle_jira_webhook(as_bytes(payload), headers or {})


def echo_from(call: dict, keep_metadata: bool, new_id: str) -> tuple:
    """Turn a captured outbound webhook into the webhook the target system would send back."""
    payload = json.loads(call["body"])
    headers = {}
    if keep_metadata:
        headers["X-Sync-Origin"] = call["headers"]["X-Sync-Origin"]
    else:
        payload.pop("sync_metadata")
        if "event" in payload:
            payload["event"]["triggerUuid"] = new_id
        else:
            headers["X-Atlassian-Webhook-Identifier"] = new_id
    return payload, headers


# 1. Challenge handshake

def test_monday_challenge_handshake_echoes_challenge(handlers, transport):
    response = post_monday(handlers, {"challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"})

    assert response.status_code == 200
    assert response.body == {"challenge": "3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"}
    assert transport.calls == []


# 2. monday.com -> pub/sub -> Jira list -> outbound webhook

def test_monday_change_updates_jira_and_fires_signed_outbound_webhook(handlers, container, transport):
    response = post_monday(handlers, monday_event(1001, "evt-m-1", status="Done", priority="Critical",
                                                  assignee="Alex Kim"))

    assert response.status_code == 200, response.body
    assert response.body["status"] == "accepted"
    assert response.body["topic"] == TOPIC_MONDAY_WORKITEM_CHANGED
    assert set(response.body["changed_fields"]) == {"status", "priority", "assignee"}

    issue = container.jira_store.get_by_key("SYNC-101")
    assert (issue.status, issue.priority, issue.assignee) == ("Done", "Highest", "Alex Kim")
    assert issue.summary == "Checkout page redesign"
    assert issue.updated_at == container.monday_store.get(1001).updated_at

    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == JIRA_URL
    assert verify_signature(SECRET, call["body"], call["headers"][SIGNATURE_HEADER])
    assert call["payload"]["issue"]["key"] == "SYNC-101"
    assert call["payload"]["issue"]["fields"]["status"] == {"name": "Done"}
    assert call["payload"]["sync_metadata"]["origin"] == "sync:monday->jira"
    assert call["payload"]["sync_metadata"]["source_event_id"] == "evt-m-1"

    topics = [e["topic"] for e in container.event_log.newest_first()]
    assert topics == [TOPIC_SYNC_COMPLETED, TOPIC_MONDAY_WORKITEM_CHANGED]
    assert response.body["outbound_webhooks"][0]["status"] == "delivered"


def test_monday_change_on_unlinked_item_creates_and_links_jira_issue(handlers, container, transport):
    response = post_monday(handlers, monday_event(1003, "evt-m-new", status="Working on it"))

    assert response.status_code == 200
    item = container.monday_store.get(1003)
    assert item.jira_issue_key == "SYNC-104"
    issue = container.jira_store.get_by_key("SYNC-104")
    assert issue.monday_item_id == 1003
    assert (issue.summary, issue.status, issue.priority) == ("Q1 marketing landing page", "In Progress", "Medium")
    assert response.body["syncs"][0]["action"] == "created"
    assert len(transport.calls) == 1


def test_real_monday_single_column_payload_shape_is_supported(handlers, container):
    payload = {"event": {"pulseId": 1002, "pulseName": "Payment gateway timeout errors", "boardId": 5001,
                         "columnId": "status", "value": {"label": {"index": 1, "text": "Done"}},
                         "triggerUuid": "evt-real-shape"}}
    response = post_monday(handlers, payload)

    assert response.status_code == 200
    assert response.body["changed_fields"] == ["status"]
    assert container.jira_store.get_by_key("SYNC-102").status == "Done"


# 3. Jira -> pub/sub -> monday.com list -> outbound webhook

def test_jira_change_updates_monday_and_fires_signed_outbound_webhook(handlers, container, transport):
    response = post_jira(handlers, jira_event("SYNC-102", status="In Progress", priority="High"),
                         {"X-Atlassian-Webhook-Identifier": "evt-j-1"})

    assert response.status_code == 200, response.body
    assert response.body["status"] == "accepted"
    assert response.body["topic"] == TOPIC_JIRA_ISSUE_CHANGED
    item = container.monday_store.get(1002)
    assert (item.status, item.priority) == ("Working on it", "High")

    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == MONDAY_URL
    assert verify_signature(SECRET, call["body"], call["headers"][SIGNATURE_HEADER])
    assert call["payload"]["event"]["pulseId"] == 1002
    assert call["payload"]["sync_metadata"]["origin"] == "sync:jira->monday"


def test_jira_change_on_unlinked_issue_creates_and_links_monday_item(handlers, container, transport):
    response = post_jira(handlers, jira_event("SYNC-103", status="In Progress"), {"X-Atlassian-Webhook-Identifier": "evt-j-new"})

    assert response.status_code == 200
    issue = container.jira_store.get_by_key("SYNC-103")
    assert issue.monday_item_id == 1005
    item = container.monday_store.get(1005)
    assert (item.name, item.status, item.jira_issue_key) == ("Upgrade API runtime to Python 3.13", "Working on it", "SYNC-103")
    assert len(transport.calls) == 1


def test_jira_unassign_clears_monday_assignee(handlers, container):
    response = post_jira(handlers, jira_event("SYNC-101", assignee=None), {"X-Atlassian-Webhook-Identifier": "evt-unassign"})

    assert response.status_code == 200
    assert container.monday_store.get(1001).assignee is None


# 4. Loop prevention and deduplication

def test_duplicate_event_id_is_processed_once(handlers, transport):
    payload = monday_event(1001, "evt-dup", status="Done")

    first = post_monday(handlers, payload)
    second = post_monday(handlers, payload)

    assert first.body["status"] == "accepted"
    assert second.status_code == 200
    assert second.body["status"] == "duplicate"
    assert len(transport.calls) == 1


def test_identical_payload_without_event_id_is_deduplicated(handlers, transport):
    payload = monday_event(1001, None, status="Done")

    assert post_monday(handlers, payload).body["status"] == "accepted"
    assert post_monday(handlers, payload).body["status"] == "duplicate"
    assert len(transport.calls) == 1


def test_echo_carrying_sync_metadata_is_ignored(handlers, container, transport):
    post_monday(handlers, monday_event(1001, "evt-origin", status="Done"))
    echo, headers = echo_from(transport.calls[0], keep_metadata=True, new_id="unused")

    response = post_jira(handlers, echo, headers)

    assert response.body["status"] == "ignored"
    assert response.body["reason"] == "echo_sync_metadata"
    assert len(transport.calls) == 1


def test_echo_without_metadata_is_ignored_by_fingerprint(handlers, container, transport):
    """Real Jira won't return our metadata; the fingerprint of our write still catches the echo."""
    post_monday(handlers, monday_event(1001, "evt-origin", status="Done", priority="Low"))
    echo, headers = echo_from(transport.calls[0], keep_metadata=False, new_id="jira-echo-1")

    response = post_jira(handlers, echo, headers)

    assert response.body["status"] == "ignored"
    assert response.body["reason"] == "echo_of_sync_write"
    assert len(transport.calls) == 1
    assert [e["topic"] for e in container.event_log.newest_first()].count(TOPIC_JIRA_ISSUE_CHANGED) == 0


def test_full_round_trip_does_not_ping_pong(handlers, container, transport):
    """monday -> Jira -> (echo) -> nothing more, in both directions."""
    post_monday(handlers, monday_event(1002, "evt-a", status="Done"))
    jira_echo, jira_headers = echo_from(transport.calls[-1], keep_metadata=False, new_id="echo-a")
    post_jira(handlers, jira_echo, jira_headers)

    post_jira(handlers, jira_event("SYNC-101", priority="Low"), {"X-Atlassian-Webhook-Identifier": "evt-b"})
    monday_echo, monday_headers = echo_from(transport.calls[-1], keep_metadata=False, new_id="echo-b")
    post_monday(handlers, monday_echo, monday_headers)

    assert len(transport.calls) == 2
    assert [c["url"] for c in transport.calls] == [JIRA_URL, MONDAY_URL]
    assert container.monday_store.get(1002).status == "Done"
    assert container.jira_store.get_by_key("SYNC-101").priority == "Low"
    assert container.monday_store.get(1001).priority == "Low"


def test_genuine_change_after_a_sync_is_not_suppressed(handlers, container, transport):
    post_monday(handlers, monday_event(1001, "evt-1", status="Done"))

    response = post_jira(handlers, jira_event("SYNC-101", status="Blocked"), {"X-Atlassian-Webhook-Identifier": "evt-2"})

    assert response.body["status"] == "accepted"
    assert container.monday_store.get(1001).status == "Stuck"
    assert len(transport.calls) == 2


def test_change_back_to_synced_value_after_genuine_change_is_not_suppressed(handlers, container, transport):
    post_monday(handlers, monday_event(1001, "evt-1", status="Done"))           # syncs Jira to Done
    post_jira(handlers, jira_event("SYNC-101", status="Blocked"), {"X-Atlassian-Webhook-Identifier": "evt-2"})

    response = post_jira(handlers, jira_event("SYNC-101", status="Done"), {"X-Atlassian-Webhook-Identifier": "evt-3"})

    assert response.body["status"] == "accepted"
    assert container.monday_store.get(1001).status == "Done"


def test_webhook_with_no_actual_change_is_reported_unchanged(handlers, transport):
    response = post_monday(handlers, monday_event(1001, "evt-same", status="Working on it"))

    assert response.body["status"] == "unchanged"
    assert transport.calls == []


def test_stale_source_does_not_overwrite_newer_target(handlers, container, transport):
    newer = replace(container.jira_store.get_by_key("SYNC-101"), status="Blocked", updated_at="2099-01-01T00:00:00.000Z")
    container.jira_store.upsert(newer)

    response = post_monday(handlers, monday_event(1001, "evt-stale", status="Done"))

    assert response.body["syncs"][0]["action"] == "skipped_stale"
    assert container.jira_store.get_by_key("SYNC-101").status == "Blocked"
    assert transport.calls == []


# 5. Validation and error handling

@pytest.mark.parametrize("payload, code", [
    (monday_event(None, "evt-x", status="Done"), "missing_item_id"),
    ({"event": {"pulseId": "not-a-number"}}, "missing_item_id"),
    ({"no_event": True}, "missing_event"),
    (b'{"event": {"pulseId": 1001,', "malformed_json"),
    (b"", "empty_body"),
    (b"[1, 2, 3]", "invalid_payload"),
])
def test_monday_bad_payloads_are_rejected(handlers, transport, payload, code):
    response = post_monday(handlers, payload)

    assert response.status_code == 400
    assert response.body["error"] == code
    assert transport.calls == []


@pytest.mark.parametrize("payload, code", [
    (jira_event(None, status="Done"), "missing_issue_id"),
    ({"webhookEvent": "jira:issue_updated"}, "missing_issue_id"),
    (b"not json", "malformed_json"),
])
def test_jira_bad_payloads_are_rejected(handlers, payload, code):
    response = post_jira(handlers, payload)

    assert response.status_code == 400
    assert response.body["error"] == code


def test_unknown_records_return_404(handlers, transport):
    assert post_monday(handlers, monday_event(9999, "evt-u1", status="Done")).status_code == 404
    assert post_jira(handlers, jira_event("NOPE-1", status="Done")).status_code == 404
    assert transport.calls == []


def test_invalid_field_values_return_422(handlers, container):
    response = post_monday(handlers, monday_event(1001, "evt-bad", status="Exploded"))

    assert response.status_code == 422
    assert response.body["error"] == "invalid_field_value"
    assert container.monday_store.get(1001).status == "Working on it"


def test_failed_outbound_delivery_is_logged_without_breaking_the_sync(settings):
    from sync_app.service import build_container

    failing = FakeTransport(status_code=503)
    handlers = SyncHttpHandlers(build_container(settings, failing))

    response = post_monday(handlers, monday_event(1001, "evt-fail", status="Done"))

    assert response.body["status"] == "accepted"
    assert handlers.c.jira_store.get_by_key("SYNC-101").status == "Done"
    assert response.body["outbound_webhooks"][0]["status"] == "failed"


# Building blocks

def test_signature_round_trip_and_tamper_detection():
    body = b'{"hello":"world"}'
    signature = sign_payload(SECRET, body)

    assert signature.startswith("sha256=")
    assert verify_signature(SECRET, body, signature)
    assert not verify_signature(SECRET, body + b" ", signature)
    assert not verify_signature("other-secret", body, signature)
    assert not verify_signature(SECRET, body, None)


def test_broker_deduplicates_and_isolates_failing_subscribers():
    broker = PubSubBroker()
    received = []

    def failing(event):
        raise RuntimeError("boom")

    broker.subscribe(TOPIC_MONDAY_WORKITEM_CHANGED, failing, "failing")
    broker.subscribe(TOPIC_MONDAY_WORKITEM_CHANGED, received.append, "recorder")
    event = MondayWorkItemChangedEvent(event_id="e1", origin="test", correlation_id="c1", item_id=1)

    first = broker.publish(event)
    second = broker.publish(event)

    assert [(s.subscriber, s.ok) for s in first.subscribers] == [("failing", False), ("recorder", True)]
    assert second.duplicate
    assert received == [event]


def test_echo_guard_expires_entries():
    now = [0.0]
    guard = EchoGuard(ttl_seconds=10, clock=lambda: now[0])
    guard.remember("jira", "SYNC-1", "fp")

    assert guard.is_echo("jira", "SYNC-1", "fp")
    assert guard.is_echo("jira", "SYNC-1", "fp")  # several echo webhooks for one write
    assert not guard.is_echo("jira", "SYNC-1", "other")
    now[0] = 11
    assert not guard.is_echo("jira", "SYNC-1", "fp")


def test_mappers_round_trip(container):
    item = container.monday_store.get(1002)
    issue_fields = monday_to_jira_fields(item)
    assert (issue_fields["status"], issue_fields["priority"]) == ("Blocked", "Highest")

    issue = replace(container.jira_store.get_by_key("SYNC-102"), **issue_fields)
    back = jira_to_monday_fields(issue)
    assert (back["name"], back["status"], back["priority"]) == (item.name, item.status, item.priority)


# Azure Functions HTTP layer

def _user_function(fn):
    return fn.build().get_user_function() if hasattr(fn, "build") else fn


@pytest.fixture
def function_app_module(container):
    import function_app

    set_container(container)
    yield function_app
    set_container(None)


def test_http_trigger_challenge_and_webhook(function_app_module, transport):
    challenge = func.HttpRequest("POST", "/api/monday/webhook", body=b'{"challenge":"abc"}', headers={})
    response = _user_function(function_app_module.monday_webhook)(challenge)
    assert response.status_code == 200
    assert json.loads(response.get_body()) == {"challenge": "abc"}

    change = func.HttpRequest("POST", "/api/jira/webhook",
                              body=as_bytes(jira_event("SYNC-101", status="Done")),
                              headers={"X-Atlassian-Webhook-Identifier": "evt-http"})
    response = _user_function(function_app_module.jira_webhook)(change)
    assert response.status_code == 200
    assert json.loads(response.get_body())["status"] == "accepted"
    assert len(transport.calls) == 1


def test_http_test_ui_and_state(function_app_module):
    page = _user_function(function_app_module.test_ui)(func.HttpRequest("GET", "/api/test-ui", body=b""))
    assert page.status_code == 200
    assert page.mimetype == "text/html"
    assert b"Mocked monday.com work items" in page.get_body()

    state = _user_function(function_app_module.sync_state)(func.HttpRequest("GET", "/api/sync/state", body=b""))
    data = json.loads(state.get_body())
    assert len(data["monday_items"]) == 4
    assert len(data["jira_issues"]) == 3
