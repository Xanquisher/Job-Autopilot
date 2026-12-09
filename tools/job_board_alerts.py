"""
Sheet B: compile LinkedIn / Indeed / Glassdoor job-alert emails -> filtered Excel -> email.

Reads the job-alert inbox (ALERT_GMAIL_ADDRESS) over IMAP, pulls every job out of alert emails
received in the last --hours (default 24), applies the same relevance rules as Sheet A
(tools/job_excel.py), drops expired LinkedIn postings, and emails the Excel to the same inbox.

LinkedIn jobs are verified/enriched from the public job page (posted time, salary, closed flag).
Indeed / Glassdoor links are tracking redirects, so their data comes from the alert email itself;
the alert being <24h old stands in for the posting age.

Usage:
    python tools/job_board_alerts.py               # build + email Sheet B
    python tools/job_board_alerts.py --dry-run     # build Excel only
    python tools/job_board_alerts.py --dump        # save raw alert HTML to .tmp/alert_samples/ (parser tuning)
    python tools/job_board_alerts.py --hours 48
"""

import argparse
import email
import email.header
import email.utils
import html as htmlmod
import imaplib
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import job_excel as jx  # noqa: E402
from job_alert_digest import TMP_DIR, deliver, load_env, load_seen, save_seen  # noqa: E402

SEEN_B = os.path.join(TMP_DIR, "job_alerts_seen_boards.json")  # separate from Sheet A so both sheets are complete

SENDERS = {
    "LinkedIn": ("linkedin.com",),
    "Indeed": ("indeed.com",),
    "Glassdoor": ("glassdoor.com",),
}
SKIP_SUBJECT = re.compile(r"verify|confirm|welcome|congrats|password|security|synced|sign.?in|code", re.I)


# --- HTML -> text blocks with links ------------------------------------------

