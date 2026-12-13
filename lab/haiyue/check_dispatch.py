"""Reconcile an exported warehouse count sheet against physical input lines."""

import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def check(raw, counts, details):
    pairs = defaultdict(list)
    waybills = defaultdict(set)
    totals = defaultdict(int)
    extra = set()
    with raw.open(encoding="utf-8-sig") as f:
        for i, line in enumerate(f, 1):
            row = json.loads(line)
            order, bill = row["order"], row["waybill"]
            seen = waybills[order]
            if seen and bill not in seen:
                extra.add(i)
            seen.add(bill)
            pairs[order, bill].append((i, row["qty"]))
            totals[order] += 1
    remaining = set(pairs)
    with counts.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            k = (r["订单号"], r["运单号"])
            remaining.remove(k)
            observed = [int(x) for x in r["原始行号"].split("、")]
            if (
                observed != [i for i, _ in pairs[k]]
                or int(r["记录数"]) != len(observed)
                or int(r["数量合计"]) != sum(q for _, q in pairs[k])
                or int(r["该订单不同运单数"]) != len(waybills[k[0]])
                or int(r["该订单总行数"]) != totals[k[0]]
            ):
                raise ValueError(k)
    if remaining:
        raise ValueError("Missing order waybill pairs")
    lines = {
        i: (k, q) for k, rows in pairs.items() if totals[k[0]] > 1 for i, q in rows
    }
    with details.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            n = int(r["原始行号"])
            if lines.pop(n) != ((r["订单号"], r["运单号"]), int(r["数量"])) or (
                r["计入重复发货"] == "是"
            ) != (n in extra):
                raise ValueError(n)
    if lines:
        raise ValueError("Missing exception lines")
    return dict(
        sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
        rows=sum(totals.values()),
        orders=len(totals),
        pairs=len(pairs),
        replays=sum(totals.values()) - len(pairs),
        extra_shipments=len(extra),
        extra_lines=sorted(extra),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for name in ["raw", "counts", "details"]:
        p.add_argument(name, type=Path)
    print(json.dumps(check(**vars(p.parse_args())), indent=2))
