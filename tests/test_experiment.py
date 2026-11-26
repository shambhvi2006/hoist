import hashlib
import shutil
from pathlib import Path

import pytest

from hoist.experiment import reviewer as R
from hoist.experiment.cleanup import cleanup_repo
from hoist.experiment.setup import setup_experiment
from hoist.experiment.ship import ship
from hoist.experiment.simulator import simulate
from hoist.flagsmith.backend import FlagsmithError, InMemoryFlagsmith
from hoist.migrate.apply import apply_plan
from hoist.migrate.plan import build_plan
from hoist.migrate.rewrite import rewrite_repo
from hoist.models import Verdict
from hoist.scan.candidates import scan_repo

APP = Path(__file__).parent / "fixtures" / "sample_app"
ALLOC = {"control": 50.0, "treatment": 50.0}


class HashClient:
    """50/50 deterministic assignment, like Flagsmith's hashing. Records what it was asked."""

    def __init__(self):
        self.exposures, self.events = [], []

    def variant(self, flag, ident, traits):
        return "treatment" if int(hashlib.md5(ident.encode()).hexdigest(), 16) % 2 else "control"

    def expose(self, flag, ident, traits):
        self.exposures.append(ident)
        return self.variant(flag, ident, traits)

    def track(self, event, ident):
        self.events.append((event, ident))

    def flush(self):
        pass


def _run(tmp_path, scenario, n=4000, seed=11):
    s = simulate(HashClient(), "new_search", scenario, n, run=f"t{scenario}", out_dir=tmp_path, seed=seed)
    log = [r for r in R.__dict__.get("_x", [])] or __import__("hoist.experiment.simulator", fromlist=["load_log"]).load_log(s.log_path)
    return s, log


def test_simulator_labels_everything(tmp_path):
    s, log = _run(tmp_path, "healthy", n=200)
    assert s.label == "SIMULATED" and all(r["simulated"] for r in log)
    assert all(r["identity"].startswith("sim-thealthy-") for r in log)


def test_healthy_scenario_ships_treatment(tmp_path):
    s, log = _run(tmp_path, "healthy")
    v = R.review(log, ALLOC)
    by = {c.name: c for c in v.checks}
    assert by["traffic_split"].passed and by["error_guardrail"].passed and by["sample_size"].passed
    assert v.decision == "ship" and v.winner == "treatment", by["winner"].numbers
    assert v.exposure_source == "simulator_log" and v.simulated


def test_broken_scenario_is_not_trusted(tmp_path):
    s, log = _run(tmp_path, "broken")
    v = R.review(log, ALLOC)
    by = {c.name: c for c in v.checks}
    assert v.decision == "dont_trust" and v.winner is None
    assert not by["traffic_split"].passed and not by["error_guardrail"].passed
    assert by["winner"].numbers["win_probability"]["treatment"] > 0.9  # looks like a winner, isn't
    assert s.dropped["treatment"] > 0 and s.dropped["control"] == 0


def test_small_sample_keeps_running(tmp_path):
    _, log = _run(tmp_path, "healthy", n=600)
    v = R.review(log, ALLOC)
    assert v.decision == "keep_running"
    assert not {c.name: c for c in v.checks}["sample_size"].passed


def test_check_fixtures_with_known_answers():
    assert R.check_srm({"control": 2000, "treatment": 2000}, ALLOC).passed
    srm = R.check_srm({"control": 2000, "treatment": 1700}, ALLOC)
    assert not srm.passed and srm.numbers["p_value"] < 1e-6
    s = {"control": R.ArmStats(2000, 200, 20), "treatment": R.ArmStats(2000, 240, 120)}
    g = R.check_error_guardrail(s)
    assert not g.passed and g.numbers["difference_pp"] == 5.0
    s2 = {"control": R.ArmStats(2000, 200, 20), "treatment": R.ArmStats(2000, 240, 40)}
    assert R.check_error_guardrail(s2).passed  # +1.0pp is not > 1pp
    z, p = R.two_prop_z(100, 1000, 130, 1000)
    assert round(z, 2) == 2.1 and 0.03 < p < 0.04
    assert R.check_sample_size({"control": 999, "treatment": 5000}, 100.0).numbers["hours_to_minimum"] == 0.02
    w, winner = R.check_winner({"control": 0.04, "treatment": 0.96}, "x")
    assert w.passed and winner == "treatment"
    w, winner = R.check_winner({"control": 0.06, "treatment": 0.94}, "x")
    assert not w.passed and winner is None


