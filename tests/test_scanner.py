from pathlib import Path

import pytest

from hoist.models import FlagKind
from hoist.scan.candidates import scan_repo
from hoist.scan.classify import classify, classify_rules
from hoist.scan.env_values import parse_dotenv, read_env_values
from hoist.scan.python_scanner import scan_python
from tests.scan_compare import compare

FIX = Path(__file__).parent / "fixtures"
APP = FIX / "sample_app"


@pytest.fixture(scope="module")
def out():
    return scan_repo(APP)


def test_matches_expected(out):
    assert compare(out, FIX / "sample_expected.json") == []


def test_no_secret_values_anywhere(out):
    blob = "".join(c.model_dump_json() for c in out.flags + out.excluded)
    for leaked in ("prod-secret-do-not-leak", "sk-live_shouldneverleak123"):
        assert leaked not in blob
    for c in out.excluded:
        assert c.values == {}


def test_test_files_are_skipped(out):
    names = {c.source_name for c in out.flags + out.excluded}
    assert "ENABLE_TEST_ONLY_THING" not in names
    assert all(not o.file.startswith("tests/") for c in out.flags for o in c.occurrences)


def test_role_membership_is_not_a_user_list(out):
    assert not any("role" in o.snippet for c in out.flags for o in c.occurrences)


def test_env_read_evaluation_is_exact():
    reads = {r.env_name: r for r in scan_python(APP).env_reads}
    s = reads["ENABLE_NEW_SEARCH"]  # == "1"
    assert s.evaluate("1") is True and s.evaluate("true") is False and s.evaluate(None) is False
    c = reads["FEATURE_NEW_CHECKOUT"]  # .lower() == "true"
    assert c.evaluate("TRUE") is True and c.evaluate("1") is False
    m = reads["MAINTENANCE_MODE"]  # bool(strtobool(...))
    assert m.evaluate("yes") is True and m.evaluate("off") is False and m.evaluate("maybe") is None
    assert reads["MAX_UPLOAD_MB"].evaluate("100") == 100
    assert reads["MAX_UPLOAD_MB"].evaluate(None) == 50
    assert reads["SECRET_KEY"].evaluate(None) is None  # os.environ[...] has no default


def test_env_files_map_to_environments():
    ev = read_env_values(APP)
    assert ev.get("production", "MAX_UPLOAD_MB") == "100"
    assert ev.get("development", "MAX_UPLOAD_MB") == "50"
    assert ev.get("production", "RECS_ALGO") == "v2"  # fly.toml is a deploy manifest
    assert ev.get("development", "ENABLE_NEW_SEARCH") is None  # blank in template = unset
    assert ev.get("staging", "FEATURE_NEW_CHECKOUT") == "true"


def test_parse_dotenv():
    got = parse_dotenv('export A=1\nB="x y"\nC=z # note\n# c\nbad line\nD=\n')
    assert got == {"A": "1", "B": "x y", "C": "z", "D": ""}


@pytest.mark.parametrize(
    "name,vt,kind,excluded",
    [
        ("ENABLE_NEW_SEARCH", "bool", FlagKind.RELEASE, False),
        ("FF_DARK", "bool", FlagKind.RELEASE, False),
        ("SHOW_BANNER", "bool", FlagKind.RELEASE, False),
        ("CHECKOUT_V2_ENABLED", "bool", FlagKind.RELEASE, False),
        ("DISABLE_PAYMENTS", "bool", FlagKind.OPS, False),
        ("KILL_SWITCH_EMAIL", "bool", FlagKind.OPS, False),
        ("MAINTENANCE_MODE", "bool", FlagKind.OPS, False),
        ("MAX_UPLOAD_MB", "int", FlagKind.CONFIG, False),
        ("REQUEST_TIMEOUT", "float", FlagKind.CONFIG, False),
        ("BANNER_TEXT", "str", FlagKind.CONFIG, False),
        ("STRIPE_SECRET", "str", None, True),
        ("DATABASE_URL", "str", None, True),
        ("REDIS_HOST", "str", None, True),
        ("DEBUG", "bool", None, True),
        ("USE_TZ", "bool", None, True),
        ("LD_ENABLE_AUTH_PROXY", "bool", FlagKind.RELEASE, False),
        ("LD_DISABLE_URL_VALIDATION", "bool", FlagKind.OPS, False),
        ("LD_AUTH_PROXY_USERNAME_HEADER", "str", None, True),
        ("API_TOKEN_ENABLED", "str", None, True),
        ("LD_DB_ENGINE", "str", None, True),
        ("LD_USE_X_FORWARDED_HOST", "bool", None, True),
    ],
)
def test_classify_rules(name, vt, kind, excluded):
    d = classify_rules(name, vt, False)
    assert d is not None
    assert d.kind == kind and d.excluded == excluded and d.confidence == 1.0


def test_borderline_goes_to_llm_and_is_constrained():
    assert classify_rules("RECS_ALGO", "str", False) is None
    seen = {}

    def llm(name, vt, snippets):
        seen["snippets"] = snippets
        return "release_toggle", 0.99, "looks like a toggle"

    d = classify("RECS_ALGO", "str", False, ['x = os.getenv("API_TOKEN", "sk-abcdefghijklmn")'], llm=llm)
    assert d.kind == FlagKind.CONFIG and d.confidence == 0.5  # LLM cannot pick a bool kind for a str
    assert "sk-abcdefghijklmn" not in seen["snippets"][0]  # redacted before the LLM call

    d = classify("WIDGET", "bool", False, [], llm=lambda *a: ("ops_switch", 0.99, "x"))
    assert d.kind == FlagKind.OPS and d.confidence == 0.9  # capped below 1.0


def test_non_literal_default_is_reported_not_dropped(tmp_path):
    from hoist.scan.candidates import scan_repo

    (tmp_path / "settings.py").write_text(
        'import os\nDEFAULT = "x"\nPROVIDER = os.getenv("APP_PROVIDER", DEFAULT)\n'
    )
    out = scan_repo(tmp_path)
    assert all(c.source_name != "APP_PROVIDER" for c in out.flags + out.excluded)
    assert any(n.startswith("APP_PROVIDER (settings.py:3)") for n in out.notes)
