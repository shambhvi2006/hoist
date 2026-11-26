"""Artifacts for one run (keyed by plan id), and the bundle the UI renders in live and replay mode.

artifacts/
  plans/<plan>.json                 MigrationPlan
  <plan>/meta.json                  local repo path, scan info
  <plan>/apply.json                 Flagsmith changes
  <plan>/rewrite.json               code changes + "needs a human"
  <plan>/parity.json, parity.md     parity rows + test runs
  <plan>/pr.json                    migration PR
  experiments/<id>.json             ExperimentRecord
  exp-<id>/sim_events.jsonl         SIMULATED traffic log
  exp-<id>/sim-<run>.json           simulator summaries
  exp-<id>/flagsmith_*.json         raw Flagsmith responses
  exp-<id>/verdict.json             Verdict
  exp-<id>/ship.json, cleanup.json
  runs/<plan>.jsonl                 timeline (every MCP/CLI/API/GitHub/LLM call)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hoist.replay.recorder import load_events

ART = Path("artifacts")


def run_dir(plan_id: str) -> Path:
    d = ART / plan_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def exp_dir(exp_id: int | str) -> Path:
    d = ART / f"exp-{exp_id}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, default=str))
    return path


def read_json(path: Path) -> Any:
    return json.loads(path.read_text()) if path.exists() else None


def list_runs() -> list[dict]:
    out = []
    for p in sorted((ART / "plans").glob("plan-*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        plan = json.loads(p.read_text())
        out.append({"id": plan["id"], "repo": plan["repo"], "commit": plan["commit_sha"][:12],
                    "flags": len(plan["flags"]), "has_pr": (ART / plan["id"] / "pr.json").exists()})
    return out


def experiments_for(plan_id: str) -> list[dict]:
    out = []
    for p in sorted((ART / "experiments").glob("*.json")):
        rec = json.loads(p.read_text())
        if rec.get("plan_id") != plan_id:
            continue
        d = ART / f"exp-{rec['id']}"
        sims = [json.loads(s.read_text()) for s in sorted(d.glob("sim-*.json"))]
        verdicts = [json.loads(v.read_text()) for v in sorted(d.glob("verdict*.json"))]
        out.append({"record": rec, "simulations": sims, "verdicts": verdicts,
                    "ship": read_json(d / "ship.json"), "cleanup": read_json(d / "cleanup.json")})
    return out


def bundle(plan_id: str) -> dict[str, Any]:
    d = ART / plan_id
    return {
        "plan": read_json(ART / "plans" / f"{plan_id}.json"),
        "meta": read_json(d / "meta.json"),
        "apply": read_json(d / "apply.json"),
        "rewrite": read_json(d / "rewrite.json"),
        "parity": read_json(d / "parity.json"),
        "pr": read_json(d / "pr.json"),
        "experiments": experiments_for(plan_id),
        "timeline": [e.model_dump() for e in load_events(plan_id, ART / "runs")],
    }