class Blocks(HTMLParser):
    """Flattens HTML into a list of (text, href) chunks in document order."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self.href, self.buf = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.flush()
            self.href = dict(attrs).get("href")
        elif tag in ("br", "p", "div", "td", "tr", "li", "table", "span", "h1", "h2", "h3", "strong", "b"):
            self.flush()

    def handle_endtag(self, tag):
        if tag == "a":
            self.flush()
            self.href = None
        elif tag in ("p", "div", "td", "tr", "li", "span", "strong", "b"):
            self.flush()

    def handle_data(self, data):
        self.buf.append(data)

    def flush(self):
        t = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        if t:
            self.items.append((t, self.href))
        self.buf = []


def blocks(html_text):
    p = Blocks()
    p.feed(html_text)
    p.flush()
    return p.items


NOISE = re.compile(
    r"^(view (job|all|similar)|view jobs|see (all|more)|apply|easy apply|easily apply|since yesterday|for last \d+ days|"
    r"do these jobs|terms|privacy|help center|save|unsubscribe|manage|job alert|"
    r"new jobs?|promoted|actively recruiting|be an early applicant|show more|learn more|privacy|help|"
    r"linkedin|indeed|glassdoor|\d+ (school|company|connection)s?|this email|you are receiving|"
    r"search (for|more)|edit|update|©)",
    re.I,
)
AGE_RX = re.compile(r"^(\d+\+?\s*(minute|min|hour|hr|day|week|month)s?\s*ago|just posted|today|posted today|new)$", re.I)
MONEY_RX = re.compile(r"\$\s?\d[\d,.]*\s*[kK]?(\s*[-–]\s*\$?\s?\d[\d,.]*\s*[kK]?)?(\s*(an?|per|/)\s*(hour|hr|year|yr))?", re.I)
JOB_LINK = {
    "LinkedIn": re.compile(r"linkedin\.com/(comm/)?jobs/view/(\d+)", re.I),
    "Indeed": re.compile(r"engage\.indeed\.com/f/a/|indeed\.com/.*(jk=|/viewjob|/rc/clk|/pagead/clk|/m/viewjob|/job/)", re.I),
    "Glassdoor": re.compile(r"glassdoor\.com/.*(joblisting|job-listing|partner/|jl=|/job/)", re.I),
}


GD_AGE = re.compile(r"^(\d+)\s*([hd])\+?$", re.I)


def parse_glassdoor(items):
    """Glassdoor alerts: every field of a job card is its own <a> with the same href:
    company, rating (3.9 ★), title, location, salary, badges (Easy Apply...), age (12h / 1d / 5d)."""
    groups, order = {}, []
    for text, href in items:
        if not href or "jobListing" not in href:
            continue
        key = re.sub(r"[?&]pos=\d+", "", href) + (re.search(r"pos=(\d+)", href) or [""])[0]
        if key not in groups:
            groups[key] = {"href": href, "texts": []}
            order.append(key)
        groups[key]["texts"].append(text.strip())
    jobs = []
    for k in order:
        g = groups[k]
        texts = [t for t in g["texts"] if t and "★" not in t]
        age = next((t for t in texts if GD_AGE.match(t)), "")
        salary = next((t for t in texts if "$" in t), "")
        rest = [t for t in texts if t not in (age, salary) and not re.fullmatch(
            r"easy apply|best place to work|new|hot job|actively hiring|urgently hiring|top company|[\d.]+", t, re.I)]
        if len(rest) < 2:
            continue
        company, title = rest[0], rest[1]
        location = rest[2] if len(rest) > 2 else ""
        dt = None
        m = GD_AGE.match(age)
        if m:
            n = int(m.group(1))
            dt = datetime.now(timezone.utc) - (timedelta(hours=n) if m.group(2).lower() == "h" else timedelta(days=n))
        jobs.append({
            "title": title, "company": company, "location": location, "url": g["href"],
            "via": "Glassdoor", "source": "Glassdoor", "posted": age, "posted_dt": dt,
            "salary": re.sub(r"\s*\((Employer|Glassdoor) est\.\)", "", salary), "job_type": "",
            "description": "", "linkedin_id": None,
        })
    return jobs


def parse_linkedin(items):
    """LinkedIn alerts: title (linked to /comm/jobs/view/<id>), "Company · City, State, Country", extras.
    Forwarded copies wrap every line in the link; direct alerts link only the title."""
    cards, order, current = {}, [], None
    for text, href in items:
        if not text.strip():
            continue
        m = re.search(r"linkedin\.com/comm/jobs/view/(\d+)", href or "")
        if not m:
            # Direct alerts: only the title is a link; the "Company · Location" line follows as plain text
            if current and not href and len(cards[current]["texts"]) < 4:
                cards[current]["texts"].append(text.strip())
            continue
        current = m.group(1)
        if current not in cards:
            cards[current] = {"href": href, "texts": []}
            order.append(current)
        cards[current]["texts"].append(text.strip())
    jobs = []
    for jid in order:
        texts = [t for t in cards[jid]["texts"] if not NOISE.search(t)]
        if not texts:
            continue
        title = texts[0]
        line = next((t for t in texts[1:] if "·" in t), "")
        company, _, location = (x.strip() for x in line.partition("·"))
        salary = next((MONEY_RX.search(t).group(0) for t in texts if MONEY_RX.search(t)), "")
        jobs.append({
            "title": title, "company": company, "location": location,
            "url": f"https://www.linkedin.com/jobs/view/{jid}", "via": "LinkedIn", "source": "LinkedIn",
            "posted": "", "posted_dt": None, "salary": salary, "job_type": "", "description": "", "linkedin_id": jid,
        })
    return jobs


def parse_alert(source, html_text):
    """Return list of jobs from one alert email: anchor text on a job link = title; next lines = company/location/etc."""
    items = blocks(html_text)
    if source == "Glassdoor":
        return parse_glassdoor(items)
    if source == "LinkedIn":
        return parse_linkedin(items)
    jobs, used = [], set()
    rx = JOB_LINK[source]
    for i, (text, href) in enumerate(items):
        if not href or not rx.search(href) or NOISE.search(text) or len(text) < 6 or len(text) > 140:
            continue
        if MONEY_RX.fullmatch(text) or AGE_RX.fullmatch(text):
            continue
        m = re.search(r"jobs/view/(\d+)", href)
        jid = m.group(1) if m else href.split("?")[0] + text
        if jid in used:
            continue
        used.add(jid)
        # Following non-link lines (until the next job link) carry company / location / salary / age
        extra = []
        for t2, h2 in items[i + 1:i + 8]:
            if h2 and rx.search(h2) and not NOISE.search(t2) and t2 != text:
                break
            if not NOISE.search(t2) and t2 != text:
                extra.append(t2)
        company, location, salary, age = "", "", "", ""
        rest = []
        for t2 in extra:
            if not salary and MONEY_RX.search(t2):
                salary = MONEY_RX.search(t2).group(0)
            elif not age and AGE_RX.match(t2.strip()):
                age = t2.strip()
            elif "·" in t2 and not company:  # LinkedIn style: "Company · City, ST (Remote)"
                company, _, location = (s.strip() for s in t2.partition("·"))
            else:
                rest.append(t2)
        rest = [r for r in rest if not re.fullmatch(r"[\d.]+|[-|·•]", r)]  # drop star ratings / separators
        desc = max((r for r in rest if len(r) > 60), key=len, default="")
        rest = [r for r in rest if r != desc]
        if not location:  # Indeed/Glassdoor style: "- City, ST"
            loc = next((r for r in rest if r.startswith("- ") or jx.US_LOC.search(r) or re.search(r"remote|hybrid", r, re.I)), "")
            if loc:
                rest.remove(loc)
                location = loc.lstrip("- ").strip()
        if not company and rest:
            company = rest.pop(0)
        jobs.append({
            "title": text, "company": company, "location": location, "url": href,
            "via": source, "source": source, "posted": age,
            "posted_dt": jx.parse_relative_age(age) if age else None,
            "salary": salary, "job_type": "", "description": desc, "linkedin_id": m.group(1) if m else None,
        })
    return jobs


# --- LinkedIn verification ------------------------------------------------------

def linkedin_check(job):
    """Fill posted time/salary and detect closed postings from the public job page.
    Returns True (open), False (closed) or None (couldn't verify: throttled / network error)."""
    page = None
    for attempt in range(3):  # LinkedIn throttles bursts (429/999); back off and retry
        try:
            req = urllib.request.Request(
                f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job['linkedin_id']}",
                headers={"User-Agent": "Mozilla/5.0"})
            page = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
            if "posted-time-ago" in page or "no longer accepting" in page.lower():
                break
        except Exception:
            pass
        page = None
        time.sleep(4 * (attempt + 1))
    if page is None:
        return None
    if re.search(r"no longer accepting applications", page, re.I):
        return False
    m = re.search(r'posted-time-ago__text[^>]*>\s*([^<]+)<', page)
    if m:
        job["posted"] = m.group(1).strip()
        job["posted_dt"] = jx.parse_relative_age(job["posted"]) or job["posted_dt"]
    m = re.search(r'compensation__salary[^>]*>\s*([^<]+)<', page)
    if m and not job["salary"]:
        job["salary"] = htmlmod.unescape(m.group(1).strip())
    m = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', page, re.S)
    if m:
        job["description"] = re.sub(r"<[^>]+>", " ", m.group(1))
    for label, key in (("Employment type", "job_type"),):
        m = re.search(label + r'\s*</h3>\s*<span[^>]*>\s*([^<]+)<', page)
        if m:
            job[key] = m.group(1).strip()
    if not job["company"]:
        m = re.search(r'topcard__org-name-link[^>]*>\s*([^<]+)<', page)
        job["company"] = m.group(1).strip() if m else ""
    if not job["location"]:
        m = re.search(r'topcard__flavor--bullet[^>]*>\s*([^<]+)<', page)
        job["location"] = m.group(1).strip() if m else ""
    return True


