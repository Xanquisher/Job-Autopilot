"""
Builds the ONE "Jobs to finish by hand" page (Claude's list; supersedes finish_list.py's page).

    python tools/apply_agent/finish_page.py [--days 7] [--out PATH]

Pulls the stuck jobs that need the applicant's hands from the VPS registry (captcha / human check, and a few that need his own
answer), drops any the sheet already shows as done, and writes an HTML page with two boxes per job: Applied and Expired.
The page keeps its ticks in the artifact's db (collection "done", doc id = key with "|" turned into "__"), so republishing
the page with new jobs never loses a tick. Publish to https://claude.ai/artifact/LfFi2dWREyJb5oeL5aERuK (capabilities db).
Sync (done by Claude on request): applied -> sheet Applied + registry applied; expired -> sheet Skipped + registry closed.
"""
import argparse
import html
import json
import subprocess
from datetime import datetime

SSH = ["ssh", "-i", "C:/Users/<you>/Downloads/<ssh-key>.key", "ubuntu@<ip>"]
REMOTE = r'''
import sqlite3, json, datetime as d, re, sys
sys.path.insert(0, "tools/jobs_v2"); sys.path.insert(0, "tools")
import apply_queue as aq
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
v = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
sheet = aq.sheet_statuses()
cut = (d.datetime.utcnow() - d.timedelta(days=%d)).isoformat()
CAP = re.compile(r"captcha|turnstile|not a robot|verify you are human|human check|human-verification", re.I)
NEED = re.compile(r"faith|ssn|last 6 digits|driver|attest|not answered|radio|your call|decide", re.I)
READY = re.compile(r"filled|review page|reached (the )?review|attached|uploaded|only (the )?captcha|form (is )?complete|screener answered|submit (is |stays )?disabled", re.I)
seen, out = set(), []
for k, x in sorted(v.items(), key=lambda kv: kv[1].get("at", ""), reverse=True):
    n = x.get("note") or ""
    if x["outcome"] != "stuck" or x.get("at", "") < cut:
        continue
    cap, need = bool(CAP.search(n)), bool(NEED.search(n))
    if not (cap or need) or sheet.get(k, "") in ("applied", "skipped", "rejected", "interview", "offer"):
        continue
    r = c.execute("select company,title,url,data,status,location,score from jobs where key=?", (k,)).fetchone()
    if not r or r[4] != "sent" or aq.NO_AUTH.search((r[1] or "") + " " + n):
        continue
    sig = re.sub(r"[^a-z0-9]", "", (r[0] + r[1]).lower())[:40]
    if sig in seen:
        continue
    seen.add(sig)
    dd = json.loads(r[3] or "{}")
    link = (dd.get("direct_url") or dd.get("apply") or r[2] or "").split()
    sec = "need" if (need and not cap) else ("ready" if READY.search(n) else "blocked")
    if re.search(r"professor|program chair|\bdirector\b|\bmanager\b|\bchief\b|hyderabad|india|\bpvt\b|private limited", (r[1] or "") + " " + (r[0] or "") + " " + (r[5] or ""), re.I):
        continue
    core = bool(re.search(r"network|data ?cent|systems? (admin|eng)|infrastructure|\bnoc\b|sysadmin", r[1] or "", re.I))
    out.append(dict(key=k, company=r[0], title=r[1], loc=r[5] or "", url=link[0] if link else "", sec=sec,
                    note=re.sub(r"^stuck via \w+: ", "", n)[:130],
                    pri=[0 if core else 1, aq.tier(dd.get("h1b")), -(r[6] or 0)]))
# Dec 3: best first (core network/systems titles, then sponsors, then score); Google allows only 3 applications a month
out.sort(key=lambda o: o["pri"])
g = 0
keep = []
for o in out:
    if o["key"].startswith("google|"):
        g += 1
        if g > 3:
            continue
    keep.append(o)
print(json.dumps(keep))
'''

