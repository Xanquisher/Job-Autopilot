"""
Daily list of untouched job-board jobs (LinkedIn / Glassdoor / Indeed) for Antigravity.

Pulls from the VPS registry every sheet job from the last N days that has no apply attempt and whose link is a job
board, newest first, and writes queue/board_jobs.md. Antigravity opens each one in the signed-in browser, finds the
employer apply link, and saves it with:  apply_queue.py --set-url KEY URL   (run on the VPS, see AGENT_SYNC.md section 11)

    python tools/apply_agent/board_list.py [--days 3]
"""
import argparse
import json
import os
import subprocess

HOME = os.path.expanduser("~/job_agent")
SSH = ["ssh", "-i", os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"), os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")]
REMOTE = r'''cd ~/job_v2 && venv/bin/python - <<'EOF'
import sqlite3, json, datetime
from urllib.parse import urlparse
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
aa = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
cut = (datetime.date.today() - datetime.timedelta(days=DAYS)).isoformat()
out = []
for k, t, co, u, fs, d in c.execute("select key,title,company,url,first_seen,data from jobs where status='sent' and first_seen>=? order by first_seen desc", (cut,)):
    if k in aa:
        continue
    try:
        dd = json.loads(d or "{}")
    except Exception:
        dd = {}
    link = dd.get("direct_url") or u or ""
    host = urlparse(link).netloc.replace("www.", "")
    if any(b in host for b in ("linkedin.com", "glassdoor.com", "indeed.com")):
        out.append({"key": k, "company": co, "title": t, "board": host, "url": link, "seen": fs[:10]})
print(json.dumps(out))
EOF'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3)
    a = ap.parse_args()
    r = subprocess.run(SSH + [REMOTE.replace("DAYS", str(a.days))], capture_output=True, text=True, encoding="utf-8")
    rows = json.loads(r.stdout.strip().splitlines()[-1])
    path = os.path.join(HOME, "queue", "board_jobs.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Untouched board jobs ({len(rows)}), newest first\n\n")
        for x in rows:
            f.write(f"- KEY `{x['key']}` | {x['company']} | {x['title']} | {x['board']} | {x['seen']}\n  {x['url']}\n")
    print(f"{len(rows)} jobs -> {path}")


if __name__ == "__main__":
    main()
