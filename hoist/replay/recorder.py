"""Run log: every MCP call, CLI command, API call, GitHub action, LLM call and approval.

One JSON line per event in artifacts/runs/<run_id>.jsonl. The same file feeds the UI's
"What Hoist did" timeline and replay mode. Arguments and results are redacted before writing.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from hoist.models import TimelineEvent
from hoist.redact import redact

RUNS_DIR = Path("artifacts/runs")
_MAX_RESULT_CHARS = 4000


def _clip(obj: Any) -> Any:
    s = json.dumps(obj, default=str)
    if len(s) <= _MAX_RESULT_CHARS:
        return json.loads(s)
    return s[:_MAX_RESULT_CHARS] + "…(truncated)"


class Recorder:
    def __init__(self, run_id: str, runs_dir: Path | None = RUNS_DIR) -> None:
        self.run_id = run_id
        self.path = (runs_dir / f"{run_id}.jsonl") if runs_dir else None
        self.events: list[TimelineEvent] = []
        self._lock = threading.Lock()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, kind: str, action: str, args: dict | None = None, result: Any = None,
               ok: bool = True, duration_ms: float = 0.0) -> TimelineEvent:
        ev = TimelineEvent(
            ts=time.time(), run_id=self.run_id, kind=kind, action=action,  # type: ignore[arg-type]
            args=redact(_clip(args or {})), result=redact(_clip(result)), ok=ok,
            duration_ms=round(duration_ms, 1),
        )
        with self._lock:
            self.events.append(ev)
            if self.path:
                with self.path.open("a") as f:
                    f.write(ev.model_dump_json() + "\n")
        return ev

    @contextmanager
    def step(self, kind: str, action: str, args: dict | None = None) -> Iterator[dict]:
        """with rec.step("mcp", "create_flag", {...}) as out: out["result"] = ..."""
        out: dict[str, Any] = {}
        t0 = time.perf_counter()
        try:
            yield out
        except Exception as e:
            self.record(kind, action, args, f"{type(e).__name__}: {e}", ok=False,
                        duration_ms=(time.perf_counter() - t0) * 1000)
            raise
        self.record(kind, action, args, out.get("result"), ok=True,
                    duration_ms=(time.perf_counter() - t0) * 1000)


def null_recorder() -> Recorder:
    return Recorder("null", runs_dir=None)


def load_events(run_id: str, runs_dir: Path = RUNS_DIR) -> list[TimelineEvent]:
    p = runs_dir / f"{run_id}.jsonl"
    if not p.exists():
        return []
    return [TimelineEvent.model_validate_json(line) for line in p.read_text().splitlines() if line]