# --- IMAP -------------------------------------------------------------------------

def dec(s):
    return str(email.header.make_header(email.header.decode_header(s or "")))


def fetch_alert_emails(env, hours, log, skip_ids=None, seen_out=None):
    """skip_ids: Message-IDs already processed (only a cheap header fetch is done for them).
    seen_out: list that receives the Message-IDs handled this time (caller persists them after success)."""
    skip_ids = skip_ids or set()
    M = imaplib.IMAP4_SSL("imap.gmail.com")
    M.login(env["ALERT_GMAIL_ADDRESS"], env["ALERT_GMAIL_APP_PASSWORD"].replace(" ", ""))
    M.select('"[Gmail]/All Mail"', readonly=True)
    since = (datetime.now() - timedelta(hours=hours + 24)).strftime("%d-%b-%Y")
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    out = []
    done = set()
    for source, domains in SENDERS.items():
        nums = []
        for dom in domains:
            _, data = M.search(None, f'(SINCE {since} FROM "{dom}")')
            nums += data[0].split()
        if source == "LinkedIn":  # alerts forwarded by hand arrive from the applicant's own address
            # Gmail's IMAP BODY search is word-based (URLs don't match), so search the word and verify below
            _, data = M.search(None, f'(SINCE {since} BODY "linkedin")')
            nums += data[0].split()
        for num in nums:
            if num in done:
                continue
            if skip_ids or seen_out is not None:
                _, hdr = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                mid = (email.message_from_bytes(hdr[0][1])["Message-ID"] or "").strip()
                if mid and mid in skip_ids:
                    done.add(num)
                    continue          # processed in an earlier run: its jobs are already in the registry
                if mid and seen_out is not None:
                    seen_out.append(mid)
            _, msg_data = M.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(msg_data[0][1])
            subj = dec(msg["Subject"])
            try:
                received = email.utils.parsedate_to_datetime(msg["Date"])
                if received.tzinfo is None:
                    received = received.replace(tzinfo=timezone.utc)
            except Exception:
                received = None
            if received and received < cutoff:
                continue
            if SKIP_SUBJECT.search(subj):
                continue
            body = ""
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
                    break
            if source == "LinkedIn" and "linkedin.com/comm/jobs/view" not in body:
                continue  # mentions LinkedIn but isn't a LinkedIn job alert (e.g. our own notification)
            if body:
                done.add(num)
                out.append((source, subj, received, body))
    M.logout()
    log(f"  Alert emails in last {hours}h: " + ", ".join(f"{s}={sum(1 for o in out if o[0] == s)}" for s in SENDERS))
    return out


