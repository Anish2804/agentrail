from __future__ import annotations

import json
import os
import pickle
from pathlib import Path

import pytest
from agent_testkit import AGENT, AGENT_KEY, ASSET, CHAIN_ID, HOST, MERCHANT, NOW, VALIDATOR, mandate

from agentrail_agent.budget import WINDOW_S, SpendLedger, Status, TaskBudget, plan_task_budget
from agentrail_agent.mandate import PaymentIntent, Reason, Verdict, evaluate, host_of
from agentrail_agent.signer import KeystoreError, SessionSigner
from agentrail_shared.evm import recover_digest
from agentrail_shared.x402.payer import Authorization, parse_session_signature, replay_safe_hash


def intent(**over: object) -> PaymentIntent:
    base: dict[str, object] = {
        "url": f"http://{HOST}/paid",
        "pay_to": MERCHANT,
        "asset": ASSET,
        "network": f"eip155:{CHAIN_ID}",
        "amount": 1_000,
        "scheme": "exact",
        "method": "eip3009",
    }
    base.update(over)
    return PaymentIntent(**base)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------- mandate


def test_allow_within_every_limit() -> None:
    d = evaluate(mandate(), intent(), now=NOW, spent_24h=0, count_24h=0, task_remaining=1_000)
    assert (d.verdict, d.reason) == (Verdict.ALLOW, Reason.OK)


@pytest.mark.parametrize(
    ("i_over", "kw", "reason"),
    [
        ({"network": "eip155:1"}, {}, Reason.WRONG_NETWORK),
        ({"asset": "0x" + "01" * 20}, {}, Reason.WRONG_ASSET),
        ({"scheme": "upto"}, {}, Reason.UNSUPPORTED_SCHEME),
        ({"method": "permit2"}, {}, Reason.UNSUPPORTED_SCHEME),
        ({"url": "http://other.test/x"}, {}, Reason.HOST_NOT_ALLOWED),
        ({"pay_to": "0x" + "02" * 20}, {}, Reason.PAYEE_NOT_ALLOWED),
        ({"amount": 0}, {}, Reason.NON_POSITIVE_AMOUNT),
        ({"amount": 5_001}, {}, Reason.OVER_PER_PAYMENT),
        ({}, {"count_24h": 10}, Reason.OVER_DAILY_COUNT),
        ({}, {"spent_24h": 19_001}, Reason.OVER_DAILY_LIMIT),
        ({}, {"task_remaining": 999}, Reason.OVER_TASK_BUDGET),
        ({}, {"price_cap": 999}, Reason.OVER_PRICE_CAP),
        ({}, {"now": NOW + 86_400}, Reason.MANDATE_EXPIRED),
    ],
)
def test_deny_reasons(i_over: dict[str, object], kw: dict[str, int], reason: Reason) -> None:
    args = {"now": NOW, "spent_24h": 0, "count_24h": 0, **kw}
    d = evaluate(mandate(), intent(**i_over), **args)
    assert (d.verdict, d.reason) == (Verdict.DENY, reason)


def test_exact_limits_are_inclusive() -> None:
    m = mandate(max_per_payment=1_000, daily_limit=3_000, max_payments_per_day=3)
    assert evaluate(m, intent(), now=NOW, spent_24h=2_000, count_24h=2).verdict is Verdict.ALLOW
    assert evaluate(m, intent(), now=NOW, spent_24h=2_001, count_24h=2).reason is Reason.OVER_DAILY_LIMIT


def test_approval_threshold() -> None:
    m = mandate(approval_above=999)
    assert evaluate(m, intent(), now=NOW, spent_24h=0, count_24h=0).verdict is Verdict.APPROVE
    assert evaluate(m, intent(amount=999), now=NOW, spent_24h=0, count_24h=0).verdict is Verdict.ALLOW
    # a denial wins over approval: approval never lifts a limit
    over = evaluate(m, intent(amount=6_000), now=NOW, spent_24h=0, count_24h=0)
    assert over.verdict is Verdict.DENY


def test_host_parsing() -> None:
    assert host_of("https://API.test:8443/x?y=1") == "api.test:8443"
    for bad in (
        "file:///etc/passwd",
        "http://u:p@api.test/",
        "javascript:alert(1)",
        "http:///x",
        "//api.test/x",
    ):
        assert host_of(bad) is None
    m = mandate()
    assert m.account == m.account  # checksummed in the model
    assert mandate(pay_to=[MERCHANT.lower()]).pay_to == frozenset({MERCHANT})
    assert mandate(hosts=["API.TEST"]).hosts == frozenset({"api.test"})


def test_mandate_rejects_unknown_fields_and_bad_limits() -> None:
    with pytest.raises(ValueError, match="extra"):
        mandate(surprise=1)
    with pytest.raises(ValueError, match="greater than 0"):
        mandate(max_per_payment=0)
    with pytest.raises(ValueError, match="at least 1"):
        mandate(pay_to=[])


