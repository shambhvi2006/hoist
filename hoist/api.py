"""FastAPI app: one process, routes per spec section 9.

Approval tokens (hard rule 2) are minted only by POST /api/approve, which requires the per-process
UI key embedded in the page the UI serves. Every write route consumes a single-use token.
In replay mode (HOIST_MODE=replay) every write route refuses and the UI plays a recorded run.
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from hoist import store
from hoist.approvals import ACTIONS, ApprovalError
from hoist.approvals import store as approvals
from hoist.experiment import reviewer
from hoist.experiment.cleanup import cleanup_repo
from hoist.experiment.setup import load_record, save_record, setup_experiment
from hoist.experiment.ship import ship as ship_winner
from hoist.experiment.simulator import SCENARIOS, load_log, simulate
from hoist.github.body import cleanup_pr_body, migration_pr_body
from hoist.migrate.apply import apply_plan
from hoist.migrate.parity import ParityReport, check_parity, write_report
from hoist.migrate.plan import (
    PlanEditError,
    PlanEdits,
    apply_edits,
    build_plan,
    load_plan,
    save_plan,
    summary,
)
from hoist.migrate.rewrite import NeedsHuman, RewriteResult, rewrite_repo
from hoist.models import FlagKind, Verdict
from hoist.replay.recorder import Recorder, load_events
from hoist.scan.candidates import scan_repo
from hoist.services import get_services
from hoist.settings import get_settings

UI_KEY = secrets.token_hex(16)
UI_DIR = Path(__file__).resolve().parent.parent / "ui"
REFRESH_MIN_SECONDS = 300
SIM_MAX_N = 20_000

app = FastAPI(title="Hoist", version="0.1.0")


@app.middleware("http")
async def _no_cache_ui(request, call_next):
    """The UI changes while Hoist is developed; never let a browser run a stale app.js."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp
_sim_progress: dict[str, dict[str, Any]] = {}


# --------------------------------------------------------------------------- helpers


def _plan_or_404(plan_id: str):
    try:
        return load_plan(plan_id)
    except (FileNotFoundError, OSError):
        raise HTTPException(404, f"plan {plan_id} not found") from None


def _exp_or_404(exp_id: int):
    try:
        return load_record(exp_id)
    except (FileNotFoundError, OSError):
        raise HTTPException(404, f"experiment {exp_id} not found") from None


def require_token(token: str | None, action: str, subject_id: str) -> None:
    try:
        approvals.consume(token or "", action, subject_id)
    except ApprovalError as e:
        raise HTTPException(403, f"approval required: {e}") from None


def live_only() -> None:
    if get_settings().hoist_mode == "replay":
        raise HTTPException(409, "replay mode: this is a recording of a real run; nothing is executed")


def rec_for(plan_id: str) -> Recorder:
    return Recorder(plan_id)


def _repo_path(plan_id: str) -> Path:
    meta = store.read_json(store.ART / plan_id / "meta.json") or {}
    p = Path(meta.get("repo_path", ""))
    if not p.is_dir():
        raise HTTPException(400, "the scanned repo is no longer on disk")
    return p


def _backend(rec: Recorder):
    svc = get_services()
    try:
        return svc.backend(rec)
    except Exception as e:  # noqa: BLE001 - surface config problems to the UI
        raise HTTPException(502, f"could not connect to Flagsmith: {e}") from None


class TokenBody(BaseModel):
    token: str | None = None


# --------------------------------------------------------------------------- scan + plan


class ScanRequest(BaseModel):
    repo_path: str
    use_llm: bool = True


@app.post("/api/scan")
def scan(req: ScanRequest) -> dict[str, Any]:
    live_only()
    repo = Path(req.repo_path).expanduser().resolve()
    if not repo.is_dir():
        raise HTTPException(400, f"not a directory: {req.repo_path}")
    s = get_settings()
    scan_rec = Recorder(f"scan-{secrets.token_hex(4)}", runs_dir=None)
    svc = get_services()
    llm = svc.llm(scan_rec) if (req.use_llm and svc.llm) else None
    t0 = time.perf_counter()
    out = scan_repo(repo, llm=llm.classify_candidate if llm else None)
    plan = build_plan(repo, out, repo_name=s.hoist_demo_repo or repo.name)
    save_plan(plan)
    rec = rec_for(plan.id)
    for ev in scan_rec.events:
        rec.record(ev.kind, ev.action, ev.args, ev.result, ev.ok, ev.duration_ms)
    info = {**summary(plan), "files_scanned": out.files_scanned, "env_files": out.env_files,
            "llm": llm.provider.name if llm else None, "notes": out.notes,
            "seconds": round(time.perf_counter() - t0, 2)}
    rec.record("info", "scan", {"repo": plan.repo, "commit": plan.commit_sha}, info)
    store.write_json(store.run_dir(plan.id) / "meta.json",
                     {"repo_path": str(repo), "repo": plan.repo, "scan": info})
    return {"plan": plan.model_dump(), "summary": summary(plan), **info}


