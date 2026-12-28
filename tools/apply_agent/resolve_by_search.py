"""
Find the employer's own apply page for board-only jobs (Glassdoor / LinkedIn / Indeed / aggregator links),
without bypassing captchas, bot checks, or using paid APIs.

    python tools/apply_agent/resolve_by_search.py [--days 4] [--limit 60] [--use-linkedin] [--dry]

Resolution stages (stops on first verified employer URL):
  1. Registry duplicate cross-match (same company + core job title already resolved on another key)
  2. Public ATS JSON APIs (Greenhouse, Lever, Ashby, SmartRecruiters) using company slugs + known registry hosts
  3. Signed-in LinkedIn cross-board search (--use-linkedin, uses linkedin_profile gently, stops on authwall)
"""
import argparse
import chrome_main  # noqa: E402  (Dec 12 2026: main-profile attach, see chrome_main.py)
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOME = os.path.expanduser("~/job_agent")
SSH = ["ssh", "-i", "C:/Users/<you>/Downloads/<ssh-key>.key", "ubuntu@<ip>"]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/<ip> Safari/537.36"

BOARDS = re.compile(
    r"linkedin|glassdoor|indeed|ziprecruiter|monster|careerbuilder|simplyhired|adzuna|bebee|jobleads|learn4good|"
    r"trabajo|snagajob|appcast|jobmesh|remotehunter|talent\.com|jooble|lensa|dice\.com|facebook|youtube|"
    r"wikipedia|reddit|twitter|instagram|builtin|salary\.com|ratemyjob|jobrapido|whatjobs|jobilize|"
    r"neuvoo|joblist|careerjet|jobsora|jobtome|click\.appcast|google\.|theladders|hackajob|workintexas",
    re.I,
)
BOARD_SQL = re.compile(
    r"linkedin|glassdoor|indeed|bebee|adzuna|jobleads|learn4good|trabajo|snagajob|monster|appcast|jobmesh|"
    r"remotehunter|digitalhire|hackajob|theladders|workintexas|ziprecruiter|dice\.com|talent\.com",
    re.I,
)
ATS = re.compile(
    r"myworkdayjobs|myworkdaysite|greenhouse\.io|lever\.co|ashbyhq|icims\.com|adp\.com|paylocity|paycom|ultipro|"
    r"ukg\.net|dayforce|workable|bamboohr|smartrecruiters|jobvite|taleo|successfactors|oraclecloud|applitrack|"
    r"isolvedhire|applicantpro|jazzhr|breezy\.hr|recruitee|trakstar|rippling|paradox|hirebridge|"
    r"governmentjobs|schooljobs|brassring|jobapscloud|peopleadmin|saashr|mykronos|applytojob",
    re.I,
)
NO_AUTH = re.compile(
    r"\bno (visa )?sponsorship|sponsorship (is )?(not (available|provided|offered)|cannot|can ?not|can't|will not|won't|unavailable)|"
    r"(unable|not able|cannot|can ?not|do(es)? not|will not|won't) (to )?(provide|offer|extend)s?\s+(\w+\s+){0,2}sponsorship|"
    r"(do|does) not sponsor|(must be|only|require[sd]?|need) (an? )?u\.?s\.? cit(?:izen)?s?|u\.?s\.? cit(?:izen)?s?( only|ship (is )?required|\s*(?:or|/)\s*(?:gc|green\s*card))|"
    r"clearance (is )?required|requires? (an? )?(active |current |valid )?(security )?clearance|"
    r"must (have|hold|possess|obtain) (an? )?(active |current |valid )?(security |dod |top secret |secret )?clearance|ts/sci",
    re.I,
)
GENERIC_CAREER_PAGE = re.compile(r"(/careers/?$|/careers/search/?$|/jobs/search|/home$|/dashboard$)", re.I)

STOPWORDS = {
    "and", "the", "for", "with", "remote", "hybrid", "onsite", "on", "site", "full", "time",
    "part", "contract", "job", "position", "role", "level", "senior", "sr", "jr", "junior",
    "llc", "inc", "corp", "corporation", "company", "co", "group", "ltd", "plc", "usa", "us",
}

