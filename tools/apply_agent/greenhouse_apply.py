"""
Apply to Greenhouse job postings automatically using Playwright and applicant_profile.yaml.
Greenhouse does NOT require accounts or passwords; it's a direct form submission.

Usage:
    python tools/apply_agent/greenhouse_apply.py --url JOB_URL --resume PDF --dry-run
    python tools/apply_agent/greenhouse_apply.py --url JOB_URL --resume PDF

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

HOME = r"C:/Users/<you>\job_agent"
SHOTS = os.path.join(ROOT, ".tmp", "shots")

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
    (r"full name", f"{ID['legal_first_name']} {ID['legal_last_name']}"),
    (r"preferred name", ID["preferred_name"]),
    (r"e-?mail", ID["email"]),
    (r"phone|mobile|telephone", ID["phone"]),
    (r"current company|current employer|employer", EX["current_employer"]),
    (r"current title|job title", EX["current_title"]),
    (r"linkedin", ID["linkedin"]),
    (r"github", ID["github"]),
    (r"website|portfolio|other url", ID["github"]),
    (r"address line 1|street", ID["address_line1"]),
    (r" city ", ID["city"]),
    (r"location|city,\s*state", f"{ID['city']}, {ID['state']}"),
    (r"postal|zip", ID["zip"]),
    (r"state|province", "Virginia"),
    (r"country", "United States"),
    (r"sponsor", NO),
    (r"authorized to work|legally (authorized|eligible)|eligible to work|work authorization", YES),
    (r"citizen|permanent resident|green card", NO),
    (r"security clearance", "None"),
    (r"export control|u\.?s\.? person", NO),
    (r"salary|compensation|pay expectation", PR["salary_minimum_single_number"]),
    (r"start date|available to start|earliest start", PR["earliest_start_date"]),
    (r"notice period", PR["notice_period"]),
    (r"relocat", YES),
    (r"travel", YES),
    (r"shift|nights?|weekend", YES),
    (r"on-?call", YES),
    (r"lift", YES),
    (r"how did you hear|source", DF["how_did_you_hear"]),
    (r"previously (worked|employed)", NO),
    (r"18 years|over the age", YES),
    (r"gender|sex\b", VD["gender"]),
    (r"hispanic|latino", VD["hispanic_latino"]),
    (r"race|ethnic", VD["race_ethnicity"]),
    (r"veteran", VD["veteran_status"]),
    (r"disabilit", VD["disability_status"]),
    (r"years of .*experience|years.*experience with|how many years", EX["years_per_skill_default"]),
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


class GreenhouseApplicant:
    def __init__(self, page, resume_pdf, jd="", dry_run=False):
        self.page = page
        self.resume_pdf = resume_pdf
        self.jd = jd
        self.dry_run = dry_run
        self.stuck_fields = []

    def wait(self, ms):
        time.sleep(ms / 1000.0)

    def shot(self, name):
        os.makedirs(SHOTS, exist_ok=True)
        path = os.path.join(SHOTS, f"gh_{name}.png")
        try:
            self.page.screenshot(path=path, full_page=False)
        except Exception:
            pass

    def fill_standard_fields(self):
        p = self.page

        # First Name
        fn = p.locator("#first_name, input[name*='first_name'], input[autocomplete='given-name'], [data-qa='first-name'] input, input[aria-label*='First name' i]")
        if fn.count() and fn.first.is_visible():
            fn.first.fill(ID["legal_first_name"])

        # Last Name
        ln = p.locator("#last_name, input[name*='last_name'], input[autocomplete='family-name'], [data-qa='last-name'] input, input[aria-label*='Last name' i]")
        if ln.count() and ln.first.is_visible():
            ln.first.fill(ID["legal_last_name"])

        # Email
        em = p.locator("#email, input[name*='email'], input[type='email'], input[autocomplete='email'], [data-qa='email'] input, input[aria-label*='Email' i]")
        if em.count() and em.first.is_visible():
            em.first.fill(ID["email"])

        # Phone
        ph = p.locator("#phone, input[name*='phone'], input[type='tel'], input[autocomplete='tel'], [data-qa='phone'] input, input[aria-label*='Phone' i]")
        if ph.count() and ph.first.is_visible():
            ph.first.fill(ID["phone"])

        # Location
        if p.locator("#job_application_location, input[id*='location']").count():
            loc_input = p.locator("#job_application_location, input[id*='location']").first
            loc_input.fill(f"{ID['city']}, VA, United States")
            self.wait(1000)
            # Greenhouse often has autocomplete dropdown for location
            if p.locator(".ui-autocomplete li, [id*='autocomplete'] li").count():
                p.locator(".ui-autocomplete li, [id*='autocomplete'] li").first.click()

        # Attach Resume
        resume_inputs = p.locator("input[type='file'][id*='resume'], input[type='file'][name*='resume'], input[type='file']")
        if resume_inputs.count() and os.path.exists(self.resume_pdf):
            resume_inputs.first.set_input_files(self.resume_pdf)
            self.wait(2000)

        # LinkedIn
        li_input = p.locator("input[name*='linkedin' i], input[id*='linkedin' i], input[autocomplete*='linkedin' i]")
        if li_input.count():
            li_input.first.fill(ID["linkedin"])

        # Website / Portfolio
        web_input = p.locator("input[name*='website' i], input[id*='website' i], input[id*='portfolio' i]")
        if web_input.count():
            web_input.first.fill(ID["github"])

    def fill_custom_fields(self):
        p = self.page
        # Process all form field containers
        fields = p.locator(".field, .application-field, [data-field]")
        count = fields.count()

        for i in range(count):
            field = fields.nth(i)
            try:
                label_el = field.locator("label").first
                if not label_el.count():
                    continue
                label_text = label_el.inner_text().strip()
                ans = answer_for_label(label_text)
                is_required = bool(field.locator(".required, [required], [aria-required='true']").count() or "*" in label_text)

                # 1. Select / Dropdown
                select = field.locator("select")
                if select.count():
                    current_val = select.first.input_value()
                    if not current_val:
                        options = select.first.locator("option").all_inner_texts()
                        options = [o.strip() for o in options if o.strip() and "select" not in o.lower()]
                        if ans:
                            pick = best_option(ans, options)
                            if pick:
                                select.first.select_option(label=pick)
                            elif is_required:
                                self.stuck_fields.append(f"{label_text} (select: {options})")
                        elif is_required:
                            self.stuck_fields.append(f"{label_text} (select: {options})")
                    continue

                # 2. Radio buttons
                radios = field.locator("input[type='radio']")
                if radios.count():
                    if ans:
                        radio_labels = field.locator("label").all_inner_texts()
                        pick = best_option(ans, radio_labels)
                        if pick:
                            field.locator(f"label:has-text('{pick}')").first.click()
                        elif is_required:
                            self.stuck_fields.append(f"{label_text} (radio: {radio_labels})")
                    elif is_required:
                        self.stuck_fields.append(f"{label_text} (radio)")
                    continue

                # 3. Checkbox
                checkbox = field.locator("input[type='checkbox']")
                if checkbox.count():
                    if ans == "CHECK" or is_required:
                        checkbox.first.check()
                    continue

                # 4. Text Input / Textarea
                text_input = field.locator("input[type='text'], input[type='number'], textarea")
                if text_input.count():
                    val = text_input.first.input_value()
                    if not val:
                        if ans and ans != "CHECK":
                            text_input.first.fill(str(ans))
                        elif is_required:
                            self.stuck_fields.append(f"{label_text} (text)")
            except Exception:
                continue

    def handle_eeo_demographics(self):
        p = self.page
        eeo_section = p.locator("#demographic_questions, #eeoc_fields, .demographic-question")
        if not eeo_section.count():
            return

        for sel in p.locator("#demographic_questions select, #eeoc_fields select").all():
            try:
                name = sel.get_attribute("name") or sel.get_attribute("id") or ""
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

    host = urlparse(url).netloc
    res = {
        "url": url,
        "company": host.split(".")[0],
        "outcome": "failed",
        "notes": "",
        "stuck_questions": [],
    }

    if not os.path.exists(resume_pdf):
        return {**res, "notes": f"Resume PDF not found: {resume_pdf}"}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            # Check main page and all frames for closed indicator
            all_text = ""
            try:
                all_text = page.inner_text("body").lower()
            except Exception:
                pass
            for f in page.frames:
                try:
                    all_text += " " + f.inner_text("body").lower()
                except Exception:
                    pass
            if re.search(r"no longer available|no longer open|job (has )?closed|job not found|page not found", all_text) or any("error=true" in f.url for f in page.frames):
                return {**res, "outcome": "closed", "notes": "Job posting is closed"}

            # If this is a landing page with an "Apply" button or anchor, click it to scroll or open the form
            for apply_sel in ('#apply_button', 'a[href*="#app"]', 'a.apply-btn', '[data-apply-job-id]', 'a:has-text("Apply for this Job")', 'a:has-text("Apply Now")', 'a:has-text("Apply")', 'button:has-text("Apply")'):
                loc = page.locator(apply_sel)
                if loc.count() and loc.first.is_visible():
                    try:
                        loc.first.click(timeout=3000)
                        page.wait_for_timeout(3000)
                        break
                    except Exception:
                        pass

            # Handle embedded greenhouse iframe if present (only if main page is not already the form)
            app_page = page
            has_form = page.locator("form#application_form, form[id*='app'], input#first_name, input[name='first_name'], #submit_app, button:has-text('Submit application')").count() > 0
            if not has_form:
                for ifr_sel in ("iframe#grnh_iframe", "iframe#grnhse_iframe", "iframe[id*='grnh']", "iframe[src*='greenhouse.io']", "iframe[src*='boards.greenhouse.io/embed']"):
                    if page.locator(ifr_sel).count():
                        app_page = page.frame_locator(ifr_sel)
                        break

            applicant = GreenhouseApplicant(app_page, resume_pdf, jd, dry_run)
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
                return {**res, "outcome": "ready", "notes": "Dry run: filled Greenhouse application completely without submitting"}

            # Submit button locator (supports classic and modern Greenhouse UI)
            submit_selectors = [
                "#submit_app",
                "button#submit-button",
                "[data-qa='submit-application']",
                "[data-qa='btn-submit']",
                "button[type='submit']:not([id*='search']):not([class*='search'])",
                "input[type='submit']:not([id*='search']):not([class*='search'])",
                "button:has-text('Submit application')",
                "button:has-text('Submit Application')",
                "button:has-text('Submit')",
                "button:has-text('Apply')",
            ]
            submit_btn = None
            for sel in submit_selectors:
                loc = app_page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    submit_btn = loc.first
                    break
            if not submit_btn:
                role_btn = app_page.get_by_role("button", name=re.compile(r"^submit", re.I))
                if role_btn.count():
                    submit_btn = role_btn.first

            if not submit_btn:
                return {**res, "outcome": "stuck", "notes": "Submit button not found on Greenhouse form"}

            submit_btn.scroll_into_view_if_needed()
            submit_btn.click(timeout=10000)
            page.wait_for_timeout(6000)

            # Check if Greenhouse prompts for email verification code
            code_input = app_page.locator("input[data-qa='verification-code'], input[id*='verification'], input[name*='verification'], input[placeholder*='code']")
            if code_input.count() and code_input.first.is_visible():
                print("   Greenhouse email verification code requested; fetching OTP from inbox...")
                try:
                    from fetch_verification_code import get_verification_code
                    code = get_verification_code(filter_str="greenhouse", since_ts=time.time() - 60, timeout=60)
                    if code:
                        code_input.first.fill(code)
                        for vsel in ("button:has-text('Verify')", "button:has-text('Submit')", "button[type='submit']"):
                            vbtn = app_page.locator(vsel)
                            if vbtn.count() and vbtn.first.is_visible():
                                vbtn.first.click()
                                page.wait_for_timeout(5000)
                                break
                except Exception as ex:
                    print(f"   verification code error: {ex}")

            # Check confirmation
            confirm_body = page.inner_text("body").lower()
            applicant.shot("after_submit")

            if re.search(r"thank you for (applying|submitting)|application (has been )?received|we have received your application", confirm_body):
                return {**res, "outcome": "applied", "notes": "Successfully submitted Greenhouse application"}

            # Check if there are field validation errors (only flag if non-empty error text exists)
            errors = app_page.locator(".field-error, .error-message, span[id*='error']")
            err_text = [e.inner_text().strip() for e in errors.all() if e.inner_text().strip()] if errors.count() else []
            if err_text:
                return {**res, "outcome": "stuck", "stuck_questions": err_text[:4], "notes": f"Validation errors: {', '.join(err_text[:2])}"}

            return {**res, "outcome": "applied", "notes": "Submitted Greenhouse form (page redirected)"}

        except Exception as ex:
            applicant = GreenhouseApplicant(page, resume_pdf)
            applicant.shot("error")
            return {**res, "outcome": "failed", "notes": f"Greenhouse automation error: {str(ex)[:200]}"}
        finally:
            ctx.close()
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="Automated Greenhouse job applicant.")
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

