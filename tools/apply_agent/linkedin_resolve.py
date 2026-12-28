"""
LinkedIn helper for the auto-apply scripts (uses the same Playwright profile as workday_apply.py).

  python tools/apply_agent/linkedin_resolve.py --login          # one time: sign in to LinkedIn in the window that opens
  python tools/apply_agent/linkedin_resolve.py --limit 20       # follow Apply on queued LinkedIn-only jobs

For each queued job that has a LinkedIn link but no employer link, open the job page and look at the Apply button:
  - "Easy Apply" -> nothing to resolve (LinkedIn handles it)
  - external "Apply" -> click it, catch the employer page it opens, save it as the job's direct link on the VPS
    (apply_queue.py --set-url) so workday_apply.py / generic_apply.py pick the job up on the next run.
Slow on purpose (random pauses, few jobs per run): LinkedIn restricts accounts that browse like a bot.
"""
import argparse
import chrome_main  # noqa: E402  (Dec 12 2026: main-profile attach, see chrome_main.py)
import json
import os
import random
import re
import shlex
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))
from make_accounts import HOME, real_click  # noqa: E402
import run_apply as R  # noqa: E402

PROFILE = os.path.join(HOME, "linkedin_profile")   # own profile: the scheduled apply run holds signup_profile


def logged_in(page):
    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    return "/feed" in page.url and "login" not in page.url and "authwall" not in page.url


def login(headless=False):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = chrome_main.persistent(p, PROFILE, headless=headless, viewport={"width": 1200, "height": 900})
        page = ctx.new_page()
        page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
        print("Sign in to LinkedIn in the window (waiting up to 10 minutes)...", flush=True)
        for _ in range(120):
            page.wait_for_timeout(5000)
            if any(c["name"] == "li_at" for c in ctx.cookies("https://www.linkedin.com")):
                break
        print("logged in" if logged_in(page) else "not logged in", flush=True)
        ctx.close()


def _unwrap_url(u):
    from urllib.parse import parse_qs, unquote, urlparse
    if not u:
        return ""
    for _ in range(3):
        qs = parse_qs(urlparse(u).query)
        nxt = next((unquote(qs[k][0]) for k in ("url", "rx_url", "dest", "redirect", "target") if k in qs and qs[k]), "")
        if nxt.startswith("http"):
            u = nxt
        else:
            break
    return u


STUCK_LINKEDIN_SQL = r'''
import sqlite3, json, re, datetime as d
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
v = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
cut = (d.datetime.now(d.timezone.utc) - d.timedelta(days=DAYS)).replace(tzinfo=None).isoformat()
BOARD = re.compile(r"linkedin|glassdoor|indeed|appcast|adzuna|theladders|hackajob|workintexas|dice|talent\.com", re.I)
BAD = re.compile(r"captcha|turnstile|apple id|sms|mfa|cloudflare|waf|access denied|akamai", re.I)
out = []
for k, x in v.items():
    if x.get("outcome") != "stuck" or (x.get("at") or "") < cut:
        continue
    if BAD.search(x.get("note") or ""):
        continue
    r = c.execute("select company,title,data,url from jobs where key=? and status='sent'", (k,)).fetchone()
    if not r:
        continue
    dd = json.loads(r[2] or "{}")
    direct = dd.get("direct_url") or ""
    if direct and not BOARD.search(direct):
        continue
    li = next((u for u in (direct, dd.get("apply"), r[3]) if u and "linkedin.com/jobs" in u), "")
    if not li:
        for s in dd.get("source_ids") or []:
            if s.startswith("linkedin:"):
                li = f"https://www.linkedin.com/jobs/view/{s.split(':',1)[1]}"
                break
    if li:
        out.append({"key": k, "company": r[0], "title": r[1], "linkedin_url": li, "employer_url": ""})
print(json.dumps(out))
'''


