"""Offline checks of the Flagsmith layer against the real MCP server's tool schemas."""
import json
from pathlib import Path

import httpx
import pytest

from hoist.flagsmith.admin_api import AdminApi
from hoist.flagsmith.backend import Env, FlagsmithError, typed_value, user_list_rules
from hoist.flagsmith.cli import cli_base_url
from hoist.flagsmith.mcp_client import McpFlagsmith, _parse_result
from hoist.replay.recorder import Recorder

SCHEMAS = json.loads((Path(__file__).parents[1] / "docs" / "mcp_tools.json").read_text())


def _check_args(tool, args):
    assert tool in SCHEMAS, f"no MCP tool {tool}"
    schema = SCHEMAS[tool]["input_schema"]
    props = schema.get("properties", {})
    missing = [r for r in schema.get("required", []) if r not in args]
    assert not missing, f"{tool}: missing required {missing}"
    # `definition` is required but undeclared in the server's schema (see FLAGSMITH_NOTES)
    unknown = [k for k in args if k not in props and k not in schema.get("required", [])]
    assert not unknown, f"{tool}: unknown params {unknown}"
    for k, v in args.items():
        enum = props.get(k, {}).get("enum")
        if enum:
            assert v in enum, f"{tool}.{k}={v!r} not in {enum}"


class SchemaCheckingCaller:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def tool_names(self):
        return list(SCHEMAS)

    def call(self, tool, args):
        _check_args(tool, args)
        self.calls.append((tool, args))
        r = self.responses.get(tool)
        return r(args) if callable(r) else r


class FakeAdmin:
    def __init__(self):
        self.calls = []

    def list_tags(self, pid):
        return [{"id": 1, "label": "config"}]

    def create_tag(self, pid, label, colour):
        self.calls.append(("create_tag", label))
        return {"id": 9}

    def start_experiment(self, key, eid):
        self.calls.append(("start", eid))
        return {}

    def refresh_experiment_results(self, key, eid):
        self.calls.append(("refresh", eid))
        return {}


FEATURE = {"id": 7, "name": "new_search", "tags": [1]}
ENV = Env("production", 3, "envkey")


@pytest.fixture
def fs():
    responses = {
        "list_project_environments": [{"id": 3, "name": "Production", "api_key": "envkey"}],
        "list_project_features": lambda a: {"results": [{**FEATURE, "environment_feature_state": {"id": 55, "enabled": False}}], "next": None},
        "create_feature": {"id": 7, "name": "new_search"},
        "update_environment_feature_state": {"ok": True},
        "update_feature": {"ok": True},
        "list_project_segments": {"results": []},
        "create_project_segment": {"id": 12},
        "list_feature_segments": {"results": []},
        "create_segment_override": {"id": 1},
        "list_feature_multivariate_options": {"results": [{"id": 31}, {"id": 32}]},
        "create_feature_multivariate_option": {"id": 32},
        "list_metrics": {"results": []},
        "create_metric": {"id": 4, "uuid": "u"},
        "create_experiment": {"id": 70},
        "get_experiment": {"id": 70},
        "get_experiment_exposures": None,
        "get_experiment_results": None,
    }
    caller = SchemaCheckingCaller(responses)
    admin = FakeAdmin()
    return McpFlagsmith(caller, admin, 42, Recorder("t", runs_dir=None)), caller, admin


def test_every_backend_call_matches_server_schema(fs):
    b, caller, admin = fs
    assert b.environments()["production"].api_key == "envkey"
    assert b.find_feature("new_search")["id"] == 7
    b.create_feature("new_search", "desc", [1], initial_value=True)
    b.set_env_state(FEATURE, ENV, True, 50)
    b.tag_flag(FEATURE, [2])
    assert b.find_segment("beta_users") is None
    b.create_segment("beta_users", user_list_rules("user_id", ["1", "2"]))
    b.segment_overrides(FEATURE, ENV)
    b.add_segment_override(FEATURE, ENV, 12, True)
    b.add_variant(FEATURE, "treatment", "treatment")
    b.set_variant_weights(FEATURE, ENV, {31: 100, 32: 0})
    b.find_metric(ENV, "conversion")
    b.create_metric(ENV, "conversion", "conversion", "up")
    b.create_metric(ENV, "error", "error", "down")
    b.create_experiment(ENV, FEATURE, "exp", "hyp", [{"metric": "u", "expected_direction": "increase"}],
                        {"enabled": True, "rollout_percentage": 100,
                         "feature_state_value": {"type": "string", "value": "control"},
                         "multivariate_feature_state_values": [{"multivariate_feature_option": 32, "percentage_allocation": 50}]})
    b.experiment(ENV, 70); b.experiment_exposures(ENV, 70); b.experiment_results(ENV, 70)
    # gaps go to the Admin API, never through MCP
    b.create_tag("release-toggle", "#0aa"); b.start_experiment(ENV, 70); b.refresh_experiment_results(ENV, 70)
    assert [c[0] for c in admin.calls] == ["create_tag", "start", "refresh"]
    assert len(caller.calls) >= 18
    weights = [a for t, a in caller.calls if t == "update_environment_feature_state" and "multivariate_feature_state_values" in a][0]
    assert {v["multivariate_feature_option"] for v in weights["multivariate_feature_state_values"]} == {31, 32}


