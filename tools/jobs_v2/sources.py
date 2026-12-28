"""
Fresh Job Collector: pulls recent postings from every source into one normalized shape.

Normalized job dict:
  title, company, location, url, source, source_ids[list], posted_at (aware UTC datetime | None),
  posted_basis ("exact" | "relative" | "date+bound" | "alert"), salary, job_type, remote(bool),
  description, via
Sources:
  jobspy_jobs()   LinkedIn / Glassdoor / Indeed via JobSpy (public guest endpoints, no login)
  ats_jobs()      employer career sites via their ATS feeds (Greenhouse, Lever, Ashby, SmartRecruiters, Workday)
  serpapi_jobs()  Google Jobs (free plan budget spread through the day)
  alert_jobs()    LinkedIn / Indeed / Glassdoor alert emails (backup safety net)
"""

import json
import logging
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # tools/
import job_excel as jx  # noqa: E402  (relative-age parsing, salary helpers)

ET = ZoneInfo("America/New_York")
log = logging.getLogger("jobs_v2")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"}


def _get_json(url, data=None, timeout=20):
    body = json.dumps(data).encode() if data is not None else None
    headers = dict(UA, **({"Content-Type": "application/json"} if body else {}))
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _clean(s):
    s = str(s or "").replace("�", "-")  # mis-decoded dash in some LinkedIn titles
    return re.sub(r"\s+", " ", s).strip()


def _strip_html(s):
    import html
    s = re.sub(r"<(br|/p|/li|/div)[^>]*>", "\n", html.unescape(s or ""), flags=re.I)
    return re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


# ---------------------------------------------------------------- JobSpy -----

def _nan(v):
    return v is None or (isinstance(v, float) and v != v)


def jobspy_jobs(queries, sites, hours_old, results_wanted, location="United States"):
    """LinkedIn / Glassdoor / Indeed postings from the last `hours_old` hours."""
    from jobspy import scrape_jobs
    now = datetime.now(timezone.utc)
    bound = now - timedelta(hours=hours_old)
    out, errors = [], []
    for site in sites:
        for q in queries:
            try:
                df = scrape_jobs(site_name=[site], search_term=q, location=location, results_wanted=results_wanted,
                                 hours_old=hours_old, country_indeed="USA", linkedin_fetch_description=False,
                                 description_format="markdown")
            except Exception as e:  # one site/query failing must not stop the run
                errors.append(f"{site}/{q}: {type(e).__name__} {str(e)[:80]}")
                continue
            for _, r in df.iterrows():
                title, company = _clean(r.get("title")), _clean(r.get("company"))
                if not title or not company or company.lower() == "nan":
                    continue
                dp = r.get("date_posted")
                posted = None
                if not _nan(dp) and str(dp) not in ("", "NaT"):
                    try:
                        d = dp if hasattr(dp, "year") else datetime.fromisoformat(str(dp)).date()
                        if hasattr(d, "date"):
                            d = d.date()
                        # Date only. The posting is on that ET date AND within the query's hours_old bound.
                        # Today -> use the bound (conservative); an earlier date -> latest moment of that day,
                        # so a job posted late last evening isn't wrongly treated as stale.
                        if d >= now.astimezone(ET).date():
                            posted = bound
                        else:
                            eod = datetime.combine(d, dtime(23, 59), ET).astimezone(timezone.utc)
                            posted = max(min(eod, now), bound)
                    except Exception:
                        posted = None
                salary = ""
                if not _nan(r.get("min_amount")):
                    lo, hi = r.get("min_amount"), r.get("max_amount")
                    unit = {"yearly": "a year", "hourly": "an hour", "monthly": "a month"}.get(str(r.get("interval")), "")
                    fmt = (lambda x: f"${x/1000:.0f}K") if str(r.get("interval")) == "yearly" else (lambda x: f"${x:.0f}")
                    salary = f"{fmt(lo)}" + (f" - {fmt(hi)}" if not _nan(hi) and hi != lo else "") + (f" {unit}" if unit else "")
                jid = str(r.get("id") or "")
                direct = r.get("job_url_direct")
                out.append({
                    "title": title, "company": company, "location": _clean(r.get("location")),
                    "url": str(r.get("job_url") or ""),
                    "direct_url": "" if _nan(direct) else str(direct),
                    "source": {"linkedin": "LinkedIn", "indeed": "Indeed", "glassdoor": "Glassdoor"}.get(site, site),
                    "source_ids": [f"{site}:{jid.split('-', 1)[-1]}"] if jid else [],
                    "posted_at": posted, "posted_basis": "date+bound" if posted else "bound",
                    "posted_bound": bound,
                    "salary": salary, "job_type": "" if _nan(r.get("job_type")) else str(r.get("job_type")),
                    "remote": bool(r.get("is_remote")) if not _nan(r.get("is_remote")) else False,
                    "description": "" if _nan(r.get("description")) else str(r.get("description"))[:8000],
                    "via": site,
                })
            time.sleep(3 if site == "linkedin" else 1.5)  # stay well under guest-endpoint rate limits
    return out, errors


