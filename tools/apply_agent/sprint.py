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
LOG = os.path.expanduser(r"~\job_agent\logs\run_apply.log")


def applied():
    try:
        return sum(1 for l in open(LOG, encoding="utf-8", errors="ignore") if "  applied  " in l)
    except OSError:
        return 0


SSH = ["ssh", "-i", os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"), os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")]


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
    ap.add_argument("--max-idle", type=int, default=3, help="stop after this many cycles in a row with 0 applied")
    a = ap.parse_args()
    h, m = map(int, a.until.split(":"))
    idle = 0
    end = datetime.datetime.combine(datetime.date.today(), datetime.time(h, m))
    if end <= datetime.datetime.now():            # cut-off already passed today (e.g. an overnight run to 06:20)
        end += datetime.timedelta(days=1)
    while datetime.datetime.now() < end and idle < a.max_idle:
        before = applied()
        vps_q("--retry-noresult")     # jobs parked for tool trouble get one more try a day later
        for script, extra in (("run_apply.py", ["--limit", "5"]), ("burst.py", ["--max-passes", "1"])):
            try:
                subprocess.run([sys.executable, os.path.join(HERE, script)] + extra, timeout=3 * 3600)
            except subprocess.TimeoutExpired:         # Nov 4: an uncaught timeout ended the whole sprint
                print(f"[{datetime.datetime.now():%H:%M}] {script} timed out, continuing", flush=True)
        gained = applied() - before
        print(f"[{datetime.datetime.now():%H:%M}] sprint cycle: {gained} applied", flush=True)
        print(f"[{datetime.datetime.now():%H:%M}] backlog: {vps_q('--backlog')}", flush=True)
        try:      # stuck report by platform and cause, saved to logs\stuck_report.txt (top groups = what to fix next)
            subprocess.run([sys.executable, os.path.join(HERE, "stuck_report.py"), "--days", "4"], capture_output=True, timeout=300)
        except Exception:
            pass
        idle = idle + 1 if gained == 0 else 0
        if gained == 0:
            time.sleep(900)    # nothing new: wait 15 min before the next cycle instead of hammering the same stuck jobs


if __name__ == "__main__":
    main()
