"""HTTP request handling, independent of the Azure Functions SDK.

function_app.py turns HTTP requests into calls on SyncHttpHandlers and turns the
HandlerResponse back into an HTTP response. Keeping this layer free of
azure.functions makes it easy to unit test.

Inbound webhook flow (both systems):
  1. Parse and validate              -> 400 malformed / missing ID
  2. Carries our sync_metadata?      -> 200 ignored (echo)
  3. Event ID already seen?          -> 200 duplicate
  4. Record exists?                  -> 404 unknown record
  5. Values valid for that system?   -> 422 invalid field value
  6. Matches our last sync write?    -> 200 ignored (echo)
  7. Anything actually changed?      -> 200 unchanged
  8. Save, publish *.changed event   -> consumer syncs -> outbound webhook
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .events import (
    ORIGIN_JIRA_WEBHOOK,
    ORIGIN_MONDAY_WEBHOOK,
    SYNC_ORIGIN_PREFIX,
    JiraIssueChangedEvent,
    MondayWorkItemChangedEvent,
    SyncEvent,
    new_id,
)
from .mappers import jira_fingerprint, monday_fingerprint
from .models import (
    JIRA_PRIORITIES,
    JIRA_STATUSES,
    JIRA_SYNC_FIELDS,
    MONDAY_PRIORITIES,
    MONDAY_STATUSES,
    MONDAY_SYNC_FIELDS,
    utc_now_iso,
)
from .service import Container
from .test_ui import TEST_UI_HTML
from .webhook_parsing import (
    InboundChange,
    WebhookValidationError,
    monday_challenge,
    parse_jira_webhook,
    parse_json,
    parse_monday_webhook,
)

logger = logging.getLogger(__name__)


@dataclass
class HandlerResponse:
    status_code: int
    body: Union[Dict[str, Any], str]
    mimetype: str = "application/json"
    headers: Dict[str, str] = field(default_factory=dict)


def _error(code: str, message: str, status_code: int, **extra: Any) -> HandlerResponse:
    return HandlerResponse(status_code, {"status": "error", "error": code, "message": message, **extra})


@dataclass(frozen=True)
class _SystemSpec:
    """What differs between the monday.com and Jira inbound flows."""

    system: str
    record_label: str
    fields: Tuple[str, ...]
    statuses: Sequence[str]
    priorities: Sequence[str]
    title_field: str
    origin: str


_MONDAY = _SystemSpec("monday", "monday.com item", MONDAY_SYNC_FIELDS, MONDAY_STATUSES,
                      MONDAY_PRIORITIES, "name", ORIGIN_MONDAY_WEBHOOK)
_JIRA = _SystemSpec("jira", "Jira issue", JIRA_SYNC_FIELDS, JIRA_STATUSES,
                    JIRA_PRIORITIES, "summary", ORIGIN_JIRA_WEBHOOK)


class SyncHttpHandlers:
    def __init__(self, container: Container) -> None:
        self.c = container

    # Inbound webhooks
    def handle_monday_webhook(self, body: bytes, headers: Mapping[str, str]) -> HandlerResponse:
        try:
            payload = parse_json(body)
            challenge = monday_challenge(payload)
            if challenge is not None:
                logger.info("monday.com challenge handshake answered")
                return HandlerResponse(200, {"challenge": challenge})
            change = parse_monday_webhook(payload, headers, body)
        except WebhookValidationError as exc:
            logger.warning("Rejected monday.com webhook: %s", exc.message)
            return _error(exc.code, exc.message, exc.status_code)

        try:
            item_id = int(change.record_id)
        except ValueError:
            return _error("missing_item_id", "The monday.com item ID must be a number.", 400)

        return self._process(
            _MONDAY, change,
            load=lambda: self.c.monday_store.get(item_id),
            save=self.c.monday_store.upsert,
            fingerprint=monday_fingerprint,
            make_event=lambda corr, changed: MondayWorkItemChangedEvent(
                event_id=change.event_id, origin=ORIGIN_MONDAY_WEBHOOK,
                correlation_id=corr, item_id=item_id, changed_fields=changed,
            ),
        )

    def handle_jira_webhook(self, body: bytes, headers: Mapping[str, str]) -> HandlerResponse:
        try:
            payload = parse_json(body)
            change = parse_jira_webhook(payload, headers, body)
        except WebhookValidationError as exc:
            logger.warning("Rejected Jira webhook: %s", exc.message)
            return _error(exc.code, exc.message, exc.status_code)

        return self._process(
            _JIRA, change,
            load=lambda: self.c.jira_store.get_by_key(change.record_id),
            save=self.c.jira_store.upsert,
            fingerprint=jira_fingerprint,
            make_event=lambda corr, changed: JiraIssueChangedEvent(
                event_id=change.event_id, origin=ORIGIN_JIRA_WEBHOOK,
                correlation_id=corr, issue_key=change.record_id, changed_fields=changed,
            ),
        )

    def _process(
        self,
        spec: _SystemSpec,
        change: InboundChange,
        *,
        load: Callable[[], Any],
        save: Callable[[Any], Any],
        fingerprint: Callable[[Any], str],
        make_event: Callable[[str, Tuple[str, ...]], SyncEvent],
    ) -> HandlerResponse:
        correlation_id = change.correlation_id or new_id()
        ctx = f"[event_id={change.event_id} correlation_id={correlation_id}]"
        base = {"event_id": change.event_id, "correlation_id": correlation_id}

        with self.c.lock:
            if change.sync_origin and change.sync_origin.startswith(SYNC_ORIGIN_PREFIX):
                self.c.broker.mark_seen(change.event_id)
                logger.info("Ignored %s webhook carrying sync origin %s %s", spec.system, change.sync_origin, ctx)
                return HandlerResponse(200, {"status": "ignored", "reason": "echo_sync_metadata",
                                             "sync_origin": change.sync_origin, **base})

            if self.c.broker.has_seen(change.event_id):
                logger.warning("Duplicate %s webhook ignored %s", spec.system, ctx)
                return HandlerResponse(200, {"status": "duplicate", **base})

            current = load()
            if current is None:
                logger.warning("Unknown %s %s %s", spec.record_label, change.record_id, ctx)
                return _error("unknown_record", f"{spec.record_label} '{change.record_id}' was not found.", 404, **base)

            if not change.changes:
                return _error("no_changes", "The webhook carried no fields to sync.", 400, **base)

            problem = self._validate(spec, change.changes)
            if problem:
                return _error("invalid_field_value", problem, 422, **base)

            updated = replace(current, **change.changes)
            if self.c.echo_guard.is_echo(spec.system, change.record_id, fingerprint(updated)):
                self.c.broker.mark_seen(change.event_id)
                logger.info("Ignored %s webhook matching our own sync write %s", spec.system, ctx)
                return HandlerResponse(200, {"status": "ignored", "reason": "echo_of_sync_write", **base})

            changed = tuple(f for f in spec.fields if getattr(updated, f) != getattr(current, f))
            if not changed:
                self.c.broker.mark_seen(change.event_id)
                return HandlerResponse(200, {"status": "unchanged", **base, "record": current.to_dict()})

            saved = save(replace(updated, updated_at=utc_now_iso()))
            # A genuine change: stop treating the last sync write as an expected echo.
            self.c.echo_guard.forget(spec.system, change.record_id)
            event = make_event(correlation_id, changed)
            result = self.c.broker.publish(event)
            logger.info("Accepted %s change to %s (%s) %s", spec.system, change.record_id, ", ".join(changed), ctx)

            return HandlerResponse(200, {
                "status": "accepted",
                **base,
                "topic": event.topic,
                "changed_fields": list(changed),
                "record": saved.to_dict(),
                "subscribers": [s.__dict__ for s in result.subscribers],
                "syncs": self._related(self.c.sync_log.newest_first(), event.event_id),
                "outbound_webhooks": self._related(self.c.delivery_log.newest_first(), event.event_id),
            })

    @staticmethod
    def _validate(spec: _SystemSpec, changes: Mapping[str, Optional[str]]) -> Optional[str]:
        if spec.title_field in changes and not changes[spec.title_field]:
            return f"'{spec.title_field}' cannot be empty."
        if "status" in changes and changes["status"] not in spec.statuses:
            return f"Unknown status '{changes['status']}'. Allowed: {', '.join(spec.statuses)}."
        if "priority" in changes and changes["priority"] not in spec.priorities:
            return f"Unknown priority '{changes['priority']}'. Allowed: {', '.join(spec.priorities)}."
        return None

    @staticmethod
    def _related(entries: List[dict], source_event_id: str) -> List[dict]:
        return [e for e in entries if e.get("source_event_id") == source_event_id]

    # Test GUI support
    def get_state(self) -> HandlerResponse:
        c = self.c
        with c.lock:
            return HandlerResponse(200, {
                "monday_items": [i.to_dict() for i in c.monday_store.list_items()],
                "jira_issues": [i.to_dict() for i in c.jira_store.list_issues()],
                "events": c.event_log.newest_first(),
                "syncs": c.sync_log.newest_first(),
                "outbound_webhooks": c.delivery_log.newest_first(),
                "options": {
                    "monday_statuses": list(MONDAY_STATUSES),
                    "monday_priorities": list(MONDAY_PRIORITIES),
                    "jira_statuses": list(JIRA_STATUSES),
                    "jira_priorities": list(JIRA_PRIORITIES),
                },
                "config": {
                    "jira_callback_url_set": bool(c.settings.jira_callback_url),
                    "monday_callback_url_set": bool(c.settings.monday_callback_url),
                    "signing_secret_is_ephemeral": c.settings.signing_secret_is_ephemeral,
                },
            }, headers={"Cache-Control": "no-store"})

    def test_ui(self) -> HandlerResponse:
        if not self.c.settings.enable_test_ui:
            return _error("not_found", "The test UI is disabled (ENABLE_TEST_UI=false).", 404)
        return HandlerResponse(200, TEST_UI_HTML, mimetype="text/html", headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
        })
