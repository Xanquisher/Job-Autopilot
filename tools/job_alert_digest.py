"""
Sheet A: daily networking job sheet (Google Jobs + company career sites) -> Excel -> email.

Sources:
  - Google Jobs via SerpAPI, last-24h filter (aggregates LinkedIn, Indeed, ZipRecruiter, Monster,
    SimplyHired, CareerBuilder, Glassdoor and company sites)
  - Greenhouse job boards of target companies (free)

Only relevant, engineering-level networking/infra jobs posted in the last 24h are kept
(filters live in tools/job_excel.py). Jobs already sent are skipped on later runs.

Usage:
    python tools/job_alert_digest.py                 # full run (SerpAPI + free sources), email Excel
    python tools/job_alert_digest.py --free-only     # skip SerpAPI (use for extra daytime runs)
    python tools/job_alert_digest.py --dry-run       # build Excel in .tmp, send nothing, don't mark seen
    python tools/job_alert_digest.py --test-email    # verify SMTP settings

.env keys:
    SERPAPI_KEY, TELEGRAM_TOKEN, TELEGRAM_USER_ID (optional)
    ALERT_GMAIL_ADDRESS, ALERT_GMAIL_APP_PASSWORD, ALERT_EXTRA_TO (optional, comma-separated)
"""

import argparse
import html
import json
import os
import re
import smtplib
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import job_excel as jx  # noqa: E402

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = os.path.join(BASE_DIR, ".tmp")
ENV_PATH = os.path.join(BASE_DIR, ".env")
SEEN_PATH = os.path.join(TMP_DIR, "job_alerts_seen.json")
BUDGET_PATH = os.path.join(TMP_DIR, "serpapi_usage.json")

SERPAPI_MONTHLY_CAP = 230  # leave ~20 of the 250 free searches for manual use

# One SerpAPI search each per full run: (query, location). 6/day ~= 180/month.
# Plain (unquoted) queries: quoted phrases + the 24h chip return junk results.
SERPAPI_QUERIES = [
    ("network engineer", "United States"),
    ("network engineer", "United States"),
    ("junior network engineer", "United States"),
    ("network administrator", "United States"),
    ("systems administrator network", "United States"),
    ("data center network engineer", "United States"),
]
SERPAPI_WEEKEND_QUERIES = [  # swapped in on Sat/Sun to widen coverage without extra budget
    ("network analyst", "United States"),
    ("infrastructure engineer network", "United States"),
    ("data center engineer", "United States"),
    ("systems engineer network", "United States"),
    ("network development engineer", "United States"),
    ("network administrator", "United States"),
]

# Greenhouse board tokens verified 2026-09-29.
GREENHOUSE_BOARDS = [
    "cloudflare", "databricks", "coreweave", "datadog", "stripe", "fastly", "zscaler",
    "netskope", "anthropic", "purestorage", "twilio", "discord", "robinhood", "togetherai",
]


# --- Helpers -----------------------------------------------------------------

def load_env():
    env = {}
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    env.update({k: v for k, v in os.environ.items() if k.startswith(("ALERT_", "SERPAPI", "TELEGRAM"))})
    return env


