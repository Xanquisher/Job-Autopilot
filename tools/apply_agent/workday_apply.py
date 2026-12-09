"""
Apply to a Workday job without Claude: Playwright drives the form, answers come from applicant_profile.yaml,
and only questions the profile can't answer go to the free open-weight models in tools/jobs_v2/llm.py.

    python tools/apply_agent/workday_apply.py --url JOB_URL --resume PDF --dry-run   # fills, stops before Submit
    python tools/apply_agent/workday_apply.py --url JOB_URL --resume PDF             # submits

Returns a dict shaped like a results.jsonl line: outcome applied | ready | closed | stuck | failed.
Uses the signup_profile browser (same one make_accounts.py creates accounts in) and APPLY_ACCOUNT_PASSWORD.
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
from make_accounts import HOME, SHOTS, real_click, env  # noqa: E402

PROFILE = yaml.safe_load(open(os.path.join(ROOT, "tools", "jobs_v2", "applicant_profile.yaml"), encoding="utf-8"))
ID, WA, EX, PR, VD, DF = (PROFILE[k] for k in ("identity", "work_authorization", "experience_and_education",
                                                  "preferences", "voluntary_disclosures", "defaults"))
YES, NO = "Yes", "No"

# (question regex, answer). First match wins. Answers are matched to dropdown/radio option text by words.
SCHOOL_NAME = os.environ.get("APPLICANT_SCHOOL", "Other")   # school to pick in Workday education dropdowns
SCHOOL_KEY = re.escape((SCHOOL_NAME.split() or ["other"])[-1].lower())

RULES = [
    (r"opt out of this (ai )?feature|ai feature that helps compare|opt out.{0,40}artificial intelligence", "Yes"),   # applicant decision, Nov 13: opt out of employer AI screening
    (r"sms|whatsapp|text(s|\b| message)|opt in for text", DF["sms_opt_in"]),
    (r"currently work here|i currently work", "CHECK"),
    (r"^location", PROFILE["identity"]["city"] + ", " + PROFILE["identity"]["state"]),
    (r"^(job )?title\b", EX["current_title"]),            # official HR title, not the resume wording
    (r"^(company|employer)\s+(website|url)", ""),
    (r"^(company|employer)(\s+name)?$", EX["current_employer"]),
    (r"\bfirst(\s*name)?\b|\bgiven(\s*name)?\b", ID["legal_first_name"]),
    (r"middle name", ID["legal_middle_name"]),
    (r"\blast(\s*name)?\b|\bfamily(\s*name)?\b|\bsurname\b", ID["legal_last_name"]),
    (r"preferred name", ID["preferred_name"]),
    (r"e-?mail|useremail|username", ID["email"]),
    (r"phone extension", ""),
    (r"phone\b|mobile|telephone", ID["phone"].replace("-", "")),
    (r"phone device|device type", "Mobile"),
    (r"country phone code|phone code", "United States of America (+1)"),
    (r"address line 1|street|^address\b", ID["address_line1"]),
    (r"address line 2", ""),
(r"\bcity\b", ID["city"]),
    (r"preferred contact method", "Email"),
    (r"more specific information|specific information", "Applied to Jacobs via LinkedIn"),
    (r"additional details|please specify|details", "Online Job Board"),
    (r"relevant skills|^skills?\b", "Networking"),
    (r"^(prefix|suffix|fax|pager)$", ""),
    (r"postal|zip", ID["zip"]),
    (r"^state|county|region|province", PROFILE["identity"].get("state_full") or PROFILE["identity"]["state"]),
    (r"^country|country/territory|place of residence", "United States of America"),
    (r"linkedin", ID["linkedin"].replace("https://linkedin.com", "https://www.linkedin.com")),   # some tenants reject the bare domain
    (r"^(candidate\s+)?(github|website|portfolio)$", ID["github"]),
    (r"how did you hear|source|referral source", DF["how_did_you_hear"]),
    (r"sponsor", NO),
    (r"itar\b|export control|export regulation", NO),
    (r"authorized to work|legally (authorized|eligible)|eligible to work|work authorization|right to work", YES),
    (r"applied (for a job |for a position |to us )?(with us|before|previously)|applied here before", NO),
    (r"(ever\s+(been\s+)?|previously\s+)(worked|employed)|former employee|worked for .* before|(currently|presently)\s+(an?\s+)?(employee|employed)|previous.*employee", NO),
    (r"adjunct", NO),
    (r"residence in.*(new jersey|nj)|resident of (new jersey|nj)", NO),
    (r"(associate('?s)?|bachelor('?s)?|master('?s)?)(\s+degree)?(\s+completed)?|associate degree or equivalent", YES),
    (r"do you have.*years.*experience", YES),
    (r"convicted|felony|criminal (history|record|offen[sc]e)|misdemeanor", NO),                       # applicant decision, Nov 1
    (r"conflict of interest|outside (role|employment|activit|business)|other (employment|business interests)", NO),
    (r"non-?compet|restrictive covenant|non-?solicit|subject to .{0,30}agreement with .{0,30}employer", NO),   # applicant decision, Nov 9
    (r"terminated|asked to resign|resign.{0,20}in lieu|in lieu of termination|discharged|forced to resign", NO),   # applicant decision, Nov 9
    (r"firearm|possess.{0,20}(gun|weapon)|own.{0,10}(gun|weapon)", NO),                               # applicant decision, Nov 9
    (r"worked (for|with|at) .{0,20}(msp|managed service provider)|(msp|managed service provider).{0,30}experience", NO),   # applicant decision, Nov 9
    (r"social security|\bssn\b", "ENV:APPLICANT_SSN"),                                                  # .env only
    (r"date of birth|birth ?date|\bdob\b", "ENV:APPLICANT_DOB"),                                         # .env only
    (r"signature|sign here|type your (full )?name to sign", "ENV:APPLICANT_SIGNATURE"),                # .env only
    (r"(worked|employed|served|employment).{0,40}(government|federal|public sector)|(government|federal|public sector).{0,40}(employee|employment|worker)|federal employee", NO),
    (r"sexual orientation", VD.get("sexual_orientation", "Prefer not to say")),
    (r"religio", VD.get("religion", "Prefer not to say")),
    (r"licen[sc]e.{0,20}(number|no|#)|(number|no|#).{0,12}licen[sc]e", "ENV:DRIVER_LICENSE_NUMBER"),
    (r"licen[sc]e.{0,20}(expir|exp)", "ENV:DRIVER_LICENSE_EXPIRY"),
    (r"licen[sc]e.{0,20}class", "ENV:DRIVER_LICENSE_CLASS"),
    (r"relative|related to|family member", NO),
    (r"18 years|over the age|legal age", YES),
    (r"background (check|investigation)|drug (screen|test)", YES),
    (r"non-?compete|restrictive covenant", NO),
    (r"security clearance|clearance", "No"),
    (r"u\.?s\.? citizen|citizenship|permanent resident|green card|u\.?s\.? person", NO),
    (r"relocat", YES),
    (r"travel", YES),
    (r"nights?|weekend|shifts?", YES),
    (r"on-?call", YES),
    (r"lift", YES),
    (r"driver", YES),
    (r"in-?person|on-?site|office\s+location", YES),
    (r"salary|compensation|pay expectation|desired (annual )?(pay|rate)|annual pay", PR["salary_minimum_single_number"]),
    (r"^from", "04/2026"),
    (r"field of study|major|area of study", "Computer Science"),
    (r"education.*start\s*date|school.*start\s*date|degree.*start\s*date", PROFILE["experience_and_education"].get("education_start_mmyyyy", "")),
    (r"education.*end\s*date|school.*end\s*date|degree.*end\s*date|graduation\s*date", PROFILE["experience_and_education"].get("education_end_mmyyyy", "")),
    (r"employment.*start\s*date|job.*start\s*date|work.*start\s*date|experience.*start\s*date|company.*start\s*date", PROFILE["experience_and_education"]["current_start_date"]),
    (r"employment.*end\s*date|job.*end\s*date|work.*end\s*date|experience.*end\s*date", "Present"),
    (r"date\s+available|available\s+start\s+date|available\s+to\s+start\s+date", PROFILE["preferences"]["earliest_start_date"]),
    (r"start date|available to start|notice period|when can you", PR["earliest_start_date"]),
    (r"may we contact|contact your (current )?employer", YES),
    (r"\bgender\b|\bsex\b", VD["gender"]),
    (r"hispanic|latino", VD["hispanic_latino"]),
    (r"race|ethnic", VD["race_ethnicity"]),
    (r"veteran", VD["veteran_status"]),
    (r"disabilit", VD["disability_status"]),
    (r"bachelor('?s)?(\s+degree)?(\s+completed)?", YES),
    (r"master('?s)?(\s+degree)?(\s+completed)?", YES),
    (r"highest\s+(level\s+of\s+)?education|highest\s+degree", EX.get("highest_degree_level", "")),
    (r"contract (position|role|opportunity|basis)|contract.?to.?hire", YES),
    (r"willing to provide references?|provide references?|^references?\b", YES),
    (r"work settings?(\s+open\s+to)?", "Hybrid, On-site, Remote"),
    (r"distance prompt|miles from job|continue with this job", "Continue with this job"),
    (r"full-?time (w-?2|employment|employee)|willing to work as a full-time", YES),
    (r"own business|have.*llc|operate.*business", NO),
    (r"experience\s+(do\s+you\s+have\s+)?in\s+a.*position|years\s+of\s+.*experience|years.*experience\s+with|how\s+many\s+years", EX["years_per_skill_default"]),
    (r"i (have )?(read|agree|acknowledge|certify|understand)|terms(\s+and\s+conditions)?|privacy(\s+policy)?|consent", "CHECK"),
]


def words(s):
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def best_option(answer, options):
    """Pick the option whose words overlap the answer most; Yes/No answers need an exact first word."""
    a = answer.strip().lower()
    for o in options:                                    # exact
        if o.strip().lower() == a:
            return o
    if a in ("yes", "no"):
        for o in options:
            if o.strip().lower().startswith(a):
                return o
        return None
    aw = words(answer)
    scored = sorted(((len(aw & words(o)), -len(o), o) for o in options if o.strip()), reverse=True)
    return scored[0][2] if scored and scored[0][0] else None


_LLM_CACHE = {}


def llm_answer(question, options, jd, resume_md):
    """Free-model answer for a question the rules don't cover. Returns (answer, confident)."""
    import llm
    nl = chr(10)
    key = (question, tuple(options))
    if key in _LLM_CACHE:
        return _LLM_CACHE[key]
    system = ("You fill out a job application for the applicant below. Always give a best-effort answer: never leave it "
              "blank and never say you cannot answer. Use the profile, facts and resume; do not invent employers, degrees, "
              "certifications, or years of experience. If the question asks about a requirement the resume does not show, "
              "answer honestly and briefly with the closest real experience (a yes/no field gets No, or the closest "
              "option). Numeric years default to the profile's years_per_skill_default. If options are given, 'answer' "
              "must be one option copied exactly. In free text, name ONLY tools, techniques, tasks, courses or numbers that appear word for word in FACTS or RESUME; if the detail is not there, stay general (for example 'I install and validate fiber and optics as part of rack builds') rather than adding specifics. Free text: first person, 2 to 4 sentences, plain words, no em dashes. "
              'Reply with JSON only: {"answer": "...", "confident": true}')
    facts_path = os.path.join(ROOT, "tools", "jobs_v2", "applicant_facts.md")
    facts = open(facts_path, encoding="utf-8").read() if os.path.exists(facts_path) else ""
    user = nl.join([
        "PROFILE:", json.dumps(PROFILE, indent=0)[:3500], "", "FACTS:", facts[:3000], "",
        "RESUME:", resume_md[:3000], "", "JOB DESCRIPTION:", jd[:1800], "",
        f"QUESTION: {question}", f"OPTIONS: {options or 'free text'}"])
    data, _ = llm.ask_json(env(), system, user, max_tokens=500)
    ans = str((data or {}).get("answer", "")).strip()
    res = (ans, bool(ans))
    _LLM_CACHE[key] = res
    return res


