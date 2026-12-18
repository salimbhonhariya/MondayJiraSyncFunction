"""Echo (ping-pong) prevention.

When we write a change to Jira, real Jira then sends us a webhook about that
same change. If we synced it back to monday.com, monday.com would send a
webhook, and so on forever. Three layers stop this:

1. Sync writes never publish *.changed events. Only inbound webhooks do.
2. Outbound webhooks carry `sync_metadata.origin = "sync:..."`; an inbound
   webhook with that marker is ignored.
3. This guard remembers a fingerprint of each sync write for a short time. An
   inbound webhook whose resulting record matches it is ignored, which catches
   echoes from systems that drop our metadata (as real monday.com and Jira do).

Entries are kept until they expire, not removed on the first match, because a
system may send several webhooks for one write (monday.com sends one per
column). A genuine change to the record clears the entry.

Production swap: keep these entries in a shared cache such as Azure Cache for
Redis (SET with an expiry), so every instance sees them.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Dict, Tuple


class EchoGuard:
    def __init__(self, ttl_seconds: float = 300.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: Dict[Tuple[str, str], Tuple[str, float]] = {}
        self._lock = threading.Lock()

    def remember(self, system: str, record_id: str, fingerprint: str) -> None:
        with self._lock:
            self._entries[(system, str(record_id))] = (fingerprint, self._clock() + self._ttl)

    def forget(self, system: str, record_id: str) -> None:
        with self._lock:
            self._entries.pop((system, str(record_id)), None)

    def is_echo(self, system: str, record_id: str, fingerprint: str) -> bool:
        key = (system, str(record_id))
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return False
            remembered, expires_at = entry
            if self._clock() > expires_at:
                del self._entries[key]
                return False
            return remembered == fingerprint
