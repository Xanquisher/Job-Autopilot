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
        ctx = p.chromium.launch_persistent_context(PROFILE, headless=headless, viewport={"width": 1200, "height": 900})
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
    qs = parse_qs(urlparse(u).query)
    for k in ("url", "rx_url", "dest", "redirect"):
        if k in qs and qs[k]:
            t = unquote(qs[k][0])
            if t.startswith("http"):
                return t
    return u


def resolve(limit, headless=False, dry_run=False, urls=None):
    from playwright.sync_api import sync_playwright
    if urls:
        jobs = [{"key": f"dryrun|{i}", "company": "", "linkedin_url": u} for i, u in enumerate(urls)]
    else:
        jobs = [j for j in R.queue(300, False, True) if j.get("linkedin_url") and not j.get("employer_url")][:limit]
    print(len(jobs), "LinkedIn-only jobs to look at", flush=True)
    done = easy = 0
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, headless=headless, viewport={"width": 1200, "height": 900})
        page = ctx.new_page()
        if not logged_in(page):
            print("Not signed in to LinkedIn: run with --login first.")
            ctx.close()
            return
        for j in jobs:
            try:
                if page.is_closed():
                    page = ctx.new_page()
                page.goto(j["linkedin_url"], wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(random.randint(4000, 8000))
                btn = page.locator(
                    'a[href*="/safety/go"]:not([href*="eeoc"]), '
                    'a[href*="externalApply"], '
                    '.jobs-apply-button--top-card button:not(:has-text("Easy Apply"))'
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
                if not url or "linkedin.com" in url or "recruitics" in url:
                    try:
                        with ctx.expect_page(timeout=15000) as ev:
                            real_click(page, btn.first)
                        new = ev.value
                        new.wait_for_load_state("domcontentloaded", timeout=30000)
                        for _ in range(12):                       # LinkedIn safety page and click trackers redirect for a few seconds
                            new.wait_for_timeout(1500)
                            if "linkedin.com" not in new.url and "click." not in new.url and "recruitics" not in new.url and "about:blank" not in new.url:
                                break
                        new.wait_for_timeout(1500)
                        url = _unwrap_url(new.url)
                        new.close()
                    except Exception:
                        url = url or ""
                if url.startswith("http") and "linkedin.com" not in url:
                    url = re.sub(r"[?&](utm_[a-z]+|src|source|trk)=[^&]*", "", url)
                    if not dry_run:
                        R.vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(j['key'])} {shlex.quote(url)}")
                    done += 1
                    print("  resolved", j["company"][:25], "->", url[:80], flush=True)
                page.wait_for_timeout(random.randint(3000, 6000) if urls else random.randint(5000, 12000))
            except Exception as ex:                       # window closed or page died: carry on with the next job
                print('  skipped one job:', str(ex)[:80], flush=True)
                try:
                    page = ctx.new_page()
                except Exception:
                    break
        ctx.close()
    print(f"resolved {done}, easy apply {easy}, of {len(jobs)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--url", action="append", default=[])
    a = ap.parse_args()
    login(headless=a.headless) if a.login else resolve(a.limit, headless=a.headless, dry_run=a.dry_run, urls=a.url or None)
