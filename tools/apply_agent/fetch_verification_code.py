"""
Fetch email verification codes (OTP) and activation links from the applicant's job search email via IMAP.
Used by make_accounts.py, workday_apply.py, and other automated application agents to solve
email verification and signup confirmations with zero manual intervention.

Usage via CLI:
    python tools/apply_agent/fetch_verification_code.py --type code --filter workday --timeout 60
    python tools/apply_agent/fetch_verification_code.py --type link --filter workday --timeout 60

Usage in Python:
    from fetch_verification_code import get_verification_code, get_verification_link

    code = get_verification_code(filter_str="workday", timeout=90)
    link = get_verification_link(filter_str="myworkdayjobs", timeout=90)
"""
import argparse
import email
import email.header
import html as htmlmod
import imaplib
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))


def load_credentials():
    """Load ALERT_GMAIL_ADDRESS and ALERT_GMAIL_APP_PASSWORD from .env or environment."""
    try:
        import job_alert_digest as A
        env = A.load_env()
    except Exception:
        env = {}
    user = os.environ.get("ALERT_GMAIL_ADDRESS") or env.get("ALERT_GMAIL_ADDRESS")
    pwd = os.environ.get("ALERT_GMAIL_APP_PASSWORD") or env.get("ALERT_GMAIL_APP_PASSWORD")
    if not user or not pwd:
        raise ValueError("ALERT_GMAIL_ADDRESS or ALERT_GMAIL_APP_PASSWORD not found in .env or environment")
    return user.strip(), pwd.replace(" ", "").strip()


def decode_header_str(val):
    if not val:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(val)))
    except Exception:
        return str(val)


def extract_raw_html(msg):
    """Return concatenated raw HTML parts from an email message."""
    parts = []
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if payload:
                charset = part.get_content_charset() or "utf-8"
                parts.append(payload.decode(charset, "ignore"))
    return "\n".join(parts)


def extract_body(msg):
    """Extract readable text from both text/plain and text/html parts."""
    plain, htm = "", ""
    for part in msg.walk():
        ct = part.get_content_type()
        if ct in ("text/plain", "text/html"):
            payload = part.get_payload(decode=True)
            if payload:
                charset = part.get_content_charset() or "utf-8"
                t = payload.decode(charset, "ignore")
                if ct == "text/plain":
                    plain += "\n" + t
                else:
                    htm += "\n" + t
    htm_txt = ""
    if htm:
        cleaned = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", htm, flags=re.S | re.I)
        htm_txt = htmlmod.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<br\s*/?>|</p>|</div>|</tr>", "\n", cleaned, flags=re.I)))
    combined = (plain.strip() + "\n" + htm_txt.strip()).strip()
    return combined


OTP_PATTERNS = [
    # Explicit "verification code is 123456" or "security code: 123456"
    # Dec 24 2026: added "otp" (Roche/Phenom sends "Your otp is: 929826")
    re.compile(r"(?:verification|security|confirmation|validation|login|one-time|passcode|pass|code|pin|otp)\s*(?:is|:|#)?\s*(?:<[^>]+>\s*)?([0-9]{6,8})\b", re.I),
    # Hyphen or space separated 6-digit code ("code is 123-456" or "123 456")
    re.compile(r"(?:verification|security|confirmation|validation|login|one-time|otp|passcode|code|pin).{0,60}?\b([0-9]{3})[\s-]([0-9]{3})\b", re.I | re.S),
    # "enter 123456 into" / "use code 123456"
    re.compile(r"(?:enter|use|input)\s+(?:code|the code)?\s*([0-9]{6,8})\b", re.I),
    # Standalone 6-8 digit code styled on its own line or surrounded by spaces/tags
    re.compile(r"(?:^|\n|\r)\s*([0-9]{6,8})\s*(?:\n|\r|$)", re.M),
    # 8-char alphanumeric code (e.g. Greenhouse)
    re.compile(r"(?:verification|security|confirmation|one-time|passcode|code)\s*(?:is|:|#)?\s*([A-Za-z0-9]{8})\b", re.I),
]

_BAD_OTP_WORDS = {
    "expires", "minutes", "seconds", "service", "services", "security",
    "password", "continue", "confirm", "account", "sign-in", "welcome",
    "22032", "20105", "7034597416",
    # Dec 24 2026: "validation code required" (Boise State / Clinch) matched the 8-char pattern as "required"
    "required", "verified", "validate", "expired", "provided", "entering", "complete", "received",
}

