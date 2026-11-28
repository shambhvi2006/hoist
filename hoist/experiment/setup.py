"""Turn one migrated release toggle into a Flagsmith experiment (spec 8.6).

Both arms are explicit multivariate variants (`control` and `treatment`): the SDK only records an
exposure when the identity gets a variant, so a "remainder" control would never be counted.
Metrics: primary `conversion` (occurrence, up) and guardrail `error` (occurrence, down).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from hoist.experiment.arms import ARMS, FLAGSMITH_KEY
from hoist.flagsmith.backend import FlagsmithBackend, FlagsmithError
from hoist.models import FlagKind, MigrationPlan

EXPERIMENTS_DIR = Path("artifacts/experiments")
PLANNED_ALLOCATION = {"control": 50.0, "treatment": 50.0}
PRIMARY_EVENT, GUARDRAIL_EVENT = "conversion", "error"


class ExperimentRecord(BaseModel):
    id: int
    plan_id: str
    flag: str
    feature_id: int
    env: str
    hypothesis: str
    variant_ids: dict[str, int]  # arm key -> multivariate option id
    allocation: dict[str, float]
    metric_ids: dict[str, str]
    created_at: str
    status: str = "running"
    shipped: str | None = None


def save_record(rec: ExperimentRecord, d: Path = EXPERIMENTS_DIR) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{rec.id}.json"
    p.write_text(rec.model_dump_json(indent=2))
    return p


def load_record(exp_id: int | str, d: Path = EXPERIMENTS_DIR) -> ExperimentRecord:
    if not re.fullmatch(r"\d+", str(exp_id)):
        raise FileNotFoundError(exp_id)
    return ExperimentRecord.model_validate_json((d / f"{exp_id}.json").read_text())


def _metric_ref(m: dict) -> str:
    return str(m.get("uuid") or m.get("id"))


def _ensure_metric(fs: FlagsmithBackend, env, name: str, direction: str, description: str) -> dict:
    return fs.find_metric(env, name) or fs.create_metric(env, name, name, direction, description)


def setup_experiment(plan: MigrationPlan, flag: str, hypothesis: str, fs: FlagsmithBackend,
                     env_name: str = "production") -> ExperimentRecord:
    cand = next((c for c in plan.flags if c.flagsmith_name == flag), None)
    if cand is None:
        raise FlagsmithError(f"{flag} is not in plan {plan.id}")
    if cand.kind != FlagKind.RELEASE:
        raise FlagsmithError("only release toggles can become experiments")
    if not hypothesis.strip():
        raise FlagsmithError("a hypothesis is required")
    env = fs.environments()[env_name]
    feature = fs.find_feature(flag)
    if feature is None:
        raise FlagsmithError(f"{flag} does not exist in Flagsmith; migrate first")

    existing = {o.get("key"): o for o in fs.variants(feature)}
    for arm in ARMS:
        key = FLAGSMITH_KEY[arm]
        if key not in existing:
            existing[key] = fs.add_variant(feature, arm, key)
    variant_ids = {arm: existing[FLAGSMITH_KEY[arm]]["id"] for arm in ARMS}
    # every variant starts at 0 until the experiment allocates them
    fs.set_variant_weights(feature, env, {variant_ids[a]: 0 for a in ARMS})
    fs.set_env_state(feature, env, True)

    conv = _ensure_metric(fs, env, PRIMARY_EVENT, "up", "Primary: share of users who convert")
    err = _ensure_metric(fs, env, GUARDRAIL_EVENT, "down", "Guardrail: share of users who hit an error")
    rollout = {
        "enabled": True,
        "rollout_percentage": 100,
        "feature_state_value": {"type": "string", "value": "control"},
        "multivariate_feature_state_values": [
            {"multivariate_feature_option": variant_ids[a], "percentage_allocation": PLANNED_ALLOCATION[a]}
            for a in ARMS
        ],
    }
    exp = fs.create_experiment(
        env, feature, name=f"{flag}: control vs treatment", hypothesis=hypothesis.strip(),
        metrics=[{"metric": _metric_ref(conv), "expected_direction": "increase"},
                 {"metric": _metric_ref(err), "expected_direction": "not_increase"}],
        rollout=rollout,
    )
    fs.start_experiment(env, exp["id"])
    rec = ExperimentRecord(
        id=exp["id"], plan_id=plan.id, flag=flag, feature_id=feature["id"], env=env_name,
        hypothesis=hypothesis.strip(), variant_ids=variant_ids, allocation=dict(PLANNED_ALLOCATION),
        metric_ids={"conversion": _metric_ref(conv), "error": _metric_ref(err)},
        created_at=datetime.now(UTC).isoformat(),
    )
    save_record(rec)
    return rec


def save_raw(exp_id: int, name: str, payload: object, base: Path = Path("artifacts")) -> Path:
    d = base / f"exp-{exp_id}"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(json.dumps(payload, indent=2, default=str))
    return p