# ------------------------------------------------------------------- ATS -----

def _workday_age(text, now):
    t = (text or "").lower()
    if "today" in t:
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*days?", t)
    return now - timedelta(days=int(m.group(1))) if m else None


def _day_end(day):
    """'2026-12-10' (date only) -> the end of that UTC day, capped at now. None when there is no date."""
    try:
        d = datetime.fromisoformat(str(day)[:10]).replace(hour=23, minute=59, tzinfo=timezone.utc)
        return min(d, datetime.now(timezone.utc))
    except Exception:
        return None


_BAMBOO_FILE = os.path.join(HERE, "data", "bamboo_seen.json")
_BAMBOO_MAX_NEW_PER_BOARD = 40
_BAMBOO_BUDGET = [300]     # at most this many new BambooHR detail pages per run: polite pace, the backlog clears over a few runs


_BAMBOO = {}


def _bamboo_cache():
    if not _BAMBOO:
        try:
            _BAMBOO.update(json.load(open(_BAMBOO_FILE, encoding="utf8")))
        except Exception:
            pass
    return _BAMBOO


def _bamboo_save():
    try:
        json.dump(_BAMBOO, open(_BAMBOO_FILE, "w", encoding="utf8"))
    except Exception:
        pass


def ats_jobs(targets, max_age_hours=30):
    """Employer career-site postings with exact (or day-level) posting times."""
    now = datetime.now(timezone.utc)
    _BAMBOO_BUDGET[0] = 300
    def one(t):
        out, errors = [], []
        name, ats, token, search = t["name"], t["ats"], t["token"], t.get("search", "")
        try:
            if ats == "greenhouse":
                for j in _get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs").get("jobs", []):
                    ts = j.get("first_published") or j.get("updated_at")
                    out.append(dict(title=j.get("title", ""), company=name, location=(j.get("location") or {}).get("name", ""),
                                    url=j.get("absolute_url", ""), source_ids=[f"greenhouse:{j.get('id')}"],
                                    posted_at=datetime.fromisoformat(ts).astimezone(timezone.utc) if ts else None,
                                    posted_basis="exact", gh=(token, j.get("id"))))
            elif ats == "lever":
                for j in _get_json(f"https://api.lever.co/v0/postings/{token}?mode=json"):
                    ms = j.get("createdAt")
                    out.append(dict(title=j.get("text", ""), company=name, location=(j.get("categories") or {}).get("location", ""),
                                    url=j.get("hostedUrl", ""), source_ids=[f"lever:{j.get('id')}"],
                                    posted_at=datetime.fromtimestamp(ms / 1000, timezone.utc) if ms else None,
                                    posted_basis="exact", description=j.get("descriptionPlain", "")[:8000]))
            elif ats == "ashby":
                for j in _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}").get("jobs", []):
                    if not j.get("isListed", True):
                        continue
                    ts = j.get("publishedAt")
                    out.append(dict(title=j.get("title", ""), company=name, location=j.get("location", ""),
                                    url=j.get("jobUrl", ""), source_ids=[f"ashby:{j.get('id')}"],
                                    posted_at=datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None,
                                    posted_basis="exact", description=j.get("descriptionPlain", "")[:8000]))
            elif ats == "smartrecruiters":
                for j in _get_json(f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100").get("content", []):
                    ts = j.get("releasedDate")
                    loc = j.get("location") or {}
                    out.append(dict(title=j.get("name", ""), company=name,
                                    location=", ".join(x for x in [loc.get("city"), loc.get("region")] if x),
                                    url=f"https://jobs.smartrecruiters.com/{token}/{j.get('id', '')}",
                                    source_ids=[f"smartrecruiters:{j.get('id')}"],
                                    posted_at=datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None,
                                    posted_basis="exact"))
            elif ats == "workable":   # Dec 12 2026: public widget API, full descriptions with details=true
                d = _get_json(f"https://apply.workable.com/api/v1/widget/accounts/{token}?details=true")
                for j in d.get("jobs", []):
                    ts = j.get("published_on") or j.get("created_at") or ""
                    out.append(dict(title=j.get("title", ""), company=name,
                                    location=", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x),
                                    url=j.get("url") or j.get("application_url") or "", source_ids=[f"workable:{j.get('shortcode')}"],
                                    posted_at=_day_end(ts), posted_basis="date+bound",
                                    description=_strip_html(j.get("description", ""))[:8000]))
            elif ats == "recruitee":  # Dec 12 2026: public offers feed, full descriptions
                d = _get_json(f"https://{token}.recruitee.com/api/offers/")
                for j in d.get("offers", []):
                    ts = j.get("published_at") or j.get("created_at") or ""
                    loc = ", ".join(x for x in [j.get("city"), j.get("state_code"), j.get("country_code")] if x) or j.get("location", "")
                    out.append(dict(title=j.get("title", ""), company=name, location=loc,
                                    url=j.get("careers_url", ""), source_ids=[f"recruitee:{j.get('id')}"],
                                    posted_at=datetime.fromisoformat(ts.replace("Z", "+00:00").replace(" UTC", "+00:00")).astimezone(timezone.utc) if ts else None,
                                    posted_basis="exact",
                                    description=_strip_html((j.get("description") or "") + "\n" + (j.get("requirements") or ""))[:8000]))
            elif ats == "bamboohr":   # Dec 12 2026: careers list + one detail call per NEW job (posting date + description)
                d = _get_json(f"https://{token}.bamboohr.com/careers/list")
                cache = _bamboo_cache()
                fetched = 0
                for j in d.get("result", []):
                    jid = str(j.get("id"))
                    key = f"{token}:{jid}"
                    if key not in cache:
                        if fetched >= _BAMBOO_MAX_NEW_PER_BOARD or _BAMBOO_BUDGET[0] <= 0:
                            continue      # the rest are picked up on later runs
                        fetched += 1; _BAMBOO_BUDGET[0] -= 1
                        det = (_get_json(f"https://{token}.bamboohr.com/careers/{jid}/detail").get("result") or {}).get("jobOpening") or {}
                        cache[key] = {"posted": det.get("datePosted") or "", "desc": _strip_html(det.get("description", ""))[:8000]}
                        time.sleep(0.5)
                    c = cache[key]
                    loc = j.get("location") or {}
                    out.append(dict(title=j.get("jobOpeningName", ""), company=name,
                                    location=", ".join(x for x in [loc.get("city"), loc.get("state")] if x),
                                    url=f"https://{token}.bamboohr.com/careers/{jid}", source_ids=[f"bamboohr:{token}:{jid}"],
                                    posted_at=_day_end(c["posted"]), posted_basis="date+bound", description=c["desc"]))
            elif ats == "phenom":  # Phenom People career sites (e.g. talent.lowes.com): token = "host|pageId"
                host, page = (token.split("|", 1) + ["page20"])[:2]
                for term in (search or "network").split(";"):
                    body = {"lang": "en_us", "deviceType": "desktop", "country": "us", "pageName": "search-results",
                            "ddoKey": "refineSearch", "sortBy": "Most recent", "subsearch": "", "from": 0, "jobs": True,
                            "counts": False, "all_fields": [], "size": 50, "clearAll": False, "jdsource": "facets",
                            "isSliderEnable": False, "pageId": page, "siteType": "external", "keywords": term.strip(),
                            "global": True, "selected_fields": {}, "locationData": {}}
                    data = _get_json(f"https://{host}/widgets", body)
                    for j in (data.get("refineSearch") or {}).get("data", {}).get("jobs", []):
                        ts = j.get("postedDate") or j.get("dateCreated")
                        jid = j.get("jobId") or j.get("reqId") or ""
                        slug = re.sub(r"[^A-Za-z0-9]+", "-", j.get("title", "")).strip("-")
                        out.append(dict(title=j.get("title", ""), company=name,
                                        location=j.get("cityStateCountry") or j.get("location", ""),
                                        url=j.get("applyUrl") or f"https://{host}/us/en/job/{jid}/{slug}",
                                        source_ids=[f"phenom:{host}:{jid}"],
                                        posted_at=datetime.fromisoformat(ts.replace("+0000", "+00:00")) if ts else None,
                                        posted_basis="exact", description=_strip_html(j.get("descriptionTeaser", ""))))
                    time.sleep(1)
            elif ats == "workday":
                host, site = token.split("|", 1)
                tenant = host.split(".")[0]
                for term in (search or "network").split(";"):
                    data = _get_json(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                                     {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term.strip()})
                    for j in data.get("jobPostings", []):
                        path = j.get("externalPath", "")
                        out.append(dict(title=j.get("title", ""), company=name, location=j.get("locationsText", ""),
                                        url=f"https://{host}/{site}{path}" if path else "",
                                        source_ids=[f"workday:{tenant}:{path.rsplit('_', 1)[-1] if path else j.get('title')}"],
                                        posted_at=_workday_age(j.get("postedOn"), now), posted_basis="relative"))
                    time.sleep(2.5)   # Dec 11: polite pace; 330+ Workday sites share this loop (429s seen at 1 s)
        except Exception as e:
            errors.append(f"{ats}/{name}: {type(e).__name__} {str(e)[:80]}")
        return out, errors

    # Career sites are independent: fetch them in parallel (I/O bound)
    from concurrent.futures import ThreadPoolExecutor
    out, errors = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for o, e in pool.map(one, targets):
            out += o
            errors += e
    for j in out:
        j.update(source="Company site", via=f"{j['company']} careers", direct_url=j.get("url", ""),
                 salary=j.get("salary", ""), job_type=j.get("job_type", ""), remote="remote" in (j.get("location") or "").lower())
        j.setdefault("description", "")
    _bamboo_save()
    cutoff = now - timedelta(hours=max_age_hours)
    return [j for j in out if j["posted_at"] and j["posted_at"] >= cutoff], errors


def greenhouse_description(job):
    board, jid = job.get("gh") or (None, None)
    if not jid:
        return ""
    try:
        return _strip_html(_get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}").get("content", ""))
    except Exception:
        return ""


# ------------------------------------------- employer-side descriptions -----
# Dec 11 2026 (the applicant): a Glassdoor posting often arrives with no description. We never touch glassdoor.com (no captcha or
# bot-check workarounds of any kind). Instead we look for the SAME posting (company + title) on the employer's own ATS
# (Greenhouse / Lever / Ashby JSON feeds, a Workday / Greenhouse / Lever / Ashby direct link, or a careers page that
# publishes schema.org JobPosting data). Plain single GET requests only; a refusal (403/429/captcha page) = give up.

_BLOCKED_HOSTS = re.compile(r"glassdoor|linkedin|indeed|ziprecruiter|google\.|facebook|jobleads|lensa|jooble|talent\.com", re.I)
_EMP_CACHE = {}      # url -> parsed JSON (or None) for the lifetime of one run


def _norm_title(t):
    t = re.sub(r"\(.*?\)|[-\u2013|,/].*$", " ", (t or "").lower())     # drop "(Remote)", "- Dallas", ", Level 2" tails
    return re.sub(r"[^a-z0-9 ]", "", t).strip()


def _title_match(a, b):
    import difflib
    x, y = _norm_title(a), _norm_title(b)
    return bool(x) and bool(y) and (x == y or difflib.SequenceMatcher(None, x, y).ratio() >= 0.92)


def _slug_candidates(company):
    c = re.sub(r"\(.*?\)", " ", (company or "").lower())
    c = re.sub(r"[,.&']", " ", c)
    words = [w for w in c.split() if w not in ("inc", "llc", "corp", "corporation", "company", "co", "ltd", "the", "group", "lp", "plc")]
    out = []
    for cand in ("".join(words), "-".join(words), "".join(c.split())):
        if cand and cand not in out:
            out.append(cand)
    return out[:3]


def _emp_get(url, timeout=12, text=False):
    if url in _EMP_CACHE:
        return _EMP_CACHE[url]
    val = None
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(3_000_000).decode("utf-8", "ignore")
        val = raw if text else json.loads(raw)
    except Exception:
        val = None            # 404 (no such board), 403/429 (refused) or bad JSON: never retried, never worked around
    _EMP_CACHE[url] = val
    time.sleep(0.4)
    return val


def _ld_description(html_text):
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html_text or "", re.S | re.I):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        for node in (data if isinstance(data, list) else [data]):
            nodes = node.get("@graph", [node]) if isinstance(node, dict) else []
            for n in nodes:
                if isinstance(n, dict) and "JobPosting" in str(n.get("@type")) and n.get("description"):
                    return _strip_html(n["description"])
    return ""


