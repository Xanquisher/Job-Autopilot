"""
One-time portal sign-ins for the auto-apply agent.

The agent can't create accounts or type passwords, so jobs on Workday-style portals get stuck. This walks you
through them one company at a time: it opens the job in Chrome, you sign in (or register) once and let Chrome
save the password, press Enter, and the company's jobs go back in the queue for the next run.

    python tools/apply_agent/portal_signin.py            # all companies, sponsors first
    python tools/apply_agent/portal_signin.py --top 10   # just the first 10
    python tools/apply_agent/portal_signin.py --list     # show the list, open nothing
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import webbrowser

KEY = os.path.expanduser(os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"))
VPS = os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")
CHROME = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]


def vps(cmd):
    r = subprocess.run(["ssh", "-o", "ConnectTimeout=20", "-i", KEY, VPS, f"cd ~/job_v2 && {cmd}"],
                       capture_output=True, text=True, encoding="utf-8", timeout=300)
    if r.returncode:
        raise RuntimeError(r.stderr[-400:])
    return r.stdout


def open_in_chrome(url):
    exe = next((c for c in CHROME if os.path.exists(c)), None)
    if exe:
        subprocess.Popen([exe, url])
    else:
        webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    companies = json.loads(vps("venv/bin/python tools/jobs_v2/apply_queue.py --signin-list"))
    if a.top:
        companies = companies[:a.top]
    print(f"{len(companies)} companies need a one-time sign-in ({sum(len(c['keys']) for c in companies)} jobs)\n")
    for i, c in enumerate(companies, 1):
        print(f"{i:2d}. {c['company']}  ({len(c['keys'])} job{'s' if len(c['keys']) > 1 else ''}): {c['titles'][0]}")
    if a.list:
        return
    print("\nFor each one: sign in or register in the Chrome tab (same Chrome that has the Claude extension),")
    print("let Chrome save the password, then come back here.")
    print("Enter = done, s = skip this company, q = quit.\n")
    done = []
    for i, c in enumerate(companies, 1):
        print(f"[{i}/{len(companies)}] {c['company']}  {c['url']}")
        open_in_chrome(c["url"])
        ans = input("   signed in? (Enter / s / q): ").strip().lower()
        if ans == "q":
            break
        if ans == "s":
            continue
        done.append(c)
        print(vps("venv/bin/python tools/jobs_v2/apply_queue.py --requeue " + " ".join(shlex.quote(k) for k in c["keys"])).strip())
    print(f"\nDone. {sum(len(c['keys']) for c in done)} jobs from {len(done)} companies are back in the queue.")


if __name__ == "__main__":
    sys.exit(main())
