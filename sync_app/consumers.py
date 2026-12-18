"""Pub/sub consumers that copy changes between the two systems.

- monday.workitem.changed -> on_monday_workitem_changed -> upsert Jira issue
- jira.issue.changed      -> on_jira_issue_changed      -> upsert monday.com item

Both publish `sync.completed`, which the outbound webhook dispatcher handles.
They never publish *.changed events: a sync write is not a new change, which is
the first line of loop prevention.

Conflicts use last-write-wins on `updated_at`: if the target record is newer
than the source, the sync is skipped.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Optional

from .broker import PubSubBroker
from .config import Settings
from .echo_guard import EchoGuard
from .events import (
    ACTION_CREATED,
    ACTION_SKIPPED_STALE,
    ACTION_UNCHANGED,
    ACTION_UPDATED,
    DIRECTION_JIRA_TO_MONDAY,
    DIRECTION_MONDAY_TO_JIRA,
    ORIGIN_SYNC_JIRA_TO_MONDAY,
    ORIGIN_SYNC_MONDAY_TO_JIRA,
    JiraIssueChangedEvent,
    MondayWorkItemChangedEvent,
    SyncCompletedEvent,
    SyncEvent,
)
from .mappers import jira_fingerprint, jira_to_monday_fields, monday_fingerprint, monday_to_jira_fields
from .models import JIRA_SYNC_FIELDS, MONDAY_SYNC_FIELDS, JiraIssue, MondayWorkItem, is_newer
from .stores import InMemoryJiraStore, InMemoryMondayStore, RecentLog

logger = logging.getLogger(__name__)


class UnknownRecordError(LookupError):
    pass


class SyncConsumers:
    def __init__(
        self,
        monday_store: InMemoryMondayStore,
        jira_store: InMemoryJiraStore,
        broker: PubSubBroker,
        echo_guard: EchoGuard,
        settings: Settings,
        sync_log: RecentLog,
    ) -> None:
        self._monday = monday_store
        self._jira = jira_store
        self._broker = broker
        self._echo = echo_guard
        self._settings = settings
        self._sync_log = sync_log

    # monday.com -> Jira
    def on_monday_workitem_changed(self, event: MondayWorkItemChangedEvent) -> None:
        item = self._monday.get(event.item_id)
        if item is None:
            raise UnknownRecordError(f"monday.com item {event.item_id} not found.")

        fields = monday_to_jira_fields(item)
        existing = self._jira.get_by_key(item.jira_issue_key) if item.jira_issue_key else None

        if existing is not None and is_newer(existing.updated_at, item.updated_at):
            action, target = ACTION_SKIPPED_STALE, existing
        elif existing is not None and all(getattr(existing, f) == fields[f] for f in JIRA_SYNC_FIELDS):
            action, target = ACTION_UNCHANGED, existing
        else:
            if existing is not None:
                action = ACTION_UPDATED
                target = replace(existing, **fields, monday_item_id=item.item_id)
            else:
                action = ACTION_CREATED
                target = JiraIssue(
                    issue_id=self._jira.next_issue_id(),
                    key=item.jira_issue_key or self._jira.next_key(self._settings.jira_project_key),
                    monday_item_id=item.item_id,
                    **fields,
                )
            self._jira.upsert(target)
            if item.jira_issue_key != target.key:
                # Writing the link is bookkeeping, not a business change: no event.
                self._monday.upsert(replace(item, jira_issue_key=target.key))
            self._echo.remember("jira", target.key, jira_fingerprint(target))

        self._complete(
            event, DIRECTION_MONDAY_TO_JIRA, ORIGIN_SYNC_MONDAY_TO_JIRA, "jira",
            source_id=str(item.item_id), target_id=target.key, action=action,
            snapshot=target.to_dict(),
        )

    # Jira -> monday.com
    def on_jira_issue_changed(self, event: JiraIssueChangedEvent) -> None:
        issue = self._jira.get_by_key(event.issue_key)
        if issue is None:
            raise UnknownRecordError(f"Jira issue {event.issue_key} not found.")

        fields = jira_to_monday_fields(issue)
        existing: Optional[MondayWorkItem] = (
            self._monday.get(issue.monday_item_id) if issue.monday_item_id is not None else None
        )

        if existing is not None and is_newer(existing.updated_at, issue.updated_at):
            action, target = ACTION_SKIPPED_STALE, existing
        elif existing is not None and all(getattr(existing, f) == fields[f] for f in MONDAY_SYNC_FIELDS):
            action, target = ACTION_UNCHANGED, existing
        else:
            if existing is not None:
                action = ACTION_UPDATED
                target = replace(existing, **fields, jira_issue_key=issue.key)
            else:
                action = ACTION_CREATED
                target = MondayWorkItem(
                    item_id=issue.monday_item_id or self._monday.next_item_id(),
                    board_id=self._settings.monday_board_id,
                    jira_issue_key=issue.key,
                    **fields,
                )
            self._monday.upsert(target)
            if issue.monday_item_id != target.item_id:
                self._jira.upsert(replace(issue, monday_item_id=target.item_id))
            self._echo.remember("monday", str(target.item_id), monday_fingerprint(target))

        self._complete(
            event, DIRECTION_JIRA_TO_MONDAY, ORIGIN_SYNC_JIRA_TO_MONDAY, "monday",
            source_id=issue.key, target_id=str(target.item_id), action=action,
            snapshot=target.to_dict(),
        )

    def _complete(
        self,
        cause: SyncEvent,
        direction: str,
        origin: str,
        target_system: str,
        *,
        source_id: str,
        target_id: str,
        action: str,
        snapshot: dict,
    ) -> None:
        logger.info(
            "Sync %s %s: %s -> %s [event_id=%s correlation_id=%s]",
            direction, action, source_id, target_id, cause.event_id, cause.correlation_id,
        )
        completed = SyncCompletedEvent(
            origin=origin,
            correlation_id=cause.correlation_id,
            causation_id=cause.event_id,
            direction=direction,
            target_system=target_system,
            source_id=source_id,
            target_id=target_id,
            action=action,
            target_snapshot=snapshot,
        )
        self._sync_log.add({
            "sync_event_id": completed.event_id,
            "source_event_id": cause.event_id,
            "correlation_id": cause.correlation_id,
            "direction": direction,
            "source_id": source_id,
            "target_id": target_id,
            "action": action,
            "at": completed.occurred_at,
        })
        self._broker.publish(completed)
