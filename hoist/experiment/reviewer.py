"""Deterministic experiment review (spec 8.7). Code decides the verdict; the LLM only explains it.

Checks, in order (constants below):
  sample_size      >= 1,000 exposed identities per variant          fail -> keep_running (+ ETA)
  traffic_split    chi-square vs planned allocation, p < 0.001       fail -> dont_trust (SRM)
  error_guardrail  treatment - control error rate > 1pp AND z p<0.01 fail -> dont_trust
  segments         per-device effect opposite to overall, 95% CI     flagged, never blocks alone
                   excludes 0
  winner           win probability >= 95% for one variant           fail -> keep_running
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats

from hoist.models import CheckResult, Verdict

MIN_EXPOSED_PER_VARIANT = 1_000
SRM_P_THRESHOLD = 0.001
GUARDRAIL_MAX_DIFF_PP = 1.0
GUARDRAIL_P_THRESHOLD = 0.01
WIN_PROBABILITY = 0.95
SEGMENT_CI = 0.95
ARMS = ("control", "treatment")
_PROB_KEYS = ("probability_to_be_best", "probability_of_being_best", "win_probability",
              "chance_to_win", "chance_to_beat_control", "probability_to_beat_control")


@dataclass
class ArmStats:
    exposed: int = 0
    conversions: int = 0
    errors: int = 0

    @property
    def conv_rate(self) -> float:
        return self.conversions / self.exposed if self.exposed else 0.0

    @property
    def error_rate(self) -> float:
        return self.errors / self.exposed if self.exposed else 0.0


def arm_stats(log: list[dict], device: str | None = None) -> dict[str, ArmStats]:
    out = {a: ArmStats() for a in ARMS}
    for r in log:
        if not r.get("exposed") or r.get("variant") not in out:
            continue
        if device and r.get("device") != device:
            continue
        s = out[r["variant"]]
        s.exposed += 1
        s.conversions += "conversion" in r.get("events", [])
        s.errors += "error" in r.get("events", [])
    return out


# --------------------------------------------------------------------------- Flagsmith parsing


def _walk(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _arm_of(d: dict) -> str | None:
    for k in ("variant", "variant_key", "key", "name", "value"):
        v = d.get(k)
        if isinstance(v, dict):
            v = v.get("key") or v.get("name") or v.get("value")
        if isinstance(v, str) and v.lower() in ARMS:
            return v.lower()
    return None


def flagsmith_win_probability(results: Any, metric: str = "conversion") -> dict[str, float] | None:
    """Find per-variant win probabilities in a Flagsmith results payload (shape VERIFY on day 1)."""
    if not results:
        return None
    scope = results
    for d in _walk(results):  # prefer the block for the primary metric if one is named
        m = d.get("metric")
        if isinstance(m, str):
            name = m
        elif isinstance(m, dict):
            name = m.get("name")
        else:
            name = d.get("name") if _arm_of(d) is None else None
        if name == metric:
            scope = d
            break
    probs: dict[str, float] = {}
    for d in _walk(scope):
        arm = _arm_of(d)
        if not arm:
            continue
        for k in _PROB_KEYS:
            if isinstance(d.get(k), (int, float)):
                p = float(d[k])
                probs[arm] = round(p / 100 if p > 1 else p, 6)
                break
    if "treatment" in probs and "control" not in probs:
        probs["control"] = 1 - probs["treatment"]
    return probs if set(probs) == set(ARMS) else None


def flagsmith_exposures(exposures: Any) -> dict[str, int] | None:
    if not exposures:
        return None
    out: dict[str, int] = {}
    for d in _walk(exposures):
        arm = _arm_of(d)
        if arm:
            for k in ("exposures", "count", "identities", "unique_identities", "exposed"):
                if isinstance(d.get(k), int):
                    out[arm] = d[k]
                    break
    if not out and isinstance(exposures, dict):
        out = {k.lower(): v for k, v in exposures.items() if k.lower() in ARMS and isinstance(v, int)}
    return out if set(out) == set(ARMS) else None


def hoist_win_probability(s: dict[str, ArmStats], draws: int = 200_000, seed: int = 7) -> dict[str, float]:
    """P(variant is best) under Beta(1,1) priors, fixed seed (deterministic)."""
    rng = np.random.default_rng(seed)
    c = rng.beta(1 + s["control"].conversions, 1 + s["control"].exposed - s["control"].conversions, draws)
    t = rng.beta(1 + s["treatment"].conversions, 1 + s["treatment"].exposed - s["treatment"].conversions, draws)
    pt = float((t > c).mean())
    return {"control": round(1 - pt, 4), "treatment": round(pt, 4)}


# --------------------------------------------------------------------------- stats


def two_prop_z(x1: int, n1: int, x2: int, n2: int) -> tuple[float, float]:
    """(z, two-sided p) for p2 - p1 with a pooled standard error."""
    if not n1 or not n2:
        return 0.0, 1.0
    p = (x1 + x2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return 0.0, 1.0
    z = (x2 / n2 - x1 / n1) / se
    return float(z), float(2 * stats.norm.sf(abs(z)))


def diff_ci(x1: int, n1: int, x2: int, n2: int, level: float = SEGMENT_CI) -> tuple[float, float, float]:
    """(diff, low, high) for p2 - p1, Wald interval."""
    if not n1 or not n2:
        return 0.0, -1.0, 1.0
    p1, p2 = x1 / n1, x2 / n2
    se = math.sqrt(p1 * (1 - p1) / n1 + p2 * (1 - p2) / n2)
    zc = float(stats.norm.ppf(0.5 + level / 2))
    d = p2 - p1
    return d, d - zc * se, d + zc * se


# --------------------------------------------------------------------------- checks


def check_sample_size(exposed: dict[str, int], rate_per_hour: float | None) -> CheckResult:
    low = min(exposed.values())
    passed = low >= MIN_EXPOSED_PER_VARIANT
    eta = None
    if not passed and rate_per_hour:
        eta = round((MIN_EXPOSED_PER_VARIANT - low) / (rate_per_hour / len(exposed)), 2)
    return CheckResult(
        name="sample_size", passed=passed,
        numbers={"exposed": exposed, "minimum_per_variant": MIN_EXPOSED_PER_VARIANT,
                 "hours_to_minimum": eta},
        rule=f">= {MIN_EXPOSED_PER_VARIANT:,} exposed identities per variant",
    )


def check_srm(exposed: dict[str, int], allocation: dict[str, float]) -> CheckResult:
    total = sum(exposed.values())
    share = {a: allocation[a] / sum(allocation.values()) for a in ARMS}
    expected = [total * share[a] for a in ARMS]
    observed = [exposed[a] for a in ARMS]
    p = float(stats.chisquare(observed, f_exp=expected).pvalue) if total else 1.0
    return CheckResult(
        name="traffic_split", passed=p >= SRM_P_THRESHOLD,
        numbers={"observed": dict(zip(ARMS, observed)),
                 "expected": {a: round(e, 1) for a, e in zip(ARMS, expected)},
                 "observed_share_treatment": round(observed[1] / total, 4) if total else None,
                 "p_value": p},
        rule=f"chi-square goodness of fit vs planned split; p < {SRM_P_THRESHOLD} = mismatch",
    )


def check_error_guardrail(s: dict[str, ArmStats]) -> CheckResult:
    c, t = s["control"], s["treatment"]
    diff_pp = (t.error_rate - c.error_rate) * 100
    _, p = two_prop_z(c.errors, c.exposed, t.errors, t.exposed)
    failed = diff_pp > GUARDRAIL_MAX_DIFF_PP and p < GUARDRAIL_P_THRESHOLD
    return CheckResult(
        name="error_guardrail", passed=not failed,
        numbers={"control_error_rate": round(c.error_rate, 4), "treatment_error_rate": round(t.error_rate, 4),
                 "difference_pp": round(diff_pp, 2), "p_value": p,
                 "control_errors": c.errors, "treatment_errors": t.errors},
        rule=f"treatment − control error rate > {GUARDRAIL_MAX_DIFF_PP} pp and two-proportion z-test "
             f"p < {GUARDRAIL_P_THRESHOLD} = don't ship",
    )


def check_segments(log: list[dict], overall: dict[str, ArmStats]) -> CheckResult:
    od, _, _ = diff_ci(overall["control"].conversions, overall["control"].exposed,
                       overall["treatment"].conversions, overall["treatment"].exposed)
    per: dict[str, Any] = {}
    flagged = []
    for device in sorted({r.get("device") for r in log if r.get("device")}):
        s = arm_stats(log, device)
        d, lo, hi = diff_ci(s["control"].conversions, s["control"].exposed,
                            s["treatment"].conversions, s["treatment"].exposed)
        opposite = bool((d * od < 0) and (lo > 0 or hi < 0))
        per[device] = {"effect_pp": round(d * 100, 2), "ci_pp": [round(lo * 100, 2), round(hi * 100, 2)],
                       "exposed": {a: s[a].exposed for a in ARMS}, "opposite": opposite}
        if opposite:
            flagged.append(device)
    return CheckResult(
        name="segments", passed=not flagged, blocking=False,
        numbers={"overall_effect_pp": round(od * 100, 2), "by_device": per, "flagged": flagged},
        rule="per device, effect opposite to overall with a 95% interval excluding 0 = flagged (does not block alone)",
    )


def check_winner(probs: dict[str, float], source: str) -> tuple[CheckResult, str | None]:
    best = max(probs, key=probs.get)
    passed = probs[best] >= WIN_PROBABILITY
    return CheckResult(
        name="winner", passed=passed,
        numbers={"win_probability": probs, "source": source, "best": best},
        rule=f"win probability >= {WIN_PROBABILITY:.0%} for one variant",
    ), (best if passed else None)


def review(log: list[dict], allocation: dict[str, float], fs_results: Any = None,
           fs_exposures: Any = None) -> Verdict:
    s = arm_stats(log)
    fx = flagsmith_exposures(fs_exposures)
    exposed = fx or {a: s[a].exposed for a in ARMS}
    exposure_source = "flagsmith_results" if fx else "simulator_log"

    ts = [r["ts"] for r in log if r.get("exposed") and "ts" in r]
    rate = (len(ts) / ((max(ts) - min(ts)) / 3600)) if len(ts) > 1 and max(ts) > min(ts) else None

    fprobs = flagsmith_win_probability(fs_results)
    probs, source = (fprobs, "Flagsmith") if fprobs else (hoist_win_probability(s), "Hoist (Beta-binomial, simulator log)")

    size = check_sample_size(exposed, rate)
    srm = check_srm(exposed, allocation)
    guard = check_error_guardrail(s)
    seg = check_segments(log, s)
    win, winner = check_winner(probs, source)
    checks = [size, srm, guard, seg, win]

    if not srm.passed or not guard.passed:
        decision = "dont_trust"
        winner = None
    elif not size.passed or not win.passed:
        decision = "keep_running"
        winner = None
    else:
        decision = "ship"
    v = Verdict(decision=decision, winner=winner, checks=checks, exposure_source=exposure_source,
                simulated=True)
    v.explanation = template_explanation(v)
    return v


def template_explanation(v: Verdict) -> str:
    by = {c.name: c for c in v.checks}
    w = by["winner"].numbers
    head = {"ship": f"Ship {v.winner}.", "keep_running": "Keep the experiment running.",
            "dont_trust": "Don't trust this result."}[v.decision]
    parts = [head, f"{w['source']} gives {w['best']} a {w['win_probability'][w['best']]:.1%} win probability."]
    for c in v.checks:
        if not c.passed:
            parts.append(f"Failed {c.name.replace('_', ' ')}: {c.rule}.")
    parts.append("All traffic in this experiment was SIMULATED.")
    return " ".join(parts)


def explanation_payload(v: Verdict) -> dict:
    return {"decision": v.decision, "winner": v.winner, "simulated_traffic": True,
            "checks": [{"name": c.name, "passed": c.passed, "blocking": c.blocking, "rule": c.rule,
                        "numbers": c.numbers} for c in v.checks]}