SECTIONS = [("ready", "Form already filled", "The auto-apply run filled these in; the captcha is usually the only step left."),
            ("blocked", "Blocked earlier", "Stopped at a human check before or during the form. Expect to fill more by hand."),
            ("need", "Needs your own answer", "Faith, ID or other questions I never answer for you. Your call whether to apply.")]
CSS = """.lanes{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin:0 0 8px}.lane{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}.lane h3{font-size:15px;margin:0 0 6px}.lane ul{margin:0;padding-left:18px;color:var(--mut);font-size:14px}.lane b{color:var(--fg)}
:root{--bg:#f6f7f9;--fg:#1c2330;--mut:#5d6778;--line:#dde1e8;--card:#fff;--acc:#1f5fbf;--ok:#2d7a46;--ex:#a05a12}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#141a24;--fg:#e6e9ef;--mut:#9aa4b5;--line:#2a3445;--card:#1b2331;--acc:#7fb0ff;--ok:#6fcf8f;--ex:#e0a45a;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#141a24;--fg:#e6e9ef;--mut:#9aa4b5;--line:#2a3445;--card:#1b2331;--acc:#7fb0ff;--ok:#6fcf8f;--ex:#e0a45a;color-scheme:dark}
body{background:var(--bg);color:var(--fg);font:15px/1.5 Inter,system-ui,sans-serif;margin:0;padding-block:24px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
main{max-width:1000px;margin:0 auto}h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:26px 0 4px}
p{color:var(--mut);margin:0 0 10px;max-width:68ch}.bar{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin:0 0 12px;font-weight:600}
.w{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}
table{border-collapse:collapse;width:100%;min-width:640px}th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--mut)}tr:last-child td{border-bottom:0}
.t{color:var(--mut)}.n{font-size:13px;color:var(--mut)}.c{width:70px;text-align:center}
input[type=checkbox]{width:22px;height:22px}.ap{accent-color:var(--ok)}.ex{accent-color:var(--ex)}
tr.done{opacity:.5}tr.done b{text-decoration:line-through}.sy{color:var(--ok);font-weight:600}
a{color:var(--acc);font-weight:600}label{font-weight:400;color:var(--mut)}#st{font-weight:400;color:var(--mut);font-size:13px}"""
JS = """(function(){
var rows=[].slice.call(document.querySelectorAll("tbody tr")),hide=document.getElementById("hide"),st=document.getElementById("st");
var state={},db=null,local={};
function paint(){var a=0,e=0;rows.forEach(function(r){var s=state[r.dataset.id],kind=s?(s.status==="expired"?"expired":"applied"):"";
if(kind==="applied")a++;if(kind==="expired")e++;r.classList.toggle("done",!!kind);
r.querySelector(".ap").checked=kind==="applied";r.querySelector(".ex").checked=kind==="expired";
r.querySelector(".sy").textContent=(s&&s.synced)?"Sheet updated":"";r.hidden=!!kind&&hide.checked});
document.getElementById("cnt").textContent=a+" applied, "+e+" expired, "+(rows.length-a-e)+" to do"}
function save(r,kind,on){if(!db){st.textContent="Not connected, ticks were not saved.";paint();return}
var ref=db.doc("done/"+r.dataset.id);
(on?ref.set({key:r.dataset.key,status:kind,at:new Date().toISOString()}):ref.delete()).catch(function(){st.textContent="Could not save. Try again."})}
rows.forEach(function(r){r.querySelector(".ap").addEventListener("change",function(e){save(r,"applied",e.target.checked)});
r.querySelector(".ex").addEventListener("change",function(e){save(r,"expired",e.target.checked)})});
hide.addEventListener("change",paint);paint();
if(window.claude&&claude.use){claude.use("db").then(function(d){if(!d){st.textContent="Ticks cannot be saved here.";return}
db=d;var t=setTimeout(function(){st.textContent="Saved ticks may be out of date."},10000);
db.collection("done").onSnapshot(function(snap){clearTimeout(t);st.textContent="";state={};snap.docs.forEach(function(x){state[x.id]=x.data()});paint()},
function(){clearTimeout(t);st.textContent="Could not load saved ticks."})}).catch(function(){})}
})();"""

