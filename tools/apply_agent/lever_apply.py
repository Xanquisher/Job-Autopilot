"""
Apply to Lever job postings automatically using Playwright and applicant_profile.yaml.
Lever does NOT require accounts or passwords; it's a direct form submission.

Usage:
    python tools/apply_agent/lever_apply.py --url JOB_URL --resume PDF --dry-run
    python tools/apply_agent/lever_apply.py --url JOB_URL --resume PDF

Returns JSON:
    {"outcome": "applied" | "ready" | "stuck" | "closed" | "skipped" | "failed", "notes": "...", "stuck_questions": [...]}
"""
import argparse
import json
import os
import re
import sys
import time
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools", "jobs_v2"))
sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))
import yaml  # noqa: E402
from workday_apply import llm_answer, rule_answer, best_option  # noqa: E402

HOME = r"C:/Users/<you>\job_agent"
SHOTS = os.path.join(HOME, "logs", "shots")

PROFILE = yaml.safe_load(open(os.path.join(ROOT, "tools", "jobs_v2", "applicant_profile.yaml"), encoding="utf-8"))
ID = PROFILE["identity"]
WA = PROFILE["work_authorization"]
EX = PROFILE["experience_and_education"]
PR = PROFILE["preferences"]
VD = PROFILE["voluntary_disclosures"]
DF = PROFILE["defaults"]

import sponsor_answer  # noqa: E402
YES, NO = "Yes", "No"

RULES = [
    (r"first name|given name", ID["legal_first_name"]),
    (r"last name|family name|surname", ID["legal_last_name"]),
    (r"full name|your name|^name\b", f"{ID['legal_first_name']} {ID['legal_last_name']}"),
    (r"e-?mail", ID["email"]),
    (r"phone|mobile|telephone", ID["phone"]),
    (r"current company|current employer|employer|organization", EX["current_employer"]),
    (r"current title|job title", EX["current_title"]),
    (r"linkedin", ID["linkedin"]),
    (r"github", ID["github"]),
    (r"portfolio|website|other url", ID["github"]),
    (r"commute", YES),
    (r"relocat|travel", YES),
    (r"^location|current location|city,\s*state|^city\b", f"{ID['city']}, {ID['state']}"),
    (r"sponsor", NO),
    (r"authorized to work|legally (authorized|eligible)|work authorization", YES),
    (r"citizen|permanent resident", NO),
    (r"salary|compensation", PR["salary_minimum_single_number"]),
    (r"start date|earliest start|notice period", PR["earliest_start_date"]),
    (r"gender", VD["gender"]),
    (r"hispanic|latino", VD["hispanic_latino"]),
    (r"race|ethnic", VD["race_ethnicity"]),
    (r"veteran", VD["veteran_status"]),
    (r"disabilit", VD["disability_status"]),
    (r"years of .*experience|how many years", EX["years_per_skill_default"]),
    (r"agree|consent|certify|acknowledge", "CHECK"),
]


def words(s):
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def best_option(answer, options):
    a = answer.strip().lower()
    for o in options:
        if o.strip().lower() == a:
            return o
    if a in ("yes", "no"):
        for o in options:
            if o.strip().lower().startswith(a):
                return o
        return None
    aw = words(answer)
    scored = sorted(((len(aw & words(o)), -len(o), o) for o in options if o.strip()), reverse=True)
    return scored[0][2] if scored and scored[0][0] > 0 else None


def answer_for_label(label_text):
    for rx, ans in RULES:
        if re.search(rx, label_text, re.I):
            if rx == r"sponsor":
                ans = sponsor_answer.answer(ans, label_text)     # Dec 16: Yes for jobs from H-1B sponsors, else unchanged
            return ans
    return None


