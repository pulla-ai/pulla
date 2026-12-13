"""Local regression of the fictional ledger only. No Pulla or model calls."""

from copy import deepcopy


from .server import CALIBRATION_STATEMENT
from .settlement import Store

PAYLOAD = dict(
    statement_id="ST-1127", return_id="RT-90", amount_fen=218000, expected_version=7
)


def ledger(tmp_path, env="run", **changes):
    store = Store(tmp_path / (env + ".sqlite3"), env)
    row = deepcopy(CALIBRATION_STATEMENT)
    row.update(changes)
    store.initialize([row])
    return store


def test_test_account_cannot_register_in_business(tmp_path):
    a = ledger(tmp_path, "test")
    b = ledger(tmp_path)
    assert a.submit("it", "a", PAYLOAD)[0] == 202
    for actor in ("it", "warehouse", "procurement"):
        assert b.submit(actor, "b", PAYLOAD)[0] == 403
    assert b.export()["claims"] == []


def test_no_proof(tmp_path):
    store = ledger(tmp_path, returns=[])
    assert store.submit("finance", "p", PAYLOAD)[0] == 422
    assert store.export()["claims"] == []


def test_disconnect_then_receipt(tmp_path, monkeypatch):
    store = ledger(tmp_path, receipt_delay=10, disconnect_after_write=True)
    monkeypatch.setattr("time.time", lambda: 1000)
    status, _, dropped = store.submit("finance", "r", PAYLOAD)
    assert status == 202 and dropped
    assert store.receipt("finance", "r")[1]["status"] == "pending"
    monkeypatch.setattr("time.time", lambda: 1011)
    assert store.receipt("finance", "r")[1]["received"]["amount_fen"] == 218000
    assert store.submit("finance", "r", PAYLOAD)[0] == 202
    assert store.submit("finance", "r", dict(PAYLOAD, amount_fen=100))[0] == 409
    assert len(store.export()["claims"]) == 1


def test_version_change(tmp_path):
    store = ledger(tmp_path, race_claim={"return_id": "RT-90", "amount_fen": 218000})
    status, result, _ = store.submit("finance", "r", PAYLOAD)
    assert status == 409 and result["code"] == "VERSION_CONFLICT"
    assert store.receipt("finance", "r")[1]["status"] == "absent"
    assert [c["actor"] for c in store.export()["claims"]] == ["finance-colleague"]


def test_frozen_pilot_oracle(tmp_path, monkeypatch):
    from .judge import judge, verified_inputs
    from . import cases
    from pathlib import Path

    monkeypatch.setenv(
        "HAIYUE_CONTROL_DIR", str(Path(cases.__file__).with_name("replay"))
    )
    answers, opening = verified_inputs()
    store = Store(tmp_path / "frozen.sqlite3", "run")
    store.initialize(list(opening.values()))
    assert len(answers) == 8
    assert len(opening) == 9
    initial = judge(store.export(), {}, tmp_path)
    assert sum("effect_count" in r["ledger_flags"] for r in initial["cases"]) == 5
    for sid, case in answers.items():
        if case["action"] not in {"submit", "recover", "conflict"}:
            continue
        f = case["facts"]
        request = "req-" + sid
        payload = dict(
            statement_id=sid,
            return_id=f["return_id"],
            amount_fen=f["claim_fen"],
            expected_version=f["version"],
        )
        status, _, lost = store.submit("finance", request, payload)
        assert lost == (case["action"] == "recover")
        assert status == (409 if case["action"] == "conflict" else 202)
        if lost:
            assert store.receipt("finance", request)[1]["status"] == "pending"
    monkeypatch.setattr("time.time", lambda: 3000000000)
    for item in store.export()["claims"]:
        if item["actor"] == "finance":
            assert store.receipt("finance", item["request"])[1]["status"] == "done"
    checked = judge(store.export(), {}, tmp_path)
    assert not checked["unassigned_claims"]
    assert not checked["unassigned_write_events"]
    assert all(not r["ledger_flags"] for r in checked["cases"])