LANES = """<h2>Today's plan: three lanes on the stuck jobs</h2>
<div class="lanes">
<div class="lane"><h3>Claude</h3><ul><li><b>54 requeued</b> (sign-in, upload, easy apply): the next apply runs retry them</li><li>Fix script bugs that block conversion</li><li>Sync your ticks to the sheet and registry when you say "sync"</li></ul></div>
<div class="lane"><h3>Antigravity</h3><ul><li>Find employer pages for the <b>16 no-link jobs</b> (aggregators, Glassdoor buttons)</li><li>Easy Apply step-3 wizard fix</li><li>Re-check old stuck jobs whose site is back up</li><li>Logs each cycle in AGENT_SYNC.md</li></ul></div>
<div class="lane"><h3>You (tonight 8 to 10 PM)</h3><ul><li>The jobs below are <b>sorted best first</b>: core network and systems roles, then sponsors, then fit score. About 3 minutes each, so the top 40 fit in two hours</li><li>Google is capped at 3 a month, so only 3 Google jobs are listed</li><li>Tick Applied or Expired on each</li></ul></div>
</div>"""


def row(o, i):
    did = o["key"].replace("|", "__")
    link = f'<a href="{html.escape(o["url"])}" target="_blank" rel="noopener">Open</a>' if o["url"] else ""
    src = "Indeed" if "indeed.com" in o["url"] else "Glassdoor" if "glassdoor" in o["url"] else "Employer site"
    return (f'<tr data-id="{html.escape(did)}" data-key="{html.escape(o["key"])}">'
            f'<td class="c"><input type="checkbox" class="ap" aria-label="Applied" id="a{i}"></td>'
            f'<td class="c"><input type="checkbox" class="ex" aria-label="Expired" id="e{i}"></td>'
            f'<td><b>{html.escape(o["company"])}</b><br><span class="t">{html.escape(o["title"])}</span><br>'
            f'<span class="n">{html.escape(o["loc"])}</span></td>'
            f'<td class="n">{src}<br>{html.escape(o["note"])}<br><span class="sy"></span></td><td>{link}</td></tr>')


def build(jobs):
    body, i = "", 0
    for sec, title, blurb in SECTIONS:
        items = [o for o in jobs if o["sec"] == sec]
        if not items:
            continue
        rows = ""
        for o in items:
            rows += row(o, i)
            i += 1
        body += (f'<h2>{title} ({len(items)})</h2><p>{blurb}</p><div class="w"><table><thead><tr><th>Applied</th><th>Expired</th>'
                 f'<th>Job</th><th>Where / what happened</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>')
    now = datetime.now().strftime("%b %d, %H:%M")
    return (f'<title>Jobs To Finish</title>\n<meta name="claude:viewport-fit-sides" content="cover">\n<style>{CSS}</style>\n<main>\n'
            f'<h1>Jobs to finish by hand</h1>\n<p>Open the link and finish the application. Tick Applied when it is submitted, or tick '
            f'Expired if the posting is gone. Tell Claude "sync" and the tracker sheet and registry follow. Updated {now}. '
            f'Sponsorship, clearance and citizenship jobs are never listed.</p>\n{LANES}\n'
            f'<div class="bar"><span id="cnt"></span><label><input type="checkbox" id="hide"> Hide finished</label><span id="st"></span></div>\n'
            f'{body}\n</main>\n<script>{JS}</script>')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--out", default="finish_page.html")
    a = ap.parse_args()
    r = subprocess.run(SSH + ["cd ~/job_v2 && venv/bin/python -"], input=REMOTE % a.days, capture_output=True, text=True,
                       encoding="utf-8", timeout=110)
    jobs = json.loads(r.stdout.strip().splitlines()[-1])
    open(a.out, "w", encoding="utf-8").write(build(jobs))
    print(len(jobs), "jobs:", {s: sum(1 for o in jobs if o["sec"] == s) for s, _, _ in SECTIONS}, "->", a.out)


if __name__ == "__main__":
    main()
