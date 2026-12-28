"""
Next jobs for the auto-apply runs (Claude Code + Claude in Chrome on the applicant's desktop).

Focus (the applicant, Oct 18 2026, one month): data center / infrastructure roles only; sysadmin, help desk and
generic network roles are left out of auto-apply (the sheet still collects everything).

Order: H-1B sponsors of network/systems roles and cap-exempt employers first, then other sponsors, then the
rest; within a tier, best fit score, then freshest. Skips anything with a My Status on the sheet (Applied,
Skipped, Rejected, ...) and anything already attempted by the agent (kv 'auto_apply').

    python tools/jobs_v2/apply_queue.py --limit 10            # JSON list on stdout
    python tools/jobs_v2/apply_queue.py --mark KEY applied "note"   # record an outcome from the desktop run
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from registry import Registry  # noqa: E402
from tailor import file_name as tailor_name, OUT_DIR as TAILOR_DIR  # noqa: E402

FOCUS = re.compile(
    r"data ?cent(er|re)|\bdatacenter|\bdc ?(ops|operations|engineer|infrastructure|network)|\bdco\b|"
    r"infrastructure (delivery|deployment|engineer|operations|specialist)|deployment engineer|"
    r"critical (infrastructure|facilit)|hardware (engineer|operations|deployment)|fleet (engineer|operations)|"
    r"server (engineer|operations)|colocation|site operations|cloud infrastructure|"
    r"(hpc|gpu|ai) (infrastructure|cluster|data ?center)", re.I)
NOT_FOCUS = re.compile(r"\bmanager\b|director|\bhead of\b|sales|account exec|mechanical|electrical engineer|"
                       r"\bmep\b|construction|project manager|program manager", re.I)
NON_US = re.compile(r"(?<![a-z])(india|pune|gurugram|gurgaon|bengaluru|bangalore|hyderabad|chennai|mumbai|noida|kolkata|"
                    r"philippines|manila|united kingdom|london|canada|ontario|toronto|germany|poland|romania|mexico|brazil|"
                    r"argentina|costa rica|singapore|australia|ireland|dublin|netherlands|france|spain|italy|roma|rome|milan|milano|"
                    r"munich|berlin|frankfurt|tokyo|sydney|zurich|geneva|madrid|barcelona|paris|amsterdam|japan|china|"
                    r"malaysia|vietnam|dubai|uae|israel|colombia|chile|peru)(?![a-z])", re.I)
BOARDS = ("linkedin.com", "glassdoor.", "indeed.com", "ziprecruiter")
NO_AUTH = re.compile(r"\bno (visa )?sponsorship|sponsorship (is )?(not (available|provided|offered)|cannot|can ?not|can't|will not|won't|unavailable)|"
                     r"(unable|not able|cannot|can ?not|do(es)? not|will not|won't) (to )?(provide|offer|extend)s?\s+(\w+\s+){0,2}sponsorship|"
                     r"(do|does) not sponsor|(must be|only|require[sd]?|need) (an? )?u\.?s\.? citizens?|u\.?s\.? citizens?( only|ship (is )?required)|"
                     r"clearance (is )?required|requires? (an? )?(active |current |valid )?(security )?clearance|"
                     r"must (have|hold|possess|obtain) (an? )?(active |current |valid )?(security |dod |top secret |secret )?clearance|ts/sci", re.I)
BAD_PAY = re.compile(r"\b(c2c|corp[- ]to[- ]corp|1099|self[- ]employed|own corp)\b|no w-?2\b|w-?2 (is )?not (available|offered)", re.I)
NO_W2 = re.compile(r"no w-?2\b|w-?2 (is )?not (available|offered)", re.I)
W2 = re.compile(r"\bw-?2\b", re.I)
DONE_STATUSES = {"applied", "skipped", "rejected", "interview", "offer"}


def tier(h1b):
    h = h1b or ""
    if "CAP-EXEMPT" in h or "network/sys" in h:
        return 0
    if h.startswith("Sponsors"):
        return 1
    return 2


def sheet_statuses():
    import run as R
    env = R.A.load_env()
    rows = R.post_sheet(env, {"action": "read", "tab": "All Jobs", "limit": 10000}).get("rows") or []
    if not rows:
        return {}
    ix = {h: i for i, h in enumerate(rows[0])}
    return {r[ix["Key"]]: (r[ix["My Status"]] or "").strip().lower() for r in rows[1:] if r[ix["Key"]]}


def build(limit, days, include_unfocused=False):
    reg = Registry()
    attempted = reg.kv_get("auto_apply", {})
    tailored = reg.kv_get("tailored", {})
    status = sheet_statuses()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    out = []
    # Dec 11 2026: a blank fit (AI check never stored) counts as Unchecked, not as a reject
    for r in reg.db.execute("SELECT * FROM jobs WHERE status='sent' AND (fit IN ('Strong','Possible','Unchecked') "
                            "OR fit IS NULL OR fit = '') "
                            "AND posted_at >= ?", (since,)):
        k = r["key"]
        if k in attempted or status.get(k) in DONE_STATUSES:
            continue
        if not include_unfocused and (not FOCUS.search(r["title"] or "") or NOT_FOCUS.search(r["title"] or "")):
            continue
        d = json.loads(r["data"] or "{}")
        direct = d.get("direct_url") or ""
        urls = (direct + " " + (d.get("apply") or "") + " " + (r["url"] or "")).replace("-", " ").replace("/", " ")
        if NON_US.search((r["location"] or "") + " " + urls):
            continue
        # W2-only rule (the applicant, Nov 2): C2C / corp-to-corp / 1099 / self-employed postings never reach the queue,
        # unless the posting also offers W2 (and does not say "no W2")
        txt = (r["title"] or "") + " " + (d.get("description") or "")
        # Nov 20 2026 (the applicant): drop any posting that says no sponsorship / citizens only / clearance, even if already on the sheet
        if NO_AUTH.search(txt):
            continue
        if BAD_PAY.search(txt) and (NO_W2.search(txt) or not W2.search(txt)):
            continue
        if any(b in direct for b in BOARDS):
            direct = ""
        board = d.get("apply") or r["url"] or ""
        lid = next((s.split(":", 1)[1] for s in d.get("source_ids", []) if s.startswith("linkedin:")), None)
        t = tailored.get(k) or {}
        # Dec 27 2026: a tailored record whose PDF is not on disk (Dec 19 data-center-tracker uploads kept only the Drive
        # link) made run_apply.py skip the job every run ("no tailored resume"); report no PDF so prepare() re-tailors it.
        # The check runs only where the tailored folder exists (the VPS); a laptop import keeps the old behaviour.
        pdf_name = tailor_name({"company": r["company"], "title": r["title"]}) + ".pdf"
        pdf_ok = bool(t.get("url")) and (not os.path.isdir(TAILOR_DIR) or os.path.exists(os.path.join(TAILOR_DIR, pdf_name)))
        out.append({
            "key": k, "title": r["title"], "company": r["company"], "location": r["location"],
            "fit": r["fit"], "score": r["score"], "h1b": d.get("h1b") or "", "tier": tier(d.get("h1b")),
            "posted_at": r["posted_at"], "employer_url": direct, "board_url": board,
            "linkedin_url": f"https://www.linkedin.com/jobs/view/{lid}" if lid else "",
            # tailor.py saves Applicant_Name_<Company>_<Title>.pdf in .tmp/tailored; else the base resume
            "resume_pdf": pdf_name if pdf_ok else "",
            "tailored_resume_drive_url": t.get("url") or "",
            "job_description": (d.get("description") or "")[:3500],
            "salary": d.get("salary") or "",
        })
    # fresh first within a tier: postings older than ~5 days were often closed by the time the agent got there (Oct 20)
    age_days = lambda j: (datetime.now(timezone.utc) - datetime.fromisoformat(j["posted_at"])).days if j["posted_at"] else 99
    # newest first: anything posted in the last 36 h goes first, in 3-hour steps (best fit first inside a step);
    # older postings follow in the earlier order
    age_h = lambda j: (datetime.now(timezone.utc) - datetime.fromisoformat(j["posted_at"])).total_seconds() / 3600 if j["posted_at"] else 9999
    out.sort(key=lambda j: (age_h(j) > 36, int(age_h(j) // 3) if age_h(j) <= 36 else 0, j["tier"], age_days(j) > 4, -(j["score"] or 0), age_days(j)))
    # Dec 16 2026 (the applicant): best matches first (sponsor + high pay + high fit, then sponsor + fit, then pay + fit, then the rest
    # by fit score, newest first). Ordering only: every job stays in the queue. See priority.py; priority_off.flag = old order.
    import priority
    if priority.enabled():
        out.sort(key=lambda j: priority.key(j["h1b"], j["salary"], j["fit"], j["score"], j["posted_at"]))
    # Dec 3 2026 (the applicant): Google allows 3 applications per month. Count the last 30 days of submissions and let only the
    # best-ranked remaining jobs through, so no Claude slot is wasted on a job Google will reject.
    out = apply_company_caps(out, attempted)
    return out[:limit]


COMPANY_CAPS = {"google": 3}      # company key prefix (as in the job key) -> max applications per rolling 30 days


def apply_company_caps(jobs, attempted):
    cut = (datetime.now(timezone.utc) - timedelta(days=30)).replace(tzinfo=None).isoformat()
    left = {}
    for co, cap in COMPANY_CAPS.items():
        recent = [x.get("outcome") for k, x in attempted.items() if k.split("|")[0] == co and (x.get("at") or "") >= cut]
        applied, tries = recent.count("applied"), recent.count("applied") + recent.count("stuck")
        # at most `cap` submissions, and at most 2 failed tries on top, so a broken form cannot drain the whole list
        left[co] = max(0, min(cap - applied, cap + 2 - tries))
    kept = []
    for j in jobs:
        co = j["key"].split("|")[0]
        if co in left:
            if left[co] <= 0:
                continue
            left[co] -= 1
        kept.append(j)
    return kept


def set_url(key, url):
    """The Claude agent got stuck on an employer page it reached from LinkedIn/Glassdoor: remember that page as the
    job's direct link and clear the stuck mark once, so the scripts (Workday / generic) try it on the next run."""
    reg = Registry()
    row = reg.db.execute("SELECT data FROM jobs WHERE key=?", (key,)).fetchone()
    if not row:
        return False
    d = json.loads(row["data"] or "{}")
    if d.get("url_retry") or any(b in url for b in BOARDS):
        return False
    d["direct_url"], d["url_retry"] = url, 1
    reg.db.execute("UPDATE jobs SET data=? WHERE key=?", (json.dumps(d), key))
    attempted = reg.kv_get("auto_apply", {})
    if attempted.get(key, {}).get("outcome") == "stuck":
        del attempted[key]
        reg.kv_set("auto_apply", attempted)
    reg.commit()
    return True


