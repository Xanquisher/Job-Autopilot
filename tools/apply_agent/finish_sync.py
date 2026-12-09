"""
Sync the applicant's ticks from the "Jobs to finish" page to the tracker sheet and the registry. Runs ON THE VPS (feed it JSON on stdin):

    echo '{"company|title": "applied", "other|title": "expired"}' | ssh VPS "cd ~/job_v2 && venv/bin/python -" < finish_sync.py   (see below)

Used by Claude: scp this file to /tmp/finish_sync.py and the JSON to /tmp/k.json, then
    cd ~/job_v2 && venv/bin/python /tmp/finish_sync.py < /tmp/k.json
applied -> sheet "Applied" (unless the sheet already shows applied / interview / offer / rejected) + registry applied
expired -> sheet "Skipped" with note "Expired (posting gone), per the applicant" + registry closed
Prints which keys were synced so Claude can set synced=true on the page's db documents.
"""
import json
import sqlite3
import sys

sys.path.insert(0, "tools/jobs_v2")
sys.path.insert(0, "tools")
import apply_queue as aq  # noqa: E402
import run as R  # noqa: E402

todo = json.loads(sys.stdin.read())
sheet = aq.sheet_statuses()
env = R.A.load_env()
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
done, notes = [], []
for k, kind in todo.items():
    if not c.execute("select 1 from jobs where key=?", (k,)).fetchone():
        notes.append((k, "not in registry"))
        continue
    cur = sheet.get(k, "")
    if kind == "applied":
        if cur not in ("applied", "interview", "offer", "rejected"):
            R.post_sheet(env, {"action": "set_status", "key": k, "status": "Applied",
                               "note": "Applied by hand after captcha (the applicant)"})
        aq.mark(k, "applied", "submitted by hand by the applicant")
    elif kind == "expired":
        if cur not in ("applied", "interview", "offer", "rejected"):
            R.post_sheet(env, {"action": "set_status", "key": k, "status": "Skipped",
                               "note": "Expired (posting gone), per the applicant"})
        aq.mark(k, "closed", "expired, reported by the applicant")
    else:
        notes.append((k, "unknown status " + str(kind)))
        continue
    done.append(k)
print(json.dumps({"synced": done, "notes": notes}))
