"""Single-use approval tokens (hard rule 2).

A token is minted only by POST /api/approve, which only the UI calls on a click.
Each token is bound to (action, subject_id), expires after 10 minutes and is
deleted when used. Every write endpoint calls `consume`.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from dataclasses import dataclass

TTL_SECONDS = 600
ACTIONS = frozenset(
    {"approve_plan", "approve_pr", "approve_experiment", "approve_ship", "approve_cleanup"}
)


class ApprovalError(PermissionError):
    pass


@dataclass(frozen=True)
class _Grant:
    action: str
    subject_id: str
    expires_at: float


class ApprovalStore:
    def __init__(self, ttl: float = TTL_SECONDS, clock=time.monotonic) -> None:
        self._ttl = ttl
        self._clock = clock
        self._grants: dict[str, _Grant] = {}
        self._lock = threading.Lock()

    def mint(self, action: str, subject_id: str) -> str:
        if action not in ACTIONS:
            raise ApprovalError(f"unknown action {action!r}")
        if not subject_id:
            raise ApprovalError("subject_id required")
        token = secrets.token_hex(32)  # 32 random bytes
        with self._lock:
            self._purge()
            self._grants[token] = _Grant(action, subject_id, self._clock() + self._ttl)
        return token

    def consume(self, token: str, action: str, subject_id: str) -> None:
        """Validate and delete the token. Raises ApprovalError on any mismatch."""
        with self._lock:
            grant = None
            for t in list(self._grants):
                if hmac.compare_digest(t, token or ""):
                    grant = self._grants.pop(t)  # single use even if later checks fail
                    break
            if grant is None:
                raise ApprovalError("invalid or already used approval token")
            if self._clock() > grant.expires_at:
                raise ApprovalError("approval token expired")
            if grant.action != action or grant.subject_id != subject_id:
                raise ApprovalError("approval token is for a different action or subject")

    def _purge(self) -> None:
        now = self._clock()
        for t, g in list(self._grants.items()):
            if now > g.expires_at:
                del self._grants[t]


store = ApprovalStore()
