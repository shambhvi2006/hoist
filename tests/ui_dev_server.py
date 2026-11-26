"""UI development ONLY: runs Hoist against the in-memory Flagsmith fake and the test fixture app,
in a throwaway temp directory. Never record a demo from this (rule 4); it does not touch artifacts/.

    uv run python tests/ui_dev_server.py   # http://127.0.0.1:8765
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="hoist-ui-dev-"))
shutil.copytree(ROOT / "tests/fixtures/sample_app", tmp / "workspace/demo")
subprocess.run(["git", "-C", str(tmp / "workspace/demo"), "init", "-q", "-b", "main"], check=True)
subprocess.run(["git", "-C", str(tmp / "workspace/demo"), "-c", "user.email=d@example.invalid", "-c", "user.name=dev",
                "commit", "-qam", "init", "--allow-empty"], check=False)
os.chdir(tmp)
os.environ.update(HOIST_MODE=os.environ.get("HOIST_MODE", "live"), HOIST_DEMO_REPO="fixture/sample-app",
                  HOIST_DEMO_REPO_LOCAL=str(tmp / "workspace/demo"))

from hoist.flagsmith.backend import InMemoryFlagsmith
from hoist.github.pr import PullRequest
from hoist.migrate.parity import InMemoryEvaluator
from hoist.services import Services, set_services

fs = InMemoryFlagsmith()


class HashClient:
    def variant(self, flag, ident, traits):
        return "treatment" if int(hashlib.md5(ident.encode()).hexdigest(), 16) % 2 else "control"

    def expose(self, flag, ident, traits):
        return self.variant(flag, ident, traits)

    def track(self, e, i): pass

    def flush(self): pass


n = {"pr": 0}


def open_pr(repo_dir, full, token, prefix, groups, title, body, recorder=None):
    n["pr"] += 1
    (tmp / f"pr-{n['pr']}.md").write_text(body)
    return PullRequest(n["pr"], f"file://{tmp}/pr-{n['pr']}.md", f"hoist/{prefix}", "main")


set_services(Services(backend=lambda rec: (fs, lambda: None),
                      evaluators=lambda rec: {e: InMemoryEvaluator(fs, e) for e in fs.env_names},
                      sim_client=lambda env: HashClient(), llm=None, open_pr=open_pr, run_tests=None,
                      workspace=tmp / "workspace"))

import uvicorn

from hoist.api import app

print(f"UI dev server (FAKE Flagsmith) in {tmp}", flush=True)
uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8765")), log_level="warning")