def _private(name):
    """Private answers (driver's license etc.) live in .env, never in the profile or the rule table."""
    try:
        import job_alert_digest as A
        return os.environ.get(name) or A.load_env().get(name) or ""
    except Exception:
        return os.environ.get(name) or ""


_CUR_PAGE = [None]
BOARD_HOSTS = ("indeed", "glassdoor", "linkedin", "ziprecruiter", "trabajo", "recruitics", "jooble", "adzuna", "monster",
               "careerbuilder", "simplyhired", "talent.com", "snagajob", "dice.com", "handshake", "appcast", "joveo",
               "jobrapido", "neuvoo", "lensa", "learn4good", "google.com", "bing.com", "facebook", "careerjet", "jobcase")


def employer_portal():
    """SSN only goes into the employer's own application site (or its ATS), never a job board or aggregator page
    (applicant decision, Nov 9). Unknown page = no."""
    try:
        from urllib.parse import urlparse
        host = (urlparse(_CUR_PAGE[0].url).hostname or "").lower()
    except Exception:
        return False
    return bool(host) and not any(b in host for b in BOARD_HOSTS)


_SKIP_URL = [False]    # set once a tenant rejected our profile URL (Nov 15: TKO validates the LinkedIn box as a Facebook URL)


def rule_answer(question, options=None):
    """First rule whose regex matches AND whose answer fits the offered options (a long Yes/No question that
    merely mentions 'email address' must not get the e-mail rule). Checks learned_answers first."""
    q = question.lower()
    if _SKIP_URL[0] and re.search(r"linkedin|facebook|twitter|website|\burl\b", q):
        return None                                    # optional social/website box this tenant rejects: leave it empty
    for item in PROFILE.get("learned_answers") or []:
        l_q = (item.get("question") or "").strip().lower()
        if l_q and (l_q in q or q in l_q):
            ans = item.get("answer")
            if options and ans != "CHECK" and best_option(ans, options) is None:
                continue
            return ans
    for rx, ans in RULES:
        if re.search(rx, q):
            if isinstance(ans, str) and ans.startswith("ENV:"):
                if ans == "ENV:APPLICANT_SSN" and not employer_portal():
                    continue
                ans = _private(ans[4:])
                if not ans:
                    continue
            if options and ans != "CHECK" and best_option(ans, options) is None:
                continue
            return ans
    return None


