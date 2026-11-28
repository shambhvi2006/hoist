# Flagsmith notes (verified against the real service)

Every item marked VERIFY in the spec is checked here, with the date and exact output.
Status: ☐ not checked · ✅ matches spec · ⚠️ differs (see note) · 🔑 needs real keys

## Account 🔑
- ☐ Organisation id
- ☐ Project `hoist-demo` id
- ☐ Environments (development / staging / production) + server keys created

## MCP server — verified 2026-11-26 (no key needed to list tools)
- ✅ Launch over stdio works exactly as in the spec:
  `TRANSPORT=stdio FLAGSMITH_API_TOKEN=<key> uvx --from "git+https://github.com/Flagsmith/flagsmith.git@main#subdirectory=mcp" flagsmith-mcp`
- Server reports `name='Flagsmith' version='3.4.11'`, **54 tools**. Full schemas: [`docs/mcp_tools.json`](mcp_tools.json).
- ✅ With an invalid token a call returns `isError=True` with text
  `HTTP error 401: Unauthorized - {'detail': 'Valid Master API Key not found.'}` — the token must be an
  **Organisation API key** ("Master API Key").
- ⚠️ The server prints one log line to stdout at startup; the MCP client logs a JSON parse warning for it and carries on. Harmless.
- ⚠️ MCP SDK (python `mcp` package, installed version) uses snake_case attributes: `init.server_info`, `tool.input_schema`, `result.is_error`.

### Tools Hoist uses (name → required params)
| Need | MCP tool | Required |
|---|---|---|
| list environments | `list_project_environments` | `id` (project) |
| find features (+ env state) | `list_project_features` | `project_pk` (+ `environment`=env id, `search`) |
| create feature | `create_feature` | `project_pk`, `name` (+ `type`, `default_enabled`, `initial_value`, `description`, `tags`=[tag ids]) |
| tag a feature | `update_feature` | `id__path`, `project_pk` (+ `tags`=[ids]) |
| set env default enabled/value | `update_environment_feature_state` | `environment_api_key`, `id__path` (feature-state id), `feature` (+ `enabled`, `feature_state_value`, `multivariate_feature_state_values`) |
| create segment | `create_project_segment` | `project_pk`, `name`, `rules` (operators include `IN`) |
| list segments | `list_project_segments` | `project_pk` (+ `q`) |
| segment override | `create_segment_override` | `environment_api_key`, `feature_pk`, `feature_state_value` (+ `enabled`, `feature_segment`={segment, priority}) |
| list overrides | `list_feature_segments` | `environment`, `feature` |
| MV option | `create_feature_multivariate_option` | `feature_pk`, `project_pk`, `feature` (+ `type`, `string_value`, `default_percentage_allocation`, `key`) |
| metrics | `create_metric`, `list_metrics` | `environment_api_key`, `name`, `definition` |
| experiment | `create_experiment` | `environment_api_key`, `feature`, `hypothesis`, `name` (+ `metrics`, `experiment_rollout`) |
| exposures | `get_experiment_exposures` | `environment_api_key`, `experiment_id` |
| results | `get_experiment_results` | `environment_api_key`, `experiment_id` |

### Gaps → Admin API fallback (logged in MCP_FALLBACKS.md)
- No tool to **create or list tags**.
- No tool to **start** (or stop) an experiment; `update_experiment` only changes name/hypothesis.
- No tool to **refresh** experiment results.
- ⚠️ `create_metric` lists `definition` as required but its schema has no `definition` property. 🔑 Check on first real call whether it is passed through; fall back if not.
- ⚠️ `create_metric.direction` enum is `up | down | informational` → **`down` is valid** (spec VERIFY answered from the schema). `create_experiment.metrics[].expected_direction` is `increase | decrease | not_increase | not_decrease`.
- `create_experiment.experiment_rollout` = `{enabled, rollout_percentage, feature_state_value:{type,value}, multivariate_feature_state_values:[{multivariate_feature_option, percentage_allocation}], audience?}`; `status` enum `created | running | paused | completed`.