LINK_PATTERNS = [
    re.compile(r'href=["\'](https?://[^"\'\s<>]+)["\']', re.I),
    re.compile(r"https?://[^\s\"'<>]+(?:verif|activate|confirm|validate|auth|token|security|signup|register|emailverif|complete|callback)[^\s\"'<>]*", re.I),
    re.compile(r"https?://[^\s\"'<>]+", re.I),
]


def extract_code(text):
    """Extract a 6-8 digit or 8-char alphanumeric verification code, ignoring zip/phone/common words."""
    for pat in OTP_PATTERNS:
        for match in pat.finditer(text or ""):
            if len(match.groups()) >= 2:
                code = (match.group(1) + match.group(2)).strip()
            else:
                code = match.group(1).strip()
            low = code.lower()
            if low in _BAD_OTP_WORDS or code in ("7034597416", "5715991558"):
                continue
            if len(code) in (6, 7, 8):
                return code
    # Dec 24 2026: some portals (Clinch / PageUp) send shorter numeric codes; only accept them
    # when the email explicitly labels them as a code.
    short = re.search(r"(?:verification|validation|security|confirmation|one-time)\s+code[^0-9]{0,60}?\b([0-9]{4,5})\b", text or "", re.I)
    if short and short.group(1) not in _BAD_OTP_WORDS:
        return short.group(1)
    # Dec 24 2026: Clinch (Boise State) sends a 5-char uppercase alphanumeric code (e.g. "HCK16") on its own line
    for m in re.finditer(r"(?:^|\n)\s*([A-Z0-9]{4,6})\s*(?:\n|$)", text or ""):
        c = m.group(1)
        if re.search(r"[0-9]", c) and re.search(r"[A-Z]", c) and c.lower() not in _BAD_OTP_WORDS:
            return c
    return None


def extract_links(text, filter_domain=None, raw_html=""):
    """Extract account verification or activation URLs from text and optional raw HTML."""
    links = []
    seen = set()
    sources = ([raw_html] if raw_html else []) + [text or ""]
    for src in sources:
        for pat in LINK_PATTERNS:
            for m in pat.finditer(src):
                url = m.group(1) if m.lastindex else m.group(0)
                url = htmlmod.unescape(url).replace("&amp;", "&").rstrip(".,;)>]\"'")
                if url in seen:
                    continue
                if filter_domain and filter_domain.lower() not in url.lower():
                    continue
                if re.search(r"unsubscribe|privacy|terms|optout|support|help|mailto:", url, re.I):
                    continue
                if re.search(r"verif|activat|confirm|validate|token|auth|signup|register|emailverif|complete|callback", url, re.I):
                    seen.add(url)
                    links.append(url)
    return links


_PORTAL_FAMILY_RX = re.compile(
    r"workday|myworkday|ukg|ultipro|adp|oracle|taleo|successfactors|sapsf|isolved|applicantpro|dayforce|paycom|icims|greenhouse|auth0",
    re.I,
)


def _select_mailbox(mail):
    for box in ('"[Gmail]/All Mail"', "INBOX"):
        try:
            st, _ = mail.select(box, readonly=True)
            if st == "OK":
                return True
        except Exception:
            pass
    return False


