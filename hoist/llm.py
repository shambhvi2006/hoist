"""Provider-pluggable LLM wrapper (hard rules 3 and 5).

The LLM does exactly three jobs, each with a fixed JSON schema:
  * classify a borderline flag candidate        -> classify_candidate()
  * propose exact find/replace code edits        -> propose_edits()
  * explain a verdict from computed check numbers -> explain_verdict()

Every prompt is redacted before it leaves the machine, and `_guard` refuses to send a prompt
that still contains anything secret-shaped. Code always validates what comes back.
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

from hoist.redact import redact_text
from hoist.replay.recorder import Recorder, null_recorder

MODEL_ANTHROPIC = "claude-opus-5-5"
# Tried in order; the next one is used when a model is overloaded (503/429) or retired (404).
MODELS_GEMINI = ("gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-3.8-flash")
GEMINI_TIMEOUT_MS = 45_000


class LLMError(RuntimeError):
    pass


class Provider(Protocol):
    name: str

    def complete_json(self, system: str, user: str, schema: dict, effort: str) -> dict: ...


def _guard(text: str) -> str:
    """Redact, then verify nothing secret-shaped survived."""
    out = redact_text(text)
    if redact_text(out) != out:  # redaction must be idempotent on a clean prompt
        raise LLMError("prompt still contains secret-shaped content after redaction")
    return out


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None = None, model: str = MODEL_ANTHROPIC) -> None:
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.model = model

    def complete_json(self, system: str, user: str, schema: dict, effort: str) -> dict:
        a = self._anthropic
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except a.RateLimitError as e:
            raise LLMError(f"rate limited: {e.message}") from e
        except a.APIStatusError as e:
            raise LLMError(f"API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise LLMError("network error reaching the Anthropic API") from e
        if resp.stop_reason == "refusal":
            raise LLMError("model declined the request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("response truncated (max_tokens)")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError("model returned invalid JSON") from e


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, models: tuple[str, ...] = MODELS_GEMINI,
                 timeout_ms: int = GEMINI_TIMEOUT_MS) -> None:
        from google import genai  # optional extra: uv sync --extra gemini
        from google.genai import types

        self.client = genai.Client(api_key=api_key,
                                   http_options=types.HttpOptions(timeout=timeout_ms))
        self.models = models
        self.model = models[0]

    def complete_json(self, system: str, user: str, schema: dict, effort: str) -> dict:
        from google.genai import errors

        last: Exception | None = None
        for model in self.models:
            try:
                resp = self.client.models.generate_content(
                    model=model,
                    contents=user,
                    config={
                        "system_instruction": system,
                        "response_mime_type": "application/json",
                        "response_json_schema": schema,
                    },
                )
            except errors.APIError as e:
                if e.code in (404, 429, 500, 503, 504):
                    last = e
                    continue
                raise
            except Exception as e:  # timeouts surface as httpx errors
                if "timed out" in str(e).lower() or "timeout" in type(e).__name__.lower():
                    last = e
                    continue
                raise
            self.model = model
            try:
                return json.loads(resp.text)
            except (TypeError, json.JSONDecodeError) as e:
                raise LLMError("model returned invalid JSON") from e
        raise LLMError(f"every Gemini model failed; last error: {last}")


class FakeProvider:
    """Deterministic provider for tests and replay. `responses` maps task -> dict or callable."""

    name = "fake"

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[dict] = []

    def complete_json(self, system: str, user: str, schema: dict, effort: str) -> dict:
        task = schema.get("title", "")
        self.calls.append({"task": task, "system": system, "user": user})
        r = self.responses.get(task)
        if callable(r):
            return r(user)
        if r is None:
            raise LLMError(f"FakeProvider has no response for {task!r}")
        return r


# --------------------------------------------------------------------------- schemas

CLASSIFY_SCHEMA = {
    "title": "classify",
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["release_toggle", "ops_switch", "config_value", "not_a_flag"]},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["kind", "confidence", "reason"],
    "additionalProperties": False,
}

EDITS_SCHEMA = {
    "title": "edits",
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "find": {"type": "string"},
                    "replace": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["find", "replace", "why"],
                "additionalProperties": False,
            },
        },
        "imports": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["edits", "imports"],
    "additionalProperties": False,
}

EXPLAIN_SCHEMA = {
    "title": "explain",
    "type": "object",
    "properties": {"explanation": {"type": "string"}},
    "required": ["explanation"],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------- facade


class LLM:
    def __init__(self, provider: Provider, recorder: Recorder | None = None) -> None:
        self.provider = provider
        self.rec = recorder or null_recorder()

    def _call(self, task: str, system: str, user: str, schema: dict, effort: str) -> dict:
        user = _guard(user)
        system = _guard(system)
        t0 = time.perf_counter()
        ok, result = True, None
        try:
            result = self.provider.complete_json(system, user, schema, effort)
            return result
        except Exception as e:
            ok, result = False, f"{type(e).__name__}: {e}"
            raise
        finally:
            self.rec.record(
                "llm", task, {"provider": self.provider.name, "prompt_chars": len(user)},
                result, ok=ok, duration_ms=(time.perf_counter() - t0) * 1000,
            )

    # (a) borderline classification — matches hoist.scan.classify.LLMClassifier
    def classify_candidate(self, name: str, value_type: str, snippets: list[str]) -> tuple[str, float, str]:
        system = (
            "You classify configuration values found in application source code. Decide whether a "
            "value is a feature flag and of what kind. release_toggle: a temporary on/off switch for a "
            "feature being rolled out. ops_switch: a permanent kill switch or operational toggle. "
            "config_value: a non-boolean value (limit, text, threshold, variant name) the product team "
            "might tune at runtime. not_a_flag: infrastructure, wiring, or anything not worth "
            "controlling from a flag tool. Give a confidence between 0 and 1 and one short reason "
            "grounded in the snippets."
        )
        user = json.dumps({"name": name, "value_type": value_type, "snippets": snippets}, indent=2)
        out = self._call("classify", system, user, CLASSIFY_SCHEMA, "low")
        return out["kind"], float(out["confidence"]), out["reason"]

    # (b) code rewrites — Hoist applies each edit only if `find` matches exactly once
    def propose_edits(self, path: str, source: str, instructions: str) -> dict:
        system = (
            "You rewrite Python source code. Return exact find/replace pairs. Each `find` must be copied "
            "verbatim from the file, character for character, and must be long enough to occur exactly "
            "once. Change only what the instructions ask for; keep behaviour, formatting and comments "
            "otherwise identical. List any import lines the file needs in `imports` (full lines). "
            "Return no edits if the instructions cannot be followed safely."
        )
        # Secret-looking literals become [REDACTED] in the prompt; an edit whose `find` contains
        # one fails the exact-match check and lands in "Needs a human".
        user = f"Instructions:\n{instructions}\n\nFile `{path}`:\n```python\n{source}\n```"
        return self._call("edits", system, user, EDITS_SCHEMA, "medium")

    # (c) explanations — only from the computed check numbers
    def explain_verdict(self, verdict_payload: dict) -> str:
        system = (
            "You explain an A/B test review to a product team in plain language. Use only the numbers "
            "and check results given. Do not add facts, do not change the decision, do not speculate "
            "about causes beyond what the checks state. 3 to 5 sentences. Say the traffic was simulated."
        )
        user = json.dumps(verdict_payload, indent=2, default=str)
        out = self._call("explain", system, user, EXPLAIN_SCHEMA, "low")
        return out["explanation"]


def make_llm(recorder: Recorder | None = None) -> LLM | None:
    """LLM from settings, or None if no key is configured (scan still works, rules only)."""
    from hoist.settings import get_settings

    s = get_settings()
    if s.hoist_llm_provider == "gemini":
        key = s.gemini_api_key.get_secret_value()
        return LLM(GeminiProvider(key), recorder) if key else None
    key = s.anthropic_api_key.get_secret_value()
    return LLM(AnthropicProvider(key), recorder) if key else None
