"""SIMULATED experiment traffic (rule 4: the only simulated data in Hoist, labelled everywhere).

Each simulated user `sim-<run>-<n>` (trait `device`: mobile 60% / desktop 40%) asks Flagsmith for
its variant with `get_experiment_flag` (which records the exposure), then sends `conversion` /
`error` events with the scenario's probabilities. Variant assignment is Flagsmith's, not ours.

Scenarios:
  healthy: control conv 10%, treatment 12%; errors 1% both; no dropped exposures.
  broken:  treatment conv 13% among exposed users, errors 6% vs 1%, and 15% of treatment users
           "crash before exposure" (their exposure is never recorded) -> traffic split mismatch.

Sample sizes: broken is caught at 4,000 users. healthy (10% vs 12%) reaches a 95% win probability
only ~50% of the time at 4,000 users (~2,000 per arm); at 12,000 users it does ~97% of the time.
The UI defaults to 12,000 for healthy and 4,000 for broken; both are configurable.

The simulator also writes its own event log (artifacts/exp-<id>/sim_events.jsonl) for checks the
results API cannot answer (per-device effects, error counts). Every line carries simulated=true.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hoist.experiment.arms import arm_of

SIMULATED = "SIMULATED"


@dataclass(frozen=True)
class Scenario:
    name: str
    conv: dict[str, float]
    errors: dict[str, float]
    drop_exposure: dict[str, float]


SCENARIOS = {
    "healthy": Scenario("healthy", {"control": 0.10, "treatment": 0.12},
                        {"control": 0.01, "treatment": 0.01}, {"control": 0.0, "treatment": 0.0}),
    "broken": Scenario("broken", {"control": 0.10, "treatment": 0.13},
                       {"control": 0.01, "treatment": 0.06}, {"control": 0.0, "treatment": 0.15}),
}


class SimClient(Protocol):
    def variant(self, flag: str, identifier: str, traits: dict) -> str | None:
        """Variant WITHOUT recording an exposure."""

    def expose(self, flag: str, identifier: str, traits: dict) -> str | None:
        """Variant AND record the exposure (get_experiment_flag)."""

    def track(self, event: str, identifier: str) -> None: ...

    def flush(self) -> None: ...


class SdkSimClient:
    """Real Flagsmith SDK, events sent one by one so nothing is lost at exit."""

    def __init__(self, server_key: str, api_url: str | None = None) -> None:
        from flagsmith import EventProcessorConfig, Flagsmith

        # local evaluation: variant lookups cost no API requests (free plan ~50k requests/month);
        # only exposure and metric events are sent. VERIFY experiment metadata under local eval.
        kw = {"environment_key": server_key, "enable_events": True,
              "enable_local_evaluation": server_key.startswith("ser."),
              "event_processor_config": EventProcessorConfig(max_buffer_items=1)}
        if api_url:
            kw["api_url"] = api_url
        self.fs = Flagsmith(**kw)

    def variant(self, flag, identifier, traits):
        return self.fs.get_identity_flags(identifier, traits=traits).get_flag(flag).variant

    def expose(self, flag, identifier, traits):
        return getattr(self.fs.get_experiment_flag(flag, identifier, traits=traits), "variant", None)

    def track(self, event, identifier):
        self.fs.track_event(event, identifier=identifier)

    def flush(self):
        proc = getattr(self.fs, "_event_processor", None)
        if proc is not None and hasattr(proc, "flush"):
            proc.flush()


@dataclass
class SimSummary:
    run: str
    scenario: str
    n: int
    exposed: dict[str, int]
    dropped: dict[str, int]
    conversions: dict[str, int]
    errors: dict[str, int]
    unassigned: int
    seed: int
    duration_s: float
    log_path: str
    label: str = SIMULATED


def simulate(client: SimClient, flag: str, scenario: str, n: int, run: str, out_dir: Path,
             seed: int | None = None, workers: int = 4,
             progress: Callable[[int, int], None] | None = None, pause_s: float = 0.0) -> SimSummary:
    sc = SCENARIOS[scenario]
    seed = seed if seed is not None else random.SystemRandom().randrange(1, 2**31)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "sim_events.jsonl"

    def one(i: int) -> dict:
        rnd = random.Random(f"{seed}:{i}")  # per-user RNG: same outcome regardless of thread order
        ident = f"sim-{run}-{i}"
        traits = {"device": "mobile" if rnd.random() < 0.6 else "desktop", "simulated": True}
        raw = client.variant(flag, ident, traits)
        assigned = arm_of(raw) or raw
        rec = {"identity": ident, "device": traits["device"], "variant": assigned, "exposed": False,
               "events": [], "simulated": True, "scenario": scenario, "ts": time.time()}
        if assigned not in sc.conv:
            return rec
        if rnd.random() < sc.drop_exposure[assigned]:
            rec["dropped"] = True  # "crashed before exposure": no exposure, no events
            return rec
        got = client.expose(flag, ident, traits)
        rec["exposed"] = True
        rec["variant"] = arm_of(got) or assigned
        arm = rec["variant"]
        if rnd.random() < sc.conv.get(arm, 0):
            client.track("conversion", ident)
            rec["events"].append("conversion")
        if rnd.random() < sc.errors.get(arm, 0):
            client.track("error", ident)
            rec["events"].append("error")
        if pause_s:
            time.sleep(pause_s)
        return rec

    t0 = time.perf_counter()
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool, log_path.open("a") as f:
        for k, rec in enumerate(pool.map(one, range(n)), 1):
            results.append(rec)
            f.write(json.dumps(rec) + "\n")
            if progress and (k % 50 == 0 or k == n):
                progress(k, n)
    client.flush()

    def count(pred) -> dict[str, int]:
        out = {"control": 0, "treatment": 0}
        for r in results:
            if r["variant"] in out and pred(r):
                out[r["variant"]] += 1
        return out

    return SimSummary(
        run=run, scenario=scenario, n=n,
        exposed=count(lambda r: r["exposed"]), dropped=count(lambda r: r.get("dropped", False)),
        conversions=count(lambda r: "conversion" in r["events"]),
        errors=count(lambda r: "error" in r["events"]),
        unassigned=sum(1 for r in results if r["variant"] not in ("control", "treatment")),
        seed=seed, duration_s=round(time.perf_counter() - t0, 1), log_path=str(log_path),
    )


def load_log(path: str | Path, run: str | None = None) -> list[dict]:
    rows = [json.loads(ln) for ln in Path(path).read_text().splitlines() if ln.strip()]
    return [r for r in rows if run is None or r["identity"].startswith(f"sim-{run}-")]