def employer_description(job):
    """(description, where) from the employer's own side, or ("", ""). Never contacts glassdoor.com."""
    company, title = job.get("company") or "", job.get("title") or ""
    # 1) a direct apply link that JobSpy already gave us
    direct = job.get("direct_url") or ""
    host = urllib.parse.urlparse(direct).netloc.lower()
    if direct and not _BLOCKED_HOSTS.search(host):
        m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([^/?]+)/jobs/(\d+)", direct) or re.search(r"[?&]gh_jid=(\d+)", direct)
        if m and len(m.groups()) == 2:
            d = _emp_get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}")
            if d and d.get("content"):
                return _strip_html(d["content"]), "employer Greenhouse link"
        m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", direct)
        if m:
            d = _emp_get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}")
            if d and d.get("descriptionPlain"):
                return d["descriptionPlain"] + "\n" + (d.get("additionalPlain") or ""), "employer Lever link"
        m = re.search(r"jobs\.smartrecruiters\.com/([^/]+)/(\d+)", direct)
        if m:
            d = _emp_get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}")
            secs = (((d or {}).get("jobAd") or {}).get("sections") or {})
            desc = " ".join(_strip_html((secs.get(k) or {}).get("text", "")) for k in ("companyDescription", "jobDescription", "qualifications"))
            if desc.strip():
                return desc, "employer SmartRecruiters link"
        m = re.search(r"https://([^/]+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/(.+?)(?:\?|$)", direct)
        if m:
            tenant = m.group(1).split(".")[0]
            d = _emp_get(f"https://{m.group(1)}/wday/cxs/{tenant}/{m.group(2)}/job/{m.group(3)}")
            desc = ((d or {}).get("jobPostingInfo") or {}).get("jobDescription")
            if desc:
                return _strip_html(desc), "employer Workday link"
        page = _emp_get(direct, text=True)
        desc = _ld_description(page)
        if len(desc) >= 400:
            return desc, "employer careers page"
    # 2) the employer's public ATS feeds, matched on company + title
    for slug in _slug_candidates(company):
        d = _emp_get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
        for it in (d or {}).get("jobs", []):
            if _title_match(title, it.get("title")) and it.get("content"):
                return _strip_html(it["content"]), f"Greenhouse board {slug}"
        d = _emp_get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        for it in (d if isinstance(d, list) else []):
            if _title_match(title, it.get("text")) and it.get("descriptionPlain"):
                return it["descriptionPlain"] + "\n" + (it.get("additionalPlain") or ""), f"Lever board {slug}"
        d = _emp_get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        for it in (d or {}).get("jobs", []):
            if _title_match(title, it.get("title")) and it.get("descriptionPlain"):
                return it["descriptionPlain"], f"Ashby board {slug}"
    return "", ""


