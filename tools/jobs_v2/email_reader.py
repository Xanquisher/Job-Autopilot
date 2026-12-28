"""
AI Email Reader (v2): employer emails in the job inbox -> status + notes on the v2 sheet, alerts by email.

Pipeline per email (each email is processed once; remembered in the registry DB):
  1. skip job-alert digests, our own notifications, account/security codes, newsletters (cheap rules)
  2. AI classifies it (private providers only: Groq / NVIDIA / Google, never Mistral) and must quote the exact
     sentence that proves the classification
  3. the quote is verified to be in the email; interviews / rejections / offers also need the quote to actually
     say so, otherwise the email is downgraded to "other" (no false alarms)
  4. matched to a job row on the v2 sheet by company (+ title) and the row's My Status / Notes are updated
  5. important events (interview, assessment, rejection, action needed, recruiter, offer) are emailed,
     only when V2_EMAIL_ALERTS=1 (off while v1's tracker is still running, to avoid duplicate alerts)

Usage:
    python tools/jobs_v2/email_reader.py                 # process new emails (last 3 days)
    python tools/jobs_v2/email_reader.py --days 7 --dry-run
"""

import argparse
import email
import email.header
import email.utils
import html as htmlmod
import imaplib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from llm import ask_json  # noqa: E402
from registry import Registry, company_norm  # noqa: E402
import job_alert_digest as A  # noqa: E402

ET = ZoneInfo("America/New_York")

SKIP_FROM = re.compile(r"jobalert|jobs ?alert|ziprecruiter|jobalerts-noreply|jobs-listings@linkedin|jobs-noreply@linkedin|noreply@glassdoor|"
                       r"info@glassdoor|jm\.indeed|match\.indeed|alerts@ziprecruiter|accounts\.google|no-reply@google|"
                       r"forwarding-noreply|drive-shares|newsletters?|editors-noreply|invitations@linkedin", re.I)
SKIP_SUBJECT = re.compile(r"verif|security code|login code|sign in to|passkey|with code|fresh opportunities|new roles|one.?time|passcode|password|reset your|confirm your (email|identity)|"
                          r"new account|account (created|registration)|welcome to|job alert|new jobs|jobs (for|like) you|"
                          r"recommended|share request|accepted your invitation|newsletter|webinar|📋|⚡|🔔|📊|📬", re.I)

# Primary-only rule (Dec 16 2026): read EVERY mail in Gmail's Primary tab, whoever sent it; skip only the
# Promotions / Social / Updates / Forums tabs. Read-only: nothing in the inbox is deleted, archived or labelled.
# Switch back to the old sender/subject filters: create tools/jobs_v2/primary_only_off.flag
NON_PRIMARY = "(category:promotions OR category:social OR category:updates OR category:forums)"
PRIMARY_OFF = os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "primary_only_off.flag"))


def non_primary_nums(M, since):
    """IMAP sequence numbers (as bytes) of mails in the four non-Primary tabs, via a read-only Gmail search."""
    try:
        _, d = M.search(None, "X-GM-RAW", f'"{NON_PRIMARY} after:{since}"')
        return set(d[0].split())
    except Exception as e:
        print(f"  category search failed ({e}); falling back to the old sender/subject filters")
        return None


def part(resp):
    """The (header/body bytes) of an IMAP fetch reply, or None when Gmail answers with a bare status."""
    for x in resp or []:
        if isinstance(x, tuple) and len(x) > 1 and isinstance(x[1], (bytes, bytearray)):
            return x[1]
    return None


TYPES = ["confirmation", "interview", "assessment", "rejection", "action_needed", "recruiter_message", "offer", "other"]
# action_needed adds a note only: it doesn't prove he applied (e.g. "opt in to SMS", "finish your draft")
STATUS_FOR = {"confirmation": "Applied", "assessment": "Applied",
              "interview": "Interview", "rejection": "Rejected", "offer": "Offer"}
LABEL = {"confirmation": "✓ Application confirmed", "interview": "📅 Interview request", "assessment": "📝 Assessment",
         "rejection": "❌ Rejection", "action_needed": "⚠️ Action needed", "recruiter_message": "💬 Recruiter message",
         "offer": "🎉 Offer", "other": "· Other"}
