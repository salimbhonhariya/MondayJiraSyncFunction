"""Outbound webhook dispatcher.

Subscribed to `sync.completed`. When a sync created or updated a record, it
sends a signed webhook to the other system's callback URL:
- monday.com -> Jira sync  => webhook to JIRA_CALLBACK_URL
- Jira -> monday.com sync  => webhook to MONDAY_CALLBACK_URL

The body is signed with HMAC-SHA256 over the exact bytes sent, in the
`X-Signature-SHA256: sha256=<hex>` header. Receivers verify with
verify_signature(). When a callback URL isn't configured, the delivery is still
built, signed and logged, but not sent.

Production swap: put outbound deliveries on a queue (Service Bus or Queue
Storage) and send them from a queue-triggered function, so failures are
retried with backoff and end up in a dead-letter queue instead of being lost.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, Optional, Protocol

from .config import Settings
from .events import ACTION_CREATED, ACTION_UPDATED, SyncCompletedEvent, new_id
from .mappers import to_jira_webhook_payload, to_monday_webhook_payload
from .models import utc_now_iso
from .stores import RecentLog

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-Signature-SHA256"


def sign_payload(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(secret: str, body: bytes, signature: Optional[str]) -> bool:
    if not signature:
        return False
    return hmac.compare_digest(sign_payload(secret, body), signature.strip())


@dataclass
class TransportResult:
    status_code: Optional[int]
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300


class WebhookTransport(Protocol):
    def post(self, url: str, body: bytes, headers: Dict[str, str], timeout: float) -> TransportResult:
        ...


class UrllibTransport:
    """Sends webhooks with the standard library, so no extra package is needed."""

    def post(self, url: str, body: bytes, headers: Dict[str, str], timeout: float) -> TransportResult:
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (URL comes from settings)
                return TransportResult(response.status)
        except urllib.error.HTTPError as exc:
            return TransportResult(exc.code, f"HTTP {exc.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return TransportResult(None, str(exc))


class OutboundWebhookDispatcher:
    def __init__(
        self,
        settings: Settings,
        delivery_log: RecentLog,
        transport: Optional[WebhookTransport] = None,
    ) -> None:
        self._settings = settings
        self._log = delivery_log
        self.transport: WebhookTransport = transport or UrllibTransport()

    def on_sync_completed(self, event: SyncCompletedEvent) -> None:
        if event.action not in (ACTION_CREATED, ACTION_UPDATED) or not event.target_snapshot:
            logger.info(
                "No outbound webhook for action %s [event_id=%s correlation_id=%s]",
                event.action, event.event_id, event.correlation_id,
            )
            return

        outbound_event_id = new_id()
        sync_metadata = {
            "origin": event.origin,
            "outbound_event_id": outbound_event_id,
            "sync_event_id": event.event_id,
            "source_event_id": event.causation_id,
            "correlation_id": event.correlation_id,
        }
        if event.target_system == "jira":
            payload = to_jira_webhook_payload(event.target_snapshot, sync_metadata)
            url = self._settings.jira_callback_url
        else:
            payload = to_monday_webhook_payload(event.target_snapshot, sync_metadata)
            url = self._settings.monday_callback_url

        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            SIGNATURE_HEADER: sign_payload(self._settings.signing_secret, body),
            "X-Event-Id": outbound_event_id,
            "X-Correlation-Id": event.correlation_id,
            "X-Sync-Origin": event.origin,
        }

        if url:
            result = self.transport.post(url, body, headers, self._settings.outbound_timeout_seconds)
            status = "delivered" if result.ok else "failed"
            log = logger.info if result.ok else logger.error
            log(
                "Outbound webhook to %s %s (HTTP %s%s) [event_id=%s correlation_id=%s]",
                event.target_system, status, result.status_code,
                f", {result.error}" if result.error else "", outbound_event_id, event.correlation_id,
            )
        else:
            result = TransportResult(None)
            status = "recorded"
            logger.info(
                "Outbound webhook to %s recorded; no callback URL configured [event_id=%s correlation_id=%s]",
                event.target_system, outbound_event_id, event.correlation_id,
            )

        self._log.add({
            "outbound_event_id": outbound_event_id,
            "sent_at": utc_now_iso(),
            "target_system": event.target_system,
            "direction": event.direction,
            "url": url,
            "status": status,
            "http_status": result.status_code,
            "error": result.error,
            "source_event_id": event.causation_id,
            "correlation_id": event.correlation_id,
            "headers": headers,
            "payload": payload,
        })