class Stuck(Exception):
    pass


class Applicant:
    def __init__(self, page, resume, jd, dry, resume_md, deadline=None):
        self.page, self.resume, self.jd, self.dry, self.md = page, resume, jd, dry, resume_md
        _CUR_PAGE[0] = page
        _SKIP_URL[0] = False
        self.deadline = deadline
        self.uploaded = False
        self.unanswered = []
        self.tag = ""

    def shot(self, name):
        os.makedirs(SHOTS, exist_ok=True)
        try:
            self.page.screenshot(path=os.path.join(SHOTS, f"wd_{self.tag}_{name}.png"), full_page=True)
        except Exception:
            pass

    # ---- field helpers -------------------------------------------------------------------------------
    def answer_for(self, question, options=None):
        required = "*" in question or bool(re.search(r"\*|required", question, re.I)) or " (select all that apply" in question
        q = re.sub(r"\s*(\*|\(required\)|required)\s*$", "", question, flags=re.I).strip()
        ans = rule_answer(q, options)
        if ans == "CHECK" and options:                    # consent asked as a dropdown/radio: pick the agreeing option
            agree = [o for o in options if re.search(r"yes|agree|acknowledge|accept|confirm|understand|consent", o.lower())]
            return agree[0] if agree else next((o for o in options if o.strip() and o.lower() != "select one"), None)
        if ans is None and not required:
            return None                                   # optional and not in the profile: leave it blank
        if ans is None:
            ans, ok = llm_answer(q, options or [], self.jd, self.md)
            if not ok or not ans:
                self.unanswered.append(q)
                return None
        return ans

    def options(self):
        """Active listbox options in an open popup, excluding already-selected chips on the page."""
        for sel in (
            '[data-automation-id="popupContainer"]:visible [role="option"]:not([data-automation-id="selectedItem"]):visible',
            '[data-automation-id="popupContainer"]:visible [data-automation-id="promptOption"]:visible',
            '[data-automation-id="menuContainer"]:visible [role="option"]:not([data-automation-id="selectedItem"]):visible',
            '[data-automation-id="activeListContainer"]:visible [role="option"]:not([data-automation-id="selectedItem"]):visible',
            '[data-automation-id="activeListContainer"]:visible [data-automation-id="promptOption"]:visible',
            'ul[role="listbox"]:not([data-automation-id="selectedItemList"]):visible [role="option"]:visible',
            'div[data-automation-widget="wd-popup"]:visible [role="option"]:visible',
            'div[data-automation-widget="wd-popup"]:visible [data-automation-id="promptOption"]:visible',
        ):
            loc = self.page.locator(sel)
            if loc.count():
                if os.environ.get("WD_TRACE"):
                    print(f"      [options() matched sel='{sel}' with {loc.count()} items: {[t.strip() for t in loc.all_inner_texts()][:5]}]", file=sys.stderr)
                return loc
        return self.page.locator('ul[role="listbox"]:not([data-automation-id="selectedItemList"]):visible [role="option"]:visible')

    def pick_from_list(self, trigger, question):
        """Open a Workday dropdown or search-prompt and choose the option matching our answer.
        Handles nested menus (e.g. 'Job Board' -> 'LinkedIn') by repeating up to 3 levels."""
        self.page.keyboard.press("Escape")                # a list left open by the previous field would swallow this click
        self.page.wait_for_timeout(350)
        real_click(self.page, trigger)
        for _ in range(10):                               # the menu can take a moment to render
            self.page.wait_for_timeout(400)
            if self.options().count():
                break
        hear = re.search(r"how did you hear|source", question.lower())
        ans = None
        for level in range(3):
            opts = self.options()
            texts = [t.strip() for t in opts.all_inner_texts()]
            if os.environ.get("WD_TRACE"):
                print("   options:", texts[:12], file=sys.stderr)
            if not texts:
                return
            if ans is None:
                ans = self.answer_for(question, texts)
                if ans is None:
                    self.page.keyboard.press("Escape")
                    return
            choice = best_option(ans, texts)
            if choice is None and hear:
                choice = next((t for t in texts if "linkedin" in t.lower()), None) or                          next((t for t in texts if re.search(r"job board|online|website|internet|other", t.lower())), texts[0])
            if choice is None and re.search(r"school|university", question.lower()):
                choice = next((t for t in texts if re.search(SCHOOL_KEY, t.lower())), None) or \
                         next((t for t in texts if re.fullmatch(r"other\W*", t.lower())), None)   # Workday: 'type OTHER if your school is not listed'
                if choice is None:
                    sbox = self.page.locator('[data-automation-id="searchBox"]:visible, [data-automation-id="popupContainer"]:visible input:visible, div[data-automation-widget="wd-popup"]:visible input:visible')
                    if sbox.count():
                        for term in (SCHOOL_NAME, "Other"):
                            try:
                                sbox.first.fill(term)
                                self.page.keyboard.press("Enter")
                                self.page.wait_for_timeout(1200)
                                opts = self.options()
                                texts = [t.strip() for t in opts.all_inner_texts()]
                                choice = next((t for t in texts if term.lower() in t.lower()), None)
                                if choice:
                                    break
                            except Exception:
                                pass
            if choice is None and level == 0:
                self.unanswered.append(f"{question} (no option matches '{ans}')")
                self.page.keyboard.press("Escape")
                return
            if choice is None:
                return
            real_click(self.page, opts.nth(texts.index(choice)))
            self.page.wait_for_timeout(900)
            after = [t.strip() for t in self.options().all_inner_texts()]
            if not after or after == texts:
                return

    def fill_fields(self):
        """Walk every visible form field on the current step and answer it."""
        p = self.page
        fields = p.locator('[data-automation-id^="formField-"]')
        for i in range(fields.count()):
            if self.deadline and time.time() > self.deadline:
                raise Stuck("took longer than 6 minutes")
            f = fields.nth(i)
            try:
                if not f.is_visible():
                    continue
                label = (f.locator("label").first.inner_text() if f.locator("label").count() else
                         f.locator("legend").first.inner_text() if f.locator("legend").count() else
                         (f.inner_text().split("\n")[0] if f.locator('input[type="file"]').count() else "")).strip()
                if not label:
                    continue
                if os.environ.get("WD_TRACE"):
                    print("   field:", label[:70].replace(chr(10), " "), file=sys.stderr)
                self.fill_one(f, label)
            except Stuck:
                raise
            except Exception as e:
                if os.environ.get("WD_TRACE"):
                    print("   error:", str(e)[:200], file=sys.stderr)
                self.unanswered.append(f"{label[:80]} (error {str(e)[:60]})")

    def fill_one(self, f, label):
        if os.environ.get("WD_TRACE"):
            print(f"   --> field_id={f.get_attribute('data-automation-id')} label={label}", file=sys.stderr)
        p = self.page
        year_in = f.locator('[data-automation-id="dateSectionYear-display"], [data-automation-id="dateSectionYear-input"]')
        if year_in.count():
            month_in = f.locator('[data-automation-id="dateSectionMonth-display"], [data-automation-id="dateSectionMonth-input"]')
            year_box = f.locator('[data-automation-id="dateSectionYear-display"], [data-automation-id="dateSectionYear-input"]')
            day_in = f.locator('[data-automation-id="dateSectionDay-display"], [data-automation-id="dateSectionDay-input"]')
            y_inp = f.locator('[data-automation-id="dateSectionYear-input"]')
            if y_inp.count() and y_inp.first.input_value() and not (day_in.count() and not f.locator('[data-automation-id="dateSectionDay-input"]').first.input_value()):
                return
            if day_in.count():                            # full date (e.g. self-identification form): today
                today = time.strftime("%m %d %Y").split()
                for box, val in zip((month_in.first, day_in.first, year_box.first), today):
                    real_click(p, box)
                    p.keyboard.press("Control+A")
                    p.keyboard.type(val, delay=80)
                return
            start = bool(re.search(r"from|start", label.lower()))
            if month_in.count():                          # employment dates: current job started 04/2026
                real_click(p, month_in.first)
                p.keyboard.type("04", delay=80)
                real_click(p, year_box.first)
                p.keyboard.type("2026", delay=80)
            else:                                         # education dates (EDU_START_YEAR / EDU_END_YEAR)
                real_click(p, year_box.first)
                p.keyboard.type(os.environ.get("EDU_START_YEAR", "2020") if start else os.environ.get("EDU_END_YEAR", "2024"), delay=80)
            return
        sel_btn = f.locator('button[aria-haspopup="listbox"]')
        radios = f.locator('input[type="radio"]')
        boxes = f.locator('input[type="checkbox"]')
        text = f.locator('input:not([type="radio"]):not([type="checkbox"]):not([type="file"]):not([type="hidden"]), textarea')
        f_inp = f.locator('input[type="file"]')
        if f_inp.count() and not sel_btn.count() and not radios.count() and not text.count():
            if f.locator('[data-automation-id="file-upload-successful"], [data-automation-id="deleteFileButton"]').count():
                return
            low_l = label.lower()
            up_path = ""
            if "resume" in low_l or re.search(r"\bcv\b", low_l):
                up_path = self.resume
            elif "cover letter" in low_l:
                up_path = os.environ.get("WD_COVER_LETTER", "")
            elif "reference" in low_l:
                up_path = os.environ.get("WD_REFERENCES", "")
            if up_path and os.path.exists(up_path):
                f_inp.first.set_input_files(up_path)
                p.wait_for_timeout(3500)
                return
            if "*" in label:
                self.unanswered.append(f"{label[:80]} (file required)")
            return
        if sel_btn.count():
            current = sel_btn.first.inner_text().strip().lower()
            if current and current not in ("select one", "select", ""):
                return
            self.pick_from_list(sel_btn.first, label)
        elif radios.count():
            if f.locator("input[type=radio]:checked").count():
                return
            pairs = []
            for i in range(radios.count()):
                rid = radios.nth(i).get_attribute("id") or ""
                lab = f.locator(f'label[for="{rid}"]') if rid else None
                pairs.append(((lab.first.inner_text() if lab is not None and lab.count() else "").strip(), radios.nth(i), lab))
            opts = [t for t, _, _ in pairs]
            ans = self.answer_for(label, opts)
            if ans is None:
                return
            choice = best_option(ans, opts)
            if choice:
                _, radio, lab = pairs[opts.index(choice)]
                real_click(p, lab.first if lab is not None and lab.count() else radio)
        elif f.locator('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"]').count():
            sel_items = f.locator('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"] li')
            if sel_items.count():
                # Workday's resume parse sometimes fills a wrong field of study (Actuarial Science, Nov 8): clear it
                if re.search(r"field of study|major", label.lower()) and not re.search(
                        r"comput|network|telecom|engineer|information|technolog", sel_items.first.inner_text().lower()):
                    try:
                        f.locator('[data-automation-id="DELETE_charm"]').first.click()
                        p.wait_for_timeout(500)
                    except Exception:
                        return
                else:
                    return
            if re.search(r"field of study|major|school or university|^school|university", label.lower()):
                box = f.locator('input[data-automation-id="searchBox"], input[type="text"], input')
                if box.count():
                    try:
                        real_click(p, box.first)
                        is_school = bool(re.search(r"school|university", label.lower()))
                        for term in ([SCHOOL_NAME, "Other"] if is_school else ["Computer Science"]):
                            box.first.fill(term)
                            p.wait_for_timeout(400)
                            p.keyboard.press("Enter")
                            p.wait_for_timeout(900)
                            if is_school:                 # pick the matching option; the page says to type OTHER when the school is not listed
                                opts = self.options()
                                hit = next((opts.nth(i) for i in range(opts.count())
                                            if term.lower() in opts.nth(i).inner_text().lower()), None)
                                if hit is not None:
                                    real_click(p, hit)
                                    p.wait_for_timeout(500)
                            if f.locator('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"] li').count():
                                break
                    except Exception:
                        pass
            elif re.search(r"skill", label.lower()):
                box = f.locator('input[data-automation-id="searchBox"], input[type="text"], input')
                if box.count():
                    for sk in ["Networking", "Linux", "Troubleshooting", "TCP/IP", "Cisco"]:
                        try:
                            real_click(p, box.first)
                            box.first.fill("")
                            p.keyboard.type(sk, delay=40)
                            p.wait_for_timeout(600)
                            p.keyboard.press("Enter")
                            p.wait_for_timeout(700)
                            opts = self.options()
                            if opts.count():
                                real_click(p, opts.first)
                                p.wait_for_timeout(500)
                        except Exception:
                            pass
                    if f.locator('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"] li').count():
                        return
            self.pick_from_list(f.locator('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"]').first, label)
        elif boxes.count() > 1:                               # "select all that apply" group
            if f.locator("input[type=checkbox]:checked").count():
                return
            labs = []
            for i in range(boxes.count()):
                bid = boxes.nth(i).get_attribute("id") or ""
                lab = f.locator(f'label[for="{bid}"]') if bid else None
                labs.append(((lab.first.inner_text() if lab is not None and lab.count() else "").strip(), boxes.nth(i), lab))
            texts = [t for t, _, _ in labs]
            ans = self.answer_for(label + " (select all that apply; reply with the exact options separated by ' || ')", texts)
            picked = [t for t in texts if ans and t and t.lower() in ans.lower()]
            if not picked:
                none = [t for t in texts if re.search(r"none|not applicable|n/a|no$", t.lower())]
                picked = none[:1] or texts[:1]
            for t in picked:
                _, box, lab = labs[texts.index(t)]
                real_click(p, lab.first if lab is not None and lab.count() else box)
        elif boxes.count():
            if re.search(r"currently work here", label.lower()):
                if getattr(self, "_current_done", None) == self.step_name():
                    return
                self._current_done = self.step_name()
            ans = self.answer_for(label, ["Yes", "No"])
            if ans in ("CHECK", "Yes") and not boxes.first.is_checked():
                real_click(p, boxes.first)
        elif text.count():
            val = text.first.input_value().strip()
            if val and val not in ("MM/YYYY", "MM/DD/YYYY", "YYYY"):
                return
            if re.search(r"from|start.*date", label.lower()) or "YYYY" in (text.first.get_attribute("placeholder") or ""):
                real_click(p, text.first)
                p.wait_for_timeout(150)
                p.keyboard.press("Control+A")
                p.keyboard.type("042026", delay=80)
                return
            ans = self.answer_for(label)
            if ans:
                text.first.fill("" if ans == "CHECK" else ans)

    # ---- steps ----------------------------------------------------------------------------------------
    def upload_resume(self):
        if self.uploaded:
            return
        inp = self.page.locator('input[type="file"]')
        if inp.count():
            inp.first.set_input_files(self.resume)
            self.uploaded = True
            self.page.wait_for_timeout(4000)

    def step_name(self):
        loc = self.page.locator('[data-automation-id="progressBarActiveStep"]')
        return loc.first.inner_text().replace("\n", " ").strip() if loc.count() else ""

    def errors(self):
        loc = self.page.locator('[data-automation-id="errorMessage"], [role="alert"], [data-automation-id="errorBanner"], [data-automation-id="formFieldError"], .error-message')
        return [t.strip() for t in loc.all_inner_texts() if t.strip()]

    def drop_rejected_urls(self):
        """A tenant flagged a URL box invalid (TKO: LinkedIn box says 'Invalid Facebook URL'). Those boxes are optional:
        empty them and stop filling social/website URLs for the rest of this application."""
        n = 0
        for el in self.page.locator('input[aria-invalid="true"]').all():
            try:
                if re.match(r"(https?://|www\.)", (el.input_value() or "").strip(), re.I):
                    el.fill("")
                    n += 1
            except Exception:
                pass
        if n:
            _SKIP_URL[0] = True
        return n

    def next(self):
        btn = self.page.locator('[data-automation-id="pageFooterNextButton"]')
        if not btn.count():
            btn = self.page.get_by_role("button", name=re.compile("^(save and continue|next|continue|submit)$", re.I))
        real_click(self.page, btn.first)
        self.page.wait_for_timeout(4000)

    def run_steps(self):
        p = self.page
        seen = {}
        reloads = 0
        for _ in range(14):
            if self.deadline and time.time() > self.deadline:
                raise Stuck("took longer than 6 minutes")
            if "something went wrong" in p.inner_text("body").lower():      # transient Workday error: reload
                reloads += 1
                if reloads > 3:
                    raise Stuck("Workday keeps showing 'Something went wrong'")
                p.reload(wait_until="domcontentloaded")
                p.wait_for_timeout(8000)
                continue
            step = self.step_name() or "(unknown)"
            seen[step] = seen.get(step, 0) + 1
            if seen[step] >= 2 and self.drop_rejected_urls():
                print(f"  cleared a URL box the tenant rejected on step '{step}'", flush=True)
            if seen[step] > 3:
                raise Stuck(f"step '{step}' will not advance: {'; '.join(self.errors())[:200] or 'no error shown'}"
                            f"{' | unanswered: ' + '; '.join(self.unanswered[:4]) if self.unanswered else ''}")
            low = step.lower()
            self.shot(re.sub(r"\W+", "_", low)[:30] or "step")
            if os.environ.get("WD_DUMP"):
                open(os.path.join(SHOTS, "wd_dump.html"), "w", encoding="utf-8").write(p.content())
            if "create account" in low or "sign in" in low:
                for _w in range(10):                      # the label lags behind the page right after signing in
                    p.wait_for_timeout(3000)
                    if p.locator('[data-automation-id="formField-legalNameSection_firstName"], [data-automation-id="legalNameSection_firstName"]').count() or not re.search(r"create account|sign in", self.step_name().lower()):
                        break
                else:
                    self.shot("signin_stuck")
                    raise Stuck("still on the sign-in step after signing in: " + (p.inner_text("body")[-300:].replace(chr(10), " | ")))
                continue
            if "review" in low:
                if self.unanswered:
                    raise Stuck("could not answer: " + "; ".join(self.unanswered[:5]))
                return "review"
            if "experience" in low:
                self.upload_resume()
            self.fill_fields()
            self.next()
        raise Stuck("too many steps")


