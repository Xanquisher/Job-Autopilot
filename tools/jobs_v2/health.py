"""
Nightly health check for Job Tracker v2. Emails a report only when something needs attention
(use --always to send it anyway, --dry-run to print without emailing).

Checks over the last 24 hours:
  - hourly job runs: how many ran, gaps, duration, errors in the log
  - jobs added, and that none were older than the freshness window when added
  - repeats: the same job key appearing twice on the sheet
  - AI: jobs left "Unchecked", emails left unread because every AI provider was busy
  - email reader: runs, important events found, unmatched important emails
  - sheet: rows queued because the sheet was unreachable
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import config as C  # noqa: E402
from registry import Registry  # noqa: E402
import job_alert_digest as A  # noqa: E402

ET = ZoneInfo("America/New_York")
BASE = os.path.dirname(os.path.dirname(HERE))
LOGS = {"job runs": os.path.join(BASE, ".tmp", "v2.log"), "email reader": os.path.join(BASE, ".tmp", "email_reader.log"),
        "resume tailoring": os.path.join(BASE, ".tmp", "tailor.log")}


def log_errors(path, since_et):
    """Tracebacks / failures in the log section written since `since_et`."""
    if not os.path.exists(path):
        return ["log file missing"]
    out, active = [], False
    stamp = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) ET\]")
    for line in open(path, encoding="utf-8", errors="ignore"):
        m = stamp.match(line)
        if m:
            active = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=ET) >= since_et
        if active and re.search(r"Traceback|Error:|ABORT|unreachable|failed", line) and "ERROR - JobSpy" not in line:
            out.append(line.strip()[:160])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--always", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    env = A.load_env()
    reg = Registry()
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=24)
    since_et = since.astimezone(ET)
    issues, facts = [], []

    # --- hourly job runs
    runs = reg.db.execute("SELECT started, finished, collected, new, sent, notes FROM runs WHERE started >= ? ORDER BY started",
                          (since.isoformat(timespec="seconds"),)).fetchall()
    sent = sum(r["sent"] for r in runs)
    durations = [(datetime.fromisoformat(r["finished"]) - datetime.fromisoformat(r["started"])).total_seconds() / 60 for r in runs]
    facts.append(f"Job runs: {len(runs)} in 24h (expected ~24), {sent} jobs added, "
                 f"avg {sum(durations) / max(1, len(durations)):.1f} min, longest {max(durations, default=0):.1f} min")
    if len(runs) < 20:
        issues.append(f"Only {len(runs)} hourly job runs in the last 24h (expected ~24)")
    if durations and max(durations) > 40:
        issues.append(f"A job run took {max(durations):.0f} min (should be under ~15)")
    starts = [datetime.fromisoformat(r["started"]) for r in runs]
    gaps = [(b - a).total_seconds() / 3600 for a, b in zip(starts, starts[1:])]
    if gaps and max(gaps) > 2.5:
        issues.append(f"Gap of {max(gaps):.1f}h between job runs")
    stats = {}
    for r in runs:
        for k, v in json.loads(r["notes"] or "{}").items():
            if isinstance(v, int):
                stats[k] = stats.get(k, 0) + v
    facts.append("Skipped: " + ", ".join(f"{k} {v}" for k, v in sorted(stats.items())))
    unchecked = reg.db.execute("SELECT COUNT(*) FROM jobs WHERE fit='Unchecked' AND first_seen >= ?", (since.isoformat(),)).fetchone()[0]
    if unchecked:
        issues.append(f"{unchecked} job(s) added as 'Unchecked': every AI provider was busy or failing")
    if sent == 0 and len(runs) >= 20:
        issues.append("No jobs added in 24h. Check the sources (JobSpy blocked? feeds changed?)")

    # --- freshness: nothing older than the window when it was first added
    late = 0
    for r in reg.db.execute("SELECT posted_at, first_seen FROM jobs WHERE status='sent' AND first_seen >= ?", (since.isoformat(),)):
        if r["posted_at"] and datetime.fromisoformat(r["first_seen"]) - datetime.fromisoformat(r["posted_at"]) > timedelta(hours=C.FRESH_HOURS + 2):
            late += 1
    if late:
        issues.append(f"{late} job(s) were added after being posted more than {C.FRESH_HOURS}h earlier")

    # --- H-1B sponsor data (DOL LCA filings) must exist, or every job shows "Unknown - check"
    h1b_db = os.path.join(os.path.dirname(os.path.abspath(__file__)), "h1b.sqlite")
    if not os.path.exists(h1b_db):
        issues.append("H-1B sponsor database (h1b.sqlite) is missing: run h1b.py --build")
    elif time.time() - os.path.getmtime(h1b_db) > 200 * 86400:
        issues.append("H-1B sponsor data is over 6 months old: add the newest DOL LCA quarter to h1b_data/ and rebuild")

    # --- sheet: repeats + queued rows
    pending = reg.kv_get("pending_rows", [])
    if pending:
        issues.append(f"{len(pending)} row(s) waiting because the sheet was unreachable")
    try:
        import run as R
        keys = R.post_sheet(env, {"action": "keys", "tab": "All Jobs", "rows": []}).get("keys") or []
        dup = len(keys) - len(set(keys))
        facts.append(f"Sheet: {len(keys)} jobs on All Jobs")
        # The email reader matches against the registry, so every sheet row must be known there as 'sent'
        known = {r[0] for r in reg.db.execute("SELECT key FROM jobs WHERE status='sent'")}
        missing = set(keys) - known
        if missing:
            issues.append(f"{len(missing)} sheet job(s) unknown to the registry; the email reader can't match them "
                          f"(e.g. {sorted(missing)[0]})")
        if dup:
            issues.append(f"{dup} repeated job key(s) on the sheet")
        rows = R.post_sheet(env, {"action": "read", "tab": "All Jobs", "limit": 5000}).get("rows") or []
        if rows:
            h = rows[0]
            tc = [(r[h.index("Company")].lower(), re.sub(r"[^a-z0-9]", "", r[h.index("Job Title")].lower())) for r in rows[1:]]
            near = len(tc) - len(set(tc))
            if near:
                issues.append(f"{near} job(s) appear twice on the sheet with the same company + title")
    except Exception as e:
        issues.append(f"Could not read the v2 sheet: {e}")

    # --- email reader
    try:
        em = reg.db.execute("SELECT type, matched FROM emails WHERE processed >= ?", (since.isoformat(),)).fetchall()
        by = {}
        for r in em:
            by[r["type"]] = by.get(r["type"], 0) + 1
        facts.append("Emails read: " + (", ".join(f"{k} {v}" for k, v in sorted(by.items())) or "none"))
        unmatched = sum(1 for r in em if r["type"] in ("interview", "rejection", "offer", "assessment", "action_needed")
                        and r["matched"] in (None, "[]"))
        if unmatched:
            facts.append(f"{unmatched} important email(s) were for jobs not on the v2 sheet (applied elsewhere)")
    except Exception:
        facts.append("Emails read: email reader has not run yet")
    for name, path in LOGS.items():
        errs = log_errors(path, since_et)
        if errs:
            issues.append(f"{len(errs)} error line(s) in the {name} log, e.g. {errs[-1]}")
    busy = sum(1 for line in open(LOGS["email reader"], encoding="utf-8", errors="ignore")
               if "left for next run (AI busy)" in line and not line.strip().endswith("0 left for next run (AI busy)")) \
        if os.path.exists(LOGS["email reader"]) else 0
    if busy >= 3:
        issues.append(f"Email reader left emails unread {busy} times because the AI was busy")

    status = "OK" if not issues else f"{len(issues)} issue(s)"
    report = [f"Job Tracker v2 health, {datetime.now(ET):%a %b %d %I:%M %p} ET: {status}", ""]
    report += [f"⚠️ {i}" for i in issues] + ([""] if issues else []) + [f"• {f}" for f in facts]
    print("\n".join(report))
    reg.kv_set("health_last", {"at": now.isoformat(), "issues": issues})
    if not args.dry_run and (issues or args.always):
        html = "<div style='font-family:Arial,sans-serif;max-width:700px'>" + "".join(
            f"<p style='margin:4px 0'>{l}</p>" for l in report if l) + "</div>"
        subject = f"{'⚠️' if issues else '✅'} Job Tracker v2 health: {status}"
        print(A.send_email(env, subject, "\n".join(report), html)[1])


if __name__ == "__main__":
    main()
