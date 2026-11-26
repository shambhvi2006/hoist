# MCP fallbacks

Every Flagsmith write that could not go through the MCP server (v3.4.11, 54 tools, checked 2026-11-26)
and uses the Admin API instead. Each call is also marked `admin_api` in the run log.

| Operation | Why MCP cannot do it | Admin API endpoint | Date |
|---|---|---|---|
| Create tag | No tag tool in the MCP server | `POST projects/{project_id}/tags/` | 2026-11-26 |
| List tags (to make tag creation idempotent) | No tag tool | `GET projects/{project_id}/tags/` | 2026-11-26 |
| Start experiment | `update_experiment` only edits name/hypothesis; no start tool | `POST environments/{env_key}/experiments/{id}/start/` | 2026-11-26 |
| Refresh experiment results | No refresh tool | `POST environments/{env_key}/experiments/{id}/results/refresh/` | 2026-11-26 |
