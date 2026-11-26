import pytest

from hoist.settings import get_settings


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    """Run with cwd in a temp dir so artifacts/ writes stay out of the repo, and no .env is read."""
    monkeypatch.chdir(tmp_path)
    for var in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "HOIST_LLM_PROVIDER"):
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