def on_form(page):
    """True once we are past the auth page (a real application step is showing)."""
    return not page.locator('[data-automation-id="password"], [data-automation-id="SignInWithEmailButton"], '
                            '[data-automation-id="createAccountLink"]').count()


def _load_host_pw(host, default_pw):
    """Read saved host password safely (supports both dict and string values)."""
    for acc_path in (os.path.join(HOME, "accounts.json"), os.path.join(HOME, "queue", "accounts.json")):
        if os.path.exists(acc_path):
            try:
                accs = json.load(open(acc_path, encoding="utf-8"))
                entry = accs.get(host)
                if isinstance(entry, dict) and entry.get("password"):
                    return entry["password"]
            except Exception:
                pass
    return default_pw


def _save_host_acct(host, user, pw_to_use):
    acc_path = os.path.join(HOME, "accounts.json")
    try:
        accs = json.load(open(acc_path, encoding="utf-8")) if os.path.exists(acc_path) else {}
        accs[host] = {"email": user, "password": pw_to_use}
        json.dump(accs, open(acc_path, "w", encoding="utf-8"), indent=2)
    except Exception:
        pass


def _handle_code_prompt(page, host, sent_ts):
    """If Workday asks for an on-screen email verification code, fetch via IMAP, fill, and submit."""
    code_sel = ('input[data-automation-id*="code" i]:visible, input[name*="code" i]:visible, '
                'input[id*="code" i]:visible, input[placeholder*="code" i]:visible')
    code_input = page.locator(code_sel)
    body = page.inner_text("body").lower()
    if not code_input.count() and not re.search(r"verification code|enter the code|security code", body):
        return False
    if not code_input.count():
        code_input = page.locator('input[type="text"]:visible, input[type="tel"]:visible, input[type="number"]:visible')
    if not code_input.count():
        return False
    try:
        from fetch_verification_code import get_verification_code
        code = get_verification_code(filter_str=host.split(".")[0], since_ts=sent_ts, timeout=120)
    except Exception:
        code = None
    if not code:
        return False
    code_input.first.fill(code)
    page.wait_for_timeout(400)
    for submit_btn in ('button:has-text("Verify")', 'button:has-text("Submit")', 'button:has-text("Continue")',
                       '[data-automation-id*="verify" i]', '[data-automation-id*="submit" i]'):
        if page.locator(submit_btn).count() and page.locator(submit_btn).first.is_visible():
            real_click(page, page.locator(submit_btn).first)
            page.wait_for_timeout(4500)
            return True
    return False


