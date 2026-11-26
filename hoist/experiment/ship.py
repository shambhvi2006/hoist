"""Ship the winner (spec 8.8): via MCP, winner 100 / loser 0 (every variant listed), then the
environment default follows the winner (treatment = feature on, control = feature off).
Only allowed when the verdict is `ship`; the API route also requires an approval token.
"""

from __future__ import annotations

from hoist.experiment.setup import ExperimentRecord, save_record
from hoist.flagsmith.backend import FlagsmithBackend, FlagsmithError
from hoist.models import Verdict


def ship(rec: ExperimentRecord, verdict: Verdict, fs: FlagsmithBackend) -> dict:
    if verdict.decision != "ship" or verdict.winner not in rec.variant_ids:
        raise FlagsmithError(f"verdict is {verdict.decision!r}; only a 'ship' verdict can be shipped")
    env = fs.environments()[rec.env]
    feature = fs.find_feature(rec.flag)
    if feature is None:
        raise FlagsmithError(f"{rec.flag} not found")
    weights = {oid: (100.0 if arm == verdict.winner else 0.0) for arm, oid in rec.variant_ids.items()}
    fs.set_variant_weights(feature, env, weights)
    enabled = verdict.winner == "treatment"
    fs.set_env_state(feature, env, enabled, verdict.winner)
    tags = fs.tags()
    tag_id = tags.get("experiment-done") or fs.create_tag("experiment-done", "#6b7280")
    fs.tag_flag(feature, [tag_id])
    rec.status, rec.shipped = "shipped", verdict.winner
    save_record(rec)
    return {"flag": rec.flag, "winner": verdict.winner, "weights": {a: weights[o] for a, o in rec.variant_ids.items()},
            "environment_default_enabled": enabled}