def get_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 JobAlertDigest/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def load_seen(path=SEEN_PATH):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_seen(seen, path=SEEN_PATH):
    os.makedirs(TMP_DIR, exist_ok=True)
    cutoff = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")
    seen = {k: v for k, v in seen.items() if v >= cutoff}  # keep file small
    with open(path, "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=1)


def serpapi_usage():
    month = datetime.now().strftime("%Y-%m")
    usage = {"month": month, "searches": 0}
    if os.path.exists(BUDGET_PATH):
        with open(BUDGET_PATH, encoding="utf-8") as f:
            usage = json.load(f)
        if usage.get("month") != month:
            usage = {"month": month, "searches": 0}
    return usage


def bump_serpapi_usage(n):
    usage = serpapi_usage()
    usage["searches"] += n
    os.makedirs(TMP_DIR, exist_ok=True)
    with open(BUDGET_PATH, "w", encoding="utf-8") as f:
        json.dump(usage, f, indent=2)


# --- Sources -----------------------------------------------------------------

SALARY_RX = re.compile(r"\$?\d[\d,.]*\s*[kK]?\s*[–-]\s*\$?\d[\d,.]*\s*[kK]?\s*(an?|per)\s*(hour|year|yr|hr)|"
                       r"\$?\d[\d,.]*\s*[kK]?\s*(an?|per)\s*(hour|year|yr|hr)", re.I)
JOB_TYPES = ("Full-time", "Part-time", "Contractor", "Internship", "Temporary", "Per diem")


def fetch_serpapi(api_key, log):
    queries = SERPAPI_WEEKEND_QUERIES if datetime.now().weekday() >= 5 else SERPAPI_QUERIES
    # Live count from SerpAPI (free call) so other tools/machines sharing the key are counted too.
    try:
        left = get_json(f"https://serpapi.com/account.json?api_key={api_key}").get("plan_searches_left", 0)
    except Exception:
        left = 250 - SERPAPI_MONTHLY_CAP + 1 if serpapi_usage()["searches"] >= SERPAPI_MONTHLY_CAP else 250
    reserve = 250 - SERPAPI_MONTHLY_CAP
    jobs, calls = [], 0
    for q, loc in queries:
        if left - calls <= reserve:
            log(f"  SerpAPI: only {left - calls} searches left this month; skipping remaining queries")
            break
        params = urllib.parse.urlencode({
            "engine": "google_jobs", "q": q, "location": loc, "hl": "en", "gl": "us",
            "chips": "date_posted:today", "api_key": api_key,
        })
        data = None
        for attempt in (1, 2):  # SerpAPI occasionally times out; one retry (60s timeout)
            try:
                data = get_json(f"https://serpapi.com/search.json?{params}", timeout=60)
                break
            except Exception as e:
                log(f"  SerpAPI '{q}' attempt {attempt} failed: {e}")
        calls += 1
        if data is None:
            continue
        if data.get("error"):
            if "hasn't returned any results" not in data["error"]:
                log(f"  SerpAPI '{q}' error: {data['error']}")
            continue
        for it in data.get("jobs_results", []):
            ext = it.get("extensions", []) or []
            dext = it.get("detected_extensions", {}) or {}
            age = next((e for e in ext if re.search(r"ago|just posted|today", e, re.I)), dext.get("posted_at", ""))
            salary = dext.get("salary") or next((e for e in ext if SALARY_RX.search(e)), "")
            jtype = dext.get("schedule_type") or next((e for e in ext if e in JOB_TYPES), "")
            opts = it.get("apply_options", []) or []
            jobs.append({
                "title": it.get("title", ""),
                "company": it.get("company_name", ""),
                "location": it.get("location", "") + (" (Remote)" if dext.get("work_from_home") or "Work from home" in ext else ""),
                "url": opts[0]["link"] if opts else it.get("share_link", ""),
                "via": "Google Jobs: " + ", ".join(o.get("title", "") for o in opts[:3]),
                "posted": age,
                "posted_dt": jx.parse_relative_age(age),
                "assume_fresh": True,  # the search itself is restricted to the last 24h
                "salary": salary.replace("–", "-"),
                "job_type": jtype,
                "description": it.get("description", ""),
                "source": "Google Jobs",
            })
    bump_serpapi_usage(calls)
    log(f"  SerpAPI: {calls} searches, {len(jobs)} raw results")
    return jobs


def greenhouse_description(job):
    board, jid = job.get("gh") or (None, None)
    if not jid:
        return ""
    try:
        return html.unescape(get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}").get("content", ""))
    except Exception:
        return ""


def fetch_greenhouse(log):
    jobs = []
    for board in GREENHOUSE_BOARDS:
        try:
            data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
        except Exception as e:
            log(f"  Greenhouse '{board}' failed: {e}")
            continue
        for j in data.get("jobs", []):
            ts = j.get("first_published") or j.get("updated_at")
            try:
                dt = datetime.fromisoformat(ts) if ts else None
            except ValueError:
                dt = None
            jobs.append({
                "title": j.get("title", ""),
                "company": j.get("company_name") or board.title(),
                "location": (j.get("location") or {}).get("name", ""),
                "url": j.get("absolute_url", ""),
                "via": "Company career site",
                "posted": "",
                "posted_dt": dt,
                "salary": "",
                "job_type": "",
                "description": "",
                "gh": (board, j.get("id")),  # full JD fetched later, only for jobs that pass filters
                "source": "Greenhouse",
            })
    log(f"  Greenhouse ({len(GREENHOUSE_BOARDS)} companies): {len(jobs)} raw postings")
    return jobs


# --- Delivery -------------------------------------------------------------------

def summary_html(jobs, heading, note=""):
    rows = []
    for j in jobs[:15]:
        meta = " · ".join(x for x in [j["company"], j["location"], j.get("salary"), jx.posted_label(j)] if x)
        rows.append(
            f'<tr><td style="padding:6px 8px 6px 0;font-weight:700;color:#1F3864;vertical-align:top">{j["score"]}</td>'
            f'<td style="padding:6px 0;border-bottom:1px solid #eee">'
            f'<a href="{html.escape(j.get("url") or "")}" style="font-weight:600;color:#1a56db;text-decoration:none">'
            f'{html.escape(j["title"])}</a><br><span style="color:#555;font-size:13px">{html.escape(meta)}</span></td></tr>'
        )
    more = f"<p>…plus {len(jobs) - 15} more in the attached Excel.</p>" if len(jobs) > 15 else ""
    return (
        '<div style="font-family:Arial,sans-serif;max-width:700px">'
        f'<h2 style="margin:0 0 4px">{html.escape(heading)}</h2>'
        f'<p style="color:#666;margin:0 0 12px">{datetime.now():%a %b %d, %Y %I:%M %p} · posted in the last 24h · '
        f'no technician / senior / clearance roles. {html.escape(note)}</p>'
        '<p style="margin:0 0 8px"><b>Top matches</b> (fit score, best first). Full list in the attached Excel.</p>'
        f'<table style="border-collapse:collapse">{"".join(rows)}</table>{more}</div>'
    )


def _daily_mode():
    """Dec 16 2026 (the applicant): ONE daily email at 8 AM ET (jobs_v2/daily_digest.py). Every other update email is held back and
    written to .tmp/email_suppressed.log instead. Back to the old emails: create tools/daily_digest_off.flag next to this file."""
    return not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "daily_digest_off.flag"))


