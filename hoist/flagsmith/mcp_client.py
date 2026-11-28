"""Flagsmith via its MCP server (stdio) — every Flagsmith write goes through here (rule 6).

`McpConnection` spawns the server once per run on a background event loop so the rest of Hoist
can call it synchronously. `McpFlagsmith` implements FlagsmithBackend on top of it; the three
operations the server lacks (tags, experiment start, results refresh) go to AdminApi and are
listed in docs/MCP_FALLBACKS.md.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Protocol

from hoist.flagsmith.admin_api import AdminApi
from hoist.flagsmith.backend import Env, FlagsmithError, typed_value
from hoist.replay.recorder import Recorder, null_recorder

TOOLS_FILE = Path("docs/mcp_tools.json")


class ToolCaller(Protocol):
    def call(self, tool: str, args: dict) -> Any: ...
    def tool_names(self) -> list[str]: ...


def _parse_result(res: Any) -> Any:
    text = "".join(getattr(c, "text", "") for c in (res.content or []))
    if res.is_error:
        raise FlagsmithError(text[:500] or "MCP tool error")
    structured = getattr(res, "structured_content", None)
    if structured is not None:
        # FastMCP wraps non-object results as {"result": ...}
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


class McpConnection:
    """One MCP server process for the lifetime of a run."""

    def __init__(self, command: str, args: list[str], token: str, api_url: str | None = None,
                 timeout: float = 120.0) -> None:
        if not token:
            raise FlagsmithError("FLAGSMITH_API_KEY is not set (MCP server needs FLAGSMITH_API_TOKEN)")
        self.command, self.args, self.timeout = command, args, timeout
        # LOG_LEVEL=ERROR: the server logs to stdout, which would corrupt the stdio JSON-RPC stream
        env = {**os.environ, "TRANSPORT": "stdio", "FLAGSMITH_API_TOKEN": token, "LOG_LEVEL": "ERROR"}
        if api_url and "api.flagsmith.com" not in api_url:
            env["FLAGSMITH_API_URL"] = api_url  # self-hosted (VERIFY variable name on first use)
        self._env = env
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._session = None
        self._ready: Future = Future()
        self._closing: asyncio.Event | None = None
        self._tools: list[str] = []
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._run(), self._loop)
        self._ready.result(timeout=300)  # first start downloads the server via uvx

    async def _run(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=self.command, args=self.args, env=self._env)
        self._closing = asyncio.Event()
        try:
            async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
                await session.initialize()
                self._tools = [t.name for t in (await session.list_tools()).tools]
                self._session = session
                self._ready.set_result(True)
                await self._closing.wait()
        except Exception as e:  # noqa: BLE001
            if not self._ready.done():
                self._ready.set_exception(FlagsmithError(f"MCP server failed to start: {e}"))

    def tool_names(self) -> list[str]:
        return list(self._tools)

    def call(self, tool: str, args: dict) -> Any:
        if tool not in self._tools:
            raise FlagsmithError(f"MCP server has no tool {tool!r}")
        fut = asyncio.run_coroutine_threadsafe(self._session.call_tool(tool, args), self._loop)
        return _parse_result(fut.result(timeout=self.timeout))

    def close(self) -> None:
        if self._closing is not None:
            self._loop.call_soon_threadsafe(self._closing.set)
        time.sleep(0.2)
        self._loop.call_soon_threadsafe(self._loop.stop)


def connect_from_settings() -> McpConnection:
    from hoist.settings import get_settings

    s = get_settings()
    return McpConnection(s.flagsmith_mcp_cmd, shlex.split(s.flagsmith_mcp_args),
                         s.flagsmith_api_key.get_secret_value(), s.flagsmith_api_url)


def _results(body: Any) -> list:
    if isinstance(body, dict) and "results" in body:
        return body["results"]
    return body or []


class McpFlagsmith:
    def __init__(self, conn: ToolCaller, admin: AdminApi, project_id: int,
                 recorder: Recorder | None = None) -> None:
        self.conn, self.admin, self.project_id = conn, admin, int(project_id)
        self.rec = recorder or null_recorder()
        self._envs: dict[str, Env] | None = None
        self._v2: set[int] = set()

    def _call(self, tool: str, args: dict) -> Any:
        with self.rec.step("mcp", tool, args) as out:
            out["result"] = self.conn.call(tool, args)
        return out["result"]

    def _all(self, tool: str, args: dict, limit: int = 20) -> list:
        items: list = []
        for page in range(1, limit + 1):
            body = self._call(tool, {**args, "page": page})
            items += _results(body)
            if not (isinstance(body, dict) and body.get("next")):
                break
        return items

    # ---- environments
    def environments(self) -> dict[str, Env]:
        if self._envs is None:
            envs = _results(self._call("list_project_environments", {"id": self.project_id}))
            self._envs = {e["name"].strip().lower(): Env(e["name"].strip().lower(), e["id"], e["api_key"])
                          for e in envs}
            # New Flagsmith environments use v2 feature versioning: every change is a published version,
            # and the v1 feature-state tools answer 400 there.
            self._v2 = {e["id"] for e in envs if e.get("use_v2_feature_versioning")}
        return self._envs

    def _is_v2(self, env: Env) -> bool:
        self.environments()
        return env.id in self._v2

    def _publish_version(self, feature, env, *, update: list | None = None, create: list | None = None):
        args: dict[str, Any] = {"environment_pk": env.id, "feature_pk": feature["id"], "publish_immediately": True}
        if update:
            args["feature_states_to_update"] = update
        if create:
            args["feature_states_to_create"] = create
        return self._call("create_environment_feature_version", args)

    # ---- features
    def find_feature(self, name: str) -> dict | None:
        found = self._all("list_project_features", {"project_pk": self.project_id, "search": name})
        return next((f for f in found if f.get("name") == name), None)

    def create_feature(self, name, description, tag_ids, initial_value=None):
        args = {"project_pk": self.project_id, "name": name, "type": "STANDARD",
                "default_enabled": False, "description": description, "tags": list(tag_ids)}
        if initial_value is not None:
            args["initial_value"] = str(initial_value).lower() if isinstance(initial_value, bool) \
                else str(initial_value)
        return self._call("create_feature", args)

    def feature_state(self, feature, env):
        found = self._all("list_project_features",
                          {"project_pk": self.project_id, "environment": env.id, "search": feature["name"]})
        f = next((x for x in found if x.get("name") == feature["name"]), None)
        st = (f or {}).get("environment_feature_state")
        if not st:
            raise FlagsmithError(f"no environment state for {feature['name']} in {env.name}")
        return st

    def set_env_state(self, feature, env, enabled, value=None):
        st = self.feature_state(feature, env)
        if self._is_v2(env):
            current = value if value is not None else st.get("feature_state_value")
            return self._publish_version(feature, env, update=[{
                "feature_segment": None, "enabled": enabled, "feature_state_value": typed_value(current),
            }])
        args: dict[str, Any] = {"environment_api_key": env.api_key, "id__path": st["id"],
                                "feature": feature["id"], "enabled": enabled}
        if value is not None:
            args["feature_state_value"] = value
        return self._call("update_environment_feature_state", args)

    # ---- tags (Admin API fallback: no MCP tool)
    def tags(self):
        return {t["label"]: t["id"] for t in self.admin.list_tags(self.project_id)}

    def create_tag(self, label, colour):
        return self.admin.create_tag(self.project_id, label, colour)["id"]

    def tag_flag(self, feature, tag_ids):
        merged = sorted(set(feature.get("tags") or []) | set(tag_ids))
        return self._call("update_feature", {"id__path": feature["id"], "project_pk": self.project_id,
                                             "name": feature["name"], "tags": merged})

    # ---- segments
    def find_segment(self, name):
        found = self._all("list_project_segments", {"project_pk": self.project_id, "q": name})
        return next((s for s in found if s.get("name") == name), None)

    def create_segment(self, name, rules, description=""):
        return self._call("create_project_segment", {"project_pk": self.project_id, "name": name,
                                                     "description": description, "rules": rules})

    def segment_overrides(self, feature, env):
        return self._all("list_feature_segments", {"environment": env.id, "feature": feature["id"]})

    def add_segment_override(self, feature, env, segment_id, enabled, value=None):
        if self._is_v2(env):
            return self._publish_version(feature, env, create=[{
                "feature_segment": {"segment": segment_id}, "enabled": enabled,
                "feature_state_value": typed_value(value),
            }])
        return self._call("create_segment_override", {
            "environment_api_key": env.api_key, "feature_pk": feature["id"], "feature": feature["id"],
            "enabled": enabled, "feature_state_value": typed_value(value),
            "feature_segment": {"segment": segment_id, "priority": 0},
        })

    # ---- multivariate
    def variants(self, feature):
        return self._all("list_feature_multivariate_options",
                         {"feature_pk": feature["id"], "project_pk": self.project_id})

    def add_variant(self, feature, value, key):
        return self._call("create_feature_multivariate_option", {
            "feature_pk": feature["id"], "project_pk": str(self.project_id), "feature": feature["id"],
            "type": "unicode", "string_value": value, "default_percentage_allocation": 0, "key": key,
        })

    def set_variant_weights(self, feature, env, weights):
        st = self.feature_state(feature, env)
        all_ids = {o["id"] for o in self.variants(feature)}
        if set(weights) != all_ids:
            raise FlagsmithError("weights must include every variant (even at 0)")
        mv = [{"multivariate_feature_option": oid, "percentage_allocation": w} for oid, w in sorted(weights.items())]
        if self._is_v2(env):
            return self._publish_version(feature, env, update=[{
                "feature_segment": None, "enabled": st.get("enabled", True),
                "feature_state_value": typed_value(st.get("feature_state_value")),
                "multivariate_feature_state_values": mv,
            }])
        return self._call("update_environment_feature_state", {
            "environment_api_key": env.api_key, "id__path": st["id"], "feature": feature["id"],
            "enabled": st.get("enabled", True),
            "multivariate_feature_state_values": [
                {"multivariate_feature_option": oid, "percentage_allocation": w}
                for oid, w in sorted(weights.items())
            ],
        })

    # ---- experiments
    def find_metric(self, env, name):
        found = self._all("list_metrics", {"environment_api_key": env.api_key, "q": name})
        return next((m for m in found if m.get("name") == name), None)

    def create_metric(self, env, name, event, direction, description=""):
        body = {"name": name, "description": description, "aggregation": "occurrence",
                "direction": direction, "definition": {"version": 1, "event": event}}
        try:
            return self._call("create_metric", {"environment_api_key": env.api_key, **body})
        except FlagsmithError as e:
            if "definition" not in str(e):
                raise
            # the MCP tool schema has no `definition` property, so it never reaches the API
            return self.admin.create_metric(env.api_key, body)

    def create_experiment(self, env, feature, name, hypothesis, metrics, rollout):
        return self._call("create_experiment", {
            "environment_api_key": env.api_key, "feature": feature["id"], "name": name,
            "hypothesis": hypothesis, "metrics": metrics, "experiment_rollout": rollout,
        })

    def start_experiment(self, env, experiment_id):
        return self.admin.start_experiment(env.api_key, experiment_id)

    def experiment(self, env, experiment_id):
        return self._call("get_experiment", {"environment_api_key": env.api_key,
                                             "experiment_id": experiment_id})

    def experiment_exposures(self, env, experiment_id):
        return self._call("get_experiment_exposures", {"environment_api_key": env.api_key,
                                                       "experiment_id": experiment_id})

    def experiment_results(self, env, experiment_id):
        return self._call("get_experiment_results", {"environment_api_key": env.api_key,
                                                     "experiment_id": experiment_id})

    def refresh_experiment_results(self, env, experiment_id):
        return self.admin.refresh_experiment_results(env.api_key, experiment_id)


def make_backend(recorder: Recorder | None = None) -> tuple[McpFlagsmith, McpConnection]:
    from hoist.settings import get_settings

    s = get_settings()
    if not s.flagsmith_project_id:
        raise FlagsmithError("FLAGSMITH_PROJECT_ID is not set")
    conn = connect_from_settings()
    admin = AdminApi(s.flagsmith_api_url, s.flagsmith_api_key.get_secret_value(), recorder)
    return McpFlagsmith(conn, admin, int(s.flagsmith_project_id), recorder), conn
