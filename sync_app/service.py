"""Builds and holds the object graph: stores, broker, consumers, dispatcher.

The Functions host keeps the Python worker process alive between requests, so
one Container per process holds the in-memory state.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Optional

from .broker import PubSubBroker
from .config import Settings
from .consumers import SyncConsumers
from .dispatcher import OutboundWebhookDispatcher, WebhookTransport
from .echo_guard import EchoGuard
from .events import TOPIC_JIRA_ISSUE_CHANGED, TOPIC_MONDAY_WORKITEM_CHANGED, TOPIC_SYNC_COMPLETED
from .stores import InMemoryJiraStore, InMemoryMondayStore, RecentLog, seed_jira_issues, seed_monday_items


@dataclass
class Container:
    settings: Settings
    monday_store: InMemoryMondayStore
    jira_store: InMemoryJiraStore
    broker: PubSubBroker
    echo_guard: EchoGuard
    dispatcher: OutboundWebhookDispatcher
    consumers: SyncConsumers
    event_log: RecentLog
    delivery_log: RecentLog
    sync_log: RecentLog
    # Serialises webhook handling so check-then-act steps (dedup, echo) are atomic.
    lock: threading.RLock


def build_container(
    settings: Optional[Settings] = None,
    transport: Optional[WebhookTransport] = None,
) -> Container:
    settings = settings or Settings.from_env()
    event_log = RecentLog(settings.recent_log_size)
    delivery_log = RecentLog(settings.recent_log_size)
    sync_log = RecentLog(settings.recent_log_size)

    monday_store = InMemoryMondayStore(seed_monday_items(settings.monday_board_id))
    jira_store = InMemoryJiraStore(seed_jira_issues())
    broker = PubSubBroker(settings.dedup_capacity, on_record=event_log.add)
    echo_guard = EchoGuard(settings.echo_ttl_seconds)
    dispatcher = OutboundWebhookDispatcher(settings, delivery_log, transport)
    consumers = SyncConsumers(monday_store, jira_store, broker, echo_guard, settings, sync_log)

    broker.subscribe(TOPIC_MONDAY_WORKITEM_CHANGED, consumers.on_monday_workitem_changed, "monday_to_jira_consumer")
    broker.subscribe(TOPIC_JIRA_ISSUE_CHANGED, consumers.on_jira_issue_changed, "jira_to_monday_consumer")
    broker.subscribe(TOPIC_SYNC_COMPLETED, dispatcher.on_sync_completed, "outbound_webhook_dispatcher")

    return Container(
        settings, monday_store, jira_store, broker, echo_guard, dispatcher, consumers,
        event_log, delivery_log, sync_log, threading.RLock(),
    )


_container: Optional[Container] = None
_container_lock = threading.Lock()


def get_container() -> Container:
    global _container
    with _container_lock:
        if _container is None:
            _container = build_container()
        return _container


def set_container(container: Optional[Container]) -> None:
    """Replace the process-wide container (used by tests)."""
    global _container
    with _container_lock:
        _container = container


def reset_container() -> Container:
    """Reload the sample data, keeping the same settings and transport."""
    global _container
    with _container_lock:
        current = _container
        _container = build_container(
            current.settings if current else None,
            current.dispatcher.transport if current else None,
        )
        return _container