LIST_REMOTE = r'''
import sqlite3, json, re, datetime as d
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
v = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
BOARD = re.compile(r"linkedin|glassdoor|indeed|bebee|adzuna|jobleads|learn4good|trabajo|snagajob|monster|appcast|jobmesh|remotehunter|digitalhire|hackajob|theladders|workintexas|ziprecruiter|dice\.com|talent\.com", re.I)
NON_BOARD_BAD = re.compile(r"captcha|turnstile|apple id|sms|mfa|cloudflare|waf|access denied|not a robot|verify you are human|unusual activity|temporarily restricted", re.I)
DAYS = __DAYS__
INC_RETRIED = __INC_RETRIED__
cut = (d.datetime.now(d.timezone.utc) - d.timedelta(days=DAYS)).replace(tzinfo=None).isoformat() if DAYS > 0 else ""

co_hosts = {}
dup_rows = []
jobs = []

for r in c.execute("select key,company,title,data,url,status,first_seen from jobs where status='sent' order by first_seen desc"):
    k, co, ti, raw, orig_u, status, fs = r
    dd = json.loads(raw or "{}")
    direct = dd.get("direct_url") or ""
    app_u = dd.get("apply") or ""
    for cand in (direct, app_u, orig_u):
        if cand and cand.startswith("http") and not BOARD.search(cand):
            co_hosts.setdefault(re.sub(r"[^a-z0-9]", "", (co or "").lower()), []).append(cand)
    if direct and direct.startswith("http") and not BOARD.search(direct):
        st = v.get(k) or {}
        if st.get("outcome") not in ("closed",):
            dup_rows.append([k, co, ti, direct])

    x = v.get(k)
    if x:
        if x.get("outcome") != "stuck":
            continue
        if cut and (x.get("at") or "") < cut:
            continue
        note = x.get("note") or ""
        if NON_BOARD_BAD.search(note):
            continue
    else:
        if cut and (fs or "") < cut[:10]:
            continue

    if not INC_RETRIED and (dd.get("url_retry") or dd.get("search_tried")):
        continue
    link = direct or app_u or orig_u or ""
    is_board = (not direct) or bool(BOARD.search(direct))
    if not is_board:
        continue
    jobs.append([k, co, ti, link, dd.get("description") or ""])

# Dedupe host lists while keeping order
co_hosts = {ck: list(dict.fromkeys(urls))[:8] for ck, urls in co_hosts.items() if ck}
print(json.dumps({"jobs": jobs, "dup_rows": dup_rows, "co_hosts": co_hosts}))
'''


