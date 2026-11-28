"""Acceptance checks A0–A9 (spec section 12). Run before calling a milestone done.

    uv run python scripts/acceptance.py            # all
    uv run python scripts/acceptance.py A0 A1      # some

Each check reports PASS / FAIL / SKIP (with why). Results go to artifacts/acceptance.json.
Live checks need .env; artifact checks read the latest real run in artifacts/.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hoist import store
from hoist.settings import ENVIRONMENTS, get_settings


class Skip(Exception):
    pass


def latest_run(require: str | None = None) -> str:
    runs = store.list_runs()
    for r in runs:
        if require is None or (store.ART / r["id"] / require).exists():
            return r["id"]
    raise Skip(f"no run in artifacts/ with {require or 'a plan'}")


def a0() -> str:
    s = get_settings()
    if not (s.flagsmith_api_key.get_secret_value() and s.flagsmith_project_id):
        raise Skip("FLAGSMITH_API_KEY / FLAGSMITH_PROJECT_ID not set")
    from hoist.flagsmith.admin_api import AdminApi
    from hoist.flagsmith.cli import cli_from_settings
    from hoist.flagsmith.mcp_client import connect_from_settings
    from hoist.flagsmith.sdk_eval import SdkEvaluator

    projects = AdminApi(s.flagsmith_api_url, s.flagsmith_api_key.get_secret_value()).projects()
    assert any(str(p["id"]) == str(s.flagsmith_project_id) for p in projects), "project not listed"
    cli = cli_from_settings()
    cli.run("environment", "list")
    conn = connect_from_settings()
    try:
        tools = conn.tool_names()
        assert "create_feature" in tools, "MCP tool list incomplete"
    finally:
        conn.close()
    for env in ENVIRONMENTS:
        SdkEvaluator(s.env_key(env), env).fs.get_environment_flags()
    return f"{len(projects)} projects, CLI ok ({cli.version()}), {len(tools)} MCP tools, SDK ok in {len(ENVIRONMENTS)} envs"


def a1() -> str:
    from hoist.scan.candidates import scan_repo
    from tests.scan_compare import compare

    exp = ROOT / "tests/fixtures/demo_expected.json"
    repo = Path(get_settings().hoist_demo_repo_local)
    if not exp.exists() or not repo.is_dir():
        raise Skip("demo repo or tests/fixtures/demo_expected.json missing")
    out = scan_repo(repo)
    problems = compare(out, exp)
    secrets = [c.source_name for c in out.flags if re.search(r"KEY|SECRET|TOKEN|PASSWORD", c.source_name)]
    assert not problems, "; ".join(problems[:5])
    assert not secrets, f"secrets in candidates: {secrets}"
    return f"{len(out.flags)} flags match the hand-made list; 0 secrets"


def a2() -> str:
    run = latest_run("apply.json")
    a = store.read_json(store.ART / run / "apply.json")
    plan = store.read_json(store.ART / "plans" / f"{run}.json")
    assert a["features_created"] + a["features_existing"] == len(plan["flags"])
    log = (store.ART / "runs" / f"{run}.jsonl").read_text().splitlines()
    mcp = sum('"kind":"mcp"' in ln for ln in log)
    return f"{run}: {len(plan['flags'])} flags, {a['segments_created']} segments, {a['tags_created']} tags; {mcp} MCP calls (re-run idempotency: see tests/test_migrate.py)"


def a3() -> str:
    run = latest_run("parity.json")
    p = store.read_json(store.ART / run / "parity.json")
    assert p["all_match"], f"{p['matched']}/{p['total']} rows match"
    t = p.get("tests_after")
    if not t:
        raise Skip("parity ok but tests were not run")
    b = p.get("tests_before") or {}
    # no regressions: the repo's own pre-existing failures (measured before migrating) are allowed
    base_f, base_e = b.get("failed", 0) or 0, b.get("errors", 0) or 0
    assert (t["failed"] or 0) <= base_f and (t["errors"] or 0) <= base_e, \
        f"tests: {t['failed']} failed after vs {base_f} before"
    pre = f" ({base_f} failed before and after: pre-existing in the repo)" if base_f else ""
    return f"parity {p['matched']}/{p['total']}; tests {t['passed']} passed{pre}"


def a4() -> str:
    run = latest_run("pr.json")
    pr = store.read_json(store.ART / run / "pr.json")
    assert pr["url"].startswith("https://github.com/"), pr["url"]
    return f"{pr['url']} (branch {pr['branch']})"


def a5() -> str:
    note = ROOT / "docs/A5_FLAG_FLIP.md"
    if not note.exists():
        raise Skip("manual: flip a flag in Flagsmith, record it, and describe it in docs/A5_FLAG_FLIP.md")
    return "recorded (docs/A5_FLAG_FLIP.md)"


def _verdicts() -> list[tuple[dict, dict]]:
    out = []
    for e in store.experiments_for(latest_run()):
        sims = {s["run"]: s for s in e["simulations"]}
        for v in e["verdicts"]:
            out.append((v, sims.get(v.get("run"), {})))
    if not out:
        raise Skip("no reviewed experiment yet")
    return out


def a6() -> str:
    hits = [(v, s) for v, s in _verdicts() if s.get("scenario") == "healthy"]
    if not hits:
        raise Skip("no healthy run reviewed")
    v, s = hits[-1]
    assert v["decision"] == "ship", f"healthy run {s['run']} -> {v['decision']}"
    return f"healthy run {s['run']} (n={s['n']}) -> ship {v['winner']}"


def a7() -> str:
    hits = [(v, s) for v, s in _verdicts() if s.get("scenario") == "broken"]
    if not hits:
        raise Skip("no broken run reviewed")
    v, s = hits[-1]
    failed = {c["name"] for c in v["checks"] if not c["passed"]}
    assert v["decision"] == "dont_trust", v["decision"]
    assert {"traffic_split", "error_guardrail"} <= failed, failed
    return f"broken run {s['run']} -> dont_trust; failed: {sorted(failed)}"


def a8() -> str:
    for e in store.experiments_for(latest_run()):
        if e["ship"] and e["cleanup"]:
            w = e["ship"]["weights"]
            assert sorted(w.values()) == [0.0, 100.0], w
            return f"weights {w}; cleanup PR {e['cleanup']['url']}"
    raise Skip("no shipped + cleaned-up experiment yet")


def a9() -> str:
    run = latest_run("pr.json")
    env = {"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(Path.home()), "HOIST_MODE": "replay"}
    code = (
        "from fastapi.testclient import TestClient; from hoist import api; c = TestClient(api.app);"
        f"b = c.get('/api/replay/{run}').json(); assert b['replay'] and b['plan'] and b['pr'];"
        "assert c.post('/api/scan', json={'repo_path': '.'}).status_code == 409; print(len(b['timeline']))"
    )
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr[-400:]
    return f"replay of {run} serves {p.stdout.strip()} timeline events with no keys; writes refused"


CHECKS = {"A0": a0, "A1": a1, "A2": a2, "A3": a3, "A4": a4, "A5": a5, "A6": a6, "A7": a7, "A8": a8, "A9": a9}


def main(ids: list[str]) -> int:
    results = {}
    for cid in ids or list(CHECKS):
        t0 = time.perf_counter()
        try:
            status, detail = "PASS", CHECKS[cid]()
        except Skip as e:
            status, detail = "SKIP", str(e)
        except AssertionError as e:
            status, detail = "FAIL", str(e) or "assertion failed"
        except Exception as e:  # noqa: BLE001
            status, detail = "FAIL", f"{type(e).__name__}: {e}"
            if "-v" in sys.argv:
                traceback.print_exc()
        results[cid] = {"status": status, "detail": detail, "seconds": round(time.perf_counter() - t0, 1)}
        print(f"{cid}  {status:4}  {detail}")
    store.write_json(store.ART / "acceptance.json", results)
    return 1 if any(r["status"] == "FAIL" for r in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main([a for a in sys.argv[1:] if a.startswith("A")]))
