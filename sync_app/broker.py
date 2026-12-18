"""In-process publish/subscribe broker with idempotent (deduplicated) delivery.

Swapping to Azure Service Bus later:
- publish()   -> send a ServiceBusMessage to a topic (or use a Service Bus output
                 binding), setting message_id=event.event_id and
                 correlation_id=event.correlation_id.
- subscribe() -> one Service Bus *subscription* per consumer, each handled by an
                 @app.service_bus_topic_trigger function that calls the same
                 consumer method.
- dedup       -> enable duplicate detection on the topic (it keys on message_id),
                 and keep consumers idempotent because delivery is at-least-once.
Azure Queue Storage works the same way with one queue per consumer.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .events import SyncEvent

logger = logging.getLogger(__name__)

Handler = Callable[[SyncEvent], None]


@dataclass
class SubscriberResult:
    subscriber: str
    ok: bool
    error: Optional[str] = None


@dataclass
class PublishResult:
    event_id: str
    topic: str
    duplicate: bool
    subscribers: List[SubscriberResult] = field(default_factory=list)


class PubSubBroker:
    def __init__(
        self,
        dedup_capacity: int = 10_000,
        on_record: Optional[Callable[[dict], None]] = None,
    ) -> None:
        self._subscriptions: Dict[str, List[Tuple[str, Handler]]] = defaultdict(list)
        self._seen: "OrderedDict[str, None]" = OrderedDict()
        self._capacity = dedup_capacity
        self._on_record = on_record
        # Re-entrant: subscribers publish follow-up events (e.g. sync.completed).
        self._lock = threading.RLock()

    def subscribe(self, topic: str, handler: Handler, name: Optional[str] = None) -> None:
        subscriber = name or getattr(handler, "__qualname__", repr(handler))
        with self._lock:
            self._subscriptions[topic].append((subscriber, handler))
        logger.info("Subscribed %s to %s", subscriber, topic)

    def has_seen(self, event_id: str) -> bool:
        with self._lock:
            return event_id in self._seen

    def mark_seen(self, event_id: str) -> bool:
        """Remember an event ID. Returns False if it was already known."""
        with self._lock:
            if event_id in self._seen:
                return False
            self._seen[event_id] = None
            while len(self._seen) > self._capacity:
                self._seen.popitem(last=False)
            return True

    def publish(self, event: SyncEvent) -> PublishResult:
        with self._lock:
            if not self.mark_seen(event.event_id):
                logger.warning(
                    "Duplicate event dropped [event_id=%s correlation_id=%s topic=%s]",
                    event.event_id, event.correlation_id, event.topic,
                )
                self._record(event, "duplicate", [])
                return PublishResult(event.event_id, event.topic, duplicate=True)

            logger.info(
                "Publishing %s [event_id=%s correlation_id=%s origin=%s]",
                event.topic, event.event_id, event.correlation_id, event.origin,
            )
            entry = self._record(event, "published", [])
            results: List[SubscriberResult] = []
            for name, handler in list(self._subscriptions.get(event.topic, [])):
                try:
                    handler(event)
                    results.append(SubscriberResult(name, ok=True))
                except Exception as exc:  # one failing subscriber must not block the others
                    logger.exception(
                        "Subscriber %s failed [event_id=%s correlation_id=%s]",
                        name, event.event_id, event.correlation_id,
                    )
                    results.append(SubscriberResult(name, ok=False, error=str(exc)))
            if entry is not None:
                entry["subscribers"] = [r.__dict__ for r in results]
            return PublishResult(event.event_id, event.topic, duplicate=False, subscribers=results)

    def _record(self, event: SyncEvent, status: str, subscribers: list) -> Optional[dict]:
        if self._on_record is None:
            return None
        entry = event.to_dict()
        entry["status"] = status
        entry["subscribers"] = subscribers
        self._on_record(entry)
        return entry