def send_email(env, subject, text, body, attachments=(), daily=False):
    if not daily and _daily_mode():
        try:
            tmp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".tmp")
            os.makedirs(tmp, exist_ok=True)
            with open(os.path.join(tmp, "email_suppressed.log"), "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%Y-%m-%d %H:%M}] {subject}\n{text[:1500]}\n---\n")
        except Exception:
            pass
        return True, "held back (daily-digest mode; see .tmp/email_suppressed.log)"
    user = env.get("ALERT_GMAIL_ADDRESS")
    pw = (env.get("ALERT_GMAIL_APP_PASSWORD") or "").replace(" ", "")
    if not user or not pw:
        return False, "ALERT_GMAIL_ADDRESS / ALERT_GMAIL_APP_PASSWORD not set in .env"
    to = [user] + [a.strip() for a in env.get("ALERT_EXTRA_TO", "").split(",") if a.strip()]
    msg = MIMEMultipart("mixed")
    msg["Subject"], msg["From"], msg["To"] = subject, user, ", ".join(to)
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(text, "plain", "utf-8"))
    alt.attach(MIMEText(body, "html", "utf-8"))
    msg.attach(alt)
    for path in attachments:
        with open(path, "rb") as f:
            part = MIMEApplication(f.read(), Name=os.path.basename(path))
        part["Content-Disposition"] = f'attachment; filename="{os.path.basename(path)}"'
        msg.attach(part)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
            s.login(user, pw)
            s.sendmail(user, to, msg.as_string())
        return True, f"emailed {', '.join(to)}"
    except Exception as e:
        return False, f"email failed: {e}"


