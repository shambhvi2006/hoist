# Flagsmith notes (verified against the real service)

Every item marked VERIFY in the spec is checked here, with the date and exact output.
Status: ☐ not checked · ✅ matches spec · ⚠️ differs (see note)

## Account
- Organisation id: ☐
- Project `hoist-demo` id: ☐
- Environments (development / staging / production) + server keys created: ☐

## Admin API (`Authorization: Api-Key <key>`)
- ☐ `GET projects/` smoke test
- ☐ `POST projects/{id}/features/` body fields
- ☐ `POST projects/{id}/segments/` rule JSON shape (`IN` on `user_id`)
- ☐ `POST projects/{id}/tags/`
- ☐ `PATCH api/__future__/environments/{key}/features/{id}/` (enabled, value, segment overrides, MV weights)
- ☐ `GET environments/{key}/warehouse-connections/`
- ☐ `POST experiment-metrics/` — does `"direction": "down"` work?
- ☐ experiments create / start / results refresh / results — raw results response saved below

## CLI
- ✅ version: `flagsmith version v2.0.0` (installed 2026-11-26 via `brew install Flagsmith/tap/flagsmith`, a cask)
- ☐ `flagsmith feature create/variant add/get` exact flags

## MCP server
- ☐ launch command works over stdio
- ☐ API URL env var name for self-hosted
- ☐ tool list (written automatically on first run of `mcp_client.py`)

## SDK
- ☐ default flag handler parameter name
- ☐ `get_experiment_flag` / `track_event` / `EventProcessorConfig` names

## Experimentation on free plan
- ☐ available? warehouse connected?