# --------------------------------------------------------------- SerpAPI -----

SALARY_RX = re.compile(r"\d[\d,.]*\s*[kK]?\s*[–-]\s*\$?\d[\d,.]*\s*[kK]?\s*(an?|per)\s*(hour|year)|\d[\d,.]*\s*[kK]?\s*(an?|per)\s*(hour|year)", re.I)


def serpapi_jobs(api_key, queries, reserve=20):
    """Google Jobs, last 24h. Stops when the free monthly plan nears `reserve` searches left."""
    out, errors = [], []
    try:
        left = _get_json(f"https://serpapi.com/account.json?api_key={api_key}").get("plan_searches_left", 0)
    except Exception:
        left = 0
    for i, (q, loc) in enumerate(queries):
        if left - i <= reserve:
            errors.append(f"serpapi: only {left - i} searches left this month; skipped")
            break
        params = urllib.parse.urlencode({"engine": "google_jobs", "q": q, "location": loc, "hl": "en", "gl": "us",
                                         "chips": "date_posted:today", "api_key": api_key})
        data = None
        for _ in (1, 2):
            try:
                data = _get_json(f"https://serpapi.com/search.json?{params}", timeout=60)
                break
            except Exception as e:
                errors.append(f"serpapi/{q}: {e}")
        for it in (data or {}).get("jobs_results", []):
            ext = it.get("extensions", []) or []
            dext = it.get("detected_extensions", {}) or {}
            age = next((e for e in ext if re.search(r"ago|just posted|today", e, re.I)), dext.get("posted_at", ""))
            opts = it.get("apply_options", []) or []
            out.append(dict(
                title=it.get("title", ""), company=it.get("company_name", ""), location=it.get("location", ""),
                url=opts[0]["link"] if opts else it.get("share_link", ""), direct_url="",
                apply_options=[o.get("link", "") for o in opts], source="Google Jobs",
                source_ids=[f"google:{it.get('job_id', '')[:120]}"] if it.get("job_id") else [],
                posted_at=jx.parse_relative_age(age), posted_basis="relative",
                salary=dext.get("salary") or next((e for e in ext if SALARY_RX.search(e)), ""),
                job_type=dext.get("schedule_type", ""), remote=bool(dext.get("work_from_home")),
                description=it.get("description", "")[:8000], via="Google Jobs: " + ", ".join(o.get("title", "") for o in opts[:3])))
    return out, errors


