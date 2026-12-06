"""Content-addressed files on the application volume for PostgreSQL metadata."""

import os
import re
import tempfile


def path_for(db, sha):
    if not re.fullmatch("[0-9a-f]{64}", sha):
        raise ValueError("文件摘要无效")
    return db.path.parent / "objects" / sha[:2] / sha


def store(db, sha, body):
    path = path_for(db, sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
            tmp.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    return len(body)


def artifact_prefix(db, oid, sha, size):
    if hasattr(db, "raw"):
        if not db.execute(
            "SELECT 1 FROM artifact WHERE work_id=? AND sha=?", (oid, sha)
        ).fetchone():
            return None
        with path_for(db, sha).open("rb") as src:
            return (src.read(size),)
    return db.execute(
        "SELECT substr(bytes,1,?) FROM artifact WHERE work_id=? AND sha=?",
        (size, oid, sha),
    ).fetchone()
