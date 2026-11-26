"""Replay a recorded real run for judges without keys (HOIST_MODE=replay).

The run log (artifacts/runs/<run>.jsonl) and the artifacts written during the real run are served
as one bundle; the UI steps through it and every write route refuses (see hoist.api.live_only).
"""

from __future__ import annotations

from hoist import store


def recorded_runs() -> list[dict]:
    return [r for r in store.list_runs() if r["has_pr"]] or store.list_runs()


def load_run(run_id: str) -> dict:
    return {**store.bundle(run_id), "replay": True}