def test_variant_weights_must_list_every_variant(fs):
    b, _, _ = fs
    with pytest.raises(FlagsmithError):
        b.set_variant_weights(FEATURE, ENV, {32: 100})


def test_mcp_calls_are_recorded(fs):
    b, _, _ = fs
    b.find_feature("new_search")
    assert b.rec.events[-1].kind == "mcp" and b.rec.events[-1].action == "list_project_features"


def test_parse_result_error_and_json():
    class R:
        def __init__(self, text, err=False, sc=None):
            self.content = [type("T", (), {"text": text})()]
            self.is_error = err
            self.structured_content = sc
    with pytest.raises(FlagsmithError, match="401"):
        _parse_result(R("HTTP error 401", err=True))
    assert _parse_result(R('{"a": 1}')) == {"a": 1}
    assert _parse_result(R("x", sc={"result": [1]})) == [1]


def test_admin_api_logs_fallback_and_raises_on_error():
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path, req.headers["authorization"]))
        if req.url.path.endswith("/tags/") and req.method == "POST":
            return httpx.Response(201, json={"id": 5, "label": "x"})
        return httpx.Response(403, json={"detail": "nope"})

    rec = Recorder("t", runs_dir=None)
    api = AdminApi("https://api.flagsmith.com/api/v1/", "org.secretvalue1234", rec, httpx.MockTransport(handler))
    assert api.create_tag(42, "config", "#fff")["id"] == 5
    assert seen[0] == ("POST", "/api/v1/projects/42/tags/", "Api-Key org.secretvalue1234")
    assert rec.events[0].args["fallback"] is True
    assert "org.secretvalue1234" not in rec.events[0].model_dump_json()
    with pytest.raises(FlagsmithError, match="403"):
        api.start_experiment("envkey", 1)


def test_helpers():
    assert typed_value(True) == {"type": "bool", "boolean_value": True}
    assert typed_value(5) == {"type": "int", "integer_value": 5}
    assert typed_value("x") == {"type": "unicode", "string_value": "x"}
    assert cli_base_url("https://api.flagsmith.com/api/v1/") == "https://api.flagsmith.com"
    assert user_list_rules("user_id", ["1", "2"])[0]["rules"][0]["conditions"][0]["value"] == "1,2"


@pytest.mark.live
def test_real_mcp_server_rejects_bad_token():
    from hoist.flagsmith.mcp_client import McpConnection
    conn = McpConnection("uvx", ["--from", "git+https://github.com/Flagsmith/flagsmith.git@main#subdirectory=mcp", "flagsmith-mcp"], "dummy")
    try:
        assert "create_feature" in conn.tool_names()
        with pytest.raises(FlagsmithError, match="401"):
            conn.call("list_organizations", {})
    finally:
        conn.close()


def test_v2_versioned_environment_writes_published_versions(fs):
    """New Flagsmith environments use v2 feature versioning; v1 state updates answer 400 there."""
    b, caller, _ = fs
    caller.responses["list_project_environments"] = [
        {"id": 3, "name": "Production", "api_key": "envkey", "use_v2_feature_versioning": True}]
    caller.responses["create_environment_feature_version"] = {"uuid": "v"}
    b.set_env_state(FEATURE, ENV, True, 50)
    b.set_env_state(FEATURE, ENV, False)
    b.add_segment_override(FEATURE, ENV, 12, True)
    b.set_variant_weights(FEATURE, ENV, {31: 50, 32: 50})
    tools = [t for t, _ in caller.calls]
    assert "update_environment_feature_state" not in tools and "create_segment_override" not in tools
    item_schema = SCHEMAS["create_environment_feature_version"]["input_schema"]["properties"]
    versions = [a for t, a in caller.calls if t == "create_environment_feature_version"]
    assert len(versions) == 4 and all(v["publish_immediately"] for v in versions)
    for v in versions:
        for key in ("feature_states_to_update", "feature_states_to_create"):
            for st in v.get(key, []):
                props = item_schema[key]["items"]["properties"]
                assert set(st) <= set(props), set(st) - set(props)
                assert "feature_state_value" in st
    assert versions[0]["feature_states_to_update"][0]["feature_state_value"] == typed_value(50)
    assert versions[2]["feature_states_to_create"][0]["feature_segment"] == {"segment": 12}
    assert len(versions[3]["feature_states_to_update"][0]["multivariate_feature_state_values"]) == 2
