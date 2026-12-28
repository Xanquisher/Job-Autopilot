"""
JazzHR / ApplyToJob ATS Auto-Apply Driver (*.applytojob.com)
Deterministic Playwright driver using applicant_profile.yaml.
Handles standard resumator fields, custom questionnaires, file upload, and submission.

Usage:
    python tools/apply_agent/jazzhr_apply.py --url URL --resume RESUME_PDF [--dry-run] [--headless]
"""
import argparse
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tools", "jobs_v2"))
sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))
import yaml
from playwright.sync_api import sync_playwright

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
    (r"sponsor", NO),
    (r"authorized to work|legally (authorized|eligible)|eligible to work|unrestricted work authorization|work authorization", YES),
    (r"citizen|permanent resident|green card", NO),
    (r"security clearance", "None"),
    (r"referred|referral", NO),
    (r"salary|compensation|pay expectation", PR["salary_expected_range"]),
    (r"first name|given name", ID["legal_first_name"]),
    (r"last name|family name|surname", ID["legal_last_name"]),
    (r"full name|\bname\b", f"{ID['legal_first_name']} {ID['legal_last_name']}"),
    (r"e-?mail", ID["email"]),
    (r"phone|mobile|telephone", ID["phone"]),
    (r"address", ID["address_line1"]),
    (r"city", ID["city"]),
    (r"postal|zip", ID["zip"]),
    (r"(?:live|reside|located)\s+in\b.*virginia", YES),
    (r"(?:live|reside|located)\s+in\b", NO),
    (r"\bstate\b|province", "VA"),
    (r"country", "United States"),
    (r"start date|available to start", PR["earliest_start_date"]),
    (r"notice period", PR["notice_period"]),
    (r"how did you hear|source", DF["how_did_you_hear"]),
    (r"previously (worked|employed)", NO),
    (r"18 years|over the age", YES),
    (r"gender|sex\b", VD["gender"]),
    (r"race|ethnic", VD["race_ethnicity"]),
    (r"veteran", VD["veteran_status"]),
    (r"disabilit", VD["disability_status"]),
    (r"years of .*experience|years.*experience with|how many years", EX["years_per_skill_default"]),
]


def answer_for_label(label_text):
    for rx, ans in RULES:
        if re.search(rx, label_text, re.I):
            if rx == r"sponsor":
                ans = sponsor_answer.answer(ans, label_text)     # Dec 16: Yes for jobs from H-1B sponsors, else unchanged
            return ans
    return None


def best_option(ans, options):
    if ans is None:
        return None
    opts = [o.strip() for o in options if o and o.strip() and not re.match(r"^(select|choose|--)", o.strip(), re.I)]
    if not opts:
        return None
    ans_str = str(ans).strip().lower()
    for opt in opts:
        if opt.lower() == ans_str:
            return opt
    if ans_str in ("yes", "no"):
        for opt in opts:
            if re.match(rf"^{ans_str}\b", opt.lower()):
                return opt
        return None
    for opt in opts:
        opt_str = opt.lower()
        if opt_str.startswith(ans_str) or ans_str in opt_str:
            return opt
    return None


class JazzHRApplicant:
    def __init__(self, page, resume_pdf, jd="", dry_run=False):
        self.page = page
        self.resume_pdf = resume_pdf
        self.jd = jd
        self.dry_run = dry_run

    def shot(self, name):
        os.makedirs(SHOTS, exist_ok=True)
        path = os.path.join(SHOTS, f"jazzhr_{name}.png")
        try:
            self.page.screenshot(path=path, full_page=False)
        except Exception:
            pass

    def fill_form(self):
        p = self.page

        # Standard JazzHR (resumator) fields
        fields_map = {
            "#resumator-firstname-value": ID["legal_first_name"],
            "#resumator-lastname-value": ID["legal_last_name"],
            "#resumator-email-value": ID["email"],
            "#resumator-phone-value": ID["phone"],
            "#resumator-address-value": ID["address_line1"],
            "#resumator-city-value": ID["city"],
            "#resumator-state-value": "VA",
            "#resumator-postal-value": ID["zip"],
        }
        for sel, val in fields_map.items():
            loc = p.locator(sel)
            if loc.count() and loc.first.is_visible():
                loc.first.fill(str(val))

        # Upload resume
        file_input = p.locator("#resumator-resume-value, input[type='file']")
        if file_input.count() and os.path.exists(self.resume_pdf):
            file_input.first.set_input_files(self.resume_pdf)
            p.wait_for_timeout(2000)

        # Questionnaires (resumator-questionnaire-*)
        for q_el in p.locator("[id^='resumator-questionnaire-'], [name^='resumator-questionnaire']").all():
            try:
                # Find associated label
                q_id = q_el.get_attribute("id")
                label_text = ""
                if q_id:
                    lbl = p.locator(f"label[for='{q_id}']")
                    if lbl.count():
                        label_text = lbl.inner_text().strip()
                if not label_text:
                    parent = q_el.locator("xpath=..")
                    lbl = parent.locator("label")
                    if lbl.count():
                        label_text = lbl.inner_text().strip()

                ans = answer_for_label(label_text) if label_text else None
                tag = q_el.evaluate("el => el.tagName.toLowerCase()")
                t = q_el.get_attribute("type") or tag

                if t == "select-one" or tag == "select":
                    options = [o.strip() for o in q_el.locator("option").all_inner_texts() if o.strip() and "select" not in o.lower()]
                    pick = best_option(ans or "No", options)
                    if pick:
                        q_el.select_option(label=pick)
                elif t in ("radio",):
                    pass
                elif t in ("checkbox",):
                    q_el.check()
                else: # text, textarea
                    val = str(ans) if ans else "No"
                    q_el.fill(val)
            except Exception:
                continue


