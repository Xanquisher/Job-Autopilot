"""
Batch Board Job Resolver for Antigravity (Section 11 of AGENT_SYNC.md)

Iterates over untouched board jobs in C:/Users/<you>\\job_agent\\queue\\board_jobs.md.
Uses linkedin_profile to inspect LinkedIn jobs, detects closed postings, Easy Apply,
W2/C2C rules, and resolves external employer URLs.

Updates the VPS apply_queue via SSH:
  - External apply: apply_queue.py --set-url KEY 'URL'
  - Easy Apply / Closed / Not W2 / Amazon: apply_queue.py --mark KEY skipped 'REASON'
"""
import argparse
import chrome_main  # noqa: E402  (Dec 12 2026: main-profile attach, see chrome_main.py)
import json
import os
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import parse_qs, unquote, urlparse
from playwright.sync_api import sync_playwright

HOME = os.path.expanduser("~/job_agent")
BOARD_JOBS_FILE = os.path.join(HOME, "queue", "board_jobs.md")
PROGRESS_FILE = os.path.join(HOME, "queue", "board_resolved.json")
PROFILE = os.path.join(HOME, "linkedin_profile")
SSH = ["ssh", "-i", "C:/Users/<you>/Downloads/<ssh-key>.key", "ubuntu@<ip>"]


def vps(cmd):
    full = f"cd ~/job_v2 && {cmd}"
    try:
        r = subprocess.run(SSH + [full], capture_output=True, text=True, encoding="utf-8", timeout=30)
        return r.stdout.strip()
    except Exception as e:
        print(f"  [SSH error] {e}", flush=True)
        return ""


def clean_url(url):
    url = re.sub(r"[?&](utm_[a-z]+|trk|refId|trackingId|midToken|midSig)=[^&]*", "", url)
    url = re.sub(r"\?&", "?", url)
    url = re.sub(r"\?$", "", url)
    return url


def decode_safety_url(href):
    if not href:
        return ""
    try:
        parsed = urlparse(href)
        qs = parse_qs(parsed.query)
        for key in ("url", "rx_url", "dest", "redirect"):
            if key in qs and qs[key]:
                target = unquote(qs[key][0])
                if target.startswith("http"):
                    return decode_safety_url(target) if key == "url" and "rx_url=" in target else target
    except Exception:
        pass
    return href


NO_AUTH = re.compile(
    r"\bno (visa )?sponsorship|sponsorship (is )?(not (available|provided|offered)|cannot|can ?not|can't|will not|won't|unavailable)|"
    r"(unable|not able|cannot|can ?not|do(es)? not|will not|won't) (to )?(provide|offer|extend)s?\s+(\w+\s+){0,2}sponsorship|"
    r"(do|does) not sponsor|(must be|only|require[sd]?|need) (an? )?u\.?s\.? cit(?:izen)?s?|u\.?s\.? cit(?:izen)?s?( only|ship (is )?required|\s*(?:or|/)\s*(?:gc|green\s*card))|"
    r"clearance (is )?required|requires? (an? )?(active |current |valid )?(security )?clearance|"
    r"must (have|hold|possess|obtain) (an? )?(active |current |valid )?(security |dod |top secret |secret )?clearance|ts/sci",
    re.I,
)


def check_fit(title, company, desc):
    # 1. Amazon / AWS: check company ONLY (not description mentions of AWS skills)
    if re.search(r"\b(amazon|aws|amazon web services)\b", company or "", re.I):
        return False, "amazon/aws"

    # 2. Non-fit roles / technician / sales
    if re.search(r"\b(cable technician|fiber technician|deskside technician|bench technician|assembler|welder|driver|sales|marketing|account executive)\b", title or "", re.I):
        return False, "not a fit"

    # 3. No sponsorship / citizenship / clearance (Nov 20 rule: titles AND descriptions)
    txt = f"{title or ''} {desc or ''}"
    if NO_AUTH.search(txt):
        return False, "no sponsorship / clearance / citizenship"

    # 4. W2 requirement: skip only when C2C/1099/self-employed is required and not negated or W2-eligible
    d = desc or ""
    if re.search(r"\b(c2c|corp[- ]to[- ]corp|1099|self[- ]employed|own corp)\b", d, re.I):
        negated = bool(re.search(r"\b(no c2c|no corp[- ]to[- ]corp|no third[- ]?party|not c2c)\b", d, re.I))
        bad_explicit = bool(re.search(r"\b(no w-?2|c2c only|1099 only)\b", d, re.I))
        has_w2 = bool(re.search(r"\bw-?2\b", d, re.I))
        if not negated and (bad_explicit or not has_w2):
            return False, "not W2"

    return True, "ok"