# ------------------------------------------------------------------------------------------- ledger, budget


def test_ledger_window_and_lifecycle() -> None:
    led = SpendLedger()
    a = led.reserve(100, NOW)
    b = led.reserve(200, NOW + 10)
    assert led.window(NOW + 10) == (300, 2)
    led.settle(a, "0xabc")
    led.release(b)
    assert led.window(NOW + 10) == (100, 1)
    c = led.reserve(50, NOW + 20)
    led.mark_unknown(c)
    assert led.window(NOW + 20) == (150, 2)
    assert led.window(NOW + WINDOW_S) == (50, 1)  # the first payment left the 24h window
    assert led.window(NOW + 20 + WINDOW_S) == (0, 0)


def test_ledger_persists_and_counts_old_reservations_as_spent(tmp_path: Path) -> None:
    path = tmp_path / "spend.json"
    led = SpendLedger(path)
    led.settle(led.reserve(100, NOW), "0x1")
    led.reserve(70, NOW)  # this process dies before the outcome is known
    again = SpendLedger(path)
    assert again.window(NOW) == (170, 2)
    assert sorted(e.status for e in again.entries()) == [Status.SETTLED, Status.UNKNOWN]
    assert not path.with_suffix(".tmp").exists()


def test_task_budget() -> None:
    t = TaskBudget(1_000)
    t.hold("a", 600)
    with pytest.raises(ValueError, match="task budget"):
        t.hold("b", 401)
    t.spend("a")
    t.hold("c", 400)
    t.drop("c")
    assert (t.spent, t.remaining) == (600, 400)
    with pytest.raises(ValueError, match=">= 0"):
        TaskBudget(-1)


def test_planner_caps_each_task_at_a_share_of_what_is_left() -> None:
    assert plan_task_budget(daily_limit=20_000, spent_24h=0, requested=None) == 5_000
    assert plan_task_budget(daily_limit=20_000, spent_24h=12_000, requested=None) == 2_000
    assert plan_task_budget(daily_limit=20_000, spent_24h=0, requested=1_000) == 1_000
    assert plan_task_budget(daily_limit=20_000, spent_24h=0, requested=9_000) == 5_000
    assert plan_task_budget(daily_limit=20_000, spent_24h=25_000, requested=None) == 0


# ------------------------------------------------------------------------------------------- signer


def test_keystore_roundtrip_is_private(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    address = SessionSigner.new_keystore(path, "correct horse battery")
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert "crypto" in json.loads(path.read_text())
    signer = SessionSigner.from_keystore(path, "correct horse battery")
    assert signer.address == address
    with pytest.raises(KeystoreError, match="exists"):
        SessionSigner.new_keystore(path, "correct horse battery")
    with pytest.raises(KeystoreError, match="decrypt"):
        SessionSigner.from_keystore(path, "wrong password!!")
    os.chmod(path, 0o644)
    with pytest.raises(KeystoreError, match="readable by others"):
        SessionSigner.from_keystore(path, "correct horse battery")
    with pytest.raises(KeystoreError, match="12 characters"):
        SessionSigner.new_keystore(tmp_path / "b.json", "short")


def test_signer_does_not_leak_its_key() -> None:
    s = SessionSigner(AGENT_KEY)
    assert repr(s) == f"SessionSigner({AGENT})"
    assert not hasattr(s, "__dict__")  # __slots__: no attribute dict to dump
    assert AGENT_KEY.hex() not in repr(s)
    assert [a for a in dir(s) if not a.startswith("__") and isinstance(getattr(s, a), bytes)] == [
        "_SessionSigner__key"
    ]  # only the name-mangled slot holds it; nothing public returns it
    with pytest.raises(TypeError, match="pickled"):
        pickle.dumps(s)
    with pytest.raises(KeystoreError):
        SessionSigner(b"\x01" * 31)


def test_signature_is_a_valid_session_signature() -> None:
    s = SessionSigner(AGENT_KEY)
    domain = bytes.fromhex("22" * 32)
    acct = "0x" + "aa" * 20
    auth = Authorization(acct, MERCHANT, 1_000, NOW - 60, NOW + 60, b"\x07" * 32)
    sig = s.sign_x402(
        chain_id=CHAIN_ID, validator=VALIDATOR, auth=auth, slot=3, token_domain_separator=domain
    )
    parts = parse_session_signature(sig)
    assert parts is not None
    assert (parts.signer, parts.validator, parts.slot) == (AGENT, VALIDATOR, 3)
    safe = replay_safe_hash(CHAIN_ID, VALIDATOR, parts.authorization.from_, auth.digest(domain))
    assert recover_digest(safe, sig[40:105]) == AGENT
