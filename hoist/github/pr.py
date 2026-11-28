"""Branch, commit and open pull requests on OUR FORK of the demo repo (spec 8.5).

Hoist never merges: this module has no merge call, and a test asserts that. Every PR needs an
approval token (checked by the API route), PRs are rate-limited to one per 10 minutes, and the
diff is scanned for anything secret-shaped before it is committed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from hoist.redact import redact_text
from hoist.replay.recorder import Recorder, null_recorder

GITHUB_API = "https://api.github.com/"
RATE_FILE = Path("artifacts/pr_log.json")
MIN_SECONDS_BETWEEN_PRS = 600
FOOTER = "Opened by Hoist; a person approved the plan and this PR. Hoist never merges."
_SECRET_IN_DIFF = re.compile(r"ser\.[A-Za-z0-9]{10,}|Api-Key\s+\S{8,}|sk-[A-Za-z0-9_\-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}")


class PRError(RuntimeError):
    pass


@dataclass
class PullRequest:
    number: int
    url: str
    branch: str
    base: str


# --------------------------------------------------------------------------- git


class Git:
    def __init__(self, repo: str | Path, recorder: Recorder | None = None) -> None:
        self.repo = Path(repo)
        self.rec = recorder or null_recorder()

    def __call__(self, *args: str, env: dict | None = None, record: bool = False) -> str:
        p = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True,
                           timeout=300, env=env)
        if record:
            self.rec.record("github", "git " + args[0], {"args": list(args[1:3])},
                            p.stdout.strip()[-300:] or p.stderr.strip()[-300:], ok=p.returncode == 0)
        if p.returncode != 0:
            raise PRError(f"git {' '.join(args[:2])} failed: {redact_text(p.stderr.strip())[:400]}")
        return p.stdout

    def head(self) -> str:
        return self("rev-parse", "HEAD").strip()

    def branch_exists(self, name: str) -> bool:
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--verify", "--quiet", name],
                              capture_output=True).returncode == 0

    def dirty_files(self) -> list[str]:
        out = self("status", "--porcelain")
        return [ln[3:] for ln in out.splitlines() if ln.strip()]


def check_diff_for_secrets(git: Git, paths: list[str]) -> None:
    diff = git("diff", "--cached", "--", *paths) if paths else git("diff", "--cached")
    hits = _SECRET_IN_DIFF.findall(diff)
    if hits:
        raise PRError(f"refusing to commit: {len(hits)} secret-shaped string(s) in the diff")


def commit_groups(git: Git, groups: list[tuple[str, list[str]]], trailer: str,
                  env: dict | None = None) -> list[str]:
    shas = []
    for msg, paths in groups:
        git("add", "--", *paths)
        check_diff_for_secrets(git, paths)
        if not git("diff", "--cached", "--name-only").strip():
            continue
        git("commit", "-m", f"{msg}\n\n{trailer}", record=True, env=env)
        shas.append(git.head())
    return shas


def push(git: Git, branch: str, token: str, repo_full_name: str) -> None:
    auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    url = f"https://github.com/{repo_full_name}.git"
    git("-c", f"http.extraheader=AUTHORIZATION: basic {auth}", "push", url, f"{branch}:{branch}",
        record=False)
    git.rec.record("github", "git push", {"repo": repo_full_name, "branch": branch}, "pushed")


# --------------------------------------------------------------------------- GitHub REST


class GitHub:
    def __init__(self, token: str, recorder: Recorder | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        if not token:
            raise PRError("GITHUB_TOKEN is not set")
        self.token = token
        self.rec = recorder or null_recorder()
        self.http = httpx.Client(base_url=GITHUB_API, timeout=30.0, transport=transport, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def _req(self, action: str, method: str, path: str, json_body: Any = None) -> Any:
        r = self.http.request(method, path, json=json_body)
        body = r.json() if r.content else None
        self.rec.record("github", action, {"method": method, "path": path},
                        {"status": r.status_code, "url": (body or {}).get("html_url") if isinstance(body, dict) else None},
                        ok=r.is_success)
        if not r.is_success:
            msg = body.get("message") if isinstance(body, dict) else r.text[:200]
            raise PRError(f"GitHub {method} {path} -> {r.status_code}: {msg}")
        return body

    def commit_identity(self) -> dict[str, str]:
        """Commit as the token's GitHub account with its private noreply address, never the
        machine's local git identity (which can leak a username and hostname)."""
        u = self._req("get_user", "GET", "user")
        name, email = u["login"], f"{u['id']}+{u['login']}@users.noreply.github.com"
        return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}

    def default_branch(self, repo: str) -> str:
        return self._req("get_repo", "GET", f"repos/{repo}")["default_branch"]

    def open_pr(self, repo: str, head: str, base: str, title: str, body: str) -> PullRequest:
        b = self._req("open_pr", "POST", f"repos/{repo}/pulls",
                      {"title": title, "head": head, "base": base, "body": body,
                       "maintainer_can_modify": True})
        return PullRequest(b["number"], b["html_url"], head, base)

    # Deliberately no merge method. Hoist never merges (hard rule 2).


# --------------------------------------------------------------------------- rate limit


def check_rate_limit(now: float | None = None, path: Path = RATE_FILE) -> None:
    now = now or time.time()
    if path.exists():
        last = json.loads(path.read_text()).get("last_pr_at", 0)
        wait = MIN_SECONDS_BETWEEN_PRS - (now - last)
        if wait > 0:
            raise PRError(f"one PR per 10 minutes; try again in {int(wait)}s")


def note_pr(url: str, now: float | None = None, path: Path = RATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text()) if path.exists() else {"prs": []}
    data["last_pr_at"] = now or time.time()
    data.setdefault("prs", []).append({"url": url, "at": data["last_pr_at"]})
    path.write_text(json.dumps(data, indent=2))


# --------------------------------------------------------------------------- flow


def branch_name(prefix: str, git: Git, today: date | None = None) -> str:
    base = f"hoist/{prefix}-{(today or date.today()).isoformat()}"
    name, n = base, 2
    while git.branch_exists(name):
        name, n = f"{base}-{n}", n + 1
    return name


def open_pull_request(repo_dir: str | Path, repo_full_name: str, token: str, prefix: str,
                      groups: list[tuple[str, list[str]]], title: str, body: str,
                      recorder: Recorder | None = None, gh: GitHub | None = None) -> PullRequest:
    check_rate_limit()
    git = Git(repo_dir, recorder)
    gh = gh or GitHub(token, recorder)
    base = gh.default_branch(repo_full_name)
    branch = branch_name(prefix, git)
    git("checkout", "-b", branch, record=True)
    env = {**os.environ, **gh.commit_identity()}
    shas = commit_groups(git, groups, trailer="Generated by Hoist after human approval.", env=env)
    if not shas:
        raise PRError("nothing to commit")
    push(git, branch, token, repo_full_name)
    pr = gh.open_pr(repo_full_name, branch, base, title, body)
    note_pr(pr.url)
    return pr
