"""Run a 50-step synthetic delivery with the configured Messages endpoint.

Run with PULLA_BASE_URL, PULLA_MODEL and PULLA_API_KEY set for a test provider.
Only synthetic records are sent. Each request drafts one short Markdown file.
"""

import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from pulla.harness.model import model_from_environ
from pulla.work.declaration import load_pack
from pulla.work.registry import Registry
from pulla.work.service import WorkService


def verify(client):
    steps = [f"delivery_{n:02d}" for n in range(1, 51)]
    pack = load_pack(
        {
            "kind": "release_benchmark",
            "title": "Synthetic delivery verification",
            "goals": {"standard": "Deliver 50 reconciled statements"},
            "slots": [
                {
                    "id": s,
                    "label": s,
                    "description": "Reconcile the supplied record",
                    "kind": "delivery",
                    "expected_files": [s + ".md"],
                }
                for s in steps
            ],
            "routes": [
                {
                    "id": "standard",
                    "label": "Reconciliation",
                    "steps": steps,
                    "confirm": [],
                }
            ],
        }
    )
    with TemporaryDirectory() as directory:
        work = WorkService(Path(directory) / "work", Registry([pack]))
        actor = "sample-user"
        oid = work.open(
            actor, pack.kind, pack.title, {"goal": "standard"}, approved_goal="standard"
        )["order_id"]
        started = time.monotonic()
        for n, step in enumerate(steps, 1):
            source = f"SAMPLE-{n:04d}"
            base, adjustment = 1000 + n * 7, n + 3
            prompt = (
                f"Source {source}. Opening {base} units. Additional {adjustment} units. "
                "Write a short Markdown receipt. Include the exact source reference and the numeric closing balance without commas."
            )
            turn = client.complete(
                [{"role": "user", "content": prompt}],
                system="Return the requested receipt only. Use plain digits for quantities.",
                tools=[],
            )
            receipt = turn.text.strip()
            if source not in receipt or not re.search(
                rf"(?<!\d){base + adjustment}(?!\d)", receipt
            ):
                raise RuntimeError(f"Expected source and total missing at step {n}")
            work.put(
                actor, pack.kind, oid, step, uploads={step + ".md": receipt.encode()}
            )
        result = work.read(actor, pack.kind, oid)
        originals = sum(len(s["files"]) for s in result["steps"])
        if not result["goal_met"] or originals != len(steps):
            raise RuntimeError("The engine did not accept all 50 originals")
        return {
            "model": client.model,
            "requests": len(steps),
            "originals": originals,
            "goal_met": True,
            "elapsed_seconds": round(time.monotonic() - started, 1),
        }


if __name__ == "__main__":
    import os

    if os.environ.get("PULLA_DATABASE_URL"):
        raise SystemExit(
            "Unset PULLA_DATABASE_URL to run in an isolated temporary SQLite database"
        )
    model = model_from_environ()
    if not model:
        raise SystemExit("Configure a Messages endpoint before running this live check")
    print(json.dumps(verify(model)))