@app.get("/api/plan/{plan_id}")
def get_plan(plan_id: str) -> dict[str, Any]:
    plan = _plan_or_404(plan_id)
    return {"plan": plan.model_dump(), "summary": summary(plan)}


@app.patch("/api/plan/{plan_id}")
def edit_plan(plan_id: str, edits: PlanEdits) -> dict[str, Any]:
    live_only()
    plan = _plan_or_404(plan_id)
    if (store.ART / plan_id / "apply.json").exists():
        raise HTTPException(409, "plan already applied; rescan to change it")
    try:
        plan = apply_edits(plan, edits)
    except PlanEditError as e:
        raise HTTPException(400, str(e)) from None
    save_plan(plan)
    rec_for(plan.id).record("info", "plan_edited", edits.model_dump(exclude_none=True), summary(plan))
    return {"plan": plan.model_dump(), "summary": summary(plan)}


# --------------------------------------------------------------------------- approvals


class ApproveRequest(BaseModel):
    action: str
    subject_id: str
    run_id: str | None = None


@app.post("/api/approve")
def approve(req: ApproveRequest, x_hoist_ui_key: str | None = Header(default=None)) -> dict[str, str]:
    live_only()
    if not x_hoist_ui_key or not secrets.compare_digest(x_hoist_ui_key, UI_KEY):
        raise HTTPException(403, "approvals can only be minted by a click in the Hoist UI")
    if req.action not in ACTIONS:
        raise HTTPException(400, f"unknown action {req.action}")
    token = approvals.mint(req.action, req.subject_id)
    run = req.run_id or req.subject_id.split(":")[0]
    if run.startswith("plan-"):
        rec_for(run).record("approval", req.action, {"subject_id": req.subject_id},
                            "approved by a click in the UI (single-use token, 10 min)")
    return {"token": token}


# --------------------------------------------------------------------------- migrate + prove + PR


@app.post("/api/migrate/{plan_id}")
def migrate(plan_id: str, body: TokenBody) -> dict[str, Any]:
    live_only()
    require_token(body.token, "approve_plan", plan_id)
    plan = _plan_or_404(plan_id)
    repo = _repo_path(plan_id)
    rec = rec_for(plan_id)
    fs, close = _backend(rec)
    try:
        t0 = time.perf_counter()
        res = apply_plan(plan, fs)
        apply_s = round(time.perf_counter() - t0, 2)
    finally:
        close()
    store.write_json(store.ART / plan_id / "apply.json", {**res.summary(), "seconds": apply_s,
                                                          "feature_ids": res.feature_ids})
    svc = get_services()
    llm = svc.llm(rec) if svc.llm else None
    rw = rewrite_repo(repo, plan, llm=llm)
    rec.record("info", "rewrite", {"files": len(plan.files_to_change)}, rw.summary())
    store.write_json(store.ART / plan_id / "rewrite.json", {
        "summary": rw.summary(), "helper_path": rw.helper_path, "helper_import": rw.helper_import,
        "files_changed": rw.files_changed, "needs_human": [n.__dict__ for n in rw.needs_human],
        "groups": rw.groups, "requirements_file": rw.requirements_file, "workflow_path": rw.workflow_path,
    })
    return {"apply": res.summary(), "rewrite": rw.summary(),
            "needs_human": [n.__dict__ for n in rw.needs_human]}


class ParityRequest(BaseModel):
    run_tests: bool = True
    baseline: bool = True


