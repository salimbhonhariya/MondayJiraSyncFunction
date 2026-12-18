"""Application settings, read from environment variables.

Locally these come from local.settings.json ("Values"). In Azure they are the
function app's application settings. No secret is hardcoded here.
"""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from typing import Mapping, Optional

logger = logging.getLogger(__name__)


def _as_bool(value: Optional[str], default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _optional(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    # HMAC-SHA256 key used to sign outbound webhooks (X-Signature-SHA256).
    signing_secret: str
    # True when no secret was configured and a random one was generated for this process.
    signing_secret_is_ephemeral: bool = False
    # Where outbound webhooks are sent. When unset, deliveries are signed and
    # recorded in the delivery log but not sent over the network.
    monday_callback_url: Optional[str] = None
    jira_callback_url: Optional[str] = None
    outbound_timeout_seconds: float = 5.0
    # How many event IDs the broker remembers for duplicate detection.
    dedup_capacity: int = 10_000
    # How long a sync write is remembered so its echo webhook can be ignored.
    echo_ttl_seconds: float = 300.0
    # How many recent events / deliveries the test GUI can show.
    recent_log_size: int = 50
    enable_test_ui: bool = True
    jira_project_key: str = "SYNC"
    monday_board_id: int = 5001

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        env = os.environ if env is None else env

        secret = (env.get("WEBHOOK_SIGNING_SECRET") or "").strip()
        ephemeral = False
        if not secret:
            secret = secrets.token_hex(32)
            ephemeral = True
            logger.warning(
                "WEBHOOK_SIGNING_SECRET is not set. Using a random secret for this "
                "process only; receivers cannot verify signatures across restarts."
            )

        return cls(
            signing_secret=secret,
            signing_secret_is_ephemeral=ephemeral,
            monday_callback_url=_optional(env.get("MONDAY_CALLBACK_URL")),
            jira_callback_url=_optional(env.get("JIRA_CALLBACK_URL")),
            outbound_timeout_seconds=float(env.get("OUTBOUND_TIMEOUT_SECONDS") or 5.0),
            echo_ttl_seconds=float(env.get("ECHO_TTL_SECONDS") or 300.0),
            enable_test_ui=_as_bool(env.get("ENABLE_TEST_UI"), True),
            jira_project_key=(env.get("JIRA_PROJECT_KEY") or "SYNC").strip().upper(),
            monday_board_id=int(env.get("MONDAY_BOARD_ID") or 5001),
        )
