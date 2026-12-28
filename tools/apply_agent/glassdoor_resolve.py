"""
Glassdoor employer-link resolver (Nov 15 2026, Claude). No Claude tokens, never submits anything.

    python tools/apply_agent/glassdoor_resolve.py [--limit 45] [--headless]

For queued/stuck sheet jobs whose only link is a glassdoor.com listing: open the listing in its OWN Playwright profile
(job_agent/glassdoor_profile), click "Apply on employer site" (a button with no href), catch the popup / navigation it
opens and, when that lands on an employer or ATS page (not a board, Indeed or a Cloudflare check), save it with
apply_queue.py --set-url so the script lanes apply to it. Stops at the first Cloudflare / block page on Glassdoor itself.
"""
import argparse
import chrome_main  # noqa: E402  (Dec 12 2026: main-profile attach, see chrome_main.py)
import json
import os
import random
import re
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from make_accounts import HOME, real_click  # noqa: E402

PROFILE = os.path.join(HOME, "glassdoor_profile")
SSH = ["ssh", "-i", "C:/Users/<you>/Downloads/<ssh-key>.key", "ubuntu@<ip>"]
BOARD = re.compile(r"glassdoor|indeed|linkedin|ziprecruiter|monster|careerbuilder|simplyhired|adzuna|bebee|jobleads|"
                   r"learn4good|trabajo|snagajob|appcast|jobmesh|remotehunter|talent\.com|jooble|lensa|dice\.com|"
                   r"google\.com|bing\.com|facebook|click\.|doubleclick|recruitics|joveo|jobcase", re.I)
BLOCK = re.compile(r"verify you are human|just a moment|additional verification|cloudflare|access denied|unusual traffic|captcha", re.I)

LIST_REMOTE = r'''
import sqlite3, json, re
c = sqlite3.connect("tools/jobs_v2/data/registry.db")
v = json.loads(c.execute("select v from kv where k='auto_apply'").fetchone()[0])
out = []
for r in c.execute("select key,company,title,data,url from jobs where status='sent' order by first_seen desc"):
    k = r[0]
    dd = json.loads(r[3] or "{}")
    if dd.get("url_retry"):
        continue
    x = v.get(k)
    if x and x["outcome"] != "stuck":
        continue
    if re.search("captcha|turnstile|apple id|sms|mfa", (x or {}).get("note", ""), re.I):
        continue
    direct = dd.get("direct_url") or ""
    if direct and not re.search("glassdoor|indeed|linkedin", direct, re.I):
        continue
    gl = next((u for u in (dd.get("apply"), r[4], direct) if u and "glassdoor.com" in u), None)
    if gl:
        out.append([k, r[1], r[2], gl])
print(json.dumps(out))
'''


def vps(cmd, stdin=None, timeout=120):
    r = subprocess.run(SSH + [f"cd ~/job_v2 && {cmd}"], input=stdin, capture_output=True, text=True,
                       encoding="utf-8", timeout=timeout)
    return r.stdout.strip()


def unwrap_redirect_url(u):
    """Extract underlying employer/ATS URL from known redirect query parameters without bypassing blocks."""
    from urllib.parse import parse_qs, unquote, urlparse
    if not u:
        return ""
    for _ in range(3):
        qs = parse_qs(urlparse(u).query)
        nxt = next((unquote(qs[k][0]) for k in ("rx_url", "url", "dest", "redirect", "target") if k in qs and qs[k]), "")
        if nxt.startswith("http"):
            u = nxt
        else:
            break
    return u


def embedded_apply_url(page):
    """Check href or embedded script JSON on the page before clicking any Apply button."""
    try:
        href = page.evaluate("""() => {
            for (const a of document.querySelectorAll('a')) {
                const t = (a.innerText || '').toLowerCase();
                const h = a.getAttribute('href') || '';
                if ((/apply on (employer|company) site|applystart/i.test(t) || /applystart/i.test(h)) && /^https?:/i.test(h)) return h;
            }
            const html = document.documentElement.innerHTML;
            const m = html.match(/"(?:applyUrl|externalApplyUrl|companyApplyUrl)"\\s*:\\s*"(https?:[^"]+)"/i);
            return m ? m[1].replace(/\\\\u002F/g, '/').replace(/\\\\\\//g, '/') : '';
        }""")
        return unwrap_redirect_url(href)
    except Exception:
        return ""


