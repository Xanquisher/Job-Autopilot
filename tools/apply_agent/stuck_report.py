"""
Stuck-job report: groups every job parked as stuck (last N days) by PLATFORM and CAUSE so we fix the biggest group first.

    python tools/apply_agent/stuck_report.py [--days 4]

Prints the table and saves it to C:/Users/<you>\\job_agent\\logs\\stuck_report.txt. The sprint calls it at the end of each
day's run. Captcha-type causes are listed but marked "skip" (no free fix); everything else is a candidate for a handler.
"""
import argparse
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict

SSH = ["ssh", "-i", "C:/Users/<you>/Downloads/<ssh-key>.key", "ubuntu@<ip>"]
OUT = r"C:/Users/<you>\job_agent\logs\stuck_report.txt"

REMOTE = r'''
import sqlite3, json, datetime as d
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
v = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
cut = (d.datetime.utcnow() - d.timedelta(days=%d)).isoformat()
rows = []
for k, x in v.items():
    if x["outcome"] != "stuck" or x.get("at", "") < cut:
        continue
    r = c.execute("select company,title,data,url from jobs where key=?", (k,)).fetchone()
    if not r:
        continue
    dd = json.loads(r[2] or "{}")
    rows.append([k, r[0], r[1], (dd.get("direct_url") or "") + " " + (dd.get("apply") or "") + " " + (r[3] or ""), x.get("note") or ""])
print(json.dumps(rows))
'''

PLATFORMS = [   # (regex on the apply link, name)
    (r"myworkday", "Workday"), (r"workforcenow\.adp|myjobs\.adp|recruiting\.adp", "ADP"), (r"paylocity", "Paylocity"),
    (r"paycom", "Paycom"), (r"ultipro|ukg\.net|saashr|kronos", "UKG/Ultipro"), (r"icims", "iCIMS"),
    (r"oraclecloud", "Oracle HCM"), (r"taleo", "Taleo"), (r"successfactors|sapsf", "SuccessFactors"),
    (r"greenhouse", "Greenhouse"), (r"lever\.co", "Lever"), (r"ashbyhq", "Ashby"), (r"workable", "Workable"),
    (r"dayforce", "Dayforce"), (r"applitrack", "Applitrack"), (r"applicantpro|isolved", "ApplicantPro/iSolved"),
    (r"csod\.com", "Cornerstone"), (r"governmentjobs|schooljobs|neogov", "NEOGOV"), (r"pageup", "PageUp"),
    (r"linkedin\.com", "LinkedIn page"), (r"glassdoor", "Glassdoor page"), (r"indeed\.com", "Indeed page"),
    (r"adzuna|bebee|jobleads|learn4good|trabajo|snagajob|monster|appcast|jobmesh|remotehunter", "Job-board mirror"),
]
CAUSES = [      # (regex on the stuck note, cause, skippable?)
    (r"captcha|turnstile|verify you are human|cloudflare|aws waf|access denied|akamai|temporarily restricted|unusual activity|not a robot|human check", "captcha / bot wall (needs the applicant)", True),
    (r"apple id|sms|mfa|phone", "Apple ID / SMS code", True),
    (r"verification (code|email)|security code|authcode|otp|did not arrive|never arrived", "email/code verification", False),
    (r"sign.?in|create.?account|account (wall|creation)|password|register|login", "account / sign-in wall", False),
    (r"no apply button|no submit|will not advance|not advance|no form|blank|did not navigate|does not navigate|no readable href|no href", "no usable form / button", False),
    (r"no result|failed \d+ times|could not load|error page", "tool failure / site error", False),
    (r"issues that need|required|question|attestation|statement of faith", "form questions / required fields", False),
]


def classify(url, note):
    plat = next((n for p, n in PLATFORMS if re.search(p, url, re.I)), "Other employer site")
    cause, skip = next(((c, s) for p, c, s in CAUSES if re.search(p, note, re.I)), ("other", False))
    return plat, cause, skip


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=4)
    a = ap.parse_args()
    code = REMOTE % a.days
    r = subprocess.run(SSH + ["cd ~/job_v2 && venv/bin/python -"], input=code, capture_output=True, text=True,
                       encoding="utf-8", timeout=120)
    try:
        rows = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        print("could not read registry:", r.stderr[-300:])
        return 1
    by_pc, by_p, by_c = Counter(), Counter(), Counter()
    ex = defaultdict(list)
    for _k, co, ti, url, note in rows:
        plat, cause, skip = classify(url, note)
        by_pc[(plat, cause, skip)] += 1
        by_p[plat] += 1
        by_c[cause] += 1
        if len(ex[(plat, cause)]) < 2:
            ex[(plat, cause)].append(f"{co[:24]} | {ti[:30]}")
    lines = [f"Stuck jobs, last {a.days} days: {len(rows)}", "", "By cause:"]
    lines += [f"  {n:4d}  {c}" for c, n in by_c.most_common()]
    lines += ["", "By platform:"] + [f"  {n:4d}  {p}" for p, n in by_p.most_common()]
    lines += ["", "Fix these first (biggest platform+cause groups that are NOT captcha / Apple ID / SMS):"]
    n = 0
    for (plat, cause, skip), cnt in by_pc.most_common():
        if skip:
            continue
        n += 1
        lines.append(f"  {cnt:3d}  {plat:22s} {cause:32s} e.g. {'; '.join(ex[(plat, cause)])}")
        if n >= 12:
            break
    text = "\n".join(lines)
    print(text)
    try:
        open(OUT, "w", encoding="utf-8").write(text)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
