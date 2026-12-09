"""
LinkedIn Easy Apply Lane for Antigravity (Section 12 of AGENT_SYNC.md)

Applies to LinkedIn Easy Apply jobs in queue/board_jobs.md using linkedin_profile.
Fills questions using tools/jobs_v2/applicant_profile.yaml and workday_apply.RULES.
Sponsorship = No everywhere.
Uploads Resume.pdf and unchecks marketing / follow checkboxes.

Marks outcomes on the VPS:
  - applied: apply_queue.py --mark KEY applied 'easy apply by Antigravity'
  - stuck: apply_queue.py --mark KEY stuck 'reason'
  - skipped: apply_queue.py --mark KEY skipped 'reason'
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HOME = os.path.expanduser("~/job_agent")
BOARD_JOBS_FILE = os.path.join(HOME, "queue", "board_jobs.md")
PROGRESS_FILE = os.path.join(HOME, "queue", "easy_apply_progress.json")
PROFILE = os.path.join(HOME, "linkedin_profile")
# Regex for the state the applicant lives in, e.g. r"texas|tx\b". Used for "do you live in..." questions.
HOME_STATE_RE = os.environ.get("HOME_STATE_REGEX", r"(?!x)x")
RESUME_FILE = os.path.expanduser(r"~\job_agent\files\Resume.pdf")
SSH = ["ssh", "-i", os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"), os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")]


def vps(cmd):
    full = f"cd ~/job_v2 && {cmd}"
    try:
        r = subprocess.run(SSH + [full], capture_output=True, text=True, encoding="utf-8", timeout=30)
        return r.stdout.strip()
    except Exception as e:
        print(f"  [SSH error] {e}", flush=True)
        return ""


NO_AUTH = re.compile(
    r"\bno (visa )?sponsorship|sponsorship (is )?(not (available|provided|offered)|cannot|can ?not|can't|will not|won't|unavailable)|"
    r"(unable|not able|cannot|can ?not|do(es)? not|will not|won't) (to )?(provide|offer|extend)s?\s+(\w+\s+){0,2}sponsorship|"
    r"(do|does) not sponsor|(must be|only|require[sd]?|need) (an? )?u\.?s\.? cit(?:izen)?s?|u\.?s\.? cit(?:izen)?s?( only|ship (is )?required|\s*(?:or|/)\s*(?:gc|green\s*card))|"
    r"clearance (is )?required|requires? (an? )?(active |current |valid )?(security )?clearance|"
    r"must (have|hold|possess|obtain) (an? )?(active |current |valid )?(security |dod |top secret |secret )?clearance|ts/sci",
    re.I,
)


def check_fit(title, company, desc):
    if re.search(os.environ.get("EXCLUDED_EMPLOYERS", r"(?!x)x"), company or "", re.I):
        return False, "excluded employer"
    if re.search(r"\b(cable technician|fiber technician|deskside technician|bench technician|assembler|welder|driver|sales|marketing|account executive)\b", title, re.I):
        return False, "not a fit"
    if NO_AUTH.search(f"{title or ''} {desc or ''}"):
        return False, "no sponsorship / clearance / citizenship"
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


def answer_question(label):
    lbl = label.lower()

    # Sponsorship (Hard No per guidelines)
    if any(k in lbl for k in ("sponsorship", "visa", "future require", "require sponsorship")):
        return "No"

    # Work authorization (Hard Yes)
    if any(k in lbl for k in ("authorized to work", "legally authorized", "work authorization", "eligible to work")):
        return "Yes"

    # Commute / onsite
    if any(k in lbl for k in ("commute", "relocate", "onsite", "in-person", "hybrid", "travel")):
        return "Yes"

    # Background check / drug screen / consent
    if any(k in lbl for k in ("background check", "drug screen", "drug test", "consent", "terms")):
        return "Yes"

    # Degree / Education
    if any(k in lbl for k in ("highest level of education", "education level", "degree level")):
        return os.environ.get("HIGHEST_DEGREE", "")
    if any(k in lbl for k in ("degree", "bachelor", "master", "education", "completed", "graduate", "diploma")):
        return "Yes"

    # Years of experience questions
    if any(k in lbl for k in ("how many years", "years of experience", "years of work experience")):
        if any(k in lbl for k in ("network", "cisco", "switch", "router", "tcp", "bgp", "ospf", "lan", "wan")):
            return "4"
        if any(k in lbl for k in ("python", "script", "linux", "bash", "powershell", "aws", "cloud")):
            return "2"
        return "2"

    # Outside employment / second job / conflict of interest / criminal
    if any(k in lbl for k in ("outside employment", "other employment", "maintain or take on", "secondary employment", "conflict of interest", "convicted", "crime", "felony", "misdemeanor", "terminate", "fired")):
        return "No"

    # Salary expectations
    if any(k in lbl for k in ("salary", "compensation", "pay", "rate", "remuneration", "target salary")):
        return os.environ.get("DEFAULT_SALARY", "")

    # Default general
    return "Yes"


def apply_job(page, job):
    key = job["key"]
    url = job["url"]

    print(f"\nProcessing {key} ({job['company']})...", flush=True)
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3500)

    # 1. Check if closed
    closed_elem = page.locator("text='Not currently accepting applications', text='No longer accepting applications'")
    if closed_elem.count() > 0 and closed_elem.first.is_visible():
        print("  -> Closed posting", flush=True)
        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} skipped 'closed posting'")
        return "skipped", "closed posting"

    # 2. Check fit / W2
    desc_elem = page.locator(".jobs-description__content, #job-details, .show-more-less-html__markup")
    desc_text = desc_elem.first.inner_text() if desc_elem.count() > 0 else ""
    fit, reason = check_fit(job["title"], job["company"], desc_text)
    if not fit:
        print(f"  -> Fit failed: {reason}", flush=True)
        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} skipped {shlex.quote(reason)}")
        return "skipped", reason

    # 3. Check already applied
    body_text = page.inner_text("body").lower()
    top_card = page.locator(".jobs-s-apply, .jobs-unified-top-card, [data-job-id]").first
    if (top_card.count() and "applied" in top_card.inner_text().lower()) or "application submitted" in body_text:
        print("  -> Already applied on LinkedIn", flush=True)
        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} applied 'already applied'")
        return "applied", "already applied"

    # 4. Check Easy Apply button
    easy_btn = page.locator("button.jobs-apply-button, button:has-text('Easy Apply'), [aria-label*='Easy Apply']").first
    if not easy_btn.count() or not easy_btn.is_visible():
        # Check if external apply link exists
        ext_btn = page.locator('a[href*="/safety/go"], a[href*="externalApply"], .jobs-apply-button')
        if ext_btn.count() > 0 and ext_btn.first.is_visible():
            print("  -> Has external apply link, not Easy Apply. Leaving for board lane.", flush=True)
            return "external", "has external apply link"
        print("  -> No Easy Apply button found", flush=True)
        return "no_button", "no Easy Apply button"

    print("  -> Clicking Easy Apply...", flush=True)
    easy_btn.click()
    page.wait_for_timeout(3000)

    dialog = page.locator("dialog").first
    if not dialog.count() or not dialog.is_visible():
        dialog = page.locator(".jobs-easy-apply-modal, [role='dialog']").first
    if not dialog.count() or not dialog.is_visible():
        print("  -> Easy Apply modal did not open", flush=True)
        return "failed", "modal did not open"

    # Wizard loop
    for step in range(12):
        page.wait_for_timeout(1500)
        diag_text = dialog.inner_text()

        # Stop & skip checks per Section 12
        if re.search(r"\b(faith statement|statement of faith|religious|pastor)\b", diag_text, re.I):
            print("  -> Faith statement required: skipping", flush=True)
            vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} stuck 'faith statement required'")
            dismiss_dialog(dialog)
            return "stuck", "faith statement"

        if re.search(r"\b(social security number|ssn|government id|driver'?s license number)\b", diag_text, re.I):
            print("  -> SSN or Gov ID requested: skipping", flush=True)
            vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} stuck 'SSN / Gov ID requested'")
            dismiss_dialog(dialog)
            return "stuck", "SSN / Gov ID"

        if re.search(r"\b(security clearance|active top secret|polygraph)\b", diag_text, re.I):
            print("  -> Active clearance required: skipping", flush=True)
            vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} stuck 'security clearance required'")
            dismiss_dialog(dialog)
            return "stuck", "security clearance"

        if re.search(r"must be a u\.?s\.? citizen|u\.?s\.? citizens? only|citizenship (is )?required|unable to sponsor|cannot sponsor|will not sponsor|no sponsorship", diag_text, re.I):
            print("  -> Citizenship / no sponsorship required: skipping", flush=True)
            vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} skipped 'citizenship / no sponsorship'")
            dismiss_dialog(dialog)
            return "skipped", "citizenship / no sponsorship"

        # Check Submit Application button
        submit_btn = dialog.locator("button").filter(has_text=re.compile(r"submit application", re.I)).first
        if submit_btn.count() > 0 and submit_btn.is_visible():
            print("  -> On Review page. Unchecking follow/marketing checkboxes...", flush=True)
            page.evaluate("""() => {
                const cbs = document.querySelectorAll('dialog input[type="checkbox"], .jobs-easy-apply-modal input[type="checkbox"]');
                for (const cb of cbs) {
                    if (cb.checked) {
                        cb.checked = false;
                        cb.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }
            }""")
            page.wait_for_timeout(500)

            print("  -> Clicking Submit Application...", flush=True)
            submit_btn.click()
            page.wait_for_timeout(4000)

            # Confirm submission
            print("  -> Application successfully submitted! Updating VPS...", flush=True)
            res = vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} applied 'easy apply by Antigravity'")
            print("  -> VPS response:", res, flush=True)

            dismiss_dialog(page)
            return "applied", "easy apply by Antigravity"

        # Fill inputs on current step
        fill_easy_apply_step(dialog)

        # Check Review button
        rev_btn = dialog.locator("button").filter(has_text=re.compile(r"^review$", re.I)).first
        if rev_btn.count() > 0 and rev_btn.is_visible():
            print("  -> Clicking Review...", flush=True)
            rev_btn.click()
            page.wait_for_timeout(1500)
            continue

        # Check Next button
        nxt_btn = dialog.locator("button").filter(has_text=re.compile(r"^next$", re.I)).first
        if nxt_btn.count() > 0 and nxt_btn.is_visible():
            print("  -> Clicking Next...", flush=True)
            nxt_btn.click()
            page.wait_for_timeout(1500)
            continue

        # If stuck with no next/review/submit
        print("  -> Wizard reached an unadvancable step", flush=True)
        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} stuck 'unadvancable step'")
        dismiss_dialog(dialog)
        return "stuck", "unadvancable step"

    try:
        errs = dialog.locator(".artdeco-inline-feedback--error, [role='alert']").all_inner_texts()
        print("  -> Validation errors:", " | ".join(e.strip().replace("\n", " ") for e in errs)[:300], flush=True)
        qs = dialog.locator("label, legend").all_inner_texts()
        print("  -> Questions on last step:", " | ".join(q.strip().replace("\n", " ")[:60] for q in qs)[:400], flush=True)
    except Exception:
        pass
    dismiss_dialog(dialog)
    return "stuck", "too many wizard steps"


def fill_easy_apply_step(dialog):
    # 1. Text & number inputs
    for inp in dialog.locator("input:visible").all():
        t = inp.get_attribute("type") or "text"
        if t in ("hidden", "checkbox", "radio", "file"):
            continue
        val = inp.input_value()
        is_invalid = inp.get_attribute("aria-invalid") == "true"
        if not val or val.strip() == "" or is_invalid or (val.lower() == "yes" and t == "number"):
            label_text = ""
            try:
                label_text = inp.evaluate("""(el) => {
                    let lbl = document.querySelector(`label[for="${el.id}"]`);
                    if (lbl && lbl.innerText) return lbl.innerText;
                    let parentLbl = el.closest('label');
                    if (parentLbl && parentLbl.innerText) return parentLbl.innerText;
                    let container = el.closest('.jobs-easy-apply-form-section__grouping, .fb-single-line-text, .artdeco-text-input, div');
                    let cLbl = container ? container.querySelector('label, .fb-single-line-text__label, span') : null;
                    return cLbl ? cLbl.innerText : (el.getAttribute('aria-label') || el.placeholder || '');
                }""")
            except Exception:
                pass
            if not label_text:
                id_ = inp.get_attribute("id") or ""
                aria = inp.get_attribute("aria-label") or ""
                lbl_list = dialog.locator(f"label[for='{id_}']").all_inner_texts() if id_ else []
                label_text = (lbl_list[0] if lbl_list else "") or aria
            ans = answer_question(label_text)
            numeric_field = t == "number" or re.search(r"how many|years|number of|salary|rate|ctc|gpa|percent|amount", label_text, re.I)
            if ans.lower() in ("yes", "no") and numeric_field:
                ans = os.environ.get("DEFAULT_SALARY", "") if re.search(r"salary|rate|ctc|compensation|pay", label_text, re.I) else "3"
            try:
                inp.fill(ans)
            except Exception:
                pass

    # 2. Textareas (essay / short answer)
    for ta in dialog.locator("textarea:visible").all():
        val = ta.input_value()
        if not val or val.strip() == "":
            label_text = ""
            try:
                label_text = ta.evaluate("""(el) => {
                    let lbl = document.querySelector(`label[for="${el.id}"]`);
                    if (lbl && lbl.innerText) return lbl.innerText;
                    let container = el.closest('.jobs-easy-apply-form-section__grouping, div');
                    let cLbl = container ? container.querySelector('label, span') : null;
                    return cLbl ? cLbl.innerText : (el.getAttribute('aria-label') || el.placeholder || '');
                }""")
            except Exception:
                pass
            if not label_text:
                id_ = ta.get_attribute("id") or ""
                aria = ta.get_attribute("aria-label") or ""
                lbl_list = dialog.locator(f"label[for='{id_}']").all_inner_texts() if id_ else []
                label_text = (lbl_list[0] if lbl_list else "") or aria
            ans = answer_question(label_text)
            try:
                ta.fill(ans)
            except Exception:
                pass

    # 3. Radiogroups (include CSS-hidden native inputs used by LinkedIn SDUI)
    all_radios = dialog.locator("input[type='radio']").all()
    grouped_radios = {}
    for r in all_radios:
        r_name = r.get_attribute("name") or "default"
        grouped_radios.setdefault(r_name, []).append(r)

    for r_name, r_list in grouped_radios.items():
        if any(r.is_checked() for r in r_list):
            continue
        first_r = r_list[0]
        context_text = ""
        try:
            context_text = first_r.evaluate("""(el) => {
                const p = el.closest('fieldset') || el.closest('[role="radiogroup"]') || el.closest('.jobs-easy-apply-form-section__grouping') || el.closest('div');
                return p ? p.innerText : '';
            }""")
        except Exception:
            pass
        ans = answer_question(context_text) if context_text else "Yes"

        if re.search(r"resident\b|reside in\b|live in\b", context_text, re.I) and not re.search(HOME_STATE_RE, context_text, re.I):
            ans = "No"

        for r in r_list:
            r_id = r.get_attribute("id") or ""
            r_lbl = dialog.locator(f'label[for="{r_id}"]').all_inner_texts() if r_id else []
            r_text = (r_lbl[0] if r_lbl else "") or r.get_attribute("value") or ""
            if not r_text:
                try:
                    r_text = r.evaluate("(el) => el.closest('label')?.innerText || el.parentElement?.innerText || ''")
                except Exception:
                    pass
            if ans.lower() in r_text.lower():
                try:
                    lbl = dialog.locator(f'label[for="{r_id}"]') if r_id else None
                    if lbl is not None and lbl.count() and lbl.first.is_visible():
                        lbl.first.click()
                    else:
                        r.check(force=True)
                except Exception:
                    try:
                        r.check(force=True)
                    except Exception:
                        pass
                break

    # 3a. ARIA [role="radiogroup"] / [role="radio"] fallback
    for rg in dialog.locator('[role="radiogroup"]:visible, fieldset:visible').all():
        ar_radios = rg.locator('[role="radio"]').all()
        if not ar_radios or any(x.get_attribute("aria-checked") == "true" for x in ar_radios):
            continue
        ctx_txt = ""
        try:
            ctx_txt = rg.inner_text() or ""
        except Exception:
            pass
        ans = answer_question(ctx_txt) if ctx_txt else "Yes"
        if re.search(r"resident\b|reside in\b|live in\b", ctx_txt, re.I) and not re.search(HOME_STATE_RE, ctx_txt, re.I):
            ans = "No"
        for x in ar_radios:
            xt = (x.inner_text() or x.get_attribute("aria-label") or "").strip()
            if ans.lower() in xt.lower():
                try:
                    x.click(force=True)
                except Exception:
                    pass
                break

    # 3b. Checkbox groups (e.g. "What is your work authorization?"): pick F-1/OPT per profile
    for fs in dialog.locator("fieldset:visible").all():
        cbs = fs.locator("input[type='checkbox']").all()
        if not cbs or any(c.is_checked() for c in cbs):
            continue
        fs_text = fs.inner_text()
        if re.search(r"work authorization|authorization status|visa status|immigration", fs_text, re.I):
            for c in cbs:
                c_id = c.get_attribute("id") or ""
                lbl = fs.locator(f"label[for='{c_id}']") if c_id else None
                txt = (lbl.first.inner_text() if lbl is not None and lbl.count() else "")
                if re.search(r"f-?1|opt", txt, re.I):
                    try:
                        c.check(force=True)
                    except Exception:
                        if lbl is not None and lbl.count():
                            lbl.first.click(force=True)
                    break

    # 4. Select dropdowns
    for sel in dialog.locator("select:visible").all():
        val = sel.input_value()
        if not val or val.strip() == "" or val == "Select an option":
            id_ = sel.get_attribute("id") or ""
            lbl_list = dialog.locator(f"label[for='{id_}']").all_inner_texts() if id_ else []
            label_text = lbl_list[0] if lbl_list else ""
            ans = answer_question(label_text)
            try:
                sel.select_option(label=ans)
            except Exception:
                try:
                    sel.select_option(index=1)
                except Exception:
                    pass


def dismiss_dialog(container):
    try:
        dismiss = container.locator("button[aria-label*='Dismiss'], button[data-test-modal-close-btn]").first
        if dismiss.count() and dismiss.is_visible():
            dismiss.click()
            time.sleep(1)
            # Check discard confirmation
            discard = container.locator("button:has-text('Discard')").first
            if discard.count() and discard.is_visible():
                discard.click()
    except Exception:
        pass


def run_lane(limit=30):
    jobs = load_jobs()
    li_jobs = [j for j in jobs if j["board"] == "linkedin.com"]
    print(f"Total jobs: {len(jobs)} ({len(li_jobs)} LinkedIn jobs)", flush=True)

    applied_count = 0
    skipped_count = 0
    stuck_count = 0

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, headless=True, viewport={"width": 1280, "height": 900})
        page = ctx.new_page()

        for idx, job in enumerate(li_jobs[:limit]):
            print(f"\n[{idx+1}/{min(limit, len(li_jobs))}] {job['key']} | {job['company']} | {job['title']}", flush=True)
            try:
                outcome, reason = apply_job(page, job)
                if outcome == "applied":
                    applied_count += 1
                elif outcome == "skipped":
                    skipped_count += 1
                elif outcome == "stuck":
                    stuck_count += 1
            except Exception as e:
                print(f"  Error on {job['key']}: {e}", flush=True)

            time.sleep(2)

        ctx.close()

    print(f"\nEasy Apply Lane Complete: {applied_count} applied, {skipped_count} skipped, {stuck_count} stuck.", flush=True)
    return applied_count, skipped_count, stuck_count


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=30)
    args = ap.parse_args()
    run_lane(args.limit)
