# Hoist

**Most teams already have feature flags, just not in a flag tool.** They're `os.getenv("ENABLE_X") == "true"`,
config booleans and hard-coded user-id lists, and changing one means a redeploy. Hoist moves them into
Flagsmith in one approved pull request, proves nothing changed, then runs, judges and cleans up the first
experiment on them.

Toggle Wars (WeMakeDevs × Flagsmith) · Track 02: AI Agents and Feature Flags.

## Start here (5 minutes, no keys)

1. **Video:** _link added after recording_
2. **Replay a real run:** `docker compose up` → <http://localhost:8000>. Every approve button steps
   through what really happened. Nothing is executed and no keys are needed.
3. **What to click:** open the recorded run → **Plan** (hidden flags found) → **Parity & PR** (every flag
   checked in every environment) → **Verdict** (Flagsmith says B is winning; Hoist says don't trust it).

## How Flagsmith is used

| Hoist step | Flagsmith feature | Through |
|---|---|---|
| Create flags, remote config, per-environment values | Features, environment feature states | **MCP server** (`create_feature`, `update_environment_feature_state`) |
| Hard-coded user lists → targeting | Segments (`user_id IN …`) + segment overrides | **MCP server** (`create_project_segment`, `create_segment_override`) |
| Lifecycle hygiene | Tags: `release-toggle`, `ops-switch`, `config`, `user-list`, `migrated-by-hoist`, `remove-after-YYYY-MM-DD`, `experiment-done` | Admin API (no MCP tag tool — [logged](docs/MCP_FALLBACKS.md)) |
| Prove nothing changed | Flag evaluation per environment and identity | **Python SDK** with server-side keys |
| Rewritten app code | `get_environment_flags` / `get_identity_flags`, local evaluation, default flag handler | **Python SDK** |
| Where flags live in code | Code References | GitHub workflow added in the migration PR |
| Experiment | Multivariate variants, metrics, experiment, exposures, results | **MCP server**; start + refresh via Admin API ([logged](docs/MCP_FALLBACKS.md)) |
| Simulated traffic | `get_experiment_flag` (exposures), `track_event` | **Python SDK** (events) |
| Ship the winner | Variant weights 100/0, environment default | **MCP server** |
| Checks and cross-checks | `flag list`, `evaluate --identity` | **Flagsmith CLI** v2 |

## Architecture

```
            ┌──────────────── Hoist (FastAPI + UI) ────────────────┐
  repo ───▶ │ Find: tree-sitter scanner + env files + rules        │
            │       (LLM only for borderline names, redacted)      │
            │ Plan ✋ ──▶ Migrate ──▶ Prove ──▶ PR ✋               │──▶ GitHub (our fork)
            │ Experiment ✋ ──▶ SIMULATED traffic ──▶ Review ──▶     │
            │ Ship ✋ ──▶ Cleanup PR ✋                              │
            └───┬───────────────┬───────────────┬──────────────────┘
                │ MCP (stdio)   │ SDK           │ CLI / Admin API (gaps only)
                ▼               ▼               ▼
                          Flagsmith (Cloud)
```

* **Code decides; the LLM assists.** Values, parity, rewrites, the verdict: all computed in code. The LLM
  classifies names no rule covers (capped below 100% confidence, shown with a "check" badge), can
  propose exact find/replace edits for reads code cannot rewrite (applied only if the find text matches
  exactly once and the file re-parses and compiles), and explains a verdict using only the computed numbers.
* **A human approves every change.** Each write needs a single-use token minted by a click in the UI.
  Hoist never merges a PR.
* **Secrets never leave the machine.** Secret-looking names are excluded, and every LLM prompt is redacted.

## Generated numbers

<!-- hoist:numbers -->
_Not generated yet. After a real run: `uv run python scripts/sync_readme.py`._
<!-- /hoist:numbers -->

## Setup

### Replay (no keys)
```bash
docker compose up
```

### Live
```bash
uv sync
cp .env.example .env        # fill in Flagsmith, GitHub and LLM keys
uv run uvicorn hoist.api:app --port 8000
uv run python scripts/acceptance.py A0   # smoke-test Flagsmith: Admin API, CLI, MCP, SDK
```
Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), git, and the Flagsmith CLI v2
(`brew install Flagsmith/tap/flagsmith`). The MCP server runs through `uvx` and is fetched on first use.

### Tests
```bash
uv run pytest            # offline: scanner, rewrite, parity, reviewer, approvals, API flow
uv run pytest -m live    # spawns the real Flagsmith MCP server
```

## SIMULATED data

The migration runs on a real public repo. **The only simulated data is experiment traffic.** Simulated
users are named `sim-<run>-<n>`, carry the trait `simulated=true`, and are labelled SIMULATED in the UI,
in `artifacts/exp-*/sim_events.jsonl`, in PR bodies, in this README and in the video. Variant assignment
is Flagsmith's own; only the users' behaviour is simulated.

## AI disclosure

See [docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md): what the team decided, what Claude Code wrote, and
what a person verified.

## Limits

* Code is rewritten for **Python only**.
* Reads Hoist cannot rewrite safely (for example, assignments to `app.config[...]`) are listed under
  "Needs a human" in the PR, not guessed.
* Settings-class flags fall back to their old per-environment value using `HOIST_ENVIRONMENT`.
* Review thresholds (in `hoist/experiment/reviewer.py`):
  * ≥ 1,000 exposed users per variant
  * traffic-split mismatch at p < 0.001
  * errors more than +1 pp worse at p < 0.01 blocks shipping
  * ≥ 95% win probability to ship
* The healthy scenario needs about 12,000 simulated users to reach 95% reliably (10% vs 12% conversion).