# ---------------------------------------------------------- Alert emails -----

def alert_jobs(env, hours=30, skip_ids=None, seen_out=None):
    """Backup: jobs from LinkedIn / Indeed / Glassdoor alert emails (ages measured from email arrival)."""
    import job_board_alerts as B
    try:
        raw = B.collect_board_jobs(env, hours, lambda *a: None, verify_linkedin=False,
                                   skip_ids=skip_ids, seen_out=seen_out)
    except Exception as e:
        return [], [f"alerts: {e}"]
    out = []
    for j in raw:
        sid = []
        if j.get("linkedin_id"):
            sid = [f"linkedin:{j['linkedin_id']}"]
        else:
            m = re.search(r"jl=(\d+)|jobListingId=(\d+)", j.get("url", ""))
            if m:
                sid = [f"glassdoor:{m.group(1) or m.group(2)}"]
        out.append(dict(title=j["title"], company=j["company"], location=j.get("location", ""), url=j.get("url", ""),
                        direct_url="", source=j["source"], source_ids=sid, posted_at=j.get("posted_dt"),
                        posted_basis="alert", salary=j.get("salary", ""), job_type=j.get("job_type", ""),
                        remote="remote" in (j.get("location") or "").lower(), description=j.get("description", ""),
                        via=f"{j['source']} alert"))
    return out, []