@app.post("/api/parity/{plan_id}")
def parity(plan_id: str, req: ParityRequest | None = None) -> dict[str, Any]:
    live_only()
    req = req or ParityRequest()
    plan = _plan_or_404(plan_id)
    if not (store.ART / plan_id / "apply.json").exists():
        raise HTTPException(409, "migrate first")
    rec = rec_for(plan_id)
    svc = get_services()
    try:
        evs = svc.evaluators(rec)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"could not build SDK evaluators: {e}") from None
    rows = check_parity(plan, evs, rec)
    report = ParityReport(plan_id=plan_id, rows=rows)
    if req.run_tests and svc.run_tests:
        repo = _repo_path(plan_id)
        venv = svc.workspace / "venvs" / plan.repo.replace("/", "_")
        try:
            if req.baseline:
                report.tests_before = _baseline_tests(repo, plan.commit_sha, venv, rec)
            report.tests_after = svc.run_tests(repo, venv, recorder=rec, label="tests_after")
        except RuntimeError as e:  # the repo's test environment could not be built
            rec.record("info", "tests", {}, str(e)[-500:], ok=False)
            raise HTTPException(502, f"could not run the repo's tests: {str(e)[-400:]}") from None
    write_report(report)
    return store.read_json(store.ART / plan_id / "parity.json")


def _baseline_tests(repo: Path, sha: str, venv: Path, rec: Recorder):
    """Run the tests on the pre-migration commit in a throwaway git worktree."""
    import subprocess

    svc = get_services()
    wt = svc.workspace / "baseline" / sha[:12]
    if not wt.exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        p = subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt.resolve()), sha],
                           capture_output=True, text=True)
        if p.returncode != 0:
            rec.record("info", "tests_before", {}, f"skipped: {p.stderr.strip()[:200]}", ok=False)
            return None
    return svc.run_tests(wt, venv, recorder=rec, label="tests_before")


class PRRequest(BaseModel):
    token: str | None = None
    open_anyway: bool = False


@app.post("/api/pr/{plan_id}")
def open_migration_pr(plan_id: str, req: PRRequest) -> dict[str, Any]:
    live_only()
    plan = _plan_or_404(plan_id)
    pdata = store.read_json(store.ART / plan_id / "parity.json")
    rwd = store.read_json(store.ART / plan_id / "rewrite.json")
    apd = store.read_json(store.ART / plan_id / "apply.json")
    if not (pdata and rwd and apd):
        raise HTTPException(409, "migrate and run parity first")
    if not pdata["ready_for_pr"] and not req.open_anyway:
        raise HTTPException(409, "parity or tests did not pass; a person can choose 'open anyway'")
    require_token(req.token, "approve_pr", plan_id)
    s = get_settings()
    report = ParityReport.model_validate(pdata)
    rw = RewriteResult(helper_path=rwd["helper_path"], helper_import=rwd["helper_import"],
                       files_changed=rwd["files_changed"], replaced=rwd["summary"]["replaced"],
                       needs_human=[NeedsHuman(**n) for n in rwd["needs_human"]],
                       groups=[tuple(g) for g in rwd["groups"]])
    fs_url = f"https://app.flagsmith.com/project/{s.flagsmith_project_id}/environment/" if s.flagsmith_project_id else "https://app.flagsmith.com"
    body = migration_pr_body(plan, apd, rw, report, fs_url, open_anyway=not pdata["ready_for_pr"])
    title = f"Move {len(plan.flags)} hand-rolled feature flags to Flagsmith"
    try:
        pr = get_services().open_pr(_repo_path(plan_id), s.hoist_demo_repo,
                                    s.github_token.get_secret_value(), "migrate", rw.groups, title, body,
                                    recorder=rec_for(plan_id))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"could not open the PR: {e}") from None
    data = {"url": pr.url, "number": pr.number, "branch": pr.branch, "base": pr.base,
            "open_anyway": not pdata["ready_for_pr"]}
    store.write_json(store.ART / plan_id / "pr.json", data)
    return data


# --------------------------------------------------------------------------- experiment


class ExperimentRequest(BaseModel):
    token: str | None = None
    plan_id: str
    flag: str
    hypothesis: str


@app.post("/api/experiment")
def create_experiment(req: ExperimentRequest) -> dict[str, Any]:
    live_only()
    plan = _plan_or_404(req.plan_id)
    if not any(c.flagsmith_name == req.flag and c.kind == FlagKind.RELEASE for c in plan.flags):
        raise HTTPException(400, "pick a migrated release toggle")
    require_token(req.token, "approve_experiment", f"{req.plan_id}:{req.flag}")
    rec = rec_for(req.plan_id)
    fs, close = _backend(rec)
    try:
        exp = setup_experiment(plan, req.flag, req.hypothesis, fs, get_settings().flagsmith_experiment_env)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"experiment setup failed: {e}") from None
    finally:
        close()
    return exp.model_dump()


