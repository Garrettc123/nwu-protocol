"""Dual-Button Manual Override — RHNS emergency bypass.

Implements a two-person integrity rule: two independent operators must
confirm within a time window before the Symbolic Knowledge Vault can be
bypassed. Every attempt is HMAC-signed, time-bounded, and appended to an
immutable audit log.

Security properties:
- Same operator cannot press both buttons.
- Session token is HMAC-derived and expires after OVERRIDE_WINDOW_SECONDS.
- Each activation requires a fresh key sequence (non-repeating).
- Either operator can cancel before execution.
- Full audit trail — swap _AUDIT_LOG for a persistent store in production.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

logger = logging.getLogger(__name__)

OVERRIDE_WINDOW_SECONDS: float = 30.0

# In-memory audit trail — replace with append-only persistent store in prod.
_AUDIT_LOG: list[dict] = []


class OverrideState(str, Enum):
    IDLE = "idle"
    FIRST_KEY_ARMED = "first_key_armed"
    ACTIVE = "active"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


@dataclass
class OverrideSession:
    session_id: str
    state: OverrideState = OverrideState.IDLE
    operator_a: Optional[str] = None
    operator_b: Optional[str] = None
    armed_at: Optional[float] = None
    activated_at: Optional[float] = None
    reason: str = ""
    _cancelled: bool = field(default=False, repr=False)

    def is_window_expired(self) -> bool:
        if self.armed_at is None:
            return False
        return (time.monotonic() - self.armed_at) > OVERRIDE_WINDOW_SECONDS


class DualButtonOverride:
    """Two-person integrity override controller.

    Sequence::

        token = override.arm(operator_id="alice", reason="P0 incident")
        override.confirm(operator_id="bob", session_token=token)
        # override.is_active() is now True
        # ... dispatcher bypasses vault ...
        override.reset()

    Args:
        hmac_secret: Secret bytes for HMAC session-token signing.
                     Load from environment in production.
    """

    def __init__(self, hmac_secret: bytes = b"change-me-in-prod") -> None:
        self._secret = hmac_secret
        self._session: Optional[OverrideSession] = None

    # ------------------------------------------------------------------
    # Key 1 — Arm
    # ------------------------------------------------------------------

    def arm(self, operator_id: str, reason: str) -> str:
        """First operator arms the override sequence.

        Args:
            operator_id: Unique operator identifier.
            reason: Human-readable justification for the override.

        Returns:
            One-time session token to pass to confirm().

        Raises:
            RuntimeError: If an armed session already exists.
        """
        self._expire_stale()

        if self._session and self._session.state == OverrideState.FIRST_KEY_ARMED:
            raise RuntimeError(
                "Override already armed — call confirm() or cancel() first."
            )

        session_id = self._derive_token(operator_id)
        self._session = OverrideSession(
            session_id=session_id,
            state=OverrideState.FIRST_KEY_ARMED,
            operator_a=operator_id,
            armed_at=time.monotonic(),
            reason=reason,
        )
        self._audit("ARM", operator_id, session_id, reason)
        logger.warning(
            "OVERRIDE ARMED | operator=%s session=%s reason='%s' window=%.0fs",
            operator_id, session_id, reason, OVERRIDE_WINDOW_SECONDS,
        )
        return session_id

    # ------------------------------------------------------------------
    # Key 2 — Confirm
    # ------------------------------------------------------------------

    def confirm(self, operator_id: str, session_token: str) -> bool:
        """Second operator confirms the override.

        Args:
            operator_id: Must differ from the arming operator.
            session_token: Token returned by arm().

        Returns:
            True if override is now ACTIVE, False on any rejection.
        """
        self._expire_stale()

        if not self._session or self._session.state != OverrideState.FIRST_KEY_ARMED:
            self._audit("CONFIRM_REJECTED", operator_id, session_token, "no armed session")
            logger.error("Override confirm rejected: no armed session (op=%s)", operator_id)
            return False

        if self._session.session_id != session_token:
            self._audit("CONFIRM_REJECTED", operator_id, session_token, "token mismatch")
            logger.error("Override confirm rejected: token mismatch (op=%s)", operator_id)
            return False

        if self._session.operator_a == operator_id:
            self._audit("CONFIRM_REJECTED", operator_id, session_token, "same operator as arm")
            logger.error(
                "Override confirm rejected: same operator cannot press both buttons (op=%s)",
                operator_id,
            )
            return False

        self._session.operator_b = operator_id
        self._session.state = OverrideState.ACTIVE
        self._session.activated_at = time.monotonic()
        self._audit("CONFIRM", operator_id, session_token, "override ACTIVE")
        logger.critical(
            "OVERRIDE ACTIVATED | operators=(%s, %s) reason='%s'",
            self._session.operator_a, operator_id, self._session.reason,
        )
        return True

    # ------------------------------------------------------------------
    # Cancel
    # ------------------------------------------------------------------

    def cancel(self, operator_id: str) -> None:
        """Cancel an armed (or active) override — either operator may call this."""
        if not self._session or self._session.state not in (
            OverrideState.FIRST_KEY_ARMED,
            OverrideState.ACTIVE,
        ):
            return
        self._session.state = OverrideState.CANCELLED
        self._audit("CANCEL", operator_id, self._session.session_id, "")
        logger.warning("Override CANCELLED by %s", operator_id)

    # ------------------------------------------------------------------
    # Status / lifecycle
    # ------------------------------------------------------------------

    def is_active(self) -> bool:
        """Return True only if the override is currently ACTIVE."""
        self._expire_stale()
        return (
            self._session is not None
            and self._session.state == OverrideState.ACTIVE
        )

    def reset(self) -> None:
        """Consume the active override and return to IDLE."""
        if self._session:
            self._audit("RESET", "system", self._session.session_id, "post-execution reset")
        self._session = None
        logger.info("Override reset to IDLE.")

    def audit_log(self) -> list[dict]:
        """Return a copy of the full audit trail."""
        return list(_AUDIT_LOG)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _expire_stale(self) -> None:
        if self._session and self._session.is_window_expired():
            if self._session.state == OverrideState.FIRST_KEY_ARMED:
                old_id = self._session.session_id
                self._session.state = OverrideState.EXPIRED
                self._audit("EXPIRE", "system", old_id, "window elapsed")
                logger.warning("Override session %s EXPIRED.", old_id)
                self._session = None

    def _derive_token(self, operator_id: str) -> str:
        raw = f"{operator_id}:{time.time()}".encode()
        return hmac.new(self._secret, raw, hashlib.sha256).hexdigest()[:16]

    @staticmethod
    def _audit(event: str, operator: str, session: str, detail: str) -> None:
        _AUDIT_LOG.append(
            {
                "ts": time.time(),
                "event": event,
                "operator": operator,
                "session": session,
                "detail": detail,
            }
        )