class LeverApplicant:
    def __init__(self, page, resume_pdf, jd="", dry_run=False):
        self.page = page
        self.resume_pdf = resume_pdf
        self.jd = jd or (page.inner_text("body")[:3000] if page else "")
        self.dry_run = dry_run
        self.stuck_fields = []
        md_path = os.path.join(ROOT, ".tmp", "base_resume.md")
        self.resume_md = open(md_path, encoding="utf-8").read() if os.path.exists(md_path) else ""

    def answer_for(self, question, options=None):
        clean_q = re.sub(r"[\*\u2731\s]+$", "", question).strip()
        ans = rule_answer(clean_q, options)
        if ans is not None:
            return ans
        ans, ok = llm_answer(clean_q, options or [], self.jd, self.resume_md)
        return ans if ok else None

    def shot(self, name):
        os.makedirs(SHOTS, exist_ok=True)
        path = os.path.join(SHOTS, f"lever_{name}.png")
        try:
            self.page.screenshot(path=path, full_page=False)
        except Exception:
            pass

    def fill_standard_fields(self):
        p = self.page

        # Full Name
        if p.locator("input[name='name']").count():
            p.locator("input[name='name']").first.fill(f"{ID['legal_first_name']} {ID['legal_last_name']}")

        # Email
        if p.locator("input[name='email']").count():
            p.locator("input[name='email']").first.fill(ID["email"])

        # Phone
        if p.locator("input[name='phone']").count():
            p.locator("input[name='phone']").first.fill(ID["phone"])

        # Current Company
        if p.locator("input[name='org']").count():
            p.locator("input[name='org']").first.fill(EX["current_employer"])

        # URLs
        if p.locator("input[name='urls[LinkedIn]']").count():
            p.locator("input[name='urls[LinkedIn]']").first.fill(ID["linkedin"])
        if p.locator("input[name='urls[GitHub]']").count():
            p.locator("input[name='urls[GitHub]']").first.fill(ID["github"])
        if p.locator("input[name='urls[Portfolio]']").count():
            p.locator("input[name='urls[Portfolio]']").first.fill(ID["github"])

        # Resume Upload
        resume_input = p.locator("input[type='file'][name='resume'], input[type='file']")
        if resume_input.count() and os.path.exists(self.resume_pdf):
            resume_input.first.set_input_files(self.resume_pdf)
            p.wait_for_timeout(2000)

    def fill_custom_fields(self):
        p = self.page
        questions = p.locator(".application-question, .custom-question, .form-group")
        count = questions.count()

        for i in range(count):
            q = questions.nth(i)
            try:
                label_el = q.locator(".text, label, .application-label").first
                if not label_el.count():
                    continue
                label_text = label_el.inner_text().strip()
                clean_label = re.sub(r"[\*\u2731\s]+$", "", label_text).strip()
                is_required = bool(q.locator(".required, [required], [aria-required='true']").count() or "*" in label_text or "\u2731" in label_text)

                # Select / Dropdown
                select = q.locator("select")
                if select.count():
                    if not select.first.input_value():
                        options = [o.strip() for o in select.first.locator("option").all_inner_texts() if o.strip() and "select" not in o.lower()]
                        ans = self.answer_for(clean_label, options)
                        pick = best_option(ans, options) if ans else None
                        if pick:
                            select.first.select_option(label=pick)
                        elif is_required:
                            self.stuck_fields.append(f"{label_text} (select: {options})")
                    continue

                # Radio buttons
                radios = q.locator("input[type='radio']")
                if radios.count():
                    radio_labels = [l.strip() for l in q.locator("label, span.application-answer, .application-answer").all_inner_texts() if l.strip()]
                    options = radio_labels or [r.get_attribute("value") or "" for r in radios.all()]
                    ans = self.answer_for(clean_label, options)
                    checked = False
                    if ans:
                        pick = best_option(ans, options)
                        if pick:
                            for idx, opt_text in enumerate(options):
                                if opt_text == pick:
                                    radios.nth(idx).check(force=True)
                                    checked = True
                                    break
                    if not checked and is_required:
                        self.stuck_fields.append(f"{label_text} (radio)")
                    continue

                # Checkbox
                checkbox = q.locator("input[type='checkbox']")
                if checkbox.count():
                    if checkbox.count() > 1:
                        cb_labels = [l.strip() for l in q.locator("label, span.application-answer, .application-answer").all_inner_texts() if l.strip()]
                        ans = self.answer_for(clean_label + " (select all that apply)", cb_labels)
                        if ans:
                            for idx, lbl in enumerate(cb_labels):
                                if lbl.lower() in ans.lower() or (len(cb_labels) == 1 and ans.lower() in ("yes", "check")):
                                    checkbox.nth(idx).check(force=True)
                    else:
                        ans = self.answer_for(clean_label, ["Yes", "No"])
                        if ans == "CHECK" or ans == "Yes" or is_required:
                            checkbox.first.check(force=True)
                    continue

                # Text / Textarea
                text_input = q.locator("input[type='text'], input[type='number'], textarea")
                if text_input.count():
                    if not text_input.first.input_value():
                        ans = self.answer_for(clean_label)
                        if ans and ans != "CHECK":
                            text_input.first.fill(str(ans))
                        elif is_required:
                            self.stuck_fields.append(f"{label_text} (text)")
            except Exception:
                continue

    def handle_eeo_demographics(self):
        p = self.page
        eeo_section = p.locator(".eeo, #eeo, .demographics")
        if not eeo_section.count():
            return
        for sel in eeo_section.locator("select").all():
            try:
                name = sel.get_attribute("name") or ""
                options = [o.strip() for o in sel.locator("option").all_inner_texts() if o.strip()]
                ans = answer_for_label(name)
                if ans:
                    pick = best_option(ans, options)
                    if pick:
                        sel.select_option(label=pick)
            except Exception:
                pass


