"""The whole pipeline through the HTTP API, offline: fakes for Flagsmith, GitHub and traffic."""
import hashlib
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hoist import api
from hoist.flagsmith.backend import InMemoryFlagsmith
from hoist.github.pr import PullRequest
from hoist.migrate.parity import InMemoryEvaluator
from hoist.migrate.plan import PlanEditError, PlanEdits, apply_edits, build_plan
from hoist.models import FlagKind
from hoist.scan.candidates import scan_repo
from hoist.services import Services, set_services
from hoist.settings import get_settings

APP = Path(__file__).parent / "fixtures" / "sample_app"


class HashClient:
    def variant(self, flag, ident, traits):
        return "treatment" if int(hashlib.md5(ident.encode()).hexdigest(), 16) % 2 else "control"

    def expose(self, flag, ident, traits):
        return self.variant(flag, ident, traits)

    def track(self, e, i): pass

    def flush(self): pass


@pytest.fixture
def world(in_tmp):
    repo = in_tmp / "demo"
    shutil.copytree(APP, repo)
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    fs = InMemoryFlagsmith()
    prs = []

    def open_pr(repo_dir, full, token, prefix, groups, title, body, recorder=None):
        prs.append({"prefix": prefix, "groups": groups, "title": title, "body": body})
        return PullRequest(len(prs), f"https://github.com/me/demo/pull/{len(prs)}", f"hoist/{prefix}", "main")

    set_services(Services(
        backend=lambda rec: (fs, lambda: None),
        evaluators=lambda rec: {e: InMemoryEvaluator(fs, e) for e in fs.env_names},
        sim_client=lambda env: HashClient(), llm=None, open_pr=open_pr, run_tests=None,
        workspace=in_tmp / "workspace"))
    yield repo, fs, prs
    set_services(None)


def approve(c, action, subject, run=None):
    r = c.post("/api/approve", json={"action": action, "subject_id": subject, "run_id": run},
               headers={"X-Hoist-UI-Key": api.UI_KEY})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_full_pipeline(world):
    repo, fs, prs = world
    c = TestClient(api.app)
    plan = c.post("/api/scan", json={"repo_path": str(repo)}).json()["plan"]
    pid = plan["id"]
    assert len(plan["flags"]) == 9

    # writes need a token, minted only with the UI key, single use
    assert c.post(f"/api/migrate/{pid}", json={}).status_code == 403
    assert c.post("/api/approve", json={"action": "approve_plan", "subject_id": pid}).status_code == 403
    tok = approve(c, "approve_plan", pid)
    r = c.post(f"/api/migrate/{pid}", json={"token": tok})
    assert r.status_code == 200, r.text
    assert r.json()["apply"]["features_created"] == 9
    assert c.post(f"/api/migrate/{pid}", json={"token": tok}).status_code == 403  # token used

    par = c.post(f"/api/parity/{pid}", json={"run_tests": False}).json()
    assert par["all_match"] and par["ready_for_pr"] and par["matched"] == par["total"]

    pr = c.post(f"/api/pr/{pid}", json={"token": approve(c, "approve_pr", pid)}).json()
    assert pr["url"].endswith("/pull/1")
    body = prs[0]["body"]
    assert "Opened by Hoist; a person approved the plan and this PR. Hoist never merges." in body
    assert "rows match" in body and "STRIPE" in body  # excluded list shows names, never values
    assert "sk-live" not in body and "prod-secret" not in body

    tok = approve(c, "approve_experiment", f"{pid}:new_search", pid)
    exp = c.post("/api/experiment", json={"token": tok, "plan_id": pid, "flag": "new_search",
                                          "hypothesis": "New search lifts conversion"}).json()
    eid = exp["id"]

    def sim(scenario):
        r = c.post("/api/simulate", json={"experiment_id": eid, "scenario": scenario, "seed": 11,
                                          "n": 12000 if scenario == "healthy" else 4000}).json()
        assert r["label"] == "SIMULATED"
        for _ in range(1200):  # up to 60s for the background simulator thread
            p = c.get(f"/api/simulate/{eid}/{r['run']}").json()
            if p["status"] != "running":
                break
            time.sleep(0.05)
        assert p["status"] == "done", p
        return r["run"]

    broken = sim("broken")
    v = c.post(f"/api/review/{eid}", json={"run": broken}).json()
    assert v["decision"] == "dont_trust" and v["simulated"]
    assert c.post(f"/api/ship/{eid}", json={"token": "x", "run": broken}).status_code == 409

    healthy = sim("healthy")
    v = c.post(f"/api/review/{eid}", json={"run": healthy}).json()
    assert v["decision"] == "ship" and v["winner"] == "treatment", v["checks"]
    shipped = c.post(f"/api/ship/{eid}", json={"token": approve(c, "approve_ship", str(eid), pid), "run": healthy})
    assert shipped.status_code == 200 and shipped.json()["weights"] == {"control": 0.0, "treatment": 100.0}

    cl = c.post(f"/api/cleanup/{eid}", json={"token": approve(c, "approve_cleanup", str(eid), pid)})
    assert cl.status_code == 200, cl.text
    assert prs[-1]["title"] == "Remove losing variant of new_search"
    assert "old search" not in (repo / "shop/app.py").read_text()

    b = c.get(f"/api/run/{pid}").json()
    assert b["pr"]["url"] and b["experiments"][0]["cleanup"]["url"]
    kinds = {e["kind"] for e in b["timeline"]}
    assert {"approval", "info", "sdk"} <= kinds


def test_replay_mode_refuses_writes(world, monkeypatch):
    monkeypatch.setenv("HOIST_MODE", "replay")
    get_settings.cache_clear()
    c = TestClient(api.app)
    r = c.post("/api/scan", json={"repo_path": str(world[0])})
    assert r.status_code == 409 and "replay" in r.json()["detail"]
    assert c.get("/api/health").json()["mode"] == "replay"


def test_plan_edit_rules():
    plan = build_plan(APP, scan_repo(APP))
    p = apply_edits(plan, PlanEdits.model_validate({"flags": [
        {"source_name": "ENABLE_NEW_SEARCH", "flagsmith_name": "search_v2"},
        {"source_name": "SHOW_PROMO_BANNER", "kind": "ops_switch"},
        {"source_name": "RECS_ALGO", "include": False}]}))
    names = {c.source_name: c for c in p.flags}
    assert names["ENABLE_NEW_SEARCH"].flagsmith_name == "search_v2"
    assert names["SHOW_PROMO_BANNER"].kind == FlagKind.OPS and "RECS_ALGO" not in names
    for bad in ({"source_name": "ENABLE_NEW_SEARCH", "flagsmith_name": "Bad Name"},
                {"source_name": "MAX_UPLOAD_MB", "kind": "release_toggle"},
                {"source_name": "STRIPE_API_KEY", "include": True},
                {"source_name": "BANNER_TEXT", "flagsmith_name": "new_search"}):
        with pytest.raises(PlanEditError):
            apply_edits(build_plan(APP, scan_repo(APP)), PlanEdits.model_validate({"flags": [bad]}))
