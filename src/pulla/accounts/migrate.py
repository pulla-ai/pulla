"""Move legacy <data>/sessions/<id> working directories to accounts/<actor>/sessions/<id>.

Idempotent: rows that already point into accounts/ are skipped, so it is safe to
run on every start (HarnessApp does) or by hand:

    uv run python -m pulla.accounts.migrate --data var/pulla [--dry-run]

Per session: take a manifest (relative path -> size, sha256) of the old
directory, rename (same file system) or copy it to the new place, compare the
manifest of the new directory, and only then update chat_session.workspace.
If anything differs the old directory is left untouched and the row is not
changed. Workspaces the user pointed elsewhere (set_workspace) are left alone.
Directories under <data>/sessions with no row are reported, never moved.
A JSON report is appended to accounts/.migrations.log.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pulla.persist import connect, postgres_enabled, table_columns
from datetime import UTC, datetime
from pathlib import Path

from pulla.accounts.paths import (
    accounts_root,
    account_session_dir,
    ensure_account,
)


def manifest(root: Path) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    root = Path(root)
    for base, dirs, names in os.walk(root, followlinks=False):
        for name in [*names, *[d for d in dirs if os.path.islink(os.path.join(base, d))]]:
            full = Path(base) / name
            rel = full.relative_to(root).as_posix()
            if full.is_symlink():
                out[rel] = (0, "link:" + os.readlink(full))
                continue
            digest = hashlib.sha256()
            with open(full, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            out[rel] = (full.stat().st_size, digest.hexdigest())
        for d in list(dirs):
            if os.path.islink(os.path.join(base, d)):
                dirs.remove(d)
        rel_dir = Path(base).relative_to(root).as_posix()
        if rel_dir != "." and not names and not dirs:
            out[rel_dir + "/"] = (0, "dir")
    return out


def _resolve(path_text: str, data_dir: Path, cwd: Path) -> Path:
    raw = Path(path_text).expanduser()
    if raw.is_absolute():
        return raw.resolve()
    # Older rows stored paths relative to the server cwd (e.g. var/pulla/sessions/<id>).
    first = (cwd / raw).resolve()
    if first.exists():
        return first
    return (data_dir.parent.parent / raw).resolve() if (data_dir.parent.parent / raw).exists() else first


def migrate(data_dir, *, db_path=None, dry_run: bool = False, cwd=None) -> dict:
    data_dir = Path(data_dir).resolve()
    db_path = Path(db_path) if db_path else data_dir / "harness.sqlite"
    cwd = Path(cwd).resolve() if cwd else Path.cwd().resolve()
    legacy = data_dir / "sessions"
    report = {
        "at": datetime.now(UTC).isoformat(),
        "dry_run": dry_run,
        "moved": [],
        "skipped": [],
        "failed": [],
        "orphans": [],
    }
    if not postgres_enabled() and not db_path.exists():
        return report
    db = connect(db_path)
    try:
        if not table_columns(db, "chat_session"):
            return report
        rows = db.execute("SELECT id, actor, workspace FROM chat_session").fetchall()
        known = set()
        for session_id, actor, workspace in rows:
            known.add(session_id)
            try:
                target = account_session_dir(data_dir, actor, session_id)
            except ValueError as exc:
                report["failed"].append({"id": session_id, "reason": str(exc)})
                continue
            current = _resolve(workspace or "", data_dir, cwd) if workspace else None
            if current is not None and (current == target or accounts_root(data_dir) in current.parents):
                report["skipped"].append({"id": session_id, "reason": "already migrated"})
                continue
            is_legacy = current is not None and current.parent == legacy
            if current is not None and not is_legacy and current != legacy:
                report["skipped"].append({"id": session_id, "reason": "custom workspace", "path": str(current)})
                continue
            if current is None or current == legacy or not current.exists():
                # Nothing on disk (or a placeholder row): just point the row at the new place.
                if not dry_run:
                    ensure_account(data_dir, actor)
                    target.mkdir(parents=True, exist_ok=True)
                    (target / ".pulla").mkdir(exist_ok=True)
                    db.execute("UPDATE chat_session SET workspace = ? WHERE id = ?", (str(target), session_id))
                    db.commit()
                report["moved"].append({"id": session_id, "actor": actor, "from": str(current) if current else "", "to": str(target), "files": 0, "bytes": 0, "note": "no old directory"})
                continue
            before = manifest(current)
            entry = {
                "id": session_id,
                "actor": actor,
                "from": str(current),
                "to": str(target),
                "files": sum(1 for k, v in before.items() if v[1] not in {"dir"}),
                "bytes": sum(v[0] for v in before.values()),
            }
            if dry_run:
                report["moved"].append(entry | {"note": "dry run"})
                continue
            if target.exists() and any(target.iterdir()):
                report["failed"].append(entry | {"reason": "target exists and is not empty"})
                continue
            ensure_account(data_dir, actor)
            if target.exists():
                target.rmdir()
            try:
                os.rename(current, target)
                how = "rename"
            except OSError:
                shutil.copytree(current, target, symlinks=True)
                how = "copy"
            after = manifest(target)
            if after != before:
                if how == "rename":
                    os.rename(target, current)
                else:
                    shutil.rmtree(target, ignore_errors=True)
                report["failed"].append(entry | {"reason": "manifest mismatch, rolled back"})
                continue
            if how == "copy":
                shutil.rmtree(current)
            db.execute("UPDATE chat_session SET workspace = ? WHERE id = ?", (str(target), session_id))
            db.commit()
            report["moved"].append(entry | {"how": how, "verified": True})
        if legacy.is_dir():
            for child in sorted(legacy.iterdir()):
                if child.name not in known:
                    report["orphans"].append(str(child))
    finally:
        db.close()
    if not dry_run and (report["moved"] or report["failed"]):
        log = accounts_root(data_dir)
        log.mkdir(parents=True, exist_ok=True)
        with open(log / ".migrations.log", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Move session folders into accounts/<actor>/sessions/")
    parser.add_argument("--data", default="var/pulla")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    report = migrate(args.data, dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
