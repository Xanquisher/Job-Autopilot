"""
Volume mode: run the free script lanes back to back until a full pass submits nothing new.
No Claude tokens (easy forms, Workday, generic forms are all script-applied). Stuck jobs stay marked and are not retried.

  python tools/apply_agent/burst.py            # until nothing more can be applied
  python tools/apply_agent/burst.py --max-passes 6
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = r"C:/Users/<you>\job_agent\logs\run_apply.log"
LOCK = r"C:/Users/<you>\job_agent\queue\run.lock"
PASSES = [["--easy-only", "--limit", "40"], ["--workday-only", "--all-roles", "--limit", "15"],
          ["--generic-only", "--limit", "20"]]


def applied_count():
    try:
        return sum(1 for l in open(LOG, encoding="utf-8", errors="ignore") if "  applied  " in l)
    except OSError:
        return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-passes", type=int, default=20)
    a = ap.parse_args()
    if os.environ.get("APPLY_MAIN_ONLY") == "1":     # Dec 12 2026: the script lanes cannot use the main profile
        print("main-profile mode: burst (script lanes) is off")
        return
    idle = 0
    for n in range(a.max_passes):
        before = applied_count()
        try:                                                 # one short Claude call drafts answers to questions the scripts could not answer
            subprocess.run([sys.executable, os.path.join(HERE, "draft_answers.py")], timeout=700)
        except Exception as ex:
            print("draft_answers skipped:", str(ex)[:80], flush=True)
        for flags in PASSES:
            while os.path.exists(LOCK):                      # a scheduled run is going: wait for it
                time.sleep(30)
            try:
                subprocess.run([sys.executable, os.path.join(HERE, "run_apply.py")] + flags, timeout=2400)
            except subprocess.TimeoutExpired:                # a hung portal must not hold the run lock for hours
                print("pass timed out, lock released", flush=True)
                if os.path.exists(LOCK):
                    os.remove(LOCK)
        gained = applied_count() - before
        print(f"pass {n + 1}: {gained} applied", flush=True)
        idle = idle + 1 if gained == 0 else 0
        if idle >= 2:
            break
    print("burst done")


if __name__ == "__main__":
    main()