def resolve(limit, headless=False, dry_run=False, urls=None, include_stuck=False, days=4):
    from playwright.sync_api import sync_playwright
    if urls:
        jobs = [{"key": f"dryrun|{i}", "company": "", "linkedin_url": u} for i, u in enumerate(urls)]
    elif include_stuck:
        raw = R.vps("venv/bin/python - <<'EOF'\n" + STUCK_LINKEDIN_SQL.replace("DAYS", str(days)) + "\nEOF")
        jobs = json.loads(raw.splitlines()[-1])[:limit]
    else:
        jobs = [j for j in R.queue(300, False, True) if j.get("linkedin_url") and not j.get("employer_url")][:limit]
    print(len(jobs), "LinkedIn-only jobs to look at", flush=True)
    done = easy = closed_cnt = applied_cnt = 0
    with sync_playwright() as p:
        ctx = chrome_main.persistent(p, PROFILE, headless=headless, viewport={"width": 1200, "height": 900})
        page = ctx.new_page()
        if not logged_in(page):
            print("Not signed in to LinkedIn: run with --login first.")
            ctx.close()
            return {"resolved": 0, "easy": 0, "closed": 0, "already_applied": 0, "total": len(jobs)}
        for j in jobs:
            try:
                if page.is_closed():
                    page = ctx.new_page()
                page.goto(j["linkedin_url"], wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(random.randint(3500, 6500))
                if any(x in page.url.lower() for x in ("linkedin.com/login", "authwall", "checkpoint")):
                    print("  LinkedIn authwall/checkpoint hit; stopping without bypass.")
                    break
                body = page.inner_text("body")
                if re.search(r"no longer accepting applications|not currently accepting applications|this job is no longer available", body, re.I):
                    closed_cnt += 1
                    print("  closed:", j.get("company", "")[:24], "|", j["linkedin_url"][:55], flush=True)
                    if not dry_run and not urls:
                        R.vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(j['key'])} closed 'posting closed on LinkedIn'")
                    continue
                if re.search(r"application submitted|applied on \w+|applied \d+ (hour|day|week)", body, re.I):
                    applied_cnt += 1
                    print("  already applied:", j.get("company", "")[:24], flush=True)
                    if not dry_run and not urls:
                        R.vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(j['key'])} applied 'already applied on LinkedIn'")
                    continue
                btn = page.locator(
                    'a[href*="/safety/go"]:not([href*="eeoc"]), '
                    'a[href*="externalApply"], '
                    '.jobs-apply-button--top-card a, '
                    '.jobs-apply-button--top-card button:not(:has-text("Easy Apply")), '
                    '.jobs-s-apply button:not(:has-text("Easy Apply"))'
                ).filter(has_text=re.compile("apply", re.I))
                if not btn.count():
                    apply_plain = page.locator('button:has-text("Apply"):not(:has-text("Easy Apply"))')
                    if apply_plain.count() and apply_plain.first.is_visible():
                        real_click(page, apply_plain.first)
                        page.wait_for_timeout(2000)
                        btn = page.locator('a:has-text("Continue applying"), a[href*="/safety/go"]:not([href*="eeoc"])')
                if not btn.count():                               # no external Apply link: Easy Apply, closed, or odd page
                    easy += 1
                    print("  no external apply (easy/closed/other):", j["linkedin_url"][:60], flush=True)
                    continue
                href = btn.first.get_attribute("href") or ""
                url = _unwrap_url(href) if ("safety/go" in href or "rx_url=" in href) else ""
                if (not url or "linkedin.com" in url or "recruitics" in url) and btn.first.is_visible():
                    try:
                        with ctx.expect_page(timeout=12000) as ev:
                            real_click(page, btn.first)
                        new = ev.value
                        new.wait_for_load_state("domcontentloaded", timeout=30000)
                        for _ in range(10):                       # LinkedIn safety page and click trackers redirect for a few seconds
                            new.wait_for_timeout(1200)
                            if "linkedin.com" not in new.url and "click." not in new.url and "recruitics" not in new.url and "about:blank" not in new.url:
                                break
                        url = _unwrap_url(new.url)
                        new.close()
                    except Exception:
                        page.wait_for_timeout(1800)
                        dlg_btn = page.locator('a:has-text("Continue applying"), a[href*="/safety/go"]:not([href*="eeoc"])')
                        if dlg_btn.count():
                            url = _unwrap_url(dlg_btn.first.get_attribute("href") or "")
                        elif "linkedin.com" not in page.url:
                            url = _unwrap_url(page.url)
                if url.startswith("http") and "linkedin.com" not in url and not re.search(r"workintexas\.com/?$|theladders\.com|hackajob\.com|adzuna\.com|click\.appcast\.io", url, re.I):
                    url = re.sub(r"[?&](utm_[a-z]+|src|source|trk)=[^&]*", "", url)
                    if not dry_run and not urls:
                        R.vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(j['key'])} {shlex.quote(url)}")
                    done += 1
                    print("  resolved", j["company"][:25], "->", url[:80], flush=True)
                page.wait_for_timeout(random.randint(2500, 4500) if (urls or include_stuck) else random.randint(5000, 12000))
            except Exception as ex:                       # window closed or page died: carry on with the next job
                print('  skipped one job:', str(ex)[:80], flush=True)
                try:
                    page = ctx.new_page()
                except Exception:
                    break
        ctx.close()
    print(f"resolved {done}, easy apply {easy}, closed {closed_cnt}, already_applied {applied_cnt}, of {len(jobs)}")
    return {"resolved": done, "easy": easy, "closed": closed_cnt, "already_applied": applied_cnt, "total": len(jobs)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--include-stuck", action="store_true")
    ap.add_argument("--days", type=int, default=4)
    ap.add_argument("--url", action="append", default=[])
    a = ap.parse_args()
    login(headless=a.headless) if a.login else resolve(a.limit, headless=a.headless, dry_run=a.dry_run, urls=a.url or None, include_stuck=a.include_stuck, days=a.days)
