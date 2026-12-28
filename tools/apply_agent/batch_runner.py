"""
Batch Auto-Apply Runner
Applies to direct ATS jobs (Greenhouse, Lever, Workday, and Generic web portals)
using the deterministic Playwright drivers without Claude token costs.

Usage:
    python tools/apply_agent/batch_runner.py --limit 3 --dry-run
    python tools/apply_agent/batch_runner.py --limit 5
"""
import argparse
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))

import greenhouse_apply
import lever_apply
import workday_apply
import ashby_apply
import jazzhr_apply

try:
    import generic_apply
except ImportError:
    generic_apply = None

WORKSPACE_RESUME = os.path.join(ROOT, "Job Docs", "resumes", "Applicant_Name_NetworkAdmin.pdf")
JOB_AGENT_RESUME = r"C:/Users/<you>\job_agent\files\Applicant_Name_Resume.pdf"
DEFAULT_RESUME = WORKSPACE_RESUME if os.path.exists(WORKSPACE_RESUME) else JOB_AGENT_RESUME

RESULTS_PATH = os.path.join(ROOT, ".tmp", "applied_batch_results.jsonl")

import sys
sys.path.insert(0, os.path.join(ROOT, "tools", "jobs_v2"))
from registry import Registry
from datetime import datetime, timezone


