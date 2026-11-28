"""Secret detection and redaction (hard rule 5).

Used by the classifier (secrets are excluded, never migrated), by the LLM
wrapper (every prompt is redacted) and by the run log.
"""

from __future__ import annotations

import re
from typing import Any

SECRET_NAME_RE = re.compile(
    r"(^|_)(KEY|SECRET|TOKEN|PASSWORD|PASSWD|PWD|CREDENTIALS?|PRIVATE|DSN|AUTH)($|_)"
    r"|^DATABASE_URL$|_URI$|_URL$",
    re.IGNORECASE,
)
INFRA_NAME_RE = re.compile(r"(^|_)(HOSTS?|PORT|PATH|DIR|URL|URI|ENDPOINT|BUCKET|REGION|DB|DATABASE|DSN)($|_)", re.IGNORECASE)

_VALUE_PATTERNS = [
    re.compile(r"\bser\.[A-Za-z0-9]{10,}"),  # Flagsmith server key
    re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"),  # OpenAI/Anthropic style
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),  # Google
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS
    re.compile(r"(?i)Api-Key\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]{8,}"),
]
_URL_CREDS = re.compile(r"(\b[a-z][a-z0-9+.\-]*://)([^/\s:@]+):([^/\s@]+)@", re.IGNORECASE)
_ASSIGN = re.compile(
    r"""(?P<name>\b[A-Za-z_][A-Za-z0-9_]*)(?P<nq>["']?)(?P<sep>\s*[:=]\s*|\s*,\s*)(?P<q>["']?)(?P<val>[^"'\s,)]+)(?P=q)"""
)

REDACTED = "[REDACTED]"


def is_secret_name(name: str) -> bool:
    bare = name.rsplit(".", 1)[-1].strip("[]\"'")
    return bool(SECRET_NAME_RE.search(bare))


def is_infra_name(name: str) -> bool:
    bare = name.rsplit(".", 1)[-1].strip("[]\"'")
    return bool(INFRA_NAME_RE.search(bare))


def redact_text(text: str) -> str:
    out = _URL_CREDS.sub(lambda m: f"{m.group(1)}{REDACTED}@", text)
    for pat in _VALUE_PATTERNS:
        out = pat.sub(REDACTED, out)

    def _assign(m: re.Match) -> str:
        if "," in m.group("sep") and not m.group("q"):
            return m.group(0)  # `name, value` only counts in getenv("NAME", "value") form (quoted)
        if is_secret_name(m.group("name")):
            return f"{m.group('name')}{m.group('nq')}{m.group('sep')}{m.group('q')}{REDACTED}{m.group('q')}"
        return m.group(0)

    return _ASSIGN.sub(_assign, out)


def redact(obj: Any) -> Any:
    """Recursively redact strings and secret-named keys in JSON-like data."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {
            k: (REDACTED if isinstance(k, str) and is_secret_name(k) and v else redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return type(obj)(redact(v) for v in obj)
    return obj