def mark(key, outcome, note=""):
    reg = Registry()
    attempted = reg.kv_get("auto_apply", {})
    attempted[key] = {"outcome": outcome, "note": note[:500], "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    reg.kv_set("auto_apply", attempted)
    reg.commit()
    if outcome == "stuck" and CAPTCHA.search(note):
        sheet_flag_captcha(key)


CAPTCHA = re.compile(r"captcha|turnstile|not a robot|verify you are human", re.I)
CAPTCHA_NOTE = "CAPTCHA: apply manually"


def sheet_flag_captcha(key):
    """Put a visible note on the tracker row so the applicant can find captcha jobs and apply by hand (status unchanged)."""
    try:
        import run as R
        R.post_sheet(R.A.load_env(), {"action": "set_status", "key": key, "status": "", "note": CAPTCHA_NOTE})
    except Exception as e:
        print("sheet flag failed:", str(e)[:100], file=sys.stderr)


SIGNIN = re.compile(r"workday|sign.?in|account|password|register|log.?in|portal", re.I)


def signin_list():
    """Stuck-on-login jobs, one entry per company, with the best URL to open for the one-time sign-in."""
    reg = Registry()
    attempted = reg.kv_get("auto_apply", {})
    by_co = {}
    for k, v in attempted.items():
        if v.get("outcome") != "stuck" or not SIGNIN.search(v.get("note") or ""):
            continue
        r = reg.db.execute("SELECT * FROM jobs WHERE key=?", (k,)).fetchone()
        if not r:
            continue
        d = json.loads(r["data"] or "{}")
        url = d.get("direct_url") or ""
        host = re.search(r"https?://[^\s/]*(?:myworkdayjobs|workday|icims|taleo|successfactors|oraclecloud|ultipro|ukg|brassring|smartrecruiters)[^\s)\"']*",
                         v.get("note") or "")
        if host:
            url = host.group(0)
        if not url or any(b in url for b in BOARDS):
            continue
        e = by_co.setdefault(r["company"], {"company": r["company"], "url": url, "keys": [], "titles": [],
                                            "tier": tier(d.get("h1b"))})
        e["keys"].append(k)
        e["titles"].append(r["title"])
    return sorted(by_co.values(), key=lambda e: (e["tier"], -len(e["keys"])))


def requeue(keys):
    """Forget the stuck mark so the next run tries these jobs again."""
    reg = Registry()
    attempted = reg.kv_get("auto_apply", {})
    n = sum(1 for k in keys if attempted.pop(k, None) is not None)
    reg.kv_set("auto_apply", attempted)
    reg.commit()
    return n


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--signin-list", action="store_true", help="stuck-on-login jobs grouped by company (JSON)")
    ap.add_argument("--requeue", nargs="+", metavar="KEY", help="clear the stuck mark so the next run retries")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--days", type=int, default=10, help="how far back to look (jobs stay open for weeks)")
    ap.add_argument("--all-roles", action="store_true", help="ignore the data-center focus")
    ap.add_argument("--mark", nargs="+", metavar=("KEY", "OUTCOME"), help="KEY OUTCOME [note]")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--backlog", action="store_true", help="count sheet jobs from the last 72 h that are still unattempted")
    ap.add_argument("--retry-noresult", action="store_true", help="requeue jobs parked as 'no result after 2 tries' more than 20 h ago")
    ap.add_argument("--workday", action="store_true", help="only jobs whose employer/apply link is a Workday page")
    ap.add_argument("--set-url", nargs=2, metavar=("KEY", "URL"), help="remember the employer page reached for this job and requeue it once")
    ap.add_argument("--generic", action="store_true", help="only jobs with a non-Workday employer apply link (generic_apply.py)")
    a = ap.parse_args()
    if a.signin_list:
        print(json.dumps(signin_list(), ensure_ascii=False))
    elif a.requeue:
        print(requeue(a.requeue), "requeued")
    elif a.set_url:
        print("requeued" if set_url(*a.set_url) else "unchanged")
    elif a.backlog:
        q = build(10000, 3, True)
        n24 = sum(1 for j in q if j["posted_at"] and datetime.fromisoformat(j["posted_at"]) >= datetime.now(timezone.utc) - timedelta(hours=24))
        print(f"{len(q)} unattempted (last 72h), {n24} of them from the last 24h; "
              f"{sum(1 for j in q if j['employer_url'])} have an employer link, {sum(1 for j in q if not j['employer_url'])} board-only")
    elif a.retry_noresult:
        reg = Registry()
        att = reg.kv_get("auto_apply", {})
        old = datetime.now(timezone.utc) - timedelta(hours=20)
        drop = [k for k, v in att.items() if v.get("outcome") == "stuck" and "no result after 2 tries" in (v.get("note") or "")
                and datetime.fromisoformat(v["at"]) < old]
        for k in drop:
            del att[k]
        reg.kv_set("auto_apply", att)
        reg.commit()
        print(len(drop), "requeued")
    elif a.mark:
        mark(a.mark[0], a.mark[1], " ".join(a.mark[2:]))
        print("ok")
    elif a.stats:
        q = build(10000, a.days, a.all_roles)
        from collections import Counter
        print(len(q), "jobs in queue;", dict(Counter(j["tier"] for j in q)), "by tier (0=network sponsor/cap-exempt)")
        for j in q[:15]:
            print(f"  t{j['tier']} {j['score']:>3} {j['fit']:8s} {j['title'][:45]:45s} | {j['company'][:22]:22s} | "
                  f"{'EMPLOYER' if j['employer_url'] else 'board'}")
    elif a.workday:
        wd = [j for j in build(10000, a.days, a.all_roles)
              if re.search(r"myworkdayjobs\.com", (j["employer_url"] or "") + " " + (j["board_url"] or ""), re.I)]
        print(json.dumps(wd[:a.limit], ensure_ascii=False))
    elif a.generic:
        gen = [j for j in build(10000, a.days, a.all_roles)
               if j["employer_url"] and not re.search(r"myworkdayjobs\.com|linkedin\.com|glassdoor\.|indeed\.", j["employer_url"], re.I)]
        print(json.dumps(gen[:a.limit], ensure_ascii=False))
    else:
        print(json.dumps(build(a.limit, a.days, a.all_roles), ensure_ascii=False))
