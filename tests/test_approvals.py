import pytest

from hoist.approvals import ApprovalError, ApprovalStore


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_token_is_single_use():
    s = ApprovalStore()
    tok = s.mint("approve_plan", "plan-1")
    s.consume(tok, "approve_plan", "plan-1")
    with pytest.raises(ApprovalError):
        s.consume(tok, "approve_plan", "plan-1")


def test_token_expires():
    c = Clock()
    s = ApprovalStore(ttl=600, clock=c)
    tok = s.mint("approve_pr", "plan-1")
    c.t = 601
    with pytest.raises(ApprovalError, match="expired"):
        s.consume(tok, "approve_pr", "plan-1")


def test_token_bound_to_action_and_subject():
    s = ApprovalStore()
    tok = s.mint("approve_plan", "plan-1")
    with pytest.raises(ApprovalError):
        s.consume(tok, "approve_ship", "plan-1")
    # a failed attempt still burns the token
    with pytest.raises(ApprovalError):
        s.consume(tok, "approve_plan", "plan-1")
    tok2 = s.mint("approve_plan", "plan-1")
    with pytest.raises(ApprovalError):
        s.consume(tok2, "approve_plan", "plan-2")


def test_unknown_action_and_bad_token():
    s = ApprovalStore()
    with pytest.raises(ApprovalError):
        s.mint("merge_pr", "x")
    with pytest.raises(ApprovalError):
        s.consume("nope", "approve_plan", "plan-1")


def test_token_is_32_random_bytes():
    s = ApprovalStore()
    a, b = s.mint("approve_plan", "p"), s.mint("approve_plan", "p")
    assert len(a) == 64 and a != b
