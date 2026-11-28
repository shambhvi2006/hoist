"""Classify flag candidates: rules first, the LLM only for borderline names (hard rule 3).

The LLM's answer is constrained in code: it can only pick a kind that fits the value type, or
"not a flag", and its confidence is capped below 1.0 so the UI shows a "check" badge.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from hoist.models import FlagKind
from hoist.redact import is_infra_name, is_secret_name

RELEASE_PREFIXES = ("ENABLE_", "FEATURE_", "FF_", "USE_", "SHOW_", "DISABLE_")
RELEASE_SUFFIXES = ("_ENABLED", "_ENABLE", "_FEATURE", "_FLAG", "_BETA")
TOGGLE_NAME_RE = re.compile(r"(^|_)(ENABLE|DISABLE|FEATURE|FF)_|_(ENABLED|DISABLED)$")
OPS_WORDS = ("KILL", "MAINTENANCE", "DISABLE", "READ_ONLY", "READONLY", "PANIC", "CIRCUIT")
CONFIG_HINTS = re.compile(
    r"(^|_)(MAX|MIN|LIMIT|LIMITS|TIMEOUT|THRESHOLD|RATE|SIZE|COUNT|TTL|PAGE|PER_PAGE|MB|KB|GB|"
    r"SECONDS|SECS|MINUTES|MINS|HOURS|DAYS|PERCENT|PERCENTAGE|RATIO|TEXT|MESSAGE|MSG|BANNER|TITLE|"
    r"LABEL|COPY|COLOR|COLOUR|THEME|VARIANT|RETRIES|BATCH|QUOTA|DISCOUNT|PRICE|LENGTH|LEN|"
    r"INTERVAL|DELAY|WINDOW|CAP|BUDGET)($|_)"
)
# Framework and runtime settings that are config, not product flags.
FRAMEWORK_SETTINGS = {
    "DEBUG", "TESTING", "ENV", "FLASK_ENV", "FLASK_DEBUG", "DJANGO_DEBUG", "PYTHONUNBUFFERED",
    "LOG_LEVEL", "LOGLEVEL", "LOGGING_LEVEL", "ALLOWED_HOSTS", "TIME_ZONE", "TIMEZONE", "TZ",
    "LANGUAGE_CODE", "USE_TZ", "USE_I18N", "USE_L10N", "STATIC_URL", "MEDIA_URL", "ROOT_URLCONF",
    "WSGI_APPLICATION", "ASGI_APPLICATION", "DEFAULT_AUTO_FIELD", "SITE_ID", "APPEND_SLASH",
    "JSON_SORT_KEYS", "PROPAGATE_EXCEPTIONS", "PREFERRED_URL_SCHEME", "SERVER_NAME",
    "APPLICATION_ROOT", "MAX_CONTENT_LENGTH", "SEND_FILE_MAX_AGE_DEFAULT", "TEMPLATES_AUTO_RELOAD",
    "WTF_CSRF_ENABLED", "CSRF_ENABLED", "SQLALCHEMY_TRACK_MODIFICATIONS", "SQLALCHEMY_ECHO",
    "WORKERS", "WEB_CONCURRENCY", "THREADS", "ENVIRONMENT", "APP_ENV", "STAGE", "NODE_ENV",
    "PYTHON_VERSION", "VERSION", "APP_VERSION", "RELEASE", "GIT_SHA", "COMMIT_SHA", "LANG",
}
FRAMEWORK_PREFIXES = ("SESSION_", "CSRF_", "SQLALCHEMY_", "CELERY_", "SECURE_", "EMAIL_",
                      "MAIL_", "AWS_", "GCP_", "AZURE_", "SENTRY_", "OTEL_", "GUNICORN_",
                      "UVICORN_", "CACHE_", "REDIS_", "DB_", "DATABASE_", "POSTGRES_", "MYSQL_",
                      "MONGO_", "RABBITMQ_", "KAFKA_", "S3_", "FLAGSMITH_")


@dataclass
class Decision:
    kind: FlagKind | None
    excluded: bool
    confidence: float
    reason: str


class LLMClassifier(Protocol):
    def __call__(self, name: str, value_type: str, snippets: list[str]) -> tuple[str, float, str]:
        """Return (kind value or "not_a_flag", confidence, reason). Snippets are pre-redacted."""


def _bare(name: str) -> str:
    return name.rsplit(".", 1)[-1].upper()


def classify_rules(name: str, value_type: str, is_user_list: bool) -> Decision | None:
    """A rule-based decision, or None if the name is borderline."""
    n = _bare(name)
    # A boolean read with a toggle-shaped name (LD_ENABLE_AUTH_PROXY, LD_DISABLE_URL_VALIDATION) only
    # ever carries True/False, so a word like AUTH or URL in its name is not a secret or infra value.
    toggle = value_type == "bool" and bool(TOGGLE_NAME_RE.search(n))
    if is_secret_name(n) and not toggle:
        return Decision(None, True, 1.0, "Looks like a secret (rule 5); never sent to Flagsmith or an LLM.")
    if is_user_list:
        return Decision(FlagKind.USER_LIST, False, 1.0, "Literal id/email collection used in a membership test.")
    if n in FRAMEWORK_SETTINGS or n.startswith(FRAMEWORK_PREFIXES):
        return Decision(None, True, 1.0, "Framework/runtime setting, not a product flag.")
    if is_infra_name(n) and not toggle:
        return Decision(None, True, 1.0, "Infrastructure config (host, port, URL, path).")
    if value_type == "bool":
        if any(w in n for w in OPS_WORDS):
            return Decision(FlagKind.OPS, False, 1.0, "Boolean with a kill-switch/maintenance name.")
        if n.startswith(RELEASE_PREFIXES) or toggle:
            return Decision(FlagKind.RELEASE, False, 1.0, "Boolean with a feature-toggle prefix.")
        if n.endswith(RELEASE_SUFFIXES):
            return Decision(FlagKind.RELEASE, False, 1.0, "Boolean with a feature-toggle suffix.")
        return None
    if CONFIG_HINTS.search(n):
        return Decision(FlagKind.CONFIG, False, 1.0, f"{value_type} value used as a limit, threshold or text.")
    return None


def _allowed(value_type: str) -> set[str]:
    if value_type == "bool":
        return {FlagKind.RELEASE.value, FlagKind.OPS.value}
    return {FlagKind.CONFIG.value}


def classify(
    name: str,
    value_type: str,
    is_user_list: bool,
    snippets: list[str],
    llm: LLMClassifier | None = None,
    redact: Callable[[str], str] | None = None,
) -> Decision:
    d = classify_rules(name, value_type, is_user_list)
    if d is not None:
        return d
    if llm is None:
        guess = FlagKind.RELEASE if value_type == "bool" else FlagKind.CONFIG
        return Decision(guess, False, 0.5, "No rule matched; needs a human check (LLM not run).")
    if redact is None:
        from hoist.redact import redact_text as redact
    try:
        kind, conf, reason = llm(name, value_type, [redact(s) for s in snippets][:8])
    except Exception as e:  # noqa: BLE001 - an LLM failure must not break the scan
        guess = FlagKind.RELEASE if value_type == "bool" else FlagKind.CONFIG
        return Decision(guess, False, 0.5, f"No rule matched; LLM failed ({type(e).__name__}).")
    conf = max(0.0, min(float(conf), 0.9))
    if kind == "not_a_flag":
        return Decision(None, True, conf, f"LLM: not a flag. {reason}".strip())
    if kind not in _allowed(value_type):
        guess = FlagKind.RELEASE if value_type == "bool" else FlagKind.CONFIG
        return Decision(guess, False, 0.5, f"LLM answer {kind!r} does not fit a {value_type}; needs a human check.")
    return Decision(FlagKind(kind), False, conf, f"LLM: {reason}".strip())
