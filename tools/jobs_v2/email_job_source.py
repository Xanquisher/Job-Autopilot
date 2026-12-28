"""
Jobs found in ordinary emails (recruiter outreach, employer / staffing-firm openings, forwarded postings).

Job-board alert digests are handled by sources.alert_jobs(); status mails (confirmations, rejections, interviews)
by email_reader.py. This source takes whatever is left, asks a private AI provider to list any specific open
positions the email advertises, and returns them in the normal job shape. run.py then puts them through the SAME
filters as every other source (role fit, clearance / citizenship, W2, AI fit check) and onto the tracker sheet.
Nothing is ever applied to straight from an email (the applicant, Nov 9 2026). Emails with no usable job are left alone.
"""

import email
import email.utils
import imaplib
import re
from datetime import datetime, timedelta, timezone

import email_reader as ER
from llm import ask_json

MAX_PER_RUN = 12
NOT_JOB_SUBJECT = re.compile(r"verif|security code|login code|passcode|password|reset your|welcome to|"
                             r"thank you for appl|application (received|status|update)|we received your|"
                             r"unfortunately|interview|your application|offer letter|invoice|receipt|indeed application|application submitted|you applied|applied to", re.I)
NOT_JOB_FROM = re.compile(r"indeedapply|@indeed\.com|glassdoor|linkedin\.com|ziprecruiter", re.I)   # alerts and apply-confirmations are handled elsewhere
HINT = re.compile(r"\b(apply|opening|position|hiring|opportunit|role|job|vacanc|requisition)\b", re.I)
BAD_LINK = re.compile(r"unsubscribe|mailto:|optout|opt-out|preferences|privacy|\.(png|jpe?g|gif)(\?|$)|"
                      r"facebook\.com|twitter\.com|instagram\.com|youtube\.com", re.I)

SYSTEM = ("You read one email from a job seeker's inbox and list ONLY specific open job positions it advertises "
          "with a link to view or apply. Answer ONLY with a JSON object.")
TEMPLATE = """the applicant applies to network, systems and IT infrastructure jobs. List every SPECIFIC open job this email
advertises. Ignore application confirmations, rejections, interview scheduling, newsletters, general career
advice and generic "we are hiring" text without a specific role.

FROM: {sender}
SUBJECT: {subject}
BODY:
{body}

LINKS (numbered):
{links}

Return JSON: {{"jobs": [{{"title": "exact job title as written", "company": "hiring company (not the recruiter's
agency unless that agency is the employer)", "location": "city, state or Remote, else empty",
"link": number of the link that opens or applies to THIS job, or null,
"quote": "the EXACT words from the email that name this job"}}]}}
Return {{"jobs": []}} when the email advertises no specific job."""


def _links(msg):
    out = []
    for part in msg.walk():
        if part.get_content_type() not in ("text/html", "text/plain"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        t = payload.decode(part.get_content_charset() or "utf-8", "ignore")
        for u in re.findall(r"""href=["'](https?://[^"']+)["']""", t, flags=re.I) + re.findall(r"""(?<![\w"'=])(https?://[^\s<>"')]+)""", t):
            u = u.replace("&amp;", "&")
            if not BAD_LINK.search(u) and u not in out:
                out.append(u)
    return out[:30]


def email_jobs(env, hours=30, skip_ids=None, seen_out=None):
    """Returns (jobs, errors). seen_out gets the Message-IDs fully handled (so they are not asked about again)."""
    skip_ids = skip_ids or set()
    jobs, errors, asked = [], [], 0
    try:
        M = imaplib.IMAP4_SSL("imap.gmail.com")
        M.login(env["ALERT_GMAIL_ADDRESS"], env["ALERT_GMAIL_APP_PASSWORD"].replace(" ", ""))
        M.select('"[Gmail]/All Mail"', readonly=True)
        since = (datetime.now() - timedelta(hours=hours + 24)).strftime("%d-%b-%Y")
        _, data = M.search(None, f"(SINCE {since})")
        skip_nums = None if ER.PRIMARY_OFF else ER.non_primary_nums(M, (datetime.now() - timedelta(hours=hours + 24)).strftime("%Y/%m/%d"))
        nums = data[0].split()[::-1]                      # newest first
    except Exception as e:
        return [], [f"email jobs: {e}"]
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    for num in nums:
        if asked >= MAX_PER_RUN:
            break
        if skip_nums is not None and num in skip_nums:      # Promotions/Social/Updates/Forums: never read
            continue
        try:
            _, hdr = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT DATE)])")
            h = email.message_from_bytes(hdr[0][1])
            mid = (h["Message-ID"] or f"{h['From']}|{h['Date']}").strip()
            sender, subject = ER.dec(h["From"]), ER.dec(h["Subject"]).replace("\n", " ").strip()
            if mid in skip_ids:
                continue
            try:
                received = email.utils.parsedate_to_datetime(h["Date"]).astimezone(timezone.utc)
            except Exception:
                received = datetime.now(timezone.utc)
            if received < cutoff:
                continue
            if ((skip_nums is None and ER.SKIP_FROM.search(sender)) or NOT_JOB_FROM.search(sender) or NOT_JOB_SUBJECT.search(subject)
                    or env["ALERT_GMAIL_ADDRESS"].lower() in sender.lower()):
                continue
            _, full = M.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(full[0][1])
            body = ER.body_text(msg)
            links = _links(msg)
            links = [u for u in links if not re.search("confirmemail|login|signin|sign-in|session/index", u, re.I)]
            if not links or not HINT.search(subject + " " + body[:3000]):
                if seen_out is not None:
                    seen_out.append(mid)
                continue
            asked += 1
            prompt = TEMPLATE.format(sender=sender, subject=subject, body=body[:5000],
                                     links="\n".join(f"{i}: {u}" for i, u in enumerate(links)))
            res, _meta = ask_json(env, SYSTEM, prompt, max_tokens=900, private=True)
            if res is None:
                continue                                  # providers busy: try again next run
            if seen_out is not None:
                seen_out.append(mid)
            for j in (res.get("jobs") or [])[:8]:
                title, company = str(j.get("title") or "").strip(), str(j.get("company") or "").strip()
                idx = j.get("link")
                if not title or not company or not isinstance(idx, int) or not 0 <= idx < len(links):
                    continue
                if not ER.quote_in_email(j.get("quote"), subject, body) or ER._n(title) not in ER._n(subject + " " + body):
                    continue                              # the AI must prove the job is really in the email
                loc = str(j.get("location") or "").strip()
                jobs.append(dict(title=title, company=company, location=loc, url=links[idx], direct_url="",
                                 source="Email", source_ids=[], posted_at=received, posted_basis="alert",
                                 salary="", job_type="", remote="remote" in loc.lower(),
                                 description=body[:3500], via="email"))
        except (imaplib.IMAP4.abort, OSError) as e:
            errors.append(f"email jobs: connection dropped ({e})")
            break
        except Exception as e:
            errors.append(f"email jobs: {str(e)[:120]}")
    try:
        M.logout()
    except Exception:
        pass
    return jobs, errors