def create_account(page, user, pw, e, host):
    """Auth page -> Create Account -> verify by email (code or link) if the tenant asks -> signed in. Returns a note or None."""
    from make_accounts import verification_link
    try:
        from fetch_verification_code import get_verification_link
    except ImportError:
        get_verification_link = None
    if not page.locator('[data-automation-id="verifyPassword"]').count():
        link = page.locator('[data-automation-id="createAccountLink"]')
        if not link.count():
            return "no Create Account link"
        real_click(page, link.first)
        page.wait_for_timeout(2500)
    body_text = page.inner_text("body").lower()
    pw_to_use = pw
    if ("16 characters" in body_text or "minimum of 16" in body_text) and len(pw_to_use) < 16:
        pw_to_use = pw + "Wkday!"
    _save_host_acct(host, user, pw_to_use)
    page.locator('[data-automation-id="email"]').first.wait_for(state="visible", timeout=10000)
    page.locator('[data-automation-id="email"]').first.fill(user)
    page.locator('[data-automation-id="password"]').first.fill(pw_to_use)
    page.locator('[data-automation-id="verifyPassword"]').first.fill(pw_to_use)
    if page.locator('[data-automation-id="createAccountCheckbox"]').count():
        cb = page.locator('[data-automation-id="createAccountCheckbox"]').first
        if not cb.is_checked():
            cb.check()
    sent = time.time()
    btn = page.locator('[data-automation-id="createAccountSubmitButton"]:visible')
    if not btn.count():
        btn = page.get_by_role("button", name=re.compile("^create account$", re.I))
    if btn.count():
        try:
            btn.first.scroll_into_view_if_needed()
            box = btn.first.bounding_box()
            if box:
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=6)
                page.mouse.down()
                page.wait_for_timeout(100)
                page.mouse.up()
            else:
                real_click(page, btn.first)
        except Exception:
            real_click(page, btn.first)
    page.wait_for_timeout(8000)
    text = page.inner_text("body").lower()
    if "already" in text and "exist" in text:
        return "account exists but the password differs"
    if re.search(r"captcha|are you a robot|verify you are human", text):
        return "captcha on account creation"
    if page.locator('[data-automation-id="verifyPassword"]:visible').count():
        return "create-account form did not submit"
    if on_form(page):
        return None
    if _handle_code_prompt(page, host, sent):
        if on_form(page):
            return None
    link = get_verification_link(filter_str=host.split(".")[0], since_ts=sent, timeout=180) if get_verification_link else None
    if not link:
        link = verification_link(e, host, sent, wait=120)
    if link:
        page.goto(link, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
    return None


def sign_in(page, user, pw, e=None, host=""):
    """Get past the Workday auth page: sign in, or create the account first when there is none.
    Returns None when signed in, else a short reason."""
    pw = _load_host_pw(host, pw)
    page.wait_for_timeout(2000)
    cookie = page.locator('[data-automation-id="legalNoticeAcceptButton"]')
    if cookie.count() and cookie.first.is_visible():
        real_click(page, cookie.first)
        page.wait_for_timeout(1000)
    if on_form(page):
        return None
    gate = page.locator('[data-automation-id="SignInWithEmailButton"]')
    if gate.count() and gate.first.is_visible():
        real_click(page, gate.first)
        page.wait_for_timeout(2500)
    for attempt in range(2):
        if on_form(page):
            return None
        if page.locator('[data-automation-id="verifyPassword"]:visible').count():      # tenant opens on Create Account
            link = page.locator('[data-automation-id="signInLink"]')
            if not link.count():
                link = page.get_by_role("button", name=re.compile("^sign in$", re.I))
            if link.count():
                real_click(page, link.first)
                page.wait_for_timeout(2500)
        if on_form(page):
            return None
        em_loc = page.locator('[data-automation-id="email"]:visible')
        pw_loc = page.locator('[data-automation-id="password"]:visible')
        if not em_loc.count() and not pw_loc.count():
            if _handle_code_prompt(page, host, time.time() - 180):
                if on_form(page):
                    return None
            return None if on_form(page) else "auth fields not visible"
        sent = time.time()
        if em_loc.count():
            em_loc.first.wait_for(state="visible", timeout=10000)
            em_loc.first.fill(user)
        if em_loc.count() and not pw_loc.count():         # email-first Workday gate
            cont = page.locator('button:has-text("Continue"), button:has-text("Next"), [data-automation-id="signInSubmitButton"]')
            if cont.count():
                real_click(page, cont.first)
                page.wait_for_timeout(3000)
            if _handle_code_prompt(page, host, sent) and on_form(page):
                return None
            pw_loc = page.locator('[data-automation-id="password"]:visible')
        if pw_loc.count():
            pw_loc.first.wait_for(state="visible", timeout=10000)
            pw_loc.first.fill(pw)
        btn = page.locator('[data-automation-id="signInSubmitButton"]:visible')
        if not btn.count():
            btn = page.get_by_role("button", name=re.compile("^sign in$", re.I))
        if btn.count():
            real_click(page, btn.last)
        page.wait_for_timeout(6000)
        if on_form(page):
            return None
        if _handle_code_prompt(page, host, sent) and on_form(page):
            return None
        if attempt == 0:                                  # sign-in refused: no account yet -> create one
            why = create_account(page, user, pw, e, host)
            if why:
                return why
            if on_form(page):
                return None
    return "could not sign in after creating the account"


def apply(url, resume, jd="", dry=True, headless=False):
    from playwright.sync_api import sync_playwright
    e = env()
    pw_ = os.environ.get("APPLY_ACCOUNT_PASSWORD") or e.get("APPLY_ACCOUNT_PASSWORD")
    user = e["ALERT_GMAIL_ADDRESS"]
    md_path = os.path.join(ROOT, ".tmp", "base_resume.md")
    md = open(md_path, encoding="utf-8").read() if os.path.exists(md_path) else ""
    url = re.sub(r"/[a-z]{2}-[A-Z]{2}/", "/en-US/", url, count=1)      # button labels are matched in English
    res = {"channel": "employer", "url": url, "stuck_questions": [], "answers": [], "notes": ""}
    with sync_playwright() as pwr:
        ctx = pwr.chromium.launch_persistent_context(os.environ.get("APPLY_PROFILE_DIR") or os.path.join(HOME, "signup_profile"), headless=headless,
                                                     viewport={"width": 1200, "height": 900})
        ctx.set_default_timeout(10000)
        deadline = time.time() + 360
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            for sel in ('[data-automation-id="legalNoticeAcceptButton"]', 'button:has-text("Accept Cookies")'):
                if page.locator(sel).count():
                    page.locator(sel).first.click()
                    break
            body = page.inner_text("body").lower()
            if re.search(r"no longer (accepting|available)|job (is )?(not found|closed)|position has been filled|page you are looking for (doesn.t|does not) exist|job posting (is )?no longer", body):
                return {**res, "outcome": "closed", "notes": "Workday says the posting is closed."}
            if re.search(r"already applied", body):
                return {**res, "outcome": "skipped", "notes": "already applied"}
            AFTER_APPLY = ('[data-automation-id="applyManually"], [data-automation-id="email"], '
                           '[data-automation-id="SignInWithEmailButton"], [data-automation-id="pageFooterNextButton"]')
            for _try in range(3):                         # the Apply click is sometimes lost before the page hydrates
                for sel in ('[data-automation-id="adventureButton"]', 'a:has-text("Apply")', 'button:has-text("Apply")'):
                    if page.locator(sel).count():
                        real_click(page, page.locator(sel).first)
                        break
                try:
                    page.wait_for_selector(AFTER_APPLY, timeout=8000)
                    break
                except Exception:
                    page.wait_for_timeout(2000)
            page.wait_for_timeout(1500)
            if page.locator('[data-automation-id="applyManually"]').count():
                real_click(page, page.locator('[data-automation-id="applyManually"]').first)
            try:
                page.wait_for_selector('[data-automation-id="email"], [data-automation-id="pageFooterNextButton"]',
                                       timeout=30000)
            except Exception:
                pass
            why = sign_in(page, user, pw_, e, urlparse(url).netloc)
            if why:
                return {**res, "outcome": "stuck", "notes": f"sign-in/account step: {why}"}
            page.wait_for_timeout(3000)
            app = Applicant(page, resume, jd, dry, md, deadline=deadline)
            app.tag = urlparse(url).netloc.split(".")[0]
            if "already applied" in page.inner_text("body").lower():
                return {**res, "outcome": "skipped", "notes": "already applied"}
            app.run_steps()
            app.shot("review")
            if dry:
                return {**res, "outcome": "ready", "notes": "dry run: filled through Review, not submitted"}
            app.next()                                    # Submit
            done = r"application (has been )?submitted|thank you for applying|we have received|congratulations"
            body = ""
            for _ in range(8):                            # Workday shows a blank page for a while after Submit
                page.wait_for_timeout(4000)
                body = page.inner_text("body").lower()
                if re.search(done, body):
                    break
            app.shot("after_submit")
            if not re.search(done, body):                 # fall back to the Candidate Home list
                home = page.get_by_text(re.compile("^candidate home$", re.I))
                if home.count():
                    real_click(page, home.first)
                    page.wait_for_timeout(8000)
                    body = page.inner_text("body").lower()
                    app.shot("candidate_home")
                    if re.search(r"submitted", body):
                        return {**res, "outcome": "applied", "notes": "submitted on Workday by script (confirmed on Candidate Home)"}
            if re.search(done, body):
                return {**res, "outcome": "applied", "notes": "submitted on Workday by script"}
            return {**res, "outcome": "stuck", "stuck_questions": app.errors()[:4],
                    "notes": "clicked Submit but could not confirm it went through"}
        except Stuck as s:
            return {**res, "outcome": "stuck", "stuck_questions": [str(s)[:200]], "notes": str(s)[:300]}
        except Exception as ex:
            try:
                page.screenshot(path=os.path.join(SHOTS, "wd_error.png"))
            except Exception:
                pass
            return {**res, "outcome": "failed", "notes": f"script error: {str(ex)[:200]}"}
        finally:
            ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--resume", required=True)
    ap.add_argument("--jd", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--headless", action="store_true")
    a = ap.parse_args()
    print(json.dumps(apply(a.url, a.resume, a.jd, a.dry_run, a.headless), indent=1))


if __name__ == "__main__":
    main()
