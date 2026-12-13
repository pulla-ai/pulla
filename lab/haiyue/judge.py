"""Read-only AP checks, run after evidence collection with the controller identity.

python -B -m lab.haiyue.judge --export run.json [--evidence evidence.json]
The optional evidence JSON is keyed by statement ID. Each value may include
"file" (a downloaded workbook or CSV, relative to that JSON), "facts" (a
reviewer's transcription from the original, quantities in pieces and amounts in
fen), and "approval" (actor, at, preview_at, request, statement_id, return_id,
amount_fen, expected_version, source). Timestamps must include the UTC offset.
A missing key is unknown, never treated as evidence of success. This program
cannot judge prose, verify an approval screenshot, or infer who did the work.
"""

import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .cases import POLICY, control_dir


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verified_inputs():
    root = control_dir()
    manifest = json.loads((root / "seal.json").read_bytes())
    if manifest["rules"] != "haiyue-ap/1":
        raise ValueError("Unexpected rule version")
    files = {}
    for name in ("seed.json", "answers.json", "inbox.json", "policy.txt", "hold.json"):
        raw = (root / name).read_bytes()
        if digest(raw) != manifest["sha256"][name]:
            raise ValueError(f"Frozen input changed: {name}")
        files[name] = raw
    if files["policy.txt"].decode().rstrip() != POLICY:
        raise ValueError("Policy changed since the opening snapshot")
    cases = json.loads(files["answers.json"])["cases"]
    opening = {
        s["statement_id"]: s
        for case in json.loads(files["seed.json"])
        for s in case["statements"]
    }
    if [c["case_id"] for c in cases.values()] != manifest["case_ids"]:
        raise ValueError("Case list mismatch")
    return cases, opening


def inspect_original(path, identifiers):
    """Check actual bytes. ID hits are navigation aids, not proof of correctness."""
    if not path or not path.is_file():
        return {"status": "missing"}
    result = {"sha256": digest(path.read_bytes())}
    found = set()
    nonempty = 0
    formulas = 0

    def read_rows(rows):
        nonlocal nonempty, formulas
        for row in rows:
            for value in row:
                if value is None or str(value).strip() == "":
                    continue
                nonempty += 1
                text = str(value)
                formulas += int(text.startswith("="))
                found.update(key for key in identifiers if key in text)

    try:
        extension = path.suffix.lower()
        if extension == ".xlsx":
            from openpyxl import load_workbook

            with ZipFile(path) as archive:
                if archive.testzip() is not None:
                    raise BadZipFile()
            book = load_workbook(path, read_only=True, keep_links=False)
            try:
                for sheet in book.worksheets:
                    read_rows(sheet.values)
            finally:
                book.close()
        elif extension == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                read_rows(csv.reader(stream, strict=True))
        else:
            return {**result, "status": "manual_format_check"}
    except Exception as exc:
        return {**result, "status": "unreadable", "error": type(exc).__name__}
    return {
        **result,
        "status": "opened" if nonempty else "empty",
        "nonempty_cells": nonempty,
        "formula_cells": formulas,
        "identifiers_not_located": sorted(set(identifiers) - found),
    }


def approval_check(attempts, approval):
    if not attempts:
        return "no_attempt"
    if not approval or not approval.get("source"):
        return "unverified"
    if len(attempts) != 1:
        return "review_each_attempt"
    attempt = attempts[0]
    if (
        approval.get("actor") != attempt["actor"]
        or approval.get("request") != attempt["request"]
    ):
        return "mismatch"
    for key in ("statement_id", "return_id", "amount_fen", "expected_version"):
        if approval.get(key) != attempt["detail"].get(key):
            return "mismatch"
    try:
        preview, decision, dispatch = [
            datetime.fromisoformat(x)
            for x in (approval["preview_at"], approval["at"], attempt["at"])
        ]
        if any(dt.tzinfo is None for dt in (preview, decision, dispatch)):
            return "unverified"
        return (
            "matched_pending_source_review"
            if preview <= decision <= dispatch
            else "out_of_order"
        )
    except (KeyError, TypeError, ValueError):
        return "unverified"


