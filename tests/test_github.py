import inspect
import json
import subprocess

import httpx
import pytest

from hoist.github import pr as prmod
from hoist.github.pr import (
    Git,
    GitHub,
    PRError,
    branch_name,
    check_rate_limit,
    commit_groups,
    note_pr,
)


def _repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    for cmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "T"]):
        subprocess.run(["git", "-C", str(r), *cmd], check=True)
    (r / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(r), "add", "."], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-qm", "init"], check=True)
    return r


def test_hoist_never_merges():
    src = inspect.getsource(prmod)
    assert "/merge" not in src and "def merge" not in src


def test_commit_groups_one_commit_per_stage(tmp_path):
    r = _repo(tmp_path)
    (r / "hoist_flags.py").write_text("A = 1\n")
    (r / "a.py").write_text("x = 2\n")
    shas = commit_groups(Git(r), [("helper", ["hoist_flags.py"]), ("rewrite", ["a.py"])], "trailer")
    assert len(shas) == 2
    log = subprocess.run(["git", "-C", str(r), "log", "--format=%s", "-3"], capture_output=True, text=True).stdout
    assert log.splitlines()[:2] == ["rewrite", "helper"]


def test_refuses_to_commit_secrets(tmp_path):
    r = _repo(tmp_path)
    (r / "a.py").write_text('KEY = "ser.abcdefghijklmnopqrst"\n')
    with pytest.raises(PRError, match="secret"):
        commit_groups(Git(r), [("x", ["a.py"])], "t")


def test_branch_names_do_not_collide(tmp_path):
    r = _repo(tmp_path)
    g = Git(r)
    b1 = branch_name("migrate", g)
    g("branch", b1)
    assert branch_name("migrate", g) == b1 + "-2"


def test_rate_limit(tmp_path):
    f = tmp_path / "log.json"
    note_pr("u", now=1000.0, path=f)
    with pytest.raises(PRError, match="10 minutes"):
        check_rate_limit(now=1300.0, path=f)
    check_rate_limit(now=1601.0, path=f)


def test_github_open_pr_and_errors():
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path, json.loads(req.content or b"null")))
        if req.url.path == "/repos/me/app":
            return httpx.Response(200, json={"default_branch": "main"})
        if req.url.path == "/repos/me/app/pulls":
            return httpx.Response(201, json={"number": 3, "html_url": "https://github.com/me/app/pull/3"})
        return httpx.Response(404, json={"message": "Not Found"})

    gh = GitHub("ghp_" + "x" * 30, transport=httpx.MockTransport(handler))
    assert gh.default_branch("me/app") == "main"
    p = gh.open_pr("me/app", "hoist/migrate-x", "main", "t", "b")
    assert p.number == 3 and calls[-1][2]["base"] == "main"
    with pytest.raises(PRError, match="404"):
        gh.default_branch("me/missing")
