"""
Ashby ATS Auto-Apply Driver (jobs.ashbyhq.com)
Deterministic Playwright driver using applicant_profile.yaml.
Handles standard fields, custom questions (buttons/radios/inputs), EEOC, resume upload, and confirmation.

Usage:
    python tools/apply_agent/ashby_apply.py --url URL --resume RESUME_PDF [--dry-run] [--headless]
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

YES, NO = "Yes", "No"

RULES = [
    (r"sponsor", NO),
    (r"authorized to work|legally (authorized|eligible)|eligible to work|unrestricted work authorization|work authorization", YES),
    (r"citizen|permanent resident|green card", NO),
    (r"security clearance", "None"),
    (r"export control|u\.?s\.? person", NO),
    (r"first name|given name", ID["legal_first_name"]),
    (r"last name|family name|surname", ID["legal_last_name"]),
    (r"full name|\bname\b", f"{ID['legal_first_name']} {ID['legal_last_name']}"),
    (r"preferred name", ID["preferred_name"]),
    (r"e-?mail", ID["email"]),
    (r"phone|mobile|telephone", ID["phone"]),
    (r"current company|current employer|employer|previous company|most recent company", EX["current_employer"]),
    (r"current title|job title", EX["current_title"]),
    (r"linkedin", ID["linkedin"]),
    (r"github", ID["github"]),
    (r"website|portfolio|other url", ID["github"]),
    (r"proud of building|share a (link|demo)|project.*link", ID["github"]),
    (r"why work at|why do you want to work|why this company", "I am excited by the company's mission and infrastructure engineering challenges, and eager to contribute my networking and systems skills."),
    (r"work onsite|onsite at|in-person", YES),
    (r"interview recording|recording consent", "Opt out of recording"),
    (r"address line 1|street", ID["address_line1"]),
    (r" city ", ID["city"]),
    (r"location|city,\s*state", f"{ID['city']}, {ID['state']}"),
    (r"postal|zip", ID["zip"]),
    (r"\bstate\b|province", ID.get("state_full") or ID["state"]),
    (r"country", "United States"),
    (r"salary|compensation|pay expectation", PR["salary_minimum_single_number"]),
    (r"education.*start\s*date|school.*start\s*date|degree.*start\s*date", EX.get("education_start_mmyyyy", "")),
    (r"education.*end\s*date|school.*end\s*date|degree.*end\s*date|graduation\s*date", EX.get("education_end_mmyyyy", "")),
    (r"notice period", PR.get("notice_period", "")),
    (r"start date|available to start|when can you", PR["earliest_start_date"]),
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
    (r"bachelor('?s)?(\s+degree)?(\s+completed)?", YES),
    (r"master('?s)?(\s+degree)?(\s+completed)?", YES),
    (r"highest\s+(level\s+of\s+)?education|highest\s+degree", EX.get("highest_degree_level", "")),
    (r"contract.?to.?hire", YES),
    (r"years of .*experience|years.*experience with|how many years", EX["years_per_skill_default"]),
    (r"agree|consent|certify|acknowledge", "CHECK"),
]


def answer_for_label(label_text):
    for rx, ans in RULES:
        if re.search(rx, label_text, re.I):
            return ans
    return None


class AshbyApplicant:
    def __init__(self, page, resume_pdf, jd="", dry_run=False):
        self.page = page
        self.resume_pdf = resume_pdf
        self.jd = jd
        self.dry_run = dry_run
        self.stuck_fields = []

    def shot(self, name):
        os.makedirs(SHOTS, exist_ok=True)
        path = os.path.join(SHOTS, f"ashby_{name}.png")
        try:
            self.page.screenshot(path=path, full_page=False)
        except Exception:
            pass

    def fill_form(self):
        p = self.page

        # 1. Attach Resume first (Ashby autofills some fields from resume)
        resume_inputs = p.locator("input[type='file'][id*='resume'], input[type='file']")
        if resume_inputs.count() and os.path.exists(self.resume_pdf):
            resume_inputs.first.set_input_files(self.resume_pdf)
            p.wait_for_timeout(3000)

        # 2. Fill Name
        name_input = p.locator("input[name='_systemfield_name'], input[id='_systemfield_name']")
        if name_input.count() and name_input.first.is_visible():
            name_input.first.fill(f"{ID['legal_first_name']} {ID['legal_last_name']}")

        # 3. Fill Email
        email_input = p.locator("input[name='_systemfield_email'], input[id='_systemfield_email'], input[type='email']")
        if email_input.count() and email_input.first.is_visible():
            email_input.first.fill(ID["email"])

        # 3b. Autocomplete Location (e.g. Lambda, Qumulo)
        loc_input = p.locator("input.ashby-application-form-input-autocomplete, input[placeholder*='Start typing']")
        if loc_input.count() and loc_input.first.is_visible():
            if not loc_input.first.input_value():
                loc_input.first.fill(ID["city"] + ", " + ID["state"])
                p.wait_for_timeout(1500)
                popup_item = p.locator("div[class*='floatingContainer'] >> text=/" + ID["city"] + ", /i").first
                if popup_item.count():
                    popup_item.click()
                    p.wait_for_timeout(500)

        # 4. Fill question entries (fieldset / field-entry containers)
        entries = p.locator("fieldset.ashby-application-form-input-radio-group, div.ashby-application-form-field-entry").all()
        for entry in entries:
            try:
                title_el = entry.locator(".ashby-application-form-question-title, label")
                if not title_el.count():
                    continue
                txt = title_el.first.inner_text().strip()
                ans = answer_for_label(txt)
                if not ans:
                    continue

                # Buttons (Yes / No / options)
                buttons = entry.locator("button").all()
                if buttons:
                    matched_btn = False
                    for b in buttons:
                        b_text = b.inner_text().strip()
                        if b_text.lower() == str(ans).lower():
                            cls = b.get_attribute("class") or ""
                            aria = b.get_attribute("aria-pressed") or ""
                            if "_active_" not in cls and aria != "true":
                                b.scroll_into_view_if_needed()
                                b.click()
                                p.wait_for_timeout(200)
                            matched_btn = True
                            break
                    if matched_btn:
                        continue

                # Checkbox / Radio inputs inside question block
                opts = entry.locator("input[type='radio'], input[type='checkbox']").all()
                if opts:
                    matched_opt = False
                    for opt in opts:
                        opt_id = opt.get_attribute("id") or ""
                        opt_name = opt.get_attribute("name") or ""
                        opt_val = opt.get_attribute("value") or ""
                        lbl_txt = ""
                        if opt_id:
                            opt_lbl = entry.locator(f"label[for='{opt_id}']")
                            if opt_lbl.count():
                                lbl_txt = opt_lbl.inner_text().strip()
                        if not lbl_txt:
                            try:
                                lbl_txt = opt.evaluate("e => e.closest('label') ? e.closest('label').innerText : ''")
                            except Exception:
                                pass
                        candidate = f"{opt_name} {opt_val} {lbl_txt}".lower()
                        if str(ans).lower() in candidate or candidate in str(ans).lower():
                            opt.check(force=True)
                            p.wait_for_timeout(200)
                            matched_opt = True
                            break
                    if matched_opt:
                        continue

                # Sub-labels (e.g. <label>No</label> or <label>Opt out of recording</label>)
                sub_labels = entry.locator("label:not(.ashby-application-form-question-title)").all()
                if sub_labels:
                    matched_sub = False
                    for sl in sub_labels:
                        stxt = sl.inner_text().strip().lower()
                        if stxt == str(ans).lower() or str(ans).lower() in stxt:
                            sl.click()
                            p.wait_for_timeout(200)
                            matched_sub = True
                            break
                    if matched_sub:
                        continue

                # Dropdowns (select / combobox)
                sels = entry.locator("select, [role='combobox'], div[class*='select'], button[aria-haspopup='listbox']").all()
                if sels:
                    matched_sel = False
                    for sel in sels:
                        try:
                            if sel.evaluate("e => e.tagName") == "SELECT":
                                opts = [o.inner_text().strip() for o in sel.locator("option").all()]
                                choice = next((o for o in opts if str(ans).lower() in o.lower()), None)
                                if choice:
                                    sel.select_option(label=choice)
                                    p.wait_for_timeout(200)
                                    matched_sel = True
                                    break
                            else:
                                sel.click()
                                p.wait_for_timeout(500)
                                pop_opts = p.locator("[role='option']:visible, div[class*='MenuOption']:visible, div[class*='Option']:visible").all()
                                opt_texts = [o.inner_text().strip() for o in pop_opts]
                                choice = next((o for o in opt_texts if str(ans).lower() in o.lower()), None)
                                if choice and choice in opt_texts:
                                    pop_opts[opt_texts.index(choice)].click()
                                    p.wait_for_timeout(300)
                                    matched_sel = True
                                    break
                                else:
                                    p.keyboard.press("Escape")
                        except Exception:
                            pass
                    if matched_sel:
                        continue

                # Text / Tel / Textarea
                inps = entry.locator("input[type='text'], input[type='tel'], input:not([type]), textarea")
                if inps.count() and inps.first.is_visible():
                    val = inps.first.input_value()
                    if not val and ans != "CHECK":
                        inps.first.fill(str(ans))
                        p.wait_for_timeout(200)
            except Exception:
                continue

        # 4b. Fallback scan by all labels
        labels = p.locator("label").all()
        for lbl in labels:
            try:
                txt = lbl.inner_text().strip()
                if not txt:
                    continue
                ans = answer_for_label(txt)
                if not ans:
                    continue

                parent = lbl.locator("xpath=..")

                # If parent has Yes/No buttons
                buttons = parent.locator("button").all()
                if buttons:
                    for b in buttons:
                        b_text = b.inner_text().strip()
                        if b_text.lower() == str(ans).lower():
                            cls = b.get_attribute("class") or ""
                            aria = b.get_attribute("aria-pressed") or ""
                            if "_active_" not in cls and aria != "true":
                                b.scroll_into_view_if_needed()
                                b.click()
                                p.wait_for_timeout(200)
                            break
                    continue

                # If parent has radio options
                radios = parent.locator("input[type='radio'], input[type='checkbox']").all()
                if radios:
                    for r in radios:
                        r_id = r.get_attribute("id")
                        r_lbl = p.locator(f"label[for='{r_id}']")
                        if r_lbl.count():
                            r_text = r_lbl.inner_text().strip()
                            if str(ans).lower() in r_text.lower() or r_text.lower() in str(ans).lower():
                                r.check(force=True)
                                p.wait_for_timeout(200)
                                break
                    continue

                # If target input linked via 'for'
                target_id = lbl.get_attribute("for")
                if target_id:
                    inp = p.locator(f"[id='{target_id}']")
                    if inp.count() and inp.first.is_visible():
                        val = inp.first.input_value()
                        if not val and ans != "CHECK":
                            inp.first.fill(str(ans))
                            p.wait_for_timeout(200)
                        continue

                # If text input inside parent
                inps = parent.locator("input[type='text'], input[type='tel'], input:not([type]), textarea")
                if inps.count() and inps.first.is_visible():
                    val = inps.first.input_value()
                    if not val and ans != "CHECK":
                        inps.first.fill(str(ans))
                        p.wait_for_timeout(200)
            except Exception:
                continue

        # 5. Fallback for Phone, Current Company, LinkedIn
        phone_inps = p.locator("input[type='tel'], [id*='phone' i], [name*='phone' i]").all()
        for pi in phone_inps:
            if pi.is_visible() and not pi.input_value():
                pi.fill(ID["phone"])

        # 6. EEOC Demographics (Radios)
        for eeo_val, key in [
            (VD["gender"], "gender"),
            (VD["race_ethnicity"], "race"),
            (VD["veteran_status"], "veteran_status")
        ]:
            try:
                for r_lbl in p.locator(f"label:has-text('{eeo_val}')").all():
                    r_lbl.click()
                    p.wait_for_timeout(200)
            except Exception:
                pass


def apply(url, resume_pdf, jd="", dry_run=False, headless=True):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"]
        )
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 900}
        )
        page = ctx.new_page()

        # Normalize application URL cleanly handling query strings
        parsed = urlparse(url)
        path = parsed.path.rstrip("/")
        if not path.endswith("/application"):
            path += "/application"
        app_url = parsed._replace(path=path).geturl()

        print(f"  Navigating to: {app_url}")
        try:
            resp = page.goto(app_url, timeout=30000, wait_until="networkidle")
        except Exception:
            resp = page.goto(app_url, timeout=30000)

        page.wait_for_timeout(3000)

        # Check if page is closed or 404
        body_text = page.inner_text("body").lower()
        if any(w in body_text for w in ["job not found", "page not found", "not found", "no longer accepting applications", "no longer available", "no longer open", "closed"]) or "404" in page.title().lower():
            browser.close()
            return {"outcome": "closed", "notes": "Ashby posting is closed / 404"}

        applicant = AshbyApplicant(page, resume_pdf, jd, dry_run=dry_run)
        applicant.fill_form()
        applicant.shot("filled")

        submit_btn = None
        for sel in [
            "button:has-text('Submit Application')",
            "button:has-text('Submit application')",
            "button:has-text('Submit')",
            "button[type='submit']",
            "[data-qa='submit-button']",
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
            return {"outcome": "stuck", "notes": "Submit button not found on Ashby form", "stuck_questions": []}

        if dry_run:
            browser.close()
            return {"outcome": "ready", "notes": "Ashby form filled successfully (dry-run)"}

        # Live submission
        submit_btn.scroll_into_view_if_needed()
        submit_btn.click()

        # Poll up to 10 seconds for confirmation, redirect, or CAPTCHA challenge
        for _ in range(5):
            page.wait_for_timeout(2000)
            after_body = ""
            try:
                after_body = page.inner_text("body").lower()
            except Exception:
                pass

            if any(w in after_body for w in [
                "thank you", "thanks", "application submitted", "received your application",
                "application received", "successfully submitted", "we have received",
                "application has been sent", "your application was sent"
            ]):
                applicant.shot("confirmed")
                browser.close()
                return {"outcome": "applied", "notes": "Submitted Ashby form successfully"}

            if "application" not in page.url or "success" in page.url:
                applicant.shot("redirected")
                browser.close()
                return {"outcome": "applied", "notes": "Submitted Ashby form (page redirected)"}

            # Check if intercepted by interactive reCAPTCHA puzzle
            rc = page.locator("iframe[src*='recaptcha/api2/bframe'], iframe[title*='recaptcha challenge'], iframe[src*='recaptcha'][title*='challenge']")
            if rc.count() and rc.first.is_visible():
                applicant.shot("recaptcha_blocked")
                browser.close()
                return {"outcome": "stuck", "notes": "Blocked by visual reCAPTCHA challenge; handed to Claude in Chrome", "stuck_questions": ["reCAPTCHA"]}

            # Check if form shows error banners / missing fields
            err_box = page.locator("div:has-text('needs corrections'), div:has-text('Missing entry'), div[class*='errorContainer']")
            if err_box.count() and err_box.first.is_visible():
                missing = page.locator("li:has-text('Missing entry'), p:has-text('Missing entry'), [class*='errorMessage']")
                if missing.count():
                    err_text = "; ".join([m.inner_text().strip().replace('\n', ' ') for m in missing.all()[:4]])
                else:
                    err_text = err_box.first.inner_text().strip().replace('\n', '; ')
                applicant.shot("validation_error")
                browser.close()
                return {"outcome": "stuck", "notes": f"Ashby validation: {err_text[:120]}", "stuck_questions": [err_text[:100]]}

        applicant.shot("after_submit")
        browser.close()
        return {"outcome": "stuck", "notes": "Submitted but did not detect confirmation screen", "stuck_questions": []}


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