def collect_board_jobs(env, hours, log, dump=False, verify_linkedin=True, skip_ids=None, seen_out=None):
    """Alert emails -> relevant, still-open job dicts (not yet freshness-filtered/enriched).
    verify_linkedin=False skips the per-job LinkedIn page checks: v2 drops already-seen jobs first and
    checks only the new ones itself (re-checking every alert job hourly made runs take 25+ minutes)."""
    mails = fetch_alert_emails(env, hours, log, skip_ids=skip_ids, seen_out=seen_out)
    raw = []
    for i, (source, subj, received, body) in enumerate(mails):
        if dump:
            d = os.path.join(TMP_DIR, "alert_samples")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"{source}_{i}.html"), "w", encoding="utf-8") as f:
                f.write(body)
        jobs = parse_alert(source, body)
        for j in jobs:
            # "1 day ago" / "12h" in an alert means relative to when the email arrived, not now
            j["posted_dt"] = jx.parse_relative_age(j["posted"], ref=received) if j.get("posted") else None
            # No age shown -> posting time unknown -> left out (LinkedIn gets it from the job page below)
        log(f"   {source}: '{subj[:60]}' -> {len(jobs)} jobs")
        raw += jobs

    # Relevance first (cheap), then verify LinkedIn postings are still open
    candidates = [j for j in raw if jx.title_ok(j["title"])]
    closed = unverified = 0
    checked = {}
    for j in candidates:
        jid = j.get("linkedin_id")
        if not jid or not verify_linkedin:
            continue
        if jid not in checked:  # the same job often appears in several alerts
            checked[jid] = (linkedin_check(j), dict(j))
            time.sleep(1.0)
        else:
            j.update({k: v for k, v in checked[jid][1].items() if k in ("posted", "posted_dt", "salary", "job_type", "description", "company", "location")})
        status = checked[jid][0]
        if status is False:
            j["closed"] = True
            closed += 1
        elif status is None:
            # Alerts include week-old jobs, so an unverified posting date can't be trusted; retried next run
            j["closed"] = True
            unverified += 1
    candidates = [j for j in candidates if not j.get("closed")]
    for j in candidates:  # after enrichment the real posting time decides freshness
        if j["source"] == "LinkedIn" and j["posted"]:
            j["assume_fresh"] = False
    log(f"  Job boards: {len(raw)} jobs in alerts, {len(candidates)} relevant + open "
        f"({closed} closed dropped, {unverified} LinkedIn unverified -> retried next run)")
    return candidates


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dump", action="store_true", help="save raw alert HTML for parser tuning")
    ap.add_argument("--no-telegram", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    log = print
    env = load_env()

    log(f"[{datetime.now():%Y-%m-%d %H:%M}] Sheet B: reading job-board alert emails...")
    candidates = collect_board_jobs(env, args.hours, log, dump=args.dump)

    seen = load_seen(SEEN_B)
    jobs = [j for j in jx.prepare(candidates) if j["key"] not in seen]
    log(f"  {len(jobs)} relevant, open, last-24h, not already sent")
    for j in jobs:
        log(f"   [{j['score']}] {j['title']} | {j['company']} | {j['location']} | {jx.posted_label(j)} | {j.get('salary') or '-'}")
    if not jobs:
        return
    ok = deliver(env, jobs, "Sheet B - LinkedIn + Indeed + Glassdoor", "SheetB_boards", log,
                 dry_run=args.dry_run, telegram=not args.no_telegram)
    if ok:
        today = datetime.now().strftime("%Y-%m-%d")
        for j in jobs:
            seen[j["key"]] = today
        save_seen(seen, SEEN_B)


if __name__ == "__main__":
    main()