ALERT_TYPES = {"interview", "assessment", "rejection", "action_needed", "recruiter_message", "offer"}
# The quote must actually say it for these high-stakes types
PROOF = {
    "interview": re.compile(r"interview|schedule|availability|calendly|call with|speak with|meet with|phone screen", re.I),
    "rejection": re.compile(r"not (be )?(moving|move|proceed)|other candidates|not (been )?selected|regret|filled|"
                            r"unable to offer|no longer|decided to|not a match|not to move", re.I),
    "offer": re.compile(r"offer", re.I),
    "assessment": re.compile(r"assessment|test|challenge|hackerrank|codility|questionnaire|exercise", re.I),
    "action_needed": re.compile(r"complete|finish|submit|provide|upload|sign|click|log in|login|action|required|needed", re.I),
}

SYSTEM = ("You read emails from a job seeker's inbox and classify employer/recruiter emails precisely. "
          "Quote evidence exactly. Answer ONLY with a JSON object.")
TEMPLATE = """The job seeker (the applicant) applies to network/IT infrastructure jobs. Classify this email.

FROM: {sender}
SUBJECT: {subject}
BODY:
{body}

Return JSON:
{{"type": one of {types},
  "company": "hiring company name (not the ATS/vendor like Workday, Greenhouse, Indeed)",
  "job_title": "job title if stated, else empty",
  "confidence": number 0-1,
  "evidence": "the EXACT sentence copied from the email that proves the type",
  "action": "what the applicant must do next, if anything, else empty",
  "deadline": "deadline if stated, else empty"}}
Definitions:
- confirmation: application received/submitted; may say "if selected we will contact you" (that is NOT an interview).
- interview: they ask to schedule/hold an interview or call, or send a time/link for one.
- assessment: they ask him to complete a test/assessment/questionnaire.
- rejection: they say they will not move forward / chose other candidates / position filled.
- action_needed: he must do something to complete the application (finish an application on their site, provide documents).
- recruiter_message: a person reaching out about a role or his profile (not an automated confirmation).
- offer: a job offer. other: anything else (marketing, newsletters, account notices).
Never infer: "Unfortunately we can't answer calls" is not a rejection; "a recruiter may schedule a call" is not an interview."""


def dec(s):
    return str(email.header.make_header(email.header.decode_header(s or "")))


def body_text(msg):
    plain, htm = "", ""
    for part in msg.walk():
        ct = part.get_content_type()
        payload = part.get_payload(decode=True) if ct in ("text/plain", "text/html") else None
        if not payload:
            continue
        t = payload.decode(part.get_content_charset() or "utf-8", "ignore")
        if ct == "text/plain" and not plain:
            plain = t
        elif ct == "text/html" and not htm:
            htm = t
    if htm:
        htm = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", htm, flags=re.S | re.I)
        htm = htmlmod.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<br\s*/?>|</p>|</div>|</tr>", "\n", htm, flags=re.I)))
    text = f"{plain}\n{htm}" if plain else htm     # Indeed Apply puts the company only in the HTML part
    return re.sub(r"[ \t‌​ ͏]+", " ", text).strip()


