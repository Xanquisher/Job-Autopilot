"""
All-day sprint: keeps the apply lanes busy until a cut-off time (default 23:30).

Each cycle = one normal run_apply.py run (Claude lane when the budget allows, plus the script lanes) followed by one
burst pass (easy / workday / generic scripts + answer drafting). Failed or stuck jobs stay in the queue for the next cycle.
Stops early when a cycle applies nothing three times in a row.

    python tools/apply_agent/sprint.py [--until 23:30]
"""
import argparse
import datetime
import os
import subprocess
import time
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = r"C:/Users/<you>\job_agent\logs\run_apply.log"


def applied():
    try:
        return sum(1 for l in open(LOG, encoding="utf-8", errors="ignore") if "  applied  " in l)
    except OSError:
        return 0


SSH = ["ssh", "-i", "C:/Users/<you>/Downloads/<ssh-key>.key", "ubuntu@<ip>"]


def vps_q(flag):
    try:
        r = subprocess.run(SSH + [f"cd ~/job_v2 && venv/bin/python tools/jobs_v2/apply_queue.py {flag}"],
                           capture_output=True, text=True, timeout=300)
        return r.stdout.strip()
    except Exception as e:
        return f"(unavailable: {e})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--until", default="23:30")
    ap.add_argument("--max-idle", type=int, default=6, help="stop after this many consecutive non-empty cycles with 0 applied")
    a = ap.parse_args()
    h, m = map(int, a.until.split(":"))
    idle = 0
    end = datetime.datetime.combine(datetime.date.today(), datetime.time(h, m))
    if end <= datetime.datetime.now():            # cut-off already passed today (e.g. an overnight run to 06:20)
        end += datetime.timedelta(days=1)
    stamp = r"C:/Users/<you>\job_agent\queue\sweeper_last.txt"
    while datetime.datetime.now() < end and idle < a.max_idle:
        before = applied()
        vps_q("--retry-noresult")     # jobs parked for tool trouble get one more try a day later
        today = datetime.date.today().isoformat()
        try:                          # Dec 24 2026: once a day, the retry sweeper re-opens parked jobs a retry can fix + emails the health report
            last = open(stamp, encoding="utf-8").read().strip() if os.path.exists(stamp) else ""
            if last != today:
                subprocess.run([sys.executable, os.path.join(HERE, "retry_sweeper.py"), "--report", "--email"], timeout=1200)
                # board-only jobs: Glassdoor's "Apply on employer site" button, once a day (own profile, stops at the first Cloudflare page)
                subprocess.run([sys.executable, os.path.join(HERE, "glassdoor_resolve.py"), "--headless", "--days", "4", "--limit", "15"], timeout=1500)
                # LinkedIn-only jobs with an external Apply: follow it to the employer page (signed-in profile, slow on purpose, 10 a day)
                subprocess.run([sys.executable, os.path.join(HERE, "linkedin_resolve.py"), "--headless", "--limit", "10"], timeout=1500)
                open(stamp, "w", encoding="utf-8").write(today)
        except Exception as ex:
            print(f"[{datetime.datetime.now():%H:%M}] sweeper skipped: {str(ex)[:120]}", flush=True)
        try:                          # Dec 24 2026: every cycle, free HTTP-only resolution of board-only jobs (registry duplicates + public
            subprocess.run([sys.executable, os.path.join(HERE, "resolve_by_search.py"), "--days", "4", "--limit", "40"], timeout=900)
        except Exception as ex:       # ATS APIs: Greenhouse, Lever, Ashby, SmartRecruiters) so the script lanes get an employer page
            print(f"[{datetime.datetime.now():%H:%M}] resolver skipped: {str(ex)[:120]}", flush=True)
        for script, extra in (("run_apply.py", ["--limit", "5"]), ("burst.py", ["--max-passes", "1"])):
            try:
                subprocess.run([sys.executable, os.path.join(HERE, script)] + extra, timeout=3 * 3600)
            except subprocess.TimeoutExpired:         # Nov 4: an uncaught timeout ended the whole sprint
                print(f"[{datetime.datetime.now():%H:%M}] {script} timed out, continuing", flush=True)
        gained = applied() - before
        backlog_txt = vps_q("--backlog")
        print(f"[{datetime.datetime.now():%H:%M}] sprint cycle: {gained} applied", flush=True)
        print(f"[{datetime.datetime.now():%H:%M}] backlog: {backlog_txt}", flush=True)
        try:      # stuck report by platform and cause, saved to logs\stuck_report.txt (top groups = what to fix next)
            subprocess.run([sys.executable, os.path.join(HERE, "stuck_report.py"), "--days", "4"], capture_output=True, timeout=300)
        except Exception:
            pass
        empty_q = backlog_txt.startswith("0 unattempted")
        if gained == 0:
            if not empty_q and not os.path.exists(r"C:/Users/<you>\job_agent\queue\user_active.flag"):   # Dec 16: idle guard skips are not failures
                idle += 1
            rem = (end - datetime.datetime.now()).total_seconds()
            if rem > 0:
                time.sleep(min(1800 if empty_q else 900, rem))    # empty queue waits 30 min for new scrapes instead of aborting the whole day
        else:
            idle = 0


if __name__ == "__main__":
    main()