def test_segments_flag_opposite_effect_without_blocking():
    log = []
    def add(device, arm, n, conv):
        for i in range(n):
            log.append({"exposed": True, "variant": arm, "device": device, "events": ["conversion"] if i < conv else []})
    add("mobile", "control", 3000, 300); add("mobile", "treatment", 3000, 450)
    add("desktop", "control", 2000, 300); add("desktop", "treatment", 2000, 200)
    overall = R.arm_stats(log)
    seg = R.check_segments(log, overall)
    assert not seg.passed and seg.numbers["flagged"] == ["desktop"] and seg.blocking is False


def test_parse_flagsmith_results_shapes():
    assert R.flagsmith_win_probability({"metrics": [{"metric": {"name": "conversion"}, "variants": [
        {"variant": {"key": "control"}, "probability_to_be_best": 3.1},
        {"variant": {"key": "treatment"}, "probability_to_be_best": 96.9}]}]}) == {"control": 0.031, "treatment": 0.969}
    assert R.flagsmith_win_probability(None) is None
    assert R.flagsmith_exposures({"variants": [{"key": "control", "exposures": 10}, {"key": "treatment", "exposures": 9}]}) == {"control": 10, "treatment": 9}
    assert R.flagsmith_exposures({"control": 3, "treatment": 4}) == {"control": 3, "treatment": 4}


@pytest.fixture
def migrated(in_tmp):
    plan = build_plan(APP, scan_repo(APP))
    fs = InMemoryFlagsmith()
    apply_plan(plan, fs)
    return plan, fs


def test_setup_ship_flow(migrated):
    plan, fs = migrated
    with pytest.raises(FlagsmithError):
        setup_experiment(plan, "max_upload_mb", "h", fs)  # not a release toggle
    rec = setup_experiment(plan, "new_search", "New search raises conversion", fs)
    assert set(rec.variant_ids) == {"control", "treatment"}
    assert fs.experiments[rec.id]["status"] == "running"
    assert {m["direction"] for m in fs.metrics.values()} == {"up", "down"}
    with pytest.raises(FlagsmithError):
        ship(rec, Verdict(decision="dont_trust"), fs)
    out = ship(rec, Verdict(decision="ship", winner="treatment"), fs)
    f = fs.find_feature("new_search")
    assert fs.mv_weights[(f["id"], "production")] == {rec.variant_ids["control"]: 0.0, rec.variant_ids["treatment"]: 100.0}
    assert out["environment_default_enabled"] is True and "experiment-done" in fs.tag_ids


@pytest.mark.parametrize("winner,expected", [("treatment", "new search"), ("control", "old search")])
def test_cleanup_keeps_only_the_winning_branch(tmp_path, winner, expected):
    repo = tmp_path / "app"
    shutil.copytree(APP, repo)
    plan = build_plan(repo, scan_repo(repo))
    rewrite_repo(repo, plan, add_workflow=False)
    res = cleanup_repo(repo, "new_search", winner)
    assert res.needs_human == [] and set(res.files_changed) == {"shop/app.py", "shop/views.py"}
    app = (repo / "shop/app.py").read_text()
    assert "is_enabled(\"new_search\")" not in app
    assert expected in app and ({"new search", "old search"} - {expected}).pop() not in app
    views = (repo / "shop/views.py").read_text()
    assert ("True" if winner == "treatment" else "False") in views
    compile(app, "app.py", "exec"); compile(views, "views.py", "exec")
