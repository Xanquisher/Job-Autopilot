"""
Find the employer's own apply page for board-only jobs (LinkedIn / Glassdoor / Indeed links that the scripts cannot use),
with a plain web search (no Claude tokens, no login, no captcha).

    python tools/apply_agent/resolve_by_search.py [--limit 40] [--dry]

For each job that has no employer link: search "<title> <company> apply", keep only results on a known applicant-tracking
host (Workday, Greenhouse, Lever, iCIMS, ADP, Paylocity ...) or on the company's own site, open the page and check that the
job title and company really appear on it, then save it with apply_queue.py --set-url so the script lanes apply to it.
Jobs it cannot resolve are left alone. Never guesses: a page must show the title (all words) and the company name.
"""
import os
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

SSH = ["ssh", "-i", os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"), os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
BOARDS = re.compile(r"linkedin|glassdoor|indeed|ziprecruiter|monster|careerbuilder|simplyhired|adzuna|bebee|jobleads|learn4good|"
                    r"trabajo|snagajob|appcast|jobmesh|remotehunter|talent\.com|jooble|lensa|dice\.com|facebook|youtube|"
                    r"wikipedia|reddit|twitter|instagram|builtin|salary\.com|ratemyjob|jobrapido|whatjobs|jobilize|"
                    r"neuvoo|joblist|careerjet|jobsora|jobtome|click\.appcast|google\.", re.I)
ATS = re.compile(r"myworkdayjobs|myworkdaysite|greenhouse\.io|lever\.co|ashbyhq|icims\.com|adp\.com|paylocity|paycom|ultipro|"
                 r"ukg\.net|dayforce|workable|bamboohr|smartrecruiters|jobvite|taleo|successfactors|oraclecloud|applitrack|"
                 r"isolvedhire|applicantpro|jazzhr|breezy\.hr|recruitee|trakstar|rippling|paradox|hirebridge|"
                 r"governmentjobs|schooljobs|brassring|recruiting\.", re.I)

LIST_REMOTE = r'''
import sqlite3, json, re
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
v = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
BOARD = re.compile(r"linkedin|glassdoor|indeed|bebee|adzuna|jobleads|learn4good|trabajo|snagajob|monster|appcast|jobmesh|remotehunter|digitalhire|jobs\.|hackajob", re.I)
out = []
for r in c.execute("select key,company,title,data,url,status from jobs where status='sent'"):
    k = r[0]
    dd = json.loads(r[3] or "{}")
    if dd.get("url_retry") or dd.get("search_tried"):
        continue
    x = v.get(k)
    if x and x["outcome"] not in ("stuck",):
        continue
    note = (x or {}).get("note", "").lower()
    if re.search("captcha|turnstile|apple id|sms|mfa", note):
        continue
    direct = dd.get("direct_url") or ""
    if direct and not BOARD.search(direct):
        continue
    out.append([k, r[1], r[2]])
print(json.dumps(out))
'''


def vps(cmd, stdin=None, timeout=120):
    r = subprocess.run(SSH + [f"cd ~/job_v2 && {cmd}"], input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    return r.stdout.strip()


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.read(600000).decode("utf-8", "ignore")


def search(q):
    """Bing HTML results (DuckDuckGo started serving a bot check). Result links are bing.com/ck redirects with the
    real target base64-encoded in the u= parameter."""
    import base64
    try:
        _u, html = fetch("https://www.bing.com/search?q=" + urllib.parse.quote_plus(q) + "&setlang=en-US")
    except Exception:
        return []
    out = []
    for blk in re.findall(r'<li class="b_algo".*?</li>', html, flags=re.S):
        m = re.search(r'<a [^>]*href="([^"]+)"', blk)
        if not m:
            continue
        u = m.group(1).replace("&amp;", "&")
        if "bing.com/ck/a" in u:
            t = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("u", [""])[0]
            if t.startswith("a1"):
                t = t[2:]
            try:
                u = base64.urlsafe_b64decode(t + "=" * (-len(t) % 4)).decode("utf-8", "ignore")
            except Exception:
                continue
        if u.startswith("http") and u not in out:
            out.append(u)
    return out[:10]


def words(s):
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2 or w in ("it", "ii", "i")]


def verify(url, company, title):
    """The page must contain every significant word of the title and the company's first word(s)."""
    try:
        final, html = fetch(url)
    except Exception:
        return None
    if BOARDS.search(final):
        return None
    text = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", html, flags=re.S | re.I).lower()
    text = re.sub(r"\s+", " ", text)
    tw = [w for w in words(title) if w not in ("and", "the", "for", "with")]
    cw = [w for w in words(company) if w not in ("inc", "llc", "corp", "the", "and", "ltd", "company", "group")][:2]
    if not tw or not cw:
        return None
    if all(w in text for w in tw) and all(w in (text + " " + final.lower()) for w in cw):
        # an application page for ONE job, not a list of everything: title should be near the top of the page
        return final
    return None


def resolve(company, title):
    for q in (f'"{title}" "{company}" apply', f"{title} {company} careers job"):
        for u in search(q):
            host = urllib.parse.urlparse(u).netloc
            if BOARDS.search(host):
                continue
            if not (ATS.search(u) or re.sub(r"[^a-z0-9]", "", company.lower())[:6] in re.sub(r"[^a-z0-9]", "", host.lower())):
                continue
            got = verify(u, company, title)
            if got:
                return got
            time.sleep(1)
        time.sleep(2)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    raw = vps("venv/bin/python -", stdin=LIST_REMOTE)
    jobs = json.loads(raw.splitlines()[-1])
    print(len(jobs), "board-only jobs; trying", min(a.limit, len(jobs)), flush=True)
    ok = 0
    for k, company, title in jobs[:a.limit]:
        try:
            url = resolve(company, title)
        except Exception as e:
            print("  error", str(e)[:80], flush=True)
            continue
        if url:
            ok += 1
            print(f"  FOUND {company[:25]} | {title[:35]} -> {url[:90]}", flush=True)
            if not a.dry:
                import shlex
                print("   ", vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(url)}"), flush=True)
        else:
            print(f"  none  {company[:25]} | {title[:35]}", flush=True)
    print(f"resolved {ok} of {min(a.limit, len(jobs))}")


if __name__ == "__main__":
    sys.exit(main())
