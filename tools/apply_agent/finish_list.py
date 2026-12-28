"""
Builds the "Finish List" page: stuck jobs that need the applicant's hands (captcha / human check / his own answers).

    python tools/apply_agent/finish_list.py [--days 7] [--out .tmp/finish_list.html]

Reads the VPS registry the same way stuck_report.py does, so a job drops off the list as soon as it is marked applied
(or requeued). Publish the HTML to the existing artifact https://claude.ai/artifact/Ppy3xLarTNQhztWPJMCfQu
"""
import argparse
import html
import json
import re
import subprocess
import sys
from datetime import datetime

sys.path.insert(0, __file__.rsplit("\\", 1)[0] if "\\" in __file__ else ".")
import stuck_report as sr

PROTECTED = re.compile(r"faith|ssn|social security|sponsor|h-?1b|clearance|citizen|itar|export control|not a us person|"
                       r"attestation|government id|driver", re.I)
FILLED = re.compile(r"filled|review page|review reached|uploaded|attached|submit (is |stays )?disabled|only (the )?captcha", re.I)
CSS = """:root{--bg:#f6f7f9;--fg:#1c2330;--mut:#5d6778;--line:#dde1e8;--card:#fff;--acc:#1f5fbf}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#141a24;--fg:#e6e9ef;--mut:#9aa4b5;--line:#2a3445;--card:#1b2331;--acc:#7fb0ff;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#141a24;--fg:#e6e9ef;--mut:#9aa4b5;--line:#2a3445;--card:#1b2331;--acc:#7fb0ff;color-scheme:dark}
body{background:var(--bg);color:var(--fg);font:15px/1.5 Inter,system-ui,sans-serif;margin:0;padding-block:24px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
main{max-width:980px;margin:0 auto}h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 6px}
p{color:var(--mut);margin:0 0 10px;max-width:65ch}
.w{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}
table{border-collapse:collapse;width:100%;min-width:560px}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--mut)}
tr:last-child td{border-bottom:0}.t{color:var(--mut)}.n{font-size:13px;color:var(--mut)}a{color:var(--acc);font-weight:600}"""


def link(blob):
    m = re.findall(r"https?://\S+", blob or "")
    return m[0] if m else ""


def table(rows):
    if not rows:
        return "<p>Nothing here right now.</p>"
    out = ['<div class="w"><table><thead><tr><th>Job</th><th>What happened</th><th></th></tr></thead><tbody>']
    for co, ti, url, note in rows:
        a = f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener">Open</a>' if url else ""
        out.append(f'<tr><td><b>{html.escape(co)}</b><br><span class="t">{html.escape(ti)}</span></td>'
                   f'<td class="n">{html.escape((note or "")[:160])}</td><td>{a}</td></tr>')
    out.append("</tbody></table></div>")
    return "".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--out", default=r"C:/Users/<you>\OneDrive\Documents\Megasync2026\AI\Getting a job\.tmp\finish_list.html")
    a = ap.parse_args()
    r = subprocess.run(sr.SSH + ["cd ~/job_v2 && venv/bin/python -"], input=sr.REMOTE % a.days, capture_output=True,
                       text=True, encoding="utf-8", timeout=180)
    rows = json.loads(r.stdout.strip().splitlines()[-1])
    filled, blocked, personal = [], [], []
    seen = set()
    for k, co, ti, blob, note in rows:
        plat, cause, skip = sr.classify(blob, note)
        item = (co, ti, link(blob), note)
        if (co, ti) in seen:
            continue
        if PROTECTED.search(note or ""):
            personal.append(item)
        elif skip:
            (filled if FILLED.search(note or "") else blocked).append(item)
        else:
            continue
        seen.add((co, ti))
    stamp = datetime.now().strftime("%b %d, %H:%M")
    page = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Captcha Finish List</title><style>{CSS}</style></head><body><main>
<h1>Captcha finish list</h1>
<p>Updated {stamp}. Jobs from the last {a.days} days that stopped at a captcha or a question only you can answer. Open the link, finish it, then mark the job Applied on the tracker sheet. Jobs the system finishes on its own drop off this list.</p>
<h2>Form already filled ({len(filled)})</h2><p>The captcha is usually the only step left.</p>{table(filled)}
<h2>Blocked earlier ({len(blocked)})</h2><p>Stopped at a human check before the form. Expect to fill more by hand.</p>{table(blocked)}
<h2>Needs your own answer ({len(personal)})</h2><p>Sponsorship, faith, clearance or ID questions I never answer for you. Your call whether to apply.</p>{table(personal)}
</main></body></html>"""
    open(a.out, "w", encoding="utf-8").write(page)
    print(f"filled {len(filled)} | blocked {len(blocked)} | personal {len(personal)} -> {a.out}")


if __name__ == "__main__":
    main()