def poll_email(target_type="code", filter_str="", since_ts=None, timeout=90, poll_interval=6):
    """
    Poll IMAP for verification code or link.
    target_type: 'code', 'link', or 'both'
    filter_str: substring to match sender, subject, or portal domain (e.g. 'workday', 'vantage')
    since_ts: unix timestamp; defaults to (now - 180s)
    """
    user, pw = load_credentials()
    if since_ts is None:
        since_ts = time.time() - 180

    start_time = time.time()
    since_date = time.strftime("%d-%b-%Y", time.gmtime(since_ts - 86400))
    filter_norm = (filter_str or "").lower().strip()

    while time.time() - start_time < timeout:
        mail = None
        try:
            mail = imaplib.IMAP4_SSL("imap.gmail.com")
            mail.login(user, pw)
            _select_mailbox(mail)

            status, data = mail.search(None, "SINCE", since_date)
            if status == "OK" and data and data[0]:
                msg_ids = data[0].split()
                candidates = []
                for mid in reversed(msg_ids[-30:]):
                    try:
                        _, msg_data = mail.fetch(mid, "(RFC822)")
                        if not msg_data or not msg_data[0]:
                            continue
                        msg = email.message_from_bytes(msg_data[0][1])
                    except Exception:
                        continue

                    msg_date = email.utils.parsedate_to_datetime(msg.get("Date")) if msg.get("Date") else None
                    msg_ts = msg_date.timestamp() if msg_date else None
                    if msg_ts is not None and msg_ts < (since_ts - 60):
                        continue

                    sender = decode_header_str(msg.get("From", "")).lower()
                    subject = decode_header_str(msg.get("Subject", "")).lower()
                    head = f"{subject} {sender}"
                    if re.search(r"job ?alert|new jobs|jobs for you|newsletter|linkedin|glassdoor|ziprecruiter", head, re.I) and not re.search(r"verif|confirm|activat|code|passcode|otp", subject, re.I):
                        continue

                    body = extract_body(msg)
                    raw_html = extract_raw_html(msg)
                    combined = f"{subject} {body}"
                    if os.environ.get("FETCH_CODE_DUMP") and filter_norm and (filter_norm in sender or filter_norm in subject or filter_norm in body.lower()):
                        # Dec 24 2026 debug aid: print the matching email body so a failed parse can be inspected
                        print(json.dumps({"dump_subject": subject, "dump_sender": sender, "dump_body": body[:1500]}), file=sys.stderr)
                    if not re.search(r"verif|confirm|code|security|activat|one.?time|passcode|otp|portal|sign.?in|welcome|register", combined, re.I):
                        continue

                    found_code = extract_code(combined)
                    found_links = extract_links(body, filter_domain=filter_norm if "." in filter_norm else None, raw_html=raw_html)
                    if not found_links and filter_norm and "." in filter_norm:
                        found_links = extract_links(body, filter_domain=None, raw_html=raw_html)
                    if (target_type == "code" and not found_code) or (target_type == "link" and not found_links) or (not found_code and not found_links):
                        continue

                    strict = (not filter_norm) or (filter_norm in sender or filter_norm in subject or filter_norm in body.lower())
                    family_or_fresh = bool(_PORTAL_FAMILY_RX.search(f"{sender} {subject} {raw_html[:500]}")) or (msg_ts is not None and msg_ts >= since_ts - 15)
                    candidates.append((strict, family_or_fresh, found_code, found_links, subject, sender))

                for pass_strict in (True, False):
                    for strict, family_or_fresh, found_code, found_links, subject, sender in candidates:
                        if pass_strict and not strict:
                            continue
                        if not pass_strict and not family_or_fresh:
                            continue
                        if target_type == "code" and found_code:
                            return {"success": True, "type": "code", "code": found_code, "subject": subject, "sender": sender}
                        elif target_type == "link" and found_links:
                            return {"success": True, "type": "link", "link": found_links[0], "subject": subject, "sender": sender}
                        elif target_type == "both":
                            return {
                                "success": True,
                                "code": found_code,
                                "link": found_links[0] if found_links else None,
                                "subject": subject,
                                "sender": sender,
                            }
        except Exception:
            pass
        finally:
            if mail:
                try:
                    mail.logout()
                except Exception:
                    pass

        time.sleep(poll_interval)

    return {"success": False, "error": f"Timed out after {timeout}s waiting for {target_type} matching '{filter_str}'"}


def get_verification_code(filter_str="", since_ts=None, timeout=90):
    res = poll_email(target_type="code", filter_str=filter_str, since_ts=since_ts, timeout=timeout)
    return res.get("code") if res.get("success") else None


def get_verification_link(filter_str="", since_ts=None, timeout=90):
    res = poll_email(target_type="link", filter_str=filter_str, since_ts=since_ts, timeout=timeout)
    return res.get("link") if res.get("success") else None


def main():
    parser = argparse.ArgumentParser(description="Fetch email verification code or activation link.")
    parser.add_argument("--type", choices=["code", "link", "both"], default="both", help="What to look for (default: both)")
    parser.add_argument("--filter", default="", help="Filter keyword (e.g. 'workday', 'vantage', or company name)")
    parser.add_argument("--timeout", type=int, default=60, help="Timeout in seconds (default: 60)")
    parser.add_argument("--since-seconds", type=int, default=300, help="Look for emails received in the last N seconds (default: 300)")

    args = parser.parse_args()
    since_ts = time.time() - args.since_seconds
    res = poll_email(target_type=args.type, filter_str=args.filter, since_ts=since_ts, timeout=args.timeout)
    print(json.dumps(res, indent=2))
    if not res.get("success"):
        sys.exit(1)


if __name__ == "__main__":
    main()

