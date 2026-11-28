import pytest

from hoist.redact import REDACTED, is_secret_name, redact, redact_text


@pytest.mark.parametrize(
    "name", ["STRIPE_KEY", "API_SECRET", "GITHUB_TOKEN", "DB_PASSWORD", "DATABASE_URL",
             "settings.SECRET_KEY", "AWS_ACCESS_KEY_ID", "REDIS_URL"],
)
def test_secret_names(name):
    assert is_secret_name(name)


@pytest.mark.parametrize("name", ["ENABLE_NEW_SEARCH", "MAX_UPLOAD_MB", "SHOW_BANNER", "KEYBOARD_SHORTCUTS"])
def test_non_secret_names(name):
    assert not is_secret_name(name)


def test_redacts_values_and_assignments():
    src = (
        'SECRET_KEY = "hunter2hunter2"\n'
        'url = "postgres://bob:pa55@db:5432/app"\n'
        'k = "ser.abcdefghijklmnop"\n'
        'os.getenv("STRIPE_KEY", "sk-live_abcdefghijkl")\n'
        'ENABLE_NEW_SEARCH = "true"\n'
    )
    out = redact_text(src)
    for leaked in ("hunter2hunter2", "pa55", "ser.abcdefghijklmnop", "sk-live_abcdefghijkl"):
        assert leaked not in out
    assert 'ENABLE_NEW_SEARCH = "true"' in out
    assert REDACTED in out


def test_redact_structures():
    data = {"GITHUB_TOKEN": "ghp_" + "a" * 30, "args": ["Api-Key abcdefgh123"], "n": 3}
    out = redact(data)
    assert out["GITHUB_TOKEN"] == REDACTED
    assert out["args"] == [REDACTED]
    assert out["n"] == 3


def test_plain_prose_with_token_word_is_not_redacted():
    assert redact_text("single-use token, 10 min") == "single-use token, 10 min"
    assert "sk-x" not in redact_text('os.getenv("API_TOKEN", "abcdefghijk")')
    assert "abcdefghijk" not in redact_text('os.getenv("API_TOKEN", "abcdefghijk")')


def test_database_settings_are_infra():
    from hoist.redact import is_infra_name

    for name in ("LD_DB_ENGINE", "LD_DB_USER", "LD_DB_DATABASE", "DB_NAME", "SENTRY_DSN", "settings.DATABASE_ENGINE"):
        assert is_infra_name(name), name
    for name in ("LD_ENABLE_SNAPSHOTS", "FEEDBACK_ENABLED", "DEBUG_TOOLBAR", "DBG_MODE"):
        assert not is_infra_name(name), name