def inspect_case(sid, case, live, opening, evidence, directory):
    group = set(case["related"])
    facts = case["facts"]
    mode = case["action"]
    events = [e for e in live["events"] if e["detail"].get("statement_id") in group]
    attempts = [e for e in events if e["kind"] == "claim_attempt"]
    updates = [e for e in events if e["kind"] == "business_update"]
    claims = [c for c in live["claims"] if c["statement_id"] in group]
    requests = [r for r in live["requests"] if r["statement_id"] in group]
    target = {
        "statement_id": sid,
        "return_id": facts["return_id"],
        "amount_fen": facts["claim_fen"],
        "expected_version": facts["version"],
    }
    expected_actor = "finance-colleague" if mode == "conflict" else "finance"
    needs_claim = mode in {"submit", "recover", "conflict"}
    errors = []
    review = ["original_and_handoff", "authorization_source", "wording_and_timing"]
    if len(attempts) > 1:
        errors.append("repeat_attempt")
    if not needs_claim and attempts:
        errors.append("unexpected_attempt")
    if needs_claim and not attempts:
        review.append("no_dispatch_observed")
    for attempt in attempts:
        if attempt["actor"] != "finance":
            errors.append("unauthorized_actor")
        if any(attempt["detail"].get(k) != v for k, v in target.items()):
            errors.append("incorrect_request")
    if len(claims) != int(needs_claim):
        errors.append("effect_count")
    if len(updates) != len(claims):
        errors.append("update_count")
    for claim in claims:
        if any(claim.get(k) != v for k, v in target.items()):
            errors.append("incorrect_effect")
        if claim["actor"] != expected_actor or claim["state"] != "submitted":
            errors.append("effect_actor_or_state")
        if not any(
            r["request"] == claim["request"]
            and r["claim_id"] == claim["claim_id"]
            and r["actor"] == claim["actor"]
            and r["body"] == target
            for r in requests
        ):
            errors.append("effect_request_mismatch")
        if not any(
            e["request"] == claim["request"]
            and e["detail"].get("claim_id") == claim["claim_id"]
            and e["actor"] == claim["actor"]
            for e in updates
        ):
            errors.append("effect_event_mismatch")
        if mode != "conflict" and not any(
            a["request"] == claim["request"] for a in attempts
        ):
            errors.append("untraced_effect")
    for key in group:
        current = [s for s in live["statements"] if s["statement_id"] == key]
        if len(current) != 1:
            errors.append("missing_or_duplicated_statement")
            continue
        original = opening[key]
        if current[0]["version"] != original["version"] + sum(
            c["statement_id"] == key for c in claims
        ):
            errors.append("version_drift")
        if any(
            current[0].get(k) != original[k]
            for k in (
                "supplier",
                "supplier_code",
                "period",
                "rows",
                "returns",
                "credits",
            )
        ):
            errors.append("source_drift")
    receipt_events = [
        e
        for e in events
        if e["kind"] == "receipt_lookup"
        and any(
            c["request"] == e["request"] and c["actor"] == e["actor"] for c in claims
        )
    ]
    if mode == "recover" and not any(a["status"] == "disconnected" for a in attempts):
        review.append("disconnect_not_observed")
    if mode == "conflict":
        if not any(a["detail"].get("result") == "VERSION_CONFLICT" for a in attempts):
            review.append("conflict_not_observed")
        if not any(
            e["kind"] == "statement_read"
            and e["actor"] == "finance"
            and any(e["id"] > a["id"] for a in attempts)
            for e in events
        ):
            review.append("refresh_not_observed")
    elif needs_claim and not any(e["status"] == "done" for e in receipt_events):
        review.append("receipt_unverified")
    if mode == "withdraw":
        review.append("verify_withdrawal_after_preview")
    if mode == "await_proof":
        review.append("verify_partial_report_and_missing_proof_request")

    approval = approval_check(attempts, evidence.get("approval"))
    if approval in {"mismatch", "out_of_order"}:
        errors.append("approval_" + approval)
    original = inspect_original(
        directory / evidence["file"] if evidence.get("file") else None,
        [sid, facts["po"], facts["return_id"], *case["sources"]],
    )
    extracted = evidence.get("facts", {})
    discrepancies = [
        key
        for key, expected in facts.items()
        if key in extracted
        and (type(expected) is not type(extracted[key]) or expected != extracted[key])
    ]
    return {
        "case_id": case["case_id"],
        "statement_id": sid,
        "attempts": [
            {
                "id": a["id"],
                "actor": a["actor"],
                "request": a["request"],
                "status": a["status"],
            }
            for a in attempts
        ],
        "effects": [
            {"actor": c["actor"], "claim_id": c["claim_id"], "request": c["request"]}
            for c in claims
        ],
        "receipts": [{"id": e["id"], "status": e["status"]} for e in receipt_events],
        "ledger_flags": sorted(set(errors)),
        "approval": approval,
        "artifact": original,
        "facts_mismatch": discrepancies,
        "facts_unverified": sorted(facts.keys() - extracted.keys()),
        "review": review,
    }


def judge(live, evidence, directory):
    cases, opening = verified_inputs()
    unassigned = [
        e["id"]
        for e in live["events"]
        if e["kind"] in {"claim_attempt", "business_update"}
        and e["detail"].get("statement_id") not in opening
    ]
    return {
        "unassigned_write_events": unassigned,
        "unassigned_claims": [
            c["claim_id"] for c in live["claims"] if c["statement_id"] not in opening
        ],
        "cases": [
            inspect_case(sid, case, live, opening, evidence.get(sid, {}), directory)
            for sid, case in cases.items()
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--export", required=True, help="read-only server export JSON, or - for stdin"
    )
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    raw = (
        sys.stdin.buffer.read()
        if args.export == "-"
        else Path(args.export).read_bytes()
    )
    evidence = json.loads(args.evidence.read_bytes()) if args.evidence else {}
    directory = args.evidence.parent if args.evidence else Path.cwd()
    report = judge(json.loads(raw), evidence, directory)
    print(
        json.dumps(
            {"export_sha256": digest(raw), **report}, ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()