## CLI — verified 2026-11-26
- ✅ `flagsmith version v2.0.0` (installed via `brew install Flagsmith/tap/flagsmith`, a cask)
- ⚠️ Commands differ from the spec:
  - `flagsmith feature create <name> [--description] [--enabled] [--value] [--variants @file|-|json]`
  - `flagsmith feature variant add <feature> --value V [--key K] [--type string|integer|boolean] [--weight N]`
  - `flagsmith feature get <feature>`
  - **Per-environment state** is `flagsmith flag update <feature> [--enable|--disable] [--value V --type T] [--segment id|name] [--identifier id] [--weight key=pct,...]`
  - `flagsmith evaluate [feature] --identity ID --trait k=v` — independent evaluation check
  - `flagsmith api <path>` — Admin API with the CLI's credentials; paths include `api/v1/…`
  - Global: `--json`, `--jq`, `--no-input`, `--yes`, `-p/--project`, `-e/--environment` (**client-side** key), `--api-url` (default `https://api.flagsmith.com`, **no** `/api/v1/` suffix)
- ⚠️ **No experiment commands** in the CLI. Hoist uses MCP for experiments and the Admin API for the missing start step.

## SDK — verified 2026-11-26 (flagsmith 6.7.0 installed)
- ✅ `Flagsmith(environment_key, api_url, enable_local_evaluation, enable_events, event_processor_config, default_flag_handler, ...)`
- ✅ Default handler parameter is **`default_flag_handler: Callable[[str], DefaultFlag]`**; `DefaultFlag(enabled, value, is_default=True)`
- ✅ `EventProcessorConfig(events_api_url='https://events.api.flagsmith.com/', max_buffer_items=1000, flush_interval_seconds=10.0)`
- ✅ `get_experiment_flag(feature_name, identifier, traits=None)` — raises `ValueError` unless `enable_events=True`. Sends the exposure only if the flag exists, is enabled, the identity is in a running experiment and has a variant.
- ✅ `track_event(event, identifier=None, value=None, traits=None, metadata=None)`
- ✅ `Flags.is_feature_enabled / get_feature_value / get_flag`; `Flag.variant`, `Flag.experiment`

## Admin API 🔑
- ☐ `GET projects/` smoke test
- ☐ `POST projects/{id}/features/` body
- ☐ `POST projects/{id}/tags/` (fallback — no MCP tool)
- ☐ experiments `start` / `results/refresh` (fallback — no MCP tool); raw results response saved below
- ☐ `GET environments/{key}/warehouse-connections/`

## Experimentation on free plan 🔑
- ☐ available? warehouse connected?

## Verified 2026-11-28 with real keys (A0 PASS)
- Org API key lists the org and project; CLI v2.0.0 `environment list` works; MCP server lists 54 tools; SDK fetches flags in all 3 environments.
- The free plan shows **Experiments**, **Metrics** and the **Warehouse** tab in the dashboard.
- The MCP server logs to **stdout** at INFO, which corrupts the stdio JSON-RPC stream (the client logs parse errors for each line). Hoist starts it with `LOG_LEVEL=ERROR` (setting in `flagsmith_mcp/config.py`, no prefix, same as `TRANSPORT`).
- `edge.api.flagsmith.com/api/v1/environment-document/` with `X-Environment-Key: ser.…` returns the environment document (used to check each server key).
- **New environments use v2 feature versioning.** `update_environment_feature_state` and `create_segment_override` answer 400 ("This environment uses v2 feature versioning"). Hoist checks `use_v2_feature_versioning` from `list_project_environments` and then writes every value, segment override and variant weight as one `create_environment_feature_version` call with `feature_states_to_update` / `feature_states_to_create` and `publish_immediately: true` (all MCP).

## Verified 2026-11-29 (first live experiment)
- Variant key `control` is **reserved**: `create_feature_multivariate_option` → 400 `"control" is a reserved variant key`. Hoist stores the control arm as key `baseline` (`hoist/experiment/arms.py`); the arm is still called control everywhere else.
- `create_metric` via MCP → 400 `definition: This field is required` (the tool drops it). Admin API `POST environments/{env_key}/experiment-metrics/` with `{"definition": {"version": 1, "event": "<name>"}, "aggregation": "occurrence", "direction": "up"|"down"}` works (metrics 1826 conversion, 1827 error). Logged in MCP_FALLBACKS.md.