def mark_applied(key, outcome="applied", note=""):
    """Marks a job key as applied in the local registry memory and results tracker
    so Claude Code never attempts to re-apply to the same job."""
    try:
        reg = Registry()
        attempted = reg.kv_get("auto_apply", {})
        attempted[key] = {
            "outcome": outcome,
            "note": note[:500],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        reg.kv_set("auto_apply", attempted)
        reg.set_status(key, "applied", note[:100])
        reg.db.commit()
    except Exception as ex:
        print(f"  [registry memory warning] could not mark {key}: {ex}")

    # Write to local tracking files
    line = json.dumps({"key": key, "outcome": outcome, "notes": note, "at": datetime.now(timezone.utc).isoformat()})
    for p in (RESULTS_PATH, os.path.join(ROOT, ".tmp", "results.jsonl"), r"C:/Users/<you>\job_agent\queue\results.jsonl"):
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    # Post to Google Sheet webhook
    try:
        import job_alert_digest as A
        import run as R
        env = A.load_env()
        payload = {
            "action": "set_status",
            "key": key,
            "status": "Applied" if outcome in ("applied", "ready") else outcome.capitalize(),
            "note": f"Applied via Antigravity ({datetime.now():%b %d}): {note}"[:300],
        }
        R.post_sheet(env, payload)
        print(f"  [sheet sync] updated My Status to '{payload['status']}' on Google Sheet for {key}")
    except Exception:
        pass

WORKDAY_RX = re.compile(r"myworkdayjobs\.com", re.I)
GREENHOUSE_RX = re.compile(r"greenhouse\.io|grnh\.se", re.I)
LEVER_RX = re.compile(r"jobs\.lever\.co", re.I)
ASHBY_RX = re.compile(r"jobs\.ashbyhq\.com|ashbyhq\.com", re.I)
JAZZHR_RX = re.compile(r"applytojob\.com", re.I)
OTHER_ATS_RX = re.compile(r"workable\.com|pinpointhq\.com|betterteam\.com|bamboohr\.com|"
                          r"smartrecruiters\.com|icims\.com|taleo\.net|jobvite\.com|oraclecloud\.com|adp\.com|"
                          r"paycom|paycor|rippling\.com|recruitee\.com", re.I)


def load_candidate_jobs(limit=10):
    q_file = os.path.join(ROOT, ".tmp", "q_all.json")
    if not os.path.exists(q_file):
        return []
    with open(q_file, encoding="utf-8") as f:
        all_jobs = json.load(f)

    try:
        reg = Registry()
        attempted = reg.kv_get("auto_apply", {})
    except Exception:
        attempted = {}

    cands = []
    for j in all_jobs:
        k = j.get("key", f"{j.get('company')}|{j.get('title')}")
        if k in attempted and attempted[k].get("outcome") in ("applied", "skipped", "ready", "closed"):
            continue
        u = j.get("employer_url") or j.get("board_url") or ""
        if not u:
            continue
        prio = 2
        if GREENHOUSE_RX.search(u) or LEVER_RX.search(u) or ASHBY_RX.search(u) or JAZZHR_RX.search(u):
            prio = 0
        elif WORKDAY_RX.search(u):
            prio = 1
        elif OTHER_ATS_RX.search(u):
            prio = 2
        else:
            continue
        cands.append((prio, j))

    cands.sort(key=lambda x: x[0])
    return [j for _, j in cands[:limit]]


def apply_job(job, resume_pdf, dry_run=True, headless=True):
    url = job.get("employer_url") or job.get("board_url")
    title = job.get("title", "Unknown")
    co = job.get("company", "Unknown")
    jd = job.get("job_description", "")
    key = job.get("key", f"{co}|{title}")

    print(f"\n[{time.strftime('%H:%M:%S')}] Processing: {co} | {title}")
    print(f"  URL: {url}")

    res = None
    channel = "unknown"

    if GREENHOUSE_RX.search(url):
        channel = "greenhouse"
        res = greenhouse_apply.apply(url, resume_pdf, jd, dry_run=dry_run, headless=headless)
    elif LEVER_RX.search(url):
        channel = "lever"
        res = lever_apply.apply(url, resume_pdf, jd, dry_run=dry_run, headless=headless)
    elif ASHBY_RX.search(url):
        channel = "ashby"
        res = ashby_apply.apply(url, resume_pdf, jd, dry_run=dry_run, headless=headless)
    elif JAZZHR_RX.search(url):
        channel = "jazzhr"
        res = jazzhr_apply.apply(url, resume_pdf, jd, dry_run=dry_run, headless=headless)
    elif WORKDAY_RX.search(url):
        channel = "workday"
        res = workday_apply.apply(url, resume_pdf, jd, dry=dry_run, headless=headless)
    elif OTHER_ATS_RX.search(url) and generic_apply:
        channel = "generic"
        res = generic_apply.apply(url, resume_pdf, jd, dry=dry_run, headless=headless)
    else:
        return {"key": key, "outcome": "skipped", "notes": "No matching ATS driver", "channel": channel, "url": url}

    res["key"] = key
    res["channel"] = channel
    res["company"] = co
    res["title"] = title
    res["url"] = url
    print(f"  Outcome: {res.get('outcome', 'unknown').upper()} | {res.get('notes', '')[:100]}")
    if res.get("outcome") in ("applied", "ready", "skipped", "closed"):
        mark_applied(key, res.get("outcome"), res.get("notes", ""))
    return res


def main():
    parser = argparse.ArgumentParser(description="Batch auto-apply runner.")
    parser.add_argument("--limit", type=int, default=3, help="Max jobs to process (default: 3)")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Fill form but do not click submit")
    parser.add_argument("--visible", action="store_true", help="Run browser in visible mode (not headless)")
    parser.add_argument("--resume", default=DEFAULT_RESUME, help="Path to resume PDF")
    args = parser.parse_args()

    if not os.path.exists(args.resume):
        sys.exit(f"Resume PDF not found: {args.resume}")

    jobs = load_candidate_jobs(limit=args.limit)
    if not jobs:
        print("No direct ATS jobs found in queue.")
        return

    mode = "DRY RUN (fills forms, tests fields, skips final submit)" if args.dry_run else "LIVE SUBMISSION (submits applications)"
    print(f"Starting batch runner: {len(jobs)} jobs | Mode: {mode}")
    print(f"Resume: {args.resume}")

    os.makedirs(os.path.dirname(RESULTS_PATH), exist_ok=True)
    results = []

    for j in jobs:
        try:
            r = apply_job(j, args.resume, dry_run=args.dry_run, headless=not args.visible)
            results.append(r)
            with open(RESULTS_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(r) + "\n")
        except Exception as ex:
            print(f"  Error processing {j.get('company')}: {ex}")

    applied = sum(1 for r in results if r.get("outcome") == "applied")
    ready = sum(1 for r in results if r.get("outcome") == "ready")
    stuck = sum(1 for r in results if r.get("outcome") == "stuck")
    closed = sum(1 for r in results if r.get("outcome") == "closed")

    print("\n--- Batch Run Summary ---")
    print(f"Total processed: {len(results)}")
    print(f"Applied: {applied} | Ready: {ready} | Stuck: {stuck} | Closed: {closed}")
    print(f"Results written to: {RESULTS_PATH}")


if __name__ == "__main__":
    main()
