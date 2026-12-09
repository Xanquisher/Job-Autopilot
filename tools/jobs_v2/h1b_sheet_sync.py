"""
Backfill H-1B sponsor labels on the v2 sheet and (re)build the "H-1B Sponsors" tab.

Rows found before the H-1B module (label "Known sponsor" / "Unknown - check") get the new label and
their Fit Score + bonus. Rows that already carry a new-style label only get a refreshed label, so the
bonus is never added twice and this is safe to re-run (e.g. after a quarterly h1b.py --build).

    python tools/jobs_v2/h1b_sheet_sync.py --dry-run   # show what would change
    python tools/jobs_v2/h1b_sheet_sync.py
"""
import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import h1b  # noqa: E402
import run as R  # noqa: E402

NEW_STYLE = ("CAP-EXEMPT", "Sponsors", "No H-1B filings found")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    env = R.A.load_env()
    res = R.post_sheet(env, {"action": "read", "tab": "All Jobs", "limit": 10000})
    rows = res.get("rows") or []
    head, body = rows[0], rows[1:]
    ix = {h: i for i, h in enumerate(head)}
    updates, kinds = {}, Counter()
    for r in body:
        key, company, label_now = r[ix["Key"]], r[ix["Company"]], r[ix["H1B Sponsor"]]
        if not key:
            continue
        label, bonus = h1b.label(company)
        if label_now.startswith(NEW_STYLE):
            updates[key] = [label, ""]               # score already includes the bonus
        else:
            try:
                score = max(0, min(100, int(float(r[ix["Fit Score"]])) + bonus))
            except ValueError:
                score = ""
            updates[key] = [label, score]
        kinds[label.split(":")[0].split(" (")[0].split(" |")[0]] += 1
    print(f"{len(body)} rows on All Jobs; labels: {dict(kinds)}")
    print(f"qualifying for the H-1B Sponsors tab: {sum(v[0].startswith(('CAP-EXEMPT', 'Sponsors')) for v in updates.values())}")
    if a.dry_run:
        return
    out = R.post_sheet(env, {"action": "h1b_sync", "updates": updates})
    print(out.get("report") or out)


if __name__ == "__main__":
    main()