class SimRequest(BaseModel):
    experiment_id: int
    scenario: str
    n: int = 4000
    seed: int | None = None  # recorded either way, so a run can be reproduced


@app.post("/api/simulate")
def start_simulation(req: SimRequest) -> dict[str, Any]:
    live_only()
    exp = _exp_or_404(req.experiment_id)
    if req.scenario not in SCENARIOS:
        raise HTTPException(400, f"scenario must be one of {sorted(SCENARIOS)}")
    if not 1 <= req.n <= SIM_MAX_N:
        raise HTTPException(400, f"n must be 1..{SIM_MAX_N}")
    run = f"{req.scenario[:1]}{uuid.uuid4().hex[:6]}"
    key = f"{exp.id}:{run}"
    _sim_progress[key] = {"done": 0, "n": req.n, "status": "running", "label": "SIMULATED"}
    rec = rec_for(exp.plan_id)
    client = get_services().sim_client(exp.env)

    def work() -> None:
        try:
            s = simulate(client, exp.flag, req.scenario, req.n, run, store.exp_dir(exp.id), seed=req.seed,
                         progress=lambda d, n: _sim_progress[key].update(done=d))
            store.write_json(store.exp_dir(exp.id) / f"sim-{run}.json", s.__dict__)
            rec.record("sdk", "simulate (SIMULATED traffic)", {"scenario": req.scenario, "n": req.n, "run": run},
                       {"exposed": s.exposed, "dropped": s.dropped, "conversions": s.conversions,
                        "errors": s.errors, "seconds": s.duration_s})
            _sim_progress[key].update(status="done", summary=s.__dict__)
        except Exception as e:  # noqa: BLE001
            _sim_progress[key].update(status="error", error=f"{type(e).__name__}: {e}")

    threading.Thread(target=work, daemon=True).start()
    return {"run": run, "progress_key": key, "label": "SIMULATED"}


@app.get("/api/simulate/{experiment_id}/{run}")
def simulation_progress(experiment_id: int, run: str) -> dict[str, Any]:
    p = _sim_progress.get(f"{experiment_id}:{run}")
    if p is None:
        raise HTTPException(404, "no such simulation")
    return p


class ReviewRequest(BaseModel):
    run: str | None = None  # simulator run to review; default = all runs of this experiment


@app.post("/api/review/{experiment_id}")
def review_experiment(experiment_id: int, req: ReviewRequest | None = None) -> dict[str, Any]:
    live_only()
    req = req or ReviewRequest()
    exp = _exp_or_404(experiment_id)
    d = store.exp_dir(exp.id)
    log_path = d / "sim_events.jsonl"
    if not log_path.exists():
        raise HTTPException(409, "no traffic yet")
    log = load_log(log_path, req.run)
    rec = rec_for(exp.plan_id)
    fs, close = _backend(rec)
    results = exposures = None
    try:
        env = fs.environments()[exp.env]
        last = store.read_json(d / "last_refresh.json") or {"at": 0}
        if time.time() - last["at"] >= REFRESH_MIN_SECONDS:
            try:
                fs.refresh_experiment_results(env, exp.id)
                store.write_json(d / "last_refresh.json", {"at": time.time()})
            except Exception as e:  # noqa: BLE001
                rec.record("info", "refresh skipped", {}, str(e)[:200], ok=False)
        results = fs.experiment_results(env, exp.id)
        exposures = fs.experiment_exposures(env, exp.id)
    finally:
        close()
    store.write_json(d / "flagsmith_results.json", results)
    store.write_json(d / "flagsmith_exposures.json", exposures)
    v = reviewer.review(log, exp.allocation, results, exposures)
    svc = get_services()
    llm = svc.llm(rec) if svc.llm else None
    if llm:
        try:
            v.explanation = llm.explain_verdict(reviewer.explanation_payload(v))
        except Exception as e:  # noqa: BLE001 - keep the template explanation
            rec.record("llm", "explain skipped", {}, f"{type(e).__name__}; using template", ok=False)
    name = f"verdict-{req.run}.json" if req.run else "verdict.json"
    store.write_json(d / name, {**v.model_dump(), "run": req.run})
    rec.record("info", "review", {"experiment": exp.id, "run": req.run},
               {"decision": v.decision, "winner": v.winner})
    return {**v.model_dump(), "run": req.run}


class ShipRequest(BaseModel):
    token: str | None = None
    run: str | None = None