def _n(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def quote_in_email(ev, subject, body):
    """The AI's quote must really be in the email. Quotes shortened with '...' are checked piece by piece."""
    hay = _n(f"{subject} {body}")
    parts = [_n(p) for p in re.split(r"\.\.\.|…", ev or "") if len(_n(p)) >= 6]
    return bool(parts) and all(p in hay for p in parts)


def classify(env, sender, subject, body, bulk=False):
    prompt = TEMPLATE.format(sender=sender, subject=subject, body=body[:5000], types=TYPES)
    data, meta = ask_json(env, SYSTEM, prompt, max_tokens=700, private=True)
    if not data:
        return None, meta
    t = str(data.get("type", "other")).strip().lower().replace(" ", "_")
    if t not in TYPES:
        t = "other"
    if t == "recruiter_message" and bulk:
        t = "other"        # mass mailings (List-Unsubscribe) are job-board marketing, not a person writing to him
    ev = str(data.get("evidence") or "")
    proven = quote_in_email(ev, subject, body)
    if t in PROOF and not (proven and PROOF[t].search(ev)):
        # The AI's claim isn't backed by the email's own words: never raise a false alarm
        data["note"] = f"AI said {t} but the email doesn't state it"
        t = "confirmation" if re.search(r"appl(y|ied|ication)", f"{subject} {body[:800]}", re.I) and t != "confirmation" else "other"
    data["type"], data["proven"] = t, proven
    return data, meta


def load_rows(reg):
    """Jobs that are on the v2 sheet, from the local registry (same keys as the sheet). Reading the whole sheet
    every hour was slow and failed ~1 in 6 runs once the sheet grew."""
    return [{"title": r["title"], "company": r["company"], "key": r["key"], "status": ""}
            for r in reg.db.execute("SELECT title, company, key FROM jobs WHERE status='sent'")]


def _co(s):
    """Company for matching: '&' == 'and', legal suffixes dropped ('Bank & Trust Company' == 'Bank and Trust')."""
    return company_norm(re.sub(r"\s*&\s*", " and ", s or ""))


def match(rows, data, sender, subject, body):
    """Rows for this email: AI-named company first, then the company appearing in sender/subject."""
    cands = []
    ai_co = _co(data.get("company"))
    head = _n(f"{sender} {subject}")
    for r in rows:
        rc = _co(r["company"])
        if len(rc) < 3:
            continue
        if ai_co and (ai_co == rc or (len(rc) >= 5 and (rc in ai_co or ai_co in rc))):
            cands.append(r)
        elif re.search(rf"\b{re.escape(_n(r['company']))}\b", head):
            cands.append(r)
    if len(cands) > 1 and data.get("job_title"):
        jt = _n(data["job_title"])
        titled = [r for r in cands if _n(re.sub(r'^=HYPERLINK\(".*?","(.*)"\)$', r"\1", r["title"]))[:25] in jt
                  or jt[:25] in _n(r["title"])]
        cands = titled or cands
    if len(cands) > 2:
        # A company-wide mailing (no specific job identified) must not stamp every job at that company
        return []
    return cands


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--reprocess", action="store_true", help="ignore the processed-email memory for the window")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    env = A.load_env()
    import run as R
    reg = Registry()
    reg.db.execute("CREATE TABLE IF NOT EXISTS emails (mid TEXT PRIMARY KEY, received TEXT, sender TEXT, subject TEXT, "
                   "type TEXT, company TEXT, evidence TEXT, matched TEXT, processed TEXT)")
    print(f"[{datetime.now(ET):%Y-%m-%d %H:%M} ET] v2 email reader")
    rows = load_rows(reg)

    M = imaplib.IMAP4_SSL("imap.gmail.com")
    M.login(env["ALERT_GMAIL_ADDRESS"], env["ALERT_GMAIL_APP_PASSWORD"].replace(" ", ""))
    M.select('"[Gmail]/All Mail"', readonly=True)
    since = (datetime.now() - timedelta(days=args.days)).strftime("%d-%b-%Y")
    _, data = M.search(None, f"(SINCE {since})")
    skip_nums = None if PRIMARY_OFF else non_primary_nums(M, (datetime.now() - timedelta(days=args.days)).strftime("%Y/%m/%d"))
    alerts, done, unavailable, skipped_tab = [], 0, 0, 0
    for num in data[0].split():
        if skip_nums is not None and num in skip_nums:
            skipped_tab += 1
            continue
        try:
            _, hdr = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT DATE LIST-UNSUBSCRIBE)])")
        except (imaplib.IMAP4.abort, OSError) as e:
            print(f"  Gmail connection dropped ({e}); the rest will be read next run")
            break
        raw = part(hdr)
        if raw is None:
            continue
        h = email.message_from_bytes(raw)
        mid = (h["Message-ID"] or f"{h['From']}|{h['Date']}").strip()
        sender, subject = dec(h["From"]), dec(h["Subject"]).replace("\n", " ").strip()
        if not args.reprocess and reg.db.execute("SELECT 1 FROM emails WHERE mid=?", (mid,)).fetchone():
            continue
        own = env["ALERT_GMAIL_ADDRESS"].lower() in sender.lower()     # the system's own mails to this inbox
        if own or (skip_nums is None and (SKIP_FROM.search(sender) or SKIP_SUBJECT.search(subject))):
            continue
        try:
            received = email.utils.parsedate_to_datetime(h["Date"]).astimezone(ET)
        except Exception:
            received = datetime.now(ET)
        try:
            _, full = M.fetch(num, "(BODY.PEEK[])")
        except (imaplib.IMAP4.abort, OSError) as e:
            print(f"  Gmail connection dropped ({e}); the rest will be read next run")
            break
        raw = part(full)
        if raw is None:
            continue
        body = body_text(email.message_from_bytes(raw))
        res, meta = classify(env, sender, subject, body, bulk=bool(h["List-Unsubscribe"]))
        if res is None:
            unavailable += 1      # every private provider busy: leave unprocessed, retry next run
            continue
        t = res["type"]
        hits = match(rows, res, sender, subject, body) if t != "other" else []
        when = received.strftime("%b %d %I:%M %p")
        line = f"{LABEL[t]} {when}"
        if res.get("action"):
            line += f" | TODO: {res['action'][:120]}" + (f" (by {res['deadline']})" if res.get("deadline") else "")
        print(f"  {LABEL[t]:24} | {res.get('company','')[:22]:22} | {subject[:55]:55} | -> "
              f"{[r['company'][:18] for r in hits] or ('—' if t == 'other' else 'NO MATCH')} | {meta.get('provider')}")
        if not args.dry_run:
            try:
                for r in hits:
                    R.post_sheet(env, {"action": "set_status", "key": r["key"], "status": STATUS_FOR.get(t, ""), "note": line})
            except RuntimeError as e:
                # Sheet briefly unreachable: leave this email unprocessed so the next hourly run retries it
                print(f"  sheet unreachable, will retry next run: {e}")
                continue
            reg.db.execute("INSERT OR REPLACE INTO emails VALUES (?,?,?,?,?,?,?,?,?)",
                           (mid, received.isoformat(), sender, subject, t, res.get("company", ""), res.get("evidence", "")[:500],
                            json.dumps([r["key"] for r in hits]), datetime.now(timezone.utc).isoformat()))
            reg.commit()
        done += 1
        if t in ALERT_TYPES:
            alerts.append({"label": LABEL[t], "company": res.get("company", ""), "title": res.get("job_title", ""),
                           "subject": subject, "when": when, "evidence": res.get("evidence", ""),
                           "action": res.get("action", ""), "deadline": res.get("deadline", ""), "matched": bool(hits)})
    try:
        M.logout()
    except Exception:
        pass
    print(f"  skipped {skipped_tab} mail(s) in Promotions/Social/Updates/Forums (Primary-only rule)")
    print(f"  processed {done} email(s); {len(alerts)} important; {unavailable} left for next run (AI busy)")

    if alerts and not args.dry_run and env.get("V2_EMAIL_ALERTS") == "1":
        items = "".join(
            f"<p><b>{htmlmod.escape(a['label'])}: {htmlmod.escape(a['company'])}</b>"
            f"{' · ' + htmlmod.escape(a['title']) if a['title'] else ''}<br>"
            f"<span style='color:#555'>“{htmlmod.escape(a['evidence'][:220])}”</span><br>"
            + (f"<b>To do:</b> {htmlmod.escape(a['action'])}{' (by ' + htmlmod.escape(a['deadline']) + ')' if a['deadline'] else ''}<br>" if a["action"] else "")
            + f"<span style='color:#999;font-size:12px'>{htmlmod.escape(a['subject'])} · {a['when']}"
            f"{'' if a['matched'] else ' · not in tracker'}</span></p>" for a in alerts)
        text = "\n\n".join(f"{a['label']}: {a['company']} {a['title']}\n\"{a['evidence']}\"\n{a['action']}" for a in alerts)
        ok, msg = A.send_email(env, f"📬 {len(alerts)} application update(s)", text,
                               f"<div style='font-family:Arial,sans-serif;max-width:700px'><h2>Application updates</h2>{items}</div>")
        print("  alert email:", msg)


if __name__ == "__main__":
    main()