def final_url(ctx, page, btn):
    """Click the button; return the URL it ends up on (popup tab or same-tab navigation)."""
    before = len(ctx.pages)
    url = ""
    try:
        with ctx.expect_page(timeout=12000) as ev:
            real_click(page, btn)
        new = ev.value
        new.wait_for_load_state("domcontentloaded", timeout=30000)
        for _ in range(12):
            new.wait_for_timeout(1500)
            if not BOARD.search(new.url) and "about:blank" not in new.url:
                break
        new.wait_for_timeout(1500)
        url = new.url
        body = ""
        try:
            body = new.inner_text("body")[:600]
        except Exception:
            pass
        new.close()
        return url, body
    except Exception:
        pass
    if len(ctx.pages) > before:                      # popup opened but expect_page missed it
        p2 = ctx.pages[-1]
        url = p2.url
        p2.close()
        return url, ""
    page.wait_for_timeout(4000)                        # same-tab redirect
    return page.url, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=45)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--indeed", action="store_true", help="include indeed.com-only stuck jobs")
    ap.add_argument("--days", type=int, default=0, help="only stuck jobs from the last N days (0=all)")
    ap.add_argument("--fallback-search", action="store_true", help="when blocked by Cloudflare, try registry/ATS-API/LinkedIn search fallback")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--url", action="append", default=[])
    a = ap.parse_args()
    if a.url:
        jobs = [[f"dryrun|{i}", "Manual", "Test", u] for i, u in enumerate(a.url)]
    else:
        sql = LIST_REMOTE.replace('"glassdoor.com" in u', '("glassdoor.com" in u or "indeed.com" in u)') if a.indeed else LIST_REMOTE
        if a.days > 0:
            sql = sql.replace("for r in c.execute",
                              f"import datetime as _dt; _cut=(_dt.datetime.now(_dt.timezone.utc)-_dt.timedelta(days={a.days})).replace(tzinfo=None).isoformat()\nfor r in c.execute")
            sql = sql.replace("if x and x[\"outcome\"] != \"stuck\":", "if x and (x[\"outcome\"] != \"stuck\" or (x.get(\"at\") or \"\") < _cut):")
        jobs = json.loads(vps("venv/bin/python -", stdin=sql).splitlines()[-1])[:a.limit]
    print(len(jobs), "Glassdoor/Indeed-only jobs to look at", flush=True)
    stats = {"resolved": 0, "no_button": 0, "landed_on_board": 0, "closed": 0, "error": 0}
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = chrome_main.persistent(p, PROFILE, headless=a.headless, viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        for k, company, title, gl in jobs:
            unwrapped = unwrap_redirect_url(gl)
            if unwrapped.startswith("http") and not BOARD.search(unwrapped):
                unwrapped = re.sub(r"[?&](utm_[a-z]+|src|source|trk|gdsrc)=[^&]*", "", unwrapped)
                if a.dry_run:
                    print("  [dry-run] unwrapped direct:", company[:25], "->", unwrapped[:80], flush=True)
                else:
                    print("  ", vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(unwrapped)}"),
                          company[:25], "->", unwrapped[:80], flush=True)
                stats["resolved"] += 1
                continue
            try:
                if page.is_closed():
                    page = ctx.new_page()
                page.goto(gl, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(random.randint(4000, 7000))
                head = (page.title() or "") + " " + page.inner_text("body")[:800]
                if BLOCK.search(head):
                    print("  Bot check / Cloudflare challenge detected; stopping without bypass.", flush=True)
                    stats["blocked"] = 1
                    break
                if re.search(r"no longer (available|accepting)|job (has )?expired|position has been filled|this job is closed", head, re.I):
                    stats["closed"] += 1
                    print("  closed", company[:25], flush=True)
                    continue
                for sel in ('button:has-text("Accept")', 'button:has-text("Got it")', '[aria-label="Close"]'):
                    try:
                        if page.locator(sel).count():
                            page.locator(sel).first.click(timeout=1500)
                    except Exception:
                        pass
                pre_url = embedded_apply_url(page)
                if pre_url.startswith("http") and not BOARD.search(pre_url):
                    pre_url = re.sub(r"[?&](utm_[a-z]+|src|source|trk|gdsrc)=[^&]*", "", pre_url)
                    if a.dry_run:
                        print("  [dry-run] pre-click resolved:", company[:25], "->", pre_url[:80], flush=True)
                    else:
                        print("  ", vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(pre_url)}"),
                              company[:25], "->", pre_url[:80], flush=True)
                    stats["resolved"] += 1
                    continue
                btn = page.locator('a:has-text("Apply on employer site"), button:has-text("Apply on employer site"), '
                                   'a:has-text("Apply on company site"), button:has-text("Apply on company site"), '
                                   '[data-test="applyButton"], a[data-test="applyButton"], button:has-text("Apply")').filter(
                    has_text=re.compile(r"employer|company|apply", re.I))
                txt_easy = page.locator('button:has-text("Easy Apply")').count()
                if not btn.count() or (txt_easy and not page.locator(':text("Apply on employer site"), :text("Apply on company site")').count()):
                    stats["no_button"] += 1
                    print("  no employer button", company[:25], flush=True)
                    continue
                url, body = final_url(ctx, page, btn.first)
                url = unwrap_redirect_url(url)
                if BLOCK.search(body or ""):
                    print("  bot check after click, stopping:", company[:25], flush=True)
                    stats["blocked"] = 1
                    break
                if url.startswith("http") and not BOARD.search(url):
                    url = re.sub(r"[?&](utm_[a-z]+|src|source|trk|gdsrc)=[^&]*", "", url)
                    if a.dry_run:
                        print("  [dry-run] resolved:", company[:25], "->", url[:80], flush=True)
                    else:
                        print("  ", vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(url)}"),
                              company[:25], "->", url[:80], flush=True)
                    stats["resolved"] += 1
                else:
                    stats["landed_on_board"] += 1
                    print("  stayed on a board:", company[:25], url[:60], flush=True)
                page.wait_for_timeout(random.randint(6000, 12000))
            except Exception as ex:
                stats["error"] += 1
                print("  error:", company[:25], str(ex)[:80], flush=True)
                try:
                    page = ctx.new_page()
                except Exception:
                    break
        ctx.close()
    if a.fallback_search and stats.get("blocked"):
        import resolve_by_search as RBS
        done_keys = {r[0] for r in jobs}
        print("Handing blocked/remaining jobs to resolve_by_search fallback (--days", a.days or 4, ")...", flush=True)
        fb_args = [sys.executable, os.path.join(HERE, "resolve_by_search.py"), "--days", str(a.days or 4), "--use-linkedin"]
        if a.dry_run:
            fb_args.append("--dry")
        r_fb = subprocess.run(fb_args, capture_output=False, text=True)
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