def send_telegram(env, jobs, label):
    token, chat = env.get("TELEGRAM_TOKEN"), env.get("TELEGRAM_USER_ID")
    if not token or not chat:
        return False, "Telegram not configured"
    lines = [f"🔔 {label}: {len(jobs)} new job(s). Excel sent to email."]
    for j in jobs[:10]:
        lines.append(f"\n[{j['score']}] {j['title']} — {j['company']} ({j['location']})\n{j.get('url', '')}")
    data = urllib.parse.urlencode({"chat_id": chat, "text": "\n".join(lines)[:4000],
                                   "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20)
        return True, "sent to Telegram"
    except Exception as e:
        return False, f"Telegram failed: {e}"


def deliver(env, jobs, sheet_label, file_stem, log, dry_run=False, telegram=True, note=""):
    """Write Excel, email it (+Telegram). Returns True if delivered."""
    path = os.path.join(TMP_DIR, "job_sheets", f"{file_stem}_{datetime.now():%Y-%m-%d_%H%M}.xlsx")
    jx.write_excel(jobs, path, sheet_label)
    log(f"  Excel: {path}")
    if dry_run:
        return False
    heading = f"{len(jobs)} new jobs: {sheet_label}"
    text = "\n\n".join(f"[{j['score']}] {j['title']} | {j['company']} | {j['location']}\n{j.get('url', '')}" for j in jobs)
    ok, msg = send_email(env, f"📊 {sheet_label}: {len(jobs)} new jobs, {datetime.now():%b %d}", text,
                         summary_html(jobs, heading, note), [path])
    log(f"  {msg}")
    if telegram:
        tok, tmsg = send_telegram(env, jobs, sheet_label)
        log(f"  {tmsg}")
        ok = ok or tok
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--free-only", action="store_true", help="skip SerpAPI")
    ap.add_argument("--dry-run", action="store_true", help="build Excel only; don't send or mark seen")
    ap.add_argument("--test-email", action="store_true", help="send a test email and exit")
    ap.add_argument("--no-telegram", action="store_true")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    log = print
    env = load_env()

    if args.test_email:
        ok, msg = send_email(env, "Job alert test ✅", "Job alert email is working.", "<p>Job alert email is working.</p>")
        log(msg)
        sys.exit(0 if ok else 1)

    log(f"[{datetime.now():%Y-%m-%d %H:%M}] Sheet A: fetching jobs...")
    raw = []
    if not args.free_only and env.get("SERPAPI_KEY"):
        raw += fetch_serpapi(env["SERPAPI_KEY"], log)
    raw += fetch_greenhouse(log)

    seen = load_seen()
    jobs = [j for j in jx.prepare(raw) if j["key"] not in seen]
    log(f"  {len(jobs)} new relevant job(s) posted in the last 24h")
    for j in jobs:
        log(f"   [{j['score']}] {j['title']} | {j['company']} | {j['location']} | {jx.posted_label(j)} | {j.get('salary') or '-'}")
    if not jobs:
        return

    ok = deliver(env, jobs, "Sheet A - Google Jobs + Company Sites", "SheetA_search", log,
                 dry_run=args.dry_run, telegram=not args.no_telegram)
    if ok:  # only mark as seen once delivered somewhere
        today = datetime.now().strftime("%Y-%m-%d")
        for j in jobs:
            seen[j["key"]] = today
        save_seen(seen)


if __name__ == "__main__":
    main()
