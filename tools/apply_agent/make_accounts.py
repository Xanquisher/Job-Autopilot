"""
Create career-portal accounts for the jobs the auto-apply agent got stuck on (Workday first).

Uses os.environ.get("JOB_EMAIL", "") and APPLY_ACCOUNT_PASSWORD from .env, reads the verification email over IMAP,
and writes ~/job_agent\\passwords.csv in Chrome's import format. Import that file once in
chrome://password-manager/settings, delete it, and Chrome autofills the logins for the agent.

    python tools/apply_agent/make_accounts.py --only vantage    # one trial portal, visible browser
    python tools/apply_agent/make_accounts.py                   # every Workday portal in the stuck list
"""
import argparse
import csv
import email
import imaplib
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))
try:
    from fetch_verification_code import get_verification_code, get_verification_link
except ImportError:
    get_verification_code = get_verification_link = None
HOME = os.path.expanduser(r"~\job_agent")
CSV_PATH = os.path.join(HOME, "passwords.csv")
DONE_PATH = os.path.join(HOME, "accounts_done.json")
SHOTS = os.path.join(HOME, "logs", "shots")
KEY = os.path.expanduser(os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"))
VPS = os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")
WORKDAY = re.compile(r"myworkdayjobs\.com|\.wd\d+\.", re.I)


def env():
    import job_alert_digest as A
    return A.load_env()


def stuck_portals():
    r = subprocess.run(["ssh", "-i", KEY, VPS, "cd ~/job_v2 && venv/bin/python tools/jobs_v2/apply_queue.py --signin-list"],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    return json.loads(r.stdout)


def verification_link(e, host, since, wait=300):
    """Poll the job inbox for the portal's 'verify your account' email and return its link."""
    user, pw = e["ALERT_GMAIL_ADDRESS"], e["ALERT_GMAIL_APP_PASSWORD"].replace(" ", "")
    end = time.time() + wait
    while time.time() < end:
        M = imaplib.IMAP4_SSL("imap.gmail.com")
        M.login(user, pw)
        M.select("INBOX", readonly=True)
        typ, d = M.search(None, "UNSEEN", "SINCE", time.strftime("%d-%b-%Y", time.gmtime(since - 86400)))
        for i in reversed(d[0].split()[-15:]):
            msg = email.message_from_bytes(M.fetch(i, "(RFC822)")[1][0][1])
            body = ""
            for part in msg.walk():
                if part.get_content_type() in ("text/plain", "text/html"):
                    body += part.get_payload(decode=True).decode("utf-8", "ignore")
            for link in re.findall(r"https?://[^\s\"'<>]+", body):
                if (host.split(".")[0] in link or "workday" in link.lower()) and re.search(r"verif|activate|confirm", link, re.I):
                    M.logout()
                    return link.replace("&amp;", "&")
        M.logout()
        time.sleep(8)
    return None


def real_click(page, loc):
    """Workday click helper: uses CDP click with fallback to mouse down/up."""
    try:
        loc.click(timeout=3000)
    except Exception:
        try:
            loc.scroll_into_view_if_needed()
            page.wait_for_timeout(150)
            box = loc.bounding_box()
            if box:
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=4)
                page.mouse.down()
                page.wait_for_timeout(80)
                page.mouse.up()
        except Exception:
            pass


def workday_signup(page, url, user, pw, e):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    for sel in ('[data-automation-id="legalNoticeAcceptButton"]', 'button:has-text("Accept Cookies")'):
        if page.locator(sel).count():
            page.locator(sel).first.click()
            break
    for sel in ('[data-automation-id="adventureButton"]', 'a:has-text("Apply")', 'button:has-text("Apply")'):
        if page.locator(sel).count():
            real_click(page, page.locator(sel).first)
            break
    page.wait_for_timeout(3500)
    if page.locator('[data-automation-id="applyManually"]').count():
        real_click(page, page.locator('[data-automation-id="applyManually"]').first)
        page.wait_for_timeout(3000)
    try:
        page.wait_for_selector('[data-automation-id="createAccountLink"], [data-automation-id="verifyPassword"]', timeout=25000)
    except Exception:
        pass
    if not page.locator('[data-automation-id="createAccountLink"]').count() and not page.locator('[data-automation-id="verifyPassword"]').count():
        page.screenshot(path=os.path.join(SHOTS, "signup_noform.png"))
        ids = page.eval_on_selector_all("[data-automation-id]", "els => els.map(e => e.getAttribute('data-automation-id'))")
        print("   url:", page.url, "\n   ids:", sorted(set(ids))[:40])
        return "no create-account form found (already signed in, or different flow)"
    if page.locator('[data-automation-id="createAccountLink"]').count():
        real_click(page, page.locator('[data-automation-id="createAccountLink"]').first)
        page.wait_for_timeout(2000)
    page.locator('[data-automation-id="email"]').fill(user)
    page.locator('[data-automation-id="password"]').fill(pw)
    page.locator('[data-automation-id="verifyPassword"]').fill(pw)
    if page.locator('[data-automation-id="createAccountCheckbox"]').count():
        page.locator('[data-automation-id="createAccountCheckbox"]').check()
    sent_at = time.time()
    # Workday's real button sits under a transparent click_filter overlay; click the visible role=button
    btn = page.get_by_role("button", name=re.compile("^create account$", re.I))
    btn.first.scroll_into_view_if_needed()
    box = btn.first.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=8)   # real mouse events
    page.mouse.down()
    page.wait_for_timeout(120)
    page.mouse.up()
    page.wait_for_timeout(8000)
    text = page.inner_text("body").lower()
    page.screenshot(path=os.path.join(SHOTS, "signup_after_submit.png"))
    print("   after submit:", text[:300].replace("\n", " | "))
    if "already" in text and "exist" in text:
        return "exists"
    if re.search(r"captcha|are you a robot|verify you are human", text):
        return "captcha"
    if page.locator('[data-automation-id="verifyPassword"]').count():
        return "not submitted: form still showing: " + " ".join(re.findall(r"error[^|]{0,80}", text)[:2])
    host = urlparse(url).netloc
    # Check for on-screen verification code prompt
    code_input = page.locator('input[data-automation-id*="code"], input[name*="code"], input[id*="code"], input[placeholder*="code"]')
    if code_input.count() and get_verification_code:
        print("   detected verification code input; fetching OTP from email...")
        code = get_verification_code(filter_str=host.split(".")[0], since_ts=sent_at, timeout=60)
        if code:
            print(f"   entering verification code: {code}")
            code_input.first.fill(code)
            for submit_btn in ('button:has-text("Verify")', 'button:has-text("Submit")', 'button:has-text("Continue")'):
                if page.locator(submit_btn).count():
                    page.locator(submit_btn).first.click()
                    page.wait_for_timeout(4000)
                    return "created"

    link = get_verification_link(filter_str=host.split(".")[0], since_ts=sent_at, timeout=60) if get_verification_link else verification_link(e, host, sent_at, wait=60)
    if link:
        page.goto(link, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        return "created"
    # no verification email: many tenants activate the account at once and move on to "My Information"
    return "created" if re.search(r"my information|check your email|verify", text) else "unknown: " + text[:120]


APPLY_TEXT = re.compile(r"^\s*(apply( now| online| for this job| to this job)?|apply on company site)\s*$", re.I)
COOKIE_TEXT = re.compile(r"^\s*(accept( all)?( cookies)?|allow all|i agree|got it|ok)\s*$", re.I)


def reach_workday(ctx, page, url):
    """From a company career page, click Apply and follow redirects/new tabs until a Workday page shows up."""
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)
    if WORKDAY.search(page.url):
        return page
    for rx in (COOKIE_TEXT,):
        b = page.get_by_role("button", name=rx)
        if b.count():
            try:
                b.first.click(timeout=3000)
            except Exception:
                pass
    for role in ("link", "button"):
        loc = page.get_by_role(role, name=APPLY_TEXT)
        for i in range(min(loc.count(), 3)):
            try:
                with ctx.expect_page(timeout=6000) as new:
                    loc.nth(i).click(timeout=5000)
                tab = new.value
                tab.wait_for_load_state("domcontentloaded", timeout=30000)
                page = tab
            except Exception:
                page.wait_for_timeout(3000)
            page.wait_for_timeout(3000)
            if WORKDAY.search(page.url):
                return page
    return page


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="substring of the company or URL")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--url", action="append", default=[], help="extra Workday job URL (repeatable) not in the stuck list")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright
    e = env()
    pw_ = os.environ.get("APPLY_ACCOUNT_PASSWORD") or e.get("APPLY_ACCOUNT_PASSWORD")
    if not pw_:
        sys.exit("APPLY_ACCOUNT_PASSWORD is not set in .env")
    user = e["ALERT_GMAIL_ADDRESS"]
    os.makedirs(SHOTS, exist_ok=True)
    done = json.load(open(DONE_PATH)) if os.path.exists(DONE_PATH) else {}
    todo = [c for c in stuck_portals() if not a.only or a.only.lower() in (c["company"] + c["url"]).lower()]
    todo += [{"company": urlparse(u).netloc.split(".")[0], "url": u} for u in a.url]
    print(f"{len(todo)} portal(s)")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(os.path.join(HOME, "signup_profile"), headless=a.headless,
                                                   viewport={"width": 1200, "height": 900})
        page = ctx.new_page()
        for c in todo:
            host = urlparse(c["url"]).netloc
            if done.get(host) in ("created", "exists"):
                print(f"skip {c['company']} ({host}) already done")
                continue
            try:
                if not WORKDAY.search(c["url"]):
                    wd = reach_workday(ctx, page, c["url"])
                    if not WORKDAY.search(wd.url):
                        res = "not workday: " + urlparse(wd.url).netloc
                        print(f"{c['company']:25s} {host:35s} {res}")
                        done[host] = res
                        json.dump(done, open(DONE_PATH, "w"), indent=1)
                        continue
                    host = urlparse(wd.url).netloc
                    if done.get(host) in ("created", "exists"):
                        print(f"skip {c['company']} ({host}) already done")
                        continue
                    page, url = wd, wd.url
                else:
                    url = c["url"]
                res = workday_signup(page, url, user, pw_, e)
            except Exception as ex:
                res = f"error: {str(ex)[:150]}"
                page.screenshot(path=os.path.join(SHOTS, f"signup_{c['company'][:20]}.png"))
            print(f"{c['company']:25s} {host:35s} {res}")
            done[host] = res
            json.dump(done, open(DONE_PATH, "w"), indent=1)
            if res in ("created", "exists", "created-unverified"):
                new = not os.path.exists(CSV_PATH)
                with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if new:
                        w.writerow(["name", "url", "username", "password", "note"])
                    w.writerow([host, f"https://{host}", user, pw_, ""])
        ctx.close()


if __name__ == "__main__":
    main()