def vps(cmd, stdin=None, timeout=120):
    r = subprocess.run(SSH + [f"cd ~/job_v2 && {cmd}"], input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    return r.stdout.strip()


def fetch(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.read(400000).decode("utf-8", "ignore")


def clean_url(url):
    url = re.sub(r"[?&](utm_[a-z]+|trk|refId|trackingId|midToken|midSig|gdsrc)=[^&]*", "", url)
    url = re.sub(r"\?&", "?", url)
    url = re.sub(r"\?$", "", url)
    return url


def decode_redirect(u):
    if not u:
        return ""
    for _ in range(3):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
        nxt = next((urllib.parse.unquote(qs[k][0]) for k in ("url", "rx_url", "dest", "redirect", "target") if k in qs and qs[k]), "")
        if nxt.startswith("http"):
            u = nxt
        else:
            break
    return clean_url(u)


def norm_text(s):
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s or "")
    s = re.sub(r"\s-\s*\d{4,}$", "", s)
    return re.findall(r"[a-z0-9]+", s.lower())


def core_tokens(title):
    toks = [w for w in norm_text(title) if (len(w) > 1 or w in ("i",)) and w not in STOPWORDS]
    return toks or [w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if len(w) > 1]


def company_tokens(company):
    cleaned = re.split(r"[,/|]", company or "")[0]
    toks = [w for w in norm_text(cleaned) if len(w) >= 2 and w not in STOPWORDS]
    return toks[:3]


def title_score(t1, t2):
    a, b = set(core_tokens(t1)), set(core_tokens(t2))
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / max(len(a), len(b)) if inter else 0.0


def verify(url, company, title):
    """Verify an employer URL genuinely matches company and core title."""
    if not url or BOARDS.search(url) or GENERIC_CAREER_PAGE.search(url):
        return None
    try:
        final, html = fetch(url)
    except Exception:
        return None
    if BOARDS.search(final) or GENERIC_CAREER_PAGE.search(final):
        return None
    if re.search(r"verify you are human|just a moment|cloudflare|access denied", html[:4000], re.I):
        return None
    text = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", html, flags=re.S | re.I).lower()
    text = re.sub(r"\s+", " ", text)
    if re.search(r"job not found|no longer available|position has been filled|requisition is closed", text, re.I):
        return None
    if NO_AUTH.search(text):
        return None
    tw = core_tokens(title)
    cw = company_tokens(company)
    if not tw or not cw:
        return None
    overlap = sum(1 for w in tw if w in text) / len(tw)
    co_ok = cw[0] in (text + " " + final.lower())
    if overlap >= 0.70 and co_ok:
        return clean_url(final)
    return None


def company_slugs(company, known_urls):
    slugs = []
    for u in known_urls or []:
        m = re.search(r"(?:boards\.greenhouse\.io|job-boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com|jobs\.smartrecruiters\.com|apply\.workable\.com)/([^/?#]+)", u, re.I)
        if m and m.group(1).lower() not in slugs:
            slugs.append(m.group(1).lower())
        h = urllib.parse.urlparse(u).netloc.lower()
        sub = h.split(".")[0]
        if sub in ("careers", "jobs", "apply") and len(h.split(".")) >= 3:
            sub = h.split(".")[1]
        if len(sub) >= 3 and sub not in ("www", "myworkdayjobs", "ultipro") and sub not in slugs:
            slugs.append(sub)
    toks = company_tokens(company)
    if toks:
        for cand in ("".join(toks), "-".join(toks), toks[0]):
            if len(cand) >= 3 and cand not in slugs:
                slugs.append(cand)
    return slugs[:5]


_ATS_CACHE = {}


def fetch_ats_board(kind, slug):
    key = (kind, slug)
    if key in _ATS_CACHE:
        return _ATS_CACHE[key]
    url_map = {
        "gh": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        "sr": f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=50",
    }
    posts = []
    try:
        _, body = fetch(url_map[kind], timeout=10)
        data = json.loads(body)
        if kind == "gh":
            posts = [(j.get("title", ""), j.get("absolute_url", "")) for j in data.get("jobs", [])]
        elif kind == "lever":
            posts = [(j.get("text", ""), j.get("hostedUrl", "")) for j in (data if isinstance(data, list) else [])]
        elif kind == "ashby":
            posts = [(j.get("title", ""), j.get("jobUrl", "")) for j in data.get("jobs", [])]
        elif kind == "sr":
            for j in data.get("content", []):
                jid = j.get("id", "")
                if jid:
                    posts.append((j.get("name", ""), f"https://jobs.smartrecruiters.com/{slug}/{jid}"))
    except Exception:
        posts = []
    _ATS_CACHE[key] = posts
    return posts


def resolve_from_registry(company, title, dup_rows):
    cn = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    cw = company_tokens(company)
    generic_first = {"state", "city", "county", "california", "texas", "virginia", "maryland", "washington",
                     "american", "national", "united", "global", "first", "pacific", "atlantic", "western",
                     "eastern", "northern", "southern", "central", "new", "north", "south", "us", "usa"}
    best = (0.0, None)
    for _k, co2, ti2, u2 in dup_rows:
        if GENERIC_CAREER_PAGE.search(u2):
            continue
        c2n = re.sub(r"[^a-z0-9]", "", (co2 or "").lower())
        c2w = company_tokens(co2)
        if cn and cn == c2n:
            same_co = True
        elif len(cw) >= 2 and len(c2w) >= 2:
            same_co = (cw[:2] == c2w[:2]) or (cw[0] == c2w[0] and cw[0] not in generic_first and cw[1] == c2w[1])
        else:
            same_co = bool(cw and c2w and cw[0] == c2w[0] and cw[0] not in generic_first)
        if not same_co:
            continue
        sc = title_score(title, ti2)
        if sc >= 0.85 and sc > best[0]:
            best = (sc, clean_url(u2))
    return best[1]


def resolve_from_ats_apis(company, title, known_urls):
    for slug in company_slugs(company, known_urls):
        for kind in ("gh", "lever", "ashby", "sr"):
            posts = fetch_ats_board(kind, slug)
            best = (0.0, None)
            for p_title, p_url in posts:
                sc = title_score(title, p_title)
                if sc >= 0.70 and sc > best[0] and p_url:
                    best = (sc, p_url)
            if best[1]:
                return clean_url(best[1])
    return None


def resolve_via_linkedin_search(page, ctx, company, title):
    clean_co = re.split(r"[,/|]", company or "")[0].strip()
    clean_ti = re.sub(r"\([^)]*\)|\[[^\]]*\]|\s-\s*\d{4,}$", " ", title or "").strip()
    q = f"{clean_co} {clean_ti}"[:90]
    search_url = "https://www.linkedin.com/jobs/search/?keywords=" + urllib.parse.quote_plus(q)
    page.goto(search_url, wait_until="domcontentloaded", timeout=35000)
    page.wait_for_timeout(2800)
    if any(x in page.url.lower() for x in ("linkedin.com/login", "authwall", "checkpoint")):
        raise RuntimeError("AUTHWALL")
    cards = page.locator("li.jobs-search-results__list-item, div.job-card-container, [data-occludable-job-id]")
    cw = company_tokens(company)
    cands = []
    for i in range(min(cards.count(), 8)):
        try:
            txt = (cards.nth(i).inner_text() or "").strip()
        except Exception:
            continue
        if not txt:
            continue
        tl = txt.lower()
        if cw and cw[0] not in tl:
            continue
        lines = [l.strip() for l in txt.splitlines() if l.strip()]
        card_title = lines[0] if lines else txt[:80]
        sc = max(title_score(title, card_title), title_score(title, txt[:140]))
        if sc >= 0.65:
            cands.append((sc, i))
    cands.sort(reverse=True)
    for _sc, idx in cands[:2]:
        try:
            cards.nth(idx).click()
            page.wait_for_timeout(2000)
            body = page.inner_text("body")
            if re.search(r"no longer accepting applications|not currently accepting applications", body, re.I):
                continue
            desc = ""
            dl = page.locator(".jobs-description__content, #job-details")
            if dl.count():
                desc = dl.first.inner_text()
            if NO_AUTH.search(f"{title} {desc}"):
                continue
            ext = page.locator(
                'a[href*="/safety/go"]:not([href*="eeoc"]):not([href*="poster"]), '
                'a[href*="externalApply"], '
                '.jobs-apply-button--top-card a, '
                '.jobs-apply-button--top-card button:not(:has-text("Easy Apply")), '
                '.jobs-s-apply button:not(:has-text("Easy Apply"))'
            )
            if not ext.count():
                ap_btn = page.locator('button:has-text("Apply"):not(:has-text("Easy Apply"))')
                if ap_btn.count() and ap_btn.first.is_visible():
                    ap_btn.first.click()
                    page.wait_for_timeout(1500)
                    ext = page.locator('a:has-text("Continue applying"), a[href*="/safety/go"]:not([href*="eeoc"])')
            if ext.count():
                href = ext.first.get_attribute("href") or ""
                dest = decode_redirect(href) if ("safety/go" in href or "rx_url=" in href) else ""
                if (not dest or "linkedin.com" in dest or "click." in dest or "recruitics" in dest) and ext.first.is_visible():
                    try:
                        with ctx.expect_page(timeout=8000) as ev:
                            ext.first.click()
                        np = ev.value
                        np.wait_for_load_state("domcontentloaded", timeout=15000)
                        for _ in range(6):
                            np.wait_for_timeout(1000)
                            if "linkedin.com" not in np.url and "click." not in np.url and "recruitics" not in np.url:
                                break
                        dest = decode_redirect(np.url)
                        np.close()
                    except Exception:
                        pass
                if dest and dest.startswith("http") and not BOARDS.search(dest) and not GENERIC_CAREER_PAGE.search(dest):
                    return dest
        except Exception:
            continue
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--days", type=int, default=0, help="only last N days (0 = all)")
    ap.add_argument("--include-retried", action="store_true", help="include url_retry/search_tried jobs (measurement)")
    ap.add_argument("--use-linkedin", action="store_true", help="cross-board search on signed-in LinkedIn profile")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    sql = LIST_REMOTE.replace("__DAYS__", str(a.days)).replace("__INC_RETRIED__", "True" if a.include_retried else "False")
    raw = vps("venv/bin/python -", stdin=sql)
    payload = json.loads(raw.splitlines()[-1])
    jobs = payload["jobs"]
    dup_rows = payload["dup_rows"]
    co_hosts = payload["co_hosts"]

    # Pre-filter NO_AUTH from titles and stored descriptions
    filtered = [j for j in jobs if not NO_AUTH.search(f"{j[2]} {j[4]}")]
    print(f"{len(filtered)} unresolved board jobs (filtered from {len(jobs)}); trying up to {a.limit}", flush=True)

    counts = {"registry_dup": 0, "ats_api": 0, "linkedin_xboard": 0}
    resolved_rows = []
    remaining = []

    for k, company, title, _link, _desc in filtered[:a.limit]:
        u = resolve_from_registry(company, title, dup_rows)
        if u:
            counts["registry_dup"] += 1
            resolved_rows.append((k, company, title, u, "registry_dup"))
            print(f"  FOUND [reg]  {company[:24]} | {title[:34]} -> {u[:85]}", flush=True)
            continue
        cn = re.sub(r"[^a-z0-9]", "", (company or "").lower())
        u = resolve_from_ats_apis(company, title, co_hosts.get(cn, []))
        if u:
            counts["ats_api"] += 1
            resolved_rows.append((k, company, title, u, "ats_api"))
            print(f"  FOUND [ats]  {company[:24]} | {title[:34]} -> {u[:85]}", flush=True)
            continue
        remaining.append((k, company, title))

    if a.use_linkedin and remaining:
        from playwright.sync_api import sync_playwright
        li_prof = os.path.join(HOME, "linkedin_profile")
        with sync_playwright() as p:
            ctx = chrome_main.persistent(p, li_prof, headless=True, viewport={"width": 1280, "height": 900})
            page = ctx.new_page()
            for k, company, title in remaining:
                try:
                    u = resolve_via_linkedin_search(page, ctx, company, title)
                except RuntimeError as ex:
                    if "AUTHWALL" in str(ex):
                        print("  LinkedIn authwall/login hit; stopping cross-board search.", flush=True)
                        break
                    u = None
                except Exception:
                    u = None
                if u:
                    counts["linkedin_xboard"] += 1
                    resolved_rows.append((k, company, title, u, "linkedin_xboard"))
                    print(f"  FOUND [li]   {company[:24]} | {title[:34]} -> {u[:85]}", flush=True)
                time.sleep(2.5)
            ctx.close()

    if not a.dry and resolved_rows:
        for k, _co, _ti, url, _src in resolved_rows:
            print("   --set-url", k, vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(url)}"), flush=True)

    total = len(resolved_rows)
    tried = min(a.limit, len(filtered))
    print(f"resolved {total} of {tried} (registry_dup={counts['registry_dup']}, ats_api={counts['ats_api']}, linkedin_xboard={counts['linkedin_xboard']})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