@app.post("/api/ship/{experiment_id}")
def ship(experiment_id: int, req: ShipRequest) -> dict[str, Any]:
    live_only()
    exp = _exp_or_404(experiment_id)
    name = f"verdict-{req.run}.json" if req.run else "verdict.json"
    vd = store.read_json(store.exp_dir(exp.id) / name)
    if not vd or vd["decision"] != "ship":
        raise HTTPException(409, "the verdict is not 'ship'")
    require_token(req.token, "approve_ship", str(experiment_id))
    rec = rec_for(exp.plan_id)
    fs, close = _backend(rec)
    try:
        out = ship_winner(exp, Verdict.model_validate(vd), fs)
    finally:
        close()
    store.write_json(store.exp_dir(exp.id) / "ship.json", out)
    return out


@app.post("/api/cleanup/{experiment_id}")
def cleanup(experiment_id: int, body: TokenBody) -> dict[str, Any]:
    live_only()
    exp = _exp_or_404(experiment_id)
    if exp.status != "shipped" or not exp.shipped:
        raise HTTPException(409, "ship the winner first")
    require_token(body.token, "approve_cleanup", str(experiment_id))
    s = get_settings()
    repo = _repo_path(exp.plan_id)
    rec = rec_for(exp.plan_id)
    res = cleanup_repo(repo, exp.flag, exp.shipped)
    svc = get_services()
    tests = None
    if svc.run_tests:
        tests = svc.run_tests(repo, svc.workspace / "venvs" / s.hoist_demo_repo.replace("/", "_"),
                              recorder=rec, label="tests_after_cleanup")
    vd = store.read_json(store.exp_dir(exp.id) / "verdict.json") or {}
    body_md = cleanup_pr_body(exp.flag, exp.shipped, vd.get("explanation", ""), res.files_changed,
                              res.needs_human, tests)
    if not res.files_changed:
        raise HTTPException(409, "no code reads this flag; nothing to clean up")
    if tests is not None and not tests.ok:
        raise HTTPException(409, f"tests fail after cleanup ({tests.failed} failed); not opening a PR")
    try:
        pr = svc.open_pr(repo, s.hoist_demo_repo, s.github_token.get_secret_value(),
                         f"cleanup-{exp.flag.replace('_', '-')}",
                         [(f"Remove losing variant of {exp.flag}", res.files_changed)],
                         f"Remove losing variant of {exp.flag}", body_md, recorder=rec)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"could not open the cleanup PR: {e}") from None
    exp.status = "cleaned_up"
    save_record(exp)
    out = {"url": pr.url, "number": pr.number, "files": res.files_changed,
           "branches_removed": res.branches_removed, "literals": res.literals,
           "needs_human": res.needs_human}
    store.write_json(store.exp_dir(exp.id) / "cleanup.json", out)
    return out


# --------------------------------------------------------------------------- read-only


@app.get("/api/timeline/{run_id}")
def timeline(run_id: str) -> list[dict[str, Any]]:
    if not run_id.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(400, "bad run id")
    return [e.model_dump() for e in load_events(run_id)]


@app.get("/api/runs")
def runs() -> list[dict]:
    return store.list_runs()


@app.get("/api/run/{plan_id}")
def run_bundle(plan_id: str) -> dict[str, Any]:
    _plan_or_404(plan_id)
    return store.bundle(plan_id)


@app.get("/api/replay/{run_id}")
def replay(run_id: str) -> dict[str, Any]:
    _plan_or_404(run_id)
    return {**store.bundle(run_id), "replay": True}


@app.get("/api/health")
def health() -> dict[str, Any]:
    s = get_settings()
    return {"mode": s.hoist_mode, "llm_provider": s.hoist_llm_provider,
            "configured": {"flagsmith": bool(s.flagsmith_api_key.get_secret_value() and s.flagsmith_project_id),
                           "github": bool(s.github_token.get_secret_value() and s.hoist_demo_repo),
                           "llm": bool(s.anthropic_api_key.get_secret_value() or s.gemini_api_key.get_secret_value())},
            "demo_repo_local": s.hoist_demo_repo_local}


# --------------------------------------------------------------------------- UI


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    page = UI_DIR / "index.html"
    if not page.exists():
        return "<h1>Hoist</h1><p>UI not built yet.</p>"
    return page.read_text().replace("__HOIST_UI_KEY__", UI_KEY).replace(
        "__HOIST_MODE__", get_settings().hoist_mode
    )


if (UI_DIR / "static").is_dir():
    app.mount("/static", StaticFiles(directory=UI_DIR / "static"), name="static")