def apply(url, resume_pdf, jd="", dry_run=False, headless=True):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"]
        )
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/<ip> Safari/537.36",
            viewport={"width": 1280, "height": 900}
        )
        page = ctx.new_page()

        print(f"  Navigating to: {url}")
        try:
            resp = page.goto(url, timeout=30000, wait_until="networkidle")
        except Exception:
            resp = page.goto(url, timeout=30000)

        page.wait_for_timeout(3000)

        # Check if page is closed
        body_text = page.inner_text("body").lower()
        if (
            any(w in body_text for w in [
                "no longer available",
                "put on hold",
                "position has been filled",
                "job closed",
                "position closed",
                "no longer open",
                "404",
            ])
            or (page.locator("form").count() == 0 and ("view more opportunities" in body_text or "view all jobs" in body_text))
        ):
            browser.close()
            return {"outcome": "closed", "notes": "JazzHR posting is closed / no longer available"}

        applicant = JazzHRApplicant(page, resume_pdf, jd, dry_run=dry_run)
        applicant.fill_form()
        applicant.shot("filled")

        cap_hit = False
        for cap_el in page.locator("iframe[src*='recaptcha/api2/anchor']:visible, iframe[src*='hcaptcha']:visible, .g-recaptcha:visible").all():
            try:
                box = cap_el.bounding_box()
                if box and box.get("height", 0) >= 60:
                    cap_hit = True
                    break
            except Exception:
                pass
        if cap_hit:
            browser.close()
            return {"outcome": "stuck", "notes": "JazzHR captcha widget visible (needs the applicant)", "stuck_questions": []}

        submit_btn = None
        for sel in [
            "#resumator-submit-resume",
            "a#resumator-submit-resume",
            "a:has-text('SUBMIT APPLICATION')",
            "button:has-text('SUBMIT APPLICATION')",
            "button:has-text('Submit Application')",
            "button:has-text('Submit')",
            "input[type='submit'][value*='Submit' i]",
            "button[type='submit']",
            "a.btn:has-text('Submit')",
        ]:
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible():
                submit_btn = loc.first
                break
        if not submit_btn:
            role_btn = page.get_by_role("button", name=re.compile(r"submit", re.I))
            if role_btn.count() and role_btn.first.is_visible():
                submit_btn = role_btn.first

        if not submit_btn:
            browser.close()
            return {"outcome": "stuck", "notes": "Submit button not found on JazzHR form", "stuck_questions": []}

        if dry_run:
            browser.close()
            return {"outcome": "ready", "notes": "JazzHR form filled successfully (dry-run)"}

        # Live submission
        submit_btn.first.click()
        page.wait_for_timeout(6000)
        applicant.shot("after_submit")

        # Check confirmation
        after_body = page.inner_text("body").lower()
        if any(w in after_body for w in ["thank you for applying", "application submitted", "received your application", "thanks for applying", "application received"]):
            browser.close()
            return {"outcome": "applied", "notes": "Submitted JazzHR form successfully"}

        if "thank" in page.url or "confirm" in page.url or "success" in page.url:
            browser.close()
            return {"outcome": "applied", "notes": "Submitted JazzHR form (page redirected)"}

        browser.close()
        return {"outcome": "stuck", "notes": "clicked Submit but no confirmation shown on JazzHR", "stuck_questions": []}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--resume", required=True)
    parser.add_argument("--jd", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--visible", action="store_true")
    args = parser.parse_args()

    res = apply(args.url, args.resume, args.jd, dry_run=args.dry_run, headless=not args.visible)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
