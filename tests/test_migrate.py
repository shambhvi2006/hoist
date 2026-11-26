"""Find -> migrate -> prove, offline, against the in-memory Flagsmith fake."""
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from hoist.flagsmith.backend import InMemoryFlagsmith
from hoist.llm import LLM, FakeProvider
from hoist.migrate.apply import apply_plan
from hoist.migrate.parity import (
    InMemoryEvaluator,
    ParityReport,
    check_parity,
    parity_markdown,
    parse_pytest,
    write_report,
)
from hoist.migrate.plan import build_plan
from hoist.migrate.rewrite import apply_exact_edits, rewrite_repo
from hoist.scan.candidates import scan_repo

APP = Path(__file__).parent / "fixtures" / "sample_app"


@pytest.fixture
def plan():
    return build_plan(APP, scan_repo(APP))


def test_apply_creates_everything_and_is_idempotent(plan):
    fs = InMemoryFlagsmith()
    r1 = apply_plan(plan, fs, today=date(2026, 11, 27))
    assert len(r1.features_created) == len(plan.flags) == 9
    assert r1.segments_created == ["beta_user_ids_users", "app_l36_email_allowlist_users"] or \
        sorted(r1.segments_created) == sorted(["beta_user_ids_users", "app_l36_email_allowlist_users"])
    assert "remove-after-2026-12-27" in fs.tag_ids and "migrated-by-hoist" in fs.tag_ids
    creates = [w for w in fs.writes if w[0].startswith("create")]
    r2 = apply_plan(plan, fs, today=date(2026, 11, 27))
    assert r2.features_created == [] and r2.segments_created == [] and r2.tags_created == []
    assert r2.overrides_created == 0
    assert [w for w in fs.writes if w[0].startswith("create")] == creates  # no duplicates
    f = fs.find_feature("new_search")
    assert f["description"] == "Migrated from ENABLE_NEW_SEARCH by Hoist; was read in 3 places."


def test_parity_all_match_after_apply(plan):
    fs = InMemoryFlagsmith()
    apply_plan(plan, fs)
    rows = check_parity(plan, {e: InMemoryEvaluator(fs, e) for e in fs.env_names})
    bad = [r for r in rows if not r.match]
    assert not bad, bad
    # 7 plain flags x 3 envs + user lists: (3 + 2 listed + 2x20 non-listed) x 3 envs
    assert len(rows) == 7 * 3 + (3 + 20 + 2 + 20) * 3
    md = parity_markdown(ParityReport(plan_id=plan.id, rows=rows))
    assert f"{len(rows)}/{len(rows)} rows match" in md


def test_parity_catches_a_wrong_value(plan):
    fs = InMemoryFlagsmith()
    apply_plan(plan, fs)
    f = fs.find_feature("max_upload_mb")
    fs.states[(f["id"], "production")]["value"] = 51
    rows = check_parity(plan, {e: InMemoryEvaluator(fs, e) for e in fs.env_names})
    bad = [r for r in rows if not r.match]
    assert [(r.flag, r.env, r.old, r.new) for r in bad] == [("max_upload_mb", "production", 100, 51)]


def test_rewrite_keeps_behaviour_without_flagsmith(plan, tmp_path):
    repo = tmp_path / "app"
    shutil.copytree(APP, repo)
    (repo / "requirements.txt").write_text("flask\n")
    res = rewrite_repo(repo, plan)
    assert res.replaced == 10 and res.needs_human == []
    assert "flagsmith>=6.3.0" in (repo / "requirements.txt").read_text()
    assert (repo / ".github/workflows/flagsmith-code-references.yml").exists()
    assert [g[0] for g in res.groups][0] == "Add hoist_flags helper backed by Flagsmith"
    views = (repo / "shop/views.py").read_text()
    assert "hoist_flags.is_enabled('new_search')" in views  # quote flipped inside f-string
    # the helper reproduces the old values exactly, per environment, with no Flagsmith key
    code = (
        "import os, sys; sys.path.insert(0, '.');"
        "from shop import hoist_flags as h;"
        "a = (h.is_enabled('new_search'), h.value('max_upload_mb'), h.is_enabled('beta_user_ids', user=77),"
        " h.is_enabled('beta_user_ids', user=5), h.is_enabled('beta_user_ids'), h.value('recs_algo'));"
        "os.environ.update(ENABLE_NEW_SEARCH='1', MAX_UPLOAD_MB='100', HOIST_ENVIRONMENT='production');"
        "b = (h.is_enabled('new_search'), h.value('max_upload_mb'), h.is_enabled('show_promo_banner'));"
        "print(a, b)"
    )
    env = {"PATH": "/usr/bin:/bin"}
    out = subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "(False, 50, True, False, False, 'v1') (True, 100, False)"


def test_assignment_targets_are_left_for_a_human(plan, tmp_path):
    repo = tmp_path / "app"
    shutil.copytree(APP, repo)
    p = repo / "shop/app.py"
    p.write_text(p.read_text() + '\n\ndef reset():\n    app.config["FEATURE_NEW_CHECKOUT"] = False\n')
    plan2 = build_plan(repo, scan_repo(repo))
    res = rewrite_repo(repo, plan2, add_workflow=False)
    assert [(n.flag, n.why) for n in res.needs_human if n.flag != "-"] == [("new_checkout", "assigned to, not read")]
    assert 'app.config["FEATURE_NEW_CHECKOUT"] = False' in p.read_text()


def test_llm_fallback_edits_must_match_exactly_once(plan, tmp_path):
    repo = tmp_path / "app"
    shutil.copytree(APP, repo)
    p = repo / "shop/app.py"
    p.write_text(p.read_text() + '\n\ndef reset():\n    app.config["FEATURE_NEW_CHECKOUT"] = False\n')
    plan2 = build_plan(repo, scan_repo(repo))
    fake = FakeProvider({"edits": {"edits": [{"find": "return", "replace": "yield", "why": "bad"}], "imports": []}})
    res = rewrite_repo(repo, plan2, llm=LLM(fake), add_workflow=False)
    assert res.by_llm == 0  # ambiguous find text rejected
    assert any(n.flag == "new_checkout" for n in res.needs_human)


def test_apply_exact_edits():
    src, applied, rejected = apply_exact_edits("a = 1\nb = 1\n", [
        {"find": "a = 1", "replace": "a = 2"}, {"find": "= 1", "replace": "= 3"}, {"find": "zzz", "replace": ""}])
    assert src == "a = 2\nb = 1\n" and len(applied) == 1 and len(rejected) == 2


def test_parse_pytest_and_report(tmp_path, plan):
    assert parse_pytest("....\n12 passed, 1 skipped in 0.3s") == {"passed": 12, "failed": 0, "errors": 0, "skipped": 1}
    assert parse_pytest("== 2 failed, 10 passed, 1 error in 1s ==")["errors"] == 1
    p = write_report(ParityReport(plan_id=plan.id, rows=[]), tmp_path)
    assert p.exists() and (p.parent / "parity.md").exists()
