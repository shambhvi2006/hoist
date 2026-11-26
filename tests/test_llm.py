import pytest

from hoist.llm import LLM, FakeProvider, LLMError, _guard
from hoist.replay.recorder import Recorder


def test_guard_redacts_before_sending():
    out = _guard('STRIPE_API_KEY = "sk-live_abcdefghijklmnop"\nkey=ser.abcdefghijklmnop')
    assert "sk-live_abcdefghijklmnop" not in out and "ser.abcdefghijklmnop" not in out


def test_classify_goes_through_redaction_and_is_logged():
    fake = FakeProvider({"classify": {"kind": "config_value", "confidence": 0.8, "reason": "variant"}})
    rec = Recorder("t", runs_dir=None)
    llm = LLM(fake, rec)
    kind, conf, reason = llm.classify_candidate("RECS_ALGO", "str", ['os.getenv("API_TOKEN", "ghp_' + "a" * 30 + '")'])
    assert (kind, conf) == ("config_value", 0.8)
    assert "ghp_" + "a" * 30 not in fake.calls[0]["user"]
    assert rec.events[0].kind == "llm" and rec.events[0].ok


def test_provider_failure_is_logged_and_raised():
    rec = Recorder("t", runs_dir=None)
    llm = LLM(FakeProvider({}), rec)
    with pytest.raises(LLMError):
        llm.explain_verdict({"decision": "ship"})
    assert rec.events[-1].ok is False
