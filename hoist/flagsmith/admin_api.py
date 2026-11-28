"""Admin API client — reads, smoke tests, and ONLY the writes the MCP server cannot do.

Every write here is listed in docs/MCP_FALLBACKS.md and logged with kind "admin_api" and
`fallback=True` in the run log.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from hoist.flagsmith.backend import FlagsmithError
from hoist.replay.recorder import Recorder, null_recorder

FALLBACK_WRITES = {"create_tag", "start_experiment", "refresh_experiment_results", "create_metric"}


class AdminApi:
    def __init__(self, api_url: str, api_key: str, recorder: Recorder | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        if not api_key:
            raise FlagsmithError("FLAGSMITH_API_KEY is not set")
        self.base = api_url.rstrip("/") + "/"
        self.rec = recorder or null_recorder()
        self.http = httpx.Client(
            base_url=self.base, timeout=30.0, transport=transport,
            headers={"Authorization": f"Api-Key {api_key}", "Accept": "application/json"},
        )

    def _req(self, action: str, method: str, path: str, json: Any = None,
             params: dict | None = None) -> Any:
        t0 = time.perf_counter()
        args = {"method": method, "path": path, "body": json, "params": params,
                "fallback": action in FALLBACK_WRITES}
        try:
            r = self.http.request(method, path.lstrip("/"), json=json, params=params)
        except httpx.HTTPError as e:
            self.rec.record("admin_api", action, args, f"{type(e).__name__}", ok=False,
                            duration_ms=(time.perf_counter() - t0) * 1000)
            raise FlagsmithError(f"Admin API {method} {path}: {type(e).__name__}") from e
        body: Any = None
        if r.content:
            try:
                body = r.json()
            except ValueError:
                body = r.text[:500]
        ok = r.is_success
        self.rec.record("admin_api", action, args, {"status": r.status_code, "body": body}, ok=ok,
                        duration_ms=(time.perf_counter() - t0) * 1000)
        if not ok:
            raise FlagsmithError(f"Admin API {method} {path} -> {r.status_code}: {str(body)[:300]}")
        return body

    @staticmethod
    def _results(body: Any) -> list:
        return body["results"] if isinstance(body, dict) and "results" in body else (body or [])

    # ---- reads / smoke
    def organisations(self) -> list[dict]:
        return self._results(self._req("list_organisations", "GET", "organisations/"))

    def projects(self) -> list[dict]:
        return self._results(self._req("list_projects", "GET", "projects/"))

    def warehouse_connections(self, env_key: str) -> Any:
        return self._req("warehouse_connections", "GET", f"environments/{env_key}/warehouse-connections/")

    # ---- fallbacks (no MCP tool exists)
    def list_tags(self, project_id: int) -> list[dict]:
        return self._results(self._req("list_tags", "GET", f"projects/{project_id}/tags/"))

    def create_tag(self, project_id: int, label: str, colour: str) -> dict:
        return self._req("create_tag", "POST", f"projects/{project_id}/tags/",
                         json={"label": label, "color": colour, "project": project_id})

    def start_experiment(self, env_key: str, experiment_id: int) -> Any:
        return self._req("start_experiment", "POST",
                         f"environments/{env_key}/experiments/{experiment_id}/start/")

    def refresh_experiment_results(self, env_key: str, experiment_id: int) -> Any:
        return self._req("refresh_experiment_results", "POST",
                         f"environments/{env_key}/experiments/{experiment_id}/results/refresh/")

    def create_metric(self, env_key: str, body: dict) -> dict:
        # MCP create_metric drops `definition` (not in its tool schema) but the API requires it
        return self._req("create_metric", "POST", f"environments/{env_key}/experiment-metrics/",
                         json=body)
