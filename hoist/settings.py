"""Settings read from .env (see .env.example)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ENVIRONMENTS = ("development", "staging", "production")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    flagsmith_api_url: str = "https://api.flagsmith.com/api/v1/"
    flagsmith_api_key: SecretStr = SecretStr("")
    flagsmith_organisation_id: str = ""
    flagsmith_project_id: str = ""
    flagsmith_env_key_development: SecretStr = SecretStr("")
    flagsmith_env_key_staging: SecretStr = SecretStr("")
    flagsmith_env_key_production: SecretStr = SecretStr("")
    flagsmith_experiment_env: str = "production"

    flagsmith_mcp_cmd: str = "uvx"
    flagsmith_mcp_args: str = (
        "--from git+https://github.com/Flagsmith/flagsmith.git@main#subdirectory=mcp flagsmith-mcp"
    )

    hoist_llm_provider: Literal["anthropic", "gemini"] = "anthropic"
    anthropic_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")

    github_token: SecretStr = SecretStr("")
    hoist_demo_repo: str = ""
    hoist_demo_repo_local: str = "./workspace/demo"

    hoist_mode: Literal["live", "replay"] = "live"
    # How the demo repo's own CI prepares and runs its tests (both recorded in the run log)
    hoist_test_setup: str = ""  # shell command run in the repo first, e.g. "mkdir -p data"
    hoist_test_args: str = ""  # extra pytest arguments, e.g. "-n auto"

    def env_key(self, env: str) -> str:
        if env not in ENVIRONMENTS:
            raise ValueError(f"unknown environment {env!r}")
        return getattr(self, f"flagsmith_env_key_{env}").get_secret_value()


@lru_cache
def get_settings() -> Settings:
    return Settings()