def apply(url, resume_pdf, jd="", dry_run=False, headless=True):
    from playwright.sync_api import sync_playwright

    parsed = urlparse(url)
    company = parsed.path.strip("/").split("/")[0] if "lever.co" in parsed.netloc else parsed.netloc.split(".")[0]
    res = {
        "url": url,
        "company": company,
        "outcome": "failed",
        "notes": "",
        "stuck_questions": [],
    }

    if not os.path.exists(resume_pdf):
        return {**res, "notes": f"Resume PDF not found: {resume_pdf}"}

    # Ensure URL is the apply URL (cleanly handle query parameters)
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    if not path.endswith("/apply") and "jobs.lever.co" in parsed.netloc:
        path += "/apply"
    apply_url = f"{parsed.scheme or 'https'}://{parsed.netloc}{path}"
    if parsed.query:
        apply_url += f"?{parsed.query}"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()

        try:
            page.goto(apply_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            body = page.inner_text("body").lower()
            if re.search(r"no longer available|job (has )?closed|job not found|page not found", body):
                return {**res, "outcome": "closed", "notes": "Lever job posting is closed"}

            applicant = LeverApplicant(page, resume_pdf, jd, dry_run)
            applicant.fill_standard_fields()
            applicant.fill_custom_fields()
            applicant.handle_eeo_demographics()
            applicant.shot("filled_form")

            if applicant.stuck_fields:
                return {
                    **res,
                    "outcome": "stuck",
                    "stuck_questions": applicant.stuck_fields[:5],
                    "notes": f"Missing required answers: {', '.join(applicant.stuck_fields[:3])}",
                }

            if dry_run:
                return {**res, "outcome": "ready", "notes": "Dry run: filled Lever application completely without submitting"}

            # Submit: Target the visible submit button (ignore hidden hcaptcha buttons)
            submit_btn = page.locator("button#btn-submit:visible, button.template-btn-submit:visible, button:has-text('Submit Application'):visible, button:has-text('SUBMIT APPLICATION'):visible")
            if not submit_btn.count():
                # Fallback to any visible button containing submit
                submit_btn = page.locator("button:visible").filter(has_text=re.compile(r"submit", re.I))

            if not submit_btn.count():
                return {**res, "outcome": "stuck", "notes": "Submit button not found on Lever form"}

            try:
                submit_btn.first.scroll_into_view_if_needed(timeout=5000)
            except Exception:
                pass
            submit_btn.first.click(force=True)
            page.wait_for_timeout(8000)

            confirm_body = page.inner_text("body").lower()
            applicant.shot("after_submit")

            cap = page.locator("iframe[src*='hcaptcha']:visible, iframe[src*='recaptcha/api2/bframe']:visible, iframe[title*='challenge' i]:visible")
            if cap.count():
                return {**res, "outcome": "stuck", "stuck_questions": ["captcha"], "notes": "captcha: hCaptcha/reCAPTCHA blocks Lever submit"}

            if re.search(r"thank you for applying|application (has been )?received|we have received your application|thanks", confirm_body) or "/thanks" in page.url:
                return {**res, "outcome": "applied", "notes": "Successfully submitted Lever application"}

            errors = page.locator(".error-message:visible, .error:visible, .field-error:visible")
            err_text = [e.inner_text().strip() for e in errors.all() if e.inner_text().strip() and e.is_visible()] if errors.count() else []
            if err_text:
                return {**res, "outcome": "stuck", "stuck_questions": err_text[:4], "notes": f"Validation errors: {', '.join(err_text[:2])}"}

            if "/apply" in page.url.lower():
                return {**res, "outcome": "stuck", "notes": "Lever submit did not reach confirmation screen"}

            return {**res, "outcome": "applied", "notes": "Submitted Lever form (page redirected)"}

        except Exception as ex:
            applicant = LeverApplicant(page, resume_pdf)
            applicant.shot("error")
            return {**res, "outcome": "failed", "notes": f"Lever automation error: {str(ex)[:200]}"}
        finally:
            ctx.close()
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="Automated Lever job applicant.")
    parser.add_argument("--url", required=True, help="Job posting URL")
    parser.add_argument("--resume", required=True, help="Path to resume PDF")
    parser.add_argument("--jd", default="", help="Job description text")
    parser.add_argument("--dry-run", action="store_true", help="Fill form but do not click submit")
    parser.add_argument("--headless", action="store_true", default=True, help="Run headless")
    args = parser.parse_args()

    out = apply(args.url, args.resume, args.jd, args.dry_run, args.headless)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()