def load_jobs():
    if not os.path.exists(BOARD_JOBS_FILE):
        return []
    with open(BOARD_JOBS_FILE, encoding="utf-8") as f:
        text = f.read()

    jobs = []
    for part in text.split("- KEY ")[1:]:
        lines = [l.strip() for l in part.splitlines() if l.strip()]
        if not lines:
            continue
        header = lines[0]
        parts = header.split(" | ")
        key = parts[0].strip("` ")
        company = parts[1].strip() if len(parts) > 1 else ""
        seen = parts[-1].strip() if len(parts) > 4 else ""
        board = parts[-2].strip() if len(parts) > 3 else ""
        title = " | ".join(parts[2:-2]).strip() if len(parts) > 4 else (parts[2].strip() if len(parts) > 2 else "")
        jobs.append({
            "key": key,
            "company": company,
            "title": title,
            "board": board,
            "seen": seen,
            "url": lines[1] if len(lines) > 1 else ""
        })
    return jobs


def load_progress():
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_progress(prog):
    try:
        with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
            json.dump(prog, f, indent=2)
    except Exception as e:
        print(f"Error saving progress: {e}")


def run_batch(limit=35, max_external=30, dry_run=False, urls=None):
    if urls:
        pending = [{"key": f"dryrun|{i}", "company": "", "title": "", "board": "linkedin.com", "seen": "", "url": u}
                   for i, u in enumerate(urls)]
    else:
        jobs = load_jobs()
        prog = load_progress()
        pending = [j for j in jobs if j["board"] == "linkedin.com" and j["key"] not in prog]
        print(f"Found {len(jobs)} total board jobs ({len(pending)} pending LinkedIn jobs).", flush=True)

    prog = {} if dry_run else load_progress()

    if not pending:
        print("No pending LinkedIn jobs found.", flush=True)
        return 0, 0

    resolved_count = 0
    skipped_count = 0
    batch = pending[:limit]

    with sync_playwright() as p:
        ctx = chrome_main.persistent(p, PROFILE, headless=True, viewport={"width": 1280, "height": 900})
        page = ctx.new_page()

        for idx, job in enumerate(batch):
            key = job["key"]
            company = job["company"]
            title = job["title"]
            url = job["url"]

            print(f"[{idx+1}/{len(batch)}] {key} | {company} | {title}", flush=True)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(3000)

                if "linkedin.com/login" in page.url or "authwall" in page.url or "linkedin.com/checkpoint" in page.url:
                    print(f"  -> LinkedIn login/authwall hit ({page.url[:60]}); stopping batch.", flush=True)
                    break

                try:
                    page.wait_for_selector('.jobs-apply-button, .jobs-s-apply button, a[href*="/safety/go"], a[href*="externalApply"], .artdeco-inline-feedback', timeout=6000)
                except Exception:
                    pass

                # Check already applied badge or body status on LinkedIn
                applied_badge = page.locator('.jobs-s-apply, .artdeco-inline-feedback')
                body_low = (page.inner_text("body") or "").lower()
                if (applied_badge.count() and re.search(r"\bapplied\b", applied_badge.first.inner_text() or "", re.I)) or "application submitted" in body_low:
                    print("  -> Already applied on LinkedIn", flush=True)
                    if not dry_run:
                        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} applied 'already applied on LinkedIn'")
                        prog[key] = {"status": "applied", "reason": "already applied on LinkedIn"}
                        save_progress(prog)
                    resolved_count += 1
                    continue

                # Check closed
                closed_elem = page.locator("text='Not currently accepting applications', text='No longer accepting applications'")
                if closed_elem.count() > 0 and closed_elem.first.is_visible():
                    print(f"  -> Marked skipped: closed posting", flush=True)
                    if not dry_run:
                        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} skipped 'closed posting'")
                        prog[key] = {"status": "skipped", "reason": "closed posting"}
                        save_progress(prog)
                    skipped_count += 1
                    continue

                # Get description text
                desc_text = ""
                desc_elem = page.locator(".jobs-description__content, #job-details, .show-more-less-html__markup")
                if desc_elem.count() > 0:
                    try:
                        desc_text = desc_elem.first.inner_text()
                    except Exception:
                        pass

                # Check role fit & W2
                fit, reason = check_fit(title, company, desc_text)
                if not fit:
                    print(f"  -> Marked skipped: {reason}", flush=True)
                    if not dry_run:
                        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} skipped {shlex.quote(reason)}")
                        prog[key] = {"status": "skipped", "reason": reason}
                        save_progress(prog)
                    skipped_count += 1
                    continue

                # Check Easy Apply
                easy_btn = page.locator("button:has-text('Easy Apply'), [aria-label*='Easy Apply']")
                if easy_btn.count() > 0 and easy_btn.first.is_visible():
                    if dry_run:
                        print("  -> [dry-run] Easy Apply detected (not submitting)", flush=True)
                        resolved_count += 1
                        continue
                    print("  -> Easy Apply detected! Applying via linkedin_easy_apply...", flush=True)
                    try:
                        from linkedin_easy_apply import apply_job
                        outcome, reason = apply_job(page, job)
                        prog[key] = {"status": outcome, "reason": reason}
                        save_progress(prog)
                        if outcome == "applied":
                            resolved_count += 1
                        else:
                            skipped_count += 1
                    except Exception as ea_ex:
                        print(f"  -> Easy apply error: {ea_ex}. Leaving untouched per Sec 11.", flush=True)
                    continue

                # External apply button
                ext_btn = page.locator(
                    'a[href*="/safety/go"]:not([href*="eeoc"]):not([href*="poster"]), '
                    'a[href*="externalApply"], '
                    '.jobs-apply-button--top-card a, '
                    '.jobs-apply-button--top-card button:not(:has-text("Easy Apply")), '
                    'button[aria-label*="Apply" i]:not([aria-label*="Easy Apply" i]), '
                    '.jobs-apply-button'
                )
                final_url = ""

                # If apply is a button that opens a reminder modal or popup
                btn_elem = page.locator("button").filter(has_text=re.compile(r"^apply$", re.I))
                if ext_btn.count() == 0 and btn_elem.count() > 0 and btn_elem.first.is_visible():
                    try:
                        btn_elem.first.click()
                        page.wait_for_timeout(2000)
                        modal_link = page.locator('a:has-text("Continue applying"), a[href*="/safety/go"]:not([href*="eeoc"]):not([href*="poster"])')
                        if modal_link.count() > 0:
                            ext_btn = modal_link
                    except Exception:
                        pass

                if ext_btn.count() > 0 and ext_btn.first.is_visible():
                    href = ext_btn.first.get_attribute("href") or ""
                    decoded = decode_safety_url(href)
                    final_url = decoded

                    # If still intermediate, empty (button click opens popup), or click tracker, follow popup
                    if not decoded or "safety/go" in decoded or "click." in decoded or "recruitics" in decoded or not decoded.startswith("http"):
                        try:
                            with ctx.expect_page(timeout=10000) as ev:
                                ext_btn.first.click()
                            new_p = ev.value
                            new_p.wait_for_load_state("domcontentloaded", timeout=20000)
                            for _ in range(8):
                                new_p.wait_for_timeout(1000)
                                if "linkedin.com" not in new_p.url and "click." not in new_p.url and "eeoc.gov" not in new_p.url and "recruitics" not in new_p.url:
                                    break
                            final_url = decode_safety_url(new_p.url)
                            new_p.close()
                        except Exception:
                            page.wait_for_timeout(1500)
                            dlg = page.locator('a:has-text("Continue applying"), a[href*="/safety/go"]:not([href*="eeoc"]):not([href*="poster"])')
                            if dlg.count():
                                final_url = decode_safety_url(dlg.first.get_attribute("href") or "")
                            elif "linkedin.com" not in page.url:
                                final_url = decode_safety_url(page.url)

                    final_url = clean_url(decode_safety_url(final_url))
                    if final_url.startswith("http") and "linkedin.com" not in final_url:
                        print(f"  -> SET-URL: {final_url}", flush=True)
                        if not dry_run:
                            vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(key)} {shlex.quote(final_url)}")
                            prog[key] = {"status": "resolved", "url": final_url}
                            save_progress(prog)
                        resolved_count += 1
                    else:
                        print(f"  -> Could not extract clean URL (left untouched): {final_url}", flush=True)
                else:
                    print("  -> No apply button found on live page (left untouched)", flush=True)

                time.sleep(2)

                if resolved_count >= max_external:
                    print(f"Reached external URL target ({resolved_count} links resolved). Stopping batch.", flush=True)
                    break

            except Exception as e:
                print(f"  Error on {key}: {e}", flush=True)
                time.sleep(3)

        ctx.close()

    print(f"\nBatch summary: {resolved_count} URLs resolved, {skipped_count} skipped.", flush=True)
    return resolved_count, skipped_count


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=45)
    ap.add_argument("--max-external", type=int, default=30)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--url", action="append", default=[], help="test specific LinkedIn job URL(s)")
    args = ap.parse_args()
    run_batch(limit=args.limit, max_external=args.max_external, dry_run=args.dry_run, urls=args.url or None)

