"""Precision metrics per field over labelled fixtures (honest, reproducible).

Usage: python -m extraction.evaluate [fixtures.json ...]
Fixture format: [{id, lines, expected:{store,date,subtotal,hst,gst,pst,total,items[]}}]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .parser import parse_receipt

FIELDS = ["store", "date", "subtotal", "hst", "gst", "pst", "total"]


def _close(a, b):
    return a is not None and b is not None and abs(float(a) - float(b)) <= 0.02


def evaluate(fixtures: list) -> dict:
    hits = {f: 0 for f in FIELDS}
    present = {f: 0 for f in FIELDS}
    item_hits = item_present = exact = review = 0
    for fx in fixtures:
        exp, r = fx["expected"], parse_receipt(fx["lines"])
        got = {"store": r.store.value, "date": r.date.value, "subtotal": r.subtotal.value,
               "total": r.total.value,
               **{k.lower(): (r.taxes[k].value if k in r.taxes else None)
                  for k in ("HST", "GST", "PST")}}
        all_ok = True
        for f in FIELDS:
            if exp.get(f) is None:
                continue
            present[f] += 1
            ok = _close(got[f], exp[f]) if isinstance(exp[f], (int, float)) else got[f] == exp[f]
            hits[f] += ok
            all_ok &= bool(ok)
        for ei in exp.get("items", []):
            item_present += 1
            ok = any(_close(gi.line_total, ei["line_total"])
                     and gi.description.lower() == ei["description"].lower() for gi in r.items)
            item_hits += ok
            all_ok &= ok
        exact += bool(all_ok)
        review += r.status == "needs_review"
    n = len(fixtures) or 1
    return {
        "receipts": len(fixtures),
        "field_accuracy": {f: (round(hits[f] / present[f], 4) if present[f] else None)
                           for f in FIELDS},
        "item_accuracy": round(item_hits / item_present, 4) if item_present else None,
        "fully_correct_rate": round(exact / n, 4),
        "needs_review_rate": round(review / n, 4),
    }


def main(paths):
    fixtures = []
    for p in paths:
        fixtures += json.loads(Path(p).read_text())
    print(json.dumps(evaluate(fixtures), indent=2))


if __name__ == "__main__":
    main(sys.argv[1:] or ["tests_eval/fixtures/synthetic_canadian.json"])
