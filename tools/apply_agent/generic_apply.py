"""

Generic application filler for portals that show an ordinary web form (Greenhouse, Lever, JazzHR/applytojob, Workable,

Ashby, iCIMS, Taleo, Oracle, ADP, Paycom, Dayforce, UKG ... anything that is not Workday).



It does not know any portal: it reads every visible field and its label from the page, answers with the same engine as

workday_apply.py (profile rules -> free-model answer -> Stuck), uploads the resume, clicks Next/Submit until the page says

the application was received. Pages that ask for an account get one (same e-mail and APPLY_ACCOUNT_PASSWORD as Workday).



    python tools/apply_agent/generic_apply.py --url URL --resume PDF [--jd TEXT] [--dry-run]

"""

import argparse
import chrome_main  # noqa: E402  (Dec 12 2026: main-profile attach, see chrome_main.py)

import json

import os

import re

import subprocess

import sys

import time

from urllib.parse import urlparse



ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))

import workday_apply as W  # noqa: E402  (answer engine: RULES, best_option, llm_answer, Applicant.answer_for)

from make_accounts import HOME, SHOTS, real_click, env, verification_link  # noqa: E402



# Reads every field on the page. Each field gets data-ga="<n>" so Python can find it again.

SCAN_JS = r"""

() => {

  window.__ga = [];

  const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);

    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };

  const txt = e => (e && (e.innerText || e.textContent) || '').replace(/\s+/g, ' ').trim();

  const labelOf = e => {

    let t = '';

    if (e.name && /resume|cv/i.test(e.name)) return 'Resume';
    if (e.type === 'email' || (e.name && /^email$/i.test(e.name)) || (e.id && /^email$/i.test(e.id))) return 'Email Address';
    if (e.name && /^(first_?name|fname)$/i.test(e.name)) return 'First Name';
    if (e.name && /^(last_?name|lname)$/i.test(e.name)) return 'Last Name';
    if (e.name && /^(phone|mobile|cell|contact_number)$/i.test(e.name)) return 'Phone Number';

    const host = e.getRootNode && e.getRootNode().host;

    if (host) {

      t = host.getAttribute('aria-label') || host.getAttribute('label') || host.getAttribute('placeholder') || '';

      if (!t && host.labels && host.labels.length) t = [...host.labels].map(txt).join(' ');

      if (!t && host.getAttribute('autocomplete')) t = host.getAttribute('autocomplete');

      if (!t && host.getAttribute('formcontrolname')) t = host.getAttribute('formcontrolname');

      if (!t && host.id) t = host.id;

    }

    const qbox = e.closest && e.closest('.question-box, [class*="question-wrapper"], [class*="form-group"]');

    if (!t && qbox) {

      const title = qbox.querySelector('.uapp-html-markup, p.required, [class*="question-title"], p, label');

      if (title && !title.contains(e) && txt(title)) t = txt(title);

    }

    if (!t && e.labels && e.labels.length) t = [...e.labels].map(txt).join(' ');

    if (!t && e.getAttribute('aria-labelledby')) t = e.getAttribute('aria-labelledby').split(' ').map(i => txt(document.getElementById(i))).join(' ');

    if (!t && e.getAttribute('autocomplete') && !/^(on|off)$/i.test(e.getAttribute('autocomplete').trim())) t = e.getAttribute('autocomplete');

    if (!t) {
      t = e.getAttribute('label-text') || e.getAttribute('aria-label') || '';
      if (t) t = t.replace(/[–-]\s*select\s*[–-]/gi, '').trim();
    }

    if (!t) t = e.getAttribute('data-for') || '';

    if (!t && e.closest) { const fs = e.closest('fieldset'); const lg = fs && fs.querySelector('legend'); t = txt(lg); }

    if (!t) { let a = e.parentElement;

      for (let i = 0; i < 5 && a && !t; i++, a = a.parentElement) {

        const l = a.querySelector('h1, h2, h3, h4, h5, label, legend, [class*="label"], [class*="question"], [class*="title"]');

        if (l && !l.contains(e) && txt(l)) t = txt(l); } }

    if (!t) t = (e.placeholder && e.placeholder.trim()) || e.name || '';

    return t.slice(0, 400);

  };

  const groupLabel = e => {

    if (e.name) {

      const labFor = document.querySelector('label[for="' + CSS.escape(e.name) + '"]');

      if (labFor) {

        const span = labFor.querySelector(':scope > span, :scope > [class*="label"], :scope > b, :scope > strong');

        const t = span ? txt(span) : txt(labFor).split('\n')[0].trim();

        if (t.length > 2) return t.slice(0, 400);

      }

    }

    const rg = e.closest && e.closest('[role="radiogroup"], [role="group"]');

    if (rg) {

      const ariaL = rg.getAttribute('aria-label') || '';

      if (ariaL.length > 2) return ariaL.slice(0, 400);

      const ariaBy = rg.getAttribute('aria-labelledby') || '';

      if (ariaBy) {

        const elBy = document.getElementById(ariaBy.split(' ')[0]);

        if (elBy && txt(elBy).length > 2) return txt(elBy).slice(0, 400);

      }

      const pLab = rg.closest('label') || (rg.parentElement && rg.parentElement.querySelector('label, [class*="label"]'));

      if (pLab) {

        const span = pLab.querySelector(':scope > span, :scope > [class*="label"], :scope > b, :scope > strong');

        const t = span ? txt(span) : txt(pLab).split('\n')[0].trim();

        if (t.length > 2) return t.slice(0, 400);

      }

    }

    const fs = e.closest && e.closest('fieldset');

    if (fs) {

      const names = new Set([...fs.querySelectorAll('input[type="radio"], input[type="checkbox"]')].map(i => i.name));

      const lg = fs.querySelector('legend') || document.getElementById((fs.getAttribute('aria-labelledby') || '').split(' ')[0]);

      const lgText = lg ? txt(lg) : '';

      const isSection = names.size > 1 || /^\d+[\.\s]|^(questions?|questionnaire|personal|details|profile|general)$/i.test(lgText);

      if (!isSection && lgText) return lgText.slice(0, 400);

    }

    let a = e.parentElement;

    for (let i = 0; i < 6 && a; i++, a = a.parentElement) {

      const l = a.querySelector(':scope > label, :scope > legend, :scope > p, :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > div > label, :scope > [class*="label"], :scope > [class*="question"], :scope > [class*="title"]');

      if (l && !l.querySelector('input') && txt(l) && txt(l).length > 3 && !/^(yes|no)$/i.test(txt(l))) return txt(l).slice(0, 400);

    }

    return labelOf(e);

  };

  const out = [], groups = {}; let n = 0;

  const allInputs = [];

  const walkInputs = root => {

    for (const el of root.querySelectorAll('input, select, textarea, div[role="combobox"], wfn-dropdown-list, sdf-select-simple, button.fab-SelectToggle, button[class*="SelectToggle"]')) allInputs.push(el);

    for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walkInputs(el.shadowRoot); }

  };

  walkInputs(document);

  for (const e of allInputs) {

    let t = (e.type || e.tagName).toLowerCase();

    if ((e.classList && e.classList.contains('fab-SelectToggle')) || (e.getAttribute('aria-haspopup') === 'true' && e.tagName === 'BUTTON')) {
      t = 'combo';
    } else if (['hidden', 'submit', 'button', 'image', 'reset'].includes(t)) continue;

    if (e.name && /^hp[-_]/i.test(e.name)) continue;

    if (e.getAttribute('autocomplete') && e.getAttribute('autocomplete').startsWith('hp-')) continue;

    if (e.closest && e.closest('[class*="job-alert"], [id*="job-alert"], [class*="refer"], form[action*="alert"]')) continue;

    const sideCard = e.closest && e.closest('div, section, form, aside');
    if (sideCard && /sign up for job alerts/i.test((sideCard.innerText || '').slice(0, 120))) continue;

    if (e.disabled || e.getAttribute('aria-hidden') === 'true' && t !== 'file') continue;

    const lab = e.labels && e.labels[0];

    const ok = t === 'file' || shown(e) || ((t === 'radio' || t === 'checkbox') && (shown(e.parentElement) || (lab && shown(lab))));

    if (!ok) continue;

    window.__ga[n] = e;

    const gl = groupLabel(e);

    const lo = labelOf(e);

    const req = e.required || e.getAttribute('aria-required') === 'true' || /\*|required/i.test((e.labels && e.labels[0] && e.labels[0].innerText) || '') || /\*|required/i.test(lo);

    if (t === 'radio') {

      const isReq = req || /\*|required/i.test(gl);

      const key = 'r:' + (e.name || gl);

      if (!groups[key]) { groups[key] = { id: n, type: 'radio', label: gl, required: isReq, options: [], value: '' }; out.push(groups[key]); }

      groups[key].options.push({ id: n, text: txt(lab) || e.value }); if (e.checked) groups[key].value = txt(lab) || e.value;

      groups[key].required = groups[key].required || isReq;

    } else if (t === 'checkbox') {

      const yesno = e.closest('[class*="yesno"]') || (e.parentElement && e.parentElement.querySelector('button[data-option="yes"], button[data-option="no"]'));

      if (yesno) {

        const yBtn = yesno.querySelector('button[data-option="yes"]');

        const nBtn = yesno.querySelector('button[data-option="no"]');

        let currentVal = '';

        if (yBtn && yBtn.getAttribute('aria-pressed') === 'true') currentVal = 'Yes';

        else if (nBtn && nBtn.getAttribute('aria-pressed') === 'true') currentVal = 'No';

        const isReq = req || Boolean(e.closest('[class*="fieldEntry"]')?.querySelector('[class*="required"]'));

        out.push({ id: n, type: 'yesno', label: gl || lo, required: isReq, options: [{id: n, text: 'Yes'}, {id: n, text: 'No'}], value: currentVal });

      } else {

        const grp = e.closest('.ant-checkbox-group, [role=group]');

        const grpName = e.name || (grp ? (grp.getAttribute('id') || grp.closest('.ant-form-item')?.querySelector('label')?.innerText || 'grp') : '');

        const g = grp || (e.name && document.querySelectorAll('input[type=checkbox][name="' + CSS.escape(e.name) + '"]').length > 1);

        const key = 'c:' + grpName;

        if (g) {

          const glabel = (grp && grp.closest('.ant-form-item')?.querySelector('label, legend')?.innerText) || gl;

          const isReq = req || /\*|required/i.test(glabel);

          if (!groups[key]) { groups[key] = { id: n, type: 'checkgroup', label: glabel, required: isReq, options: [], value: '' }; out.push(groups[key]); }

          groups[key].options.push({ id: n, text: txt(lab) || e.value }); if (e.checked) groups[key].value = 'x';

        }

        else out.push({ id: n, type: 'checkbox', label: txt(lab) || lo, required: req || /\*|required/i.test(lo), options: [], value: e.checked ? 'x' : '' });

      }

    } else if (t === 'select' || t === 'select-one') {

      let sVal = e.value || '';

      if (sVal.includes('undefined:undefined') || sVal === '?' || sVal === '--' || /^select/i.test(sVal)) sVal = '';

      out.push({ id: n, type: 'select', label: labelOf(e), required: req, value: sVal,

                 options: [...e.options].map(o => ({ text: (o.text || txt(o) || '').trim(), value: o.value })) });

    } else if (t === 'file') {

      out.push({ id: n, type: 'file', label: labelOf(e) || txt(e.closest('div')), required: req, options: [], value: e.files && e.files.length ? 'x' : '' });

    } else {

      const combo = e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') || e.getAttribute('aria-haspopup') || t === 'wfn-dropdown-list' || t === 'sdf-select-simple';

      let val = '';
      try {
        if (typeof e.value === 'string') val = e.value;
        else if (e.value && typeof e.value.name === 'string') val = e.value.name;
        else if (typeof txt(e) === 'string') val = txt(e);
      } catch (err) {}
      val = (val || '').trim();

      if (!val && e.closest) {
        const item = (e.closest('.ant-select') && e.closest('.ant-select').querySelector('.ant-select-selection-item')) ||
                     (e.closest('[class*="value-container"]') && e.closest('[class*="value-container"]').querySelector('[class*="-singleValue"]'));
        if (item) val = (item.innerText || '').trim();
      }

      const isBlank = !val || val === '--' || /^select/i.test(val);

      out.push({ id: n, type: combo ? 'combo' : (t === 'textarea' ? 'textarea' : t), label: labelOf(e), required: req, options: [], value: isBlank ? '' : val });

    }

    n++;

  }

  return out;

}

"""



BUTTONS_JS = r"""

() => {

  window.__gb = [];

  const all = [];

  const walk = root => {

    for (const el of root.querySelectorAll('button, sdf-button, ukg-button, input[type=submit], input[type=button], a[role=button], [type=button], [role=button], a[class*=btn], a[class*=button], a[id*=submit], a[id*=apply], a[href*=apply], a[href*=applicant], a[aria-label]')) all.push(el);
    for (const el of root.querySelectorAll('a')) { if (/complete (your )?applic/i.test(el.innerText || '')) all.push(el); }

    for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }

  };

  walk(document);

  return all

    .filter(b => { if (/cookie/i.test((b.id || '') + ' ' + (b.getAttribute('aria-label') || ''))) return false; const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !b.disabled; })

    .map((b, i) => {
      window.__gb = window.__gb || []; window.__gb[i] = b;
      const inModal = Boolean(b.closest && b.closest('[role="dialog"], .modal, .modal-dialog, [class*="modal"]'));
      const text = (b.innerText || b.value || b.getAttribute('aria-label') || b.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
      return { id: i, text, inModal };
    });

}

"""



DONE = (r"application (has been |was )?(successfully )?(submitted|received|sent)|thank you for (applying|your application)|"

        r"we have received your application|your application (is|has been) (complete|in)|successfully applied|application complete")

CLOSED = (r"no longer (accepting|available|open)|(job|position|posting|requisition|opportunity) (is )?(has been |currently )?(not available|no longer available|closed|filled|expired|no longer (accepting|available|open))|"

          r"this opportunity is (currently )?not available|this job (has )?expired|page (you are looking for )?(was )?not found|no longer open|requisition is no longer active|no longer active")

CODE_ASK = (r"(enter|type|paste|input|check your email for).{0,60}(security|verification|confirmation|pass)?code|"

            r"code (we|was|has been) (sent|emailed)|(sent|emailed) (you )?a (security |verification )?code|"

            r"\b(passcode|verification code|security code)\b")

OAUTH_BTN_RX = re.compile(r"(continue|sign ?in|log ?in|sign ?up|create account)\s+with\s+(google|apple|microsoft|linkedin|facebook|indeed|github|sso)\b|\bcontinue with google\b", re.I)

FINAL = re.compile(r"submit( (your |my )?application)?|send application|complete application|finish(ing)? (my |your )?application|^finish$", re.I)

NEXT = re.compile(r"^(next|continue|save (and|&) continue|save & next|proceed|save|agree|accept|i accept|i agree|create( an)? (account|profile)|register|send|complete (your )?applic|continue (your )?applic)\b", re.I)

SKIP_BTN = re.compile(r"sign in with|continue with (google|apple|microsoft|linkedin|facebook|indeed)|google|linkedin|facebook|apple|indeed|"
                      r"back|previous|cancel|finish later|save (for )?later|save draft|save (and|&) exit|exit application|"
                      r"attach|dropbox|paste|upload|choose|browse|remove|delete|close|share|save job|tweet|email this|"
                      r"view (all|our)|cookie|reject|decline|allow|dismiss|search|forgot|send me jobs|job alert|subscribe|sign up for job", re.I)

ENTRY = re.compile(r"apply without|as (a )?guest|without (an? )?(account|sign)|apply manually|type it in myself|"

                   r"enter (my information )?manually|fill out manually|autofill manually|start (my )?application|"

                   r"begin (my |your )?application|apply online|apply for job|i'?m interested|"

                   r"complete (your )?applic|continue (your )?applic|finish (your )?applic|application saved for|"

                   r"apply with (my )?resume|apply for (this )?(job|posit|role)|apply to (this )?(job|posit|role)|"
                   r"quick apply|express apply|easy apply|^apply( now)?\W*$", re.I)





BANK_FILE = os.path.join(HOME, "queue", "answer_bank.json")

OPEN_FILE = os.path.join(HOME, "queue", "open_questions.jsonl")





def norm_q(q):

    return re.sub(r"[^a-z0-9 ]", "", q.lower()).strip()[:160]





def answer_bank():

    try:

        return json.load(open(BANK_FILE, encoding="utf-8"))

    except Exception:

        return {}





def log_open_question(q, options):

    """Questions the rules and the free model could not answer: draft_answers.py drafts them later from the profile."""

    try:

        with open(OPEN_FILE, "a", encoding="utf-8") as fh:

            fh.write(json.dumps({"q": q[:300], "options": (options or [])[:12]}) + chr(10))

    except Exception:

        pass







CASES_DIR = os.path.join(HOME, "queue", "stuck_cases")





def save_stuck_case(page, url, why):

    """Screenshot + page text + reason for every stuck job: Antigravity (which can look at screenshots) works from these."""

    try:

        os.makedirs(CASES_DIR, exist_ok=True)

        slug = re.sub(r"[^a-z0-9]+", "_", urlparse(url).netloc.lower())[:40] + "_" + time.strftime("%m%d_%H%M%S")

        page.screenshot(path=os.path.join(CASES_DIR, slug + ".png"), full_page=True)

        text = page.inner_text("body")[:3000]

        json.dump({"url": url, "page_url": page.url, "why": why, "text": text}, open(os.path.join(CASES_DIR, slug + ".json"), "w", encoding="utf-8"), indent=1)

        files = sorted(os.listdir(CASES_DIR))

        for f in files[:-120]:                                   # keep the newest 60 cases (png + json each)

            os.remove(os.path.join(CASES_DIR, f))

    except Exception:

        pass





class Gen(W.Applicant):

    """Reuses Applicant.answer_for (rules -> free model -> unanswered) on arbitrary pages."""



    def answer_for(self, question, options=None):

        """Answer bank first (drafted by draft_answers.py from the profile), then the usual rules/model; unknowns are logged for drafting."""

        q = re.sub(r"\s*(\*|\(required\)|required)\s*$", "", question, flags=re.I).strip()

        if options and re.search(r"salary|compensation|pay expectation|expected pay|desired pay", q, re.I):
            flex = next((o for o in options if re.search(r"flexible|negotiable|open", o, re.I)), None)
            if flex:
                return flex

        bank = answer_bank().get(norm_q(q))

        if bank:

            return (W.best_option(bank, options) or bank) if options else bank

        before = len(self.unanswered)

        ans = super().answer_for(question, options)

        if ans is None and len(self.unanswered) > before:

            log_open_question(q, options)

        return ans



    @property

    def target(self):

        """Active frame that contains the application form or inputs (skipping cookie/captcha widgets)."""

        skip_f = re.compile(r"cookiebot|hcaptcha|recaptcha|arkose|funcaptcha|doubleclick|sitescout|googletagmanager", re.I)

        for f in self.page.frames:

            if f != self.page.main_frame and not f.is_detached():

                if skip_f.search((f.name or "") + " " + (f.url or "")):

                    continue

                if re.search(r"icims_content_iframe|icims|grnhse_iframe|job_application|ashby", f.name or "", re.I) or re.search(r"icims\.com|greenhouse\.io|ashbyhq\.com", f.url or "", re.I):

                    return f

        for f in self.page.frames:

            if f != self.page.main_frame and not f.is_detached():

                if skip_f.search((f.name or "") + " " + (f.url or "")):

                    continue

                try:

                    if f.locator('input:not([type="hidden"]), select, textarea, div[role="combobox"]').count() > 0:

                        return f

                except Exception:

                    pass

        return self.page



    def loc(self, fid):

        return self.target.evaluate_handle("i => window.__ga[i]", fid).as_element()



    def scan(self):

        return self.target.evaluate(SCAN_JS)



    def set_text(self, f, ans):

        el = self.loc(f["id"])

        if f["type"] == "number":

            ans = re.sub(r"[^0-9.]", "", ans) or "2"

        elif f["type"] == "date":

            m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(ans))

            if m:

                ans = f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"

        el.fill(ans)

        try:

            el.evaluate("""(e, val) => {
                e.value = val;
                e.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
                e.dispatchEvent(new Event('change', {bubbles: true, composed: true}));
                const host = e.getRootNode && e.getRootNode().host;
                if (host && host.tagName.toLowerCase().startsWith('sdf-')) {
                    host.value = val;
                    host.dispatchEvent(new CustomEvent('input', {bubbles: true, composed: true}));
                    host.dispatchEvent(new CustomEvent('change', {bubbles: true, composed: true}));
                }
            }""", ans)

        except Exception:

            pass



    def pick_combo(self, f, q):

        p, el = self.page, self.loc(f["id"])

        real_click(p, el)

        p.wait_for_timeout(700)

        opts = p.locator('[role="option"]:visible, .select__option:visible, li[role="option"]:visible, .rw-list-option:visible, sdf-select-item:visible, .wfn-dropdown-item:visible, [class*="dropdown-item"]:visible, [class*="MenuOption"]:visible, div.fab-MenuOption:visible')

        texts = [t.strip() for t in opts.all_inner_texts() if t.strip() and t.strip() != "--"] if opts.count() else []

        if texts:

            ans = self.answer_for(q, texts)

            choice = W.best_option(ans, texts) if ans else None

            if not choice and ("how did you hear" in q.lower() or "source" in q.lower() or f.get("required")):

                other = next((t for t in texts if "indeed" in t.lower() or "website" in t.lower() or "internet" in t.lower() or "other" in t.lower()), None)

                choice = other or (texts[0] if texts else None)

            if choice:

                target_idx = next((i for i in range(opts.count()) if choice.lower() in (opts.nth(i).inner_text() or "").lower()), 0)

                real_click(p, opts.nth(target_idx))

                return

            p.keyboard.press("Escape")

            if ans is not None:

                self.unanswered.append(f"{q} (no option matches '{ans}')")

            return

        ans = self.answer_for(q)                                  # type-ahead search box (school, location ...)

        if not ans:

            return

        try:
            el.fill("")
            el.type(ans[:25], delay=40)
        except Exception:
            pass

        p.wait_for_timeout(1500)

        opts = p.locator('[role="option"]:visible, .rw-list-option:visible')

        if opts.count():

            texts = [t.strip() for t in opts.all_inner_texts()]

            choice = W.best_option(ans, texts) or texts[0]

            real_click(p, opts.nth(texts.index(choice)))

        else:

            p.keyboard.press("Tab" if re.search(r"mm/dd/yyyy|yyyy-mm-dd|\bdate\b", q, re.I) else "Enter")



    def fill_all(self):

        """Fill every field. Some portals (Ashby) re-render the whole form after the resume upload, so the pass

        restarts whenever that happens; fields that already hold a value are skipped, which keeps it safe."""

        for _ in range(4):

            if not self._pass():

                return

        self.unanswered.append("form kept re-rendering")



    def _pass(self):

        p = self.page

        self.unanswered = []

        force_file = p.locator('#btn-forceResume, [id*="forceResume" i], #forceUploadResumeModal input[type="file"]')

        if not self.uploaded:
            try:
                bt = (self.target.inner_text("body") or "").lower()
                if "bravo! we have your resume" in bt or (os.path.basename(self.resume).lower() in bt and "remove" in bt):
                    self.uploaded = True
            except Exception:
                pass

        if force_file.count() and not self.uploaded:

            try:

                force_file.first.set_input_files(self.resume)

                self.uploaded = True

                p.wait_for_timeout(5000)

                return True

            except Exception:

                pass

        fields = self.scan()

        for idx, f in enumerate(fields):

            q = f["label"].strip()

            try:

                if f["type"] == "file":

                    is_attach = bool(re.search(r"attachment|additional doc|supporting doc|work sample|transcript|other doc", q.lower()))

                    if is_attach and not f.get("required"):

                        continue

                    is_cv = bool(re.search(r"resume|cv", q.lower()))

                    is_cl = bool(re.search(r"cover|letter", q.lower())) and not is_cv

                    if f["value"] or (self.uploaded and not is_cl):

                        continue

                    if is_cl:
                        cl_path = None
                        cl_dir = os.path.dirname(self.resume)
                        try:
                            for cand in os.listdir(cl_dir):
                                if "cover" in cand.lower() and cand.lower().endswith((".pdf", ".doc", ".docx")):
                                    host_parts = [tok for tok in re.split(r"[._/-]", host.lower() + " " + self.page.url.lower()) if len(tok) > 3]
                                    if any(tok in cand.lower() for tok in host_parts):
                                        cl_path = os.path.join(cl_dir, cand)
                                        break
                                    elif not cl_path:
                                        cl_path = os.path.join(cl_dir, cand)
                        except Exception:
                            pass
                        if not cl_path and f.get("required"):
                            cl_path = self.resume
                        if cl_path:
                            try:
                                self.loc(f["id"]).set_input_files(cl_path)
                                self.loc(f["id"]).evaluate("el => { el.dispatchEvent(new Event('change', { bubbles: true })); el.dispatchEvent(new Event('input', { bubbles: true })); }")
                                p.wait_for_timeout(2000)
                            except Exception:
                                pass
                        elif f.get("required"):
                            self.unanswered.append(q + " (cover letter file)")
                        continue

                    try:

                        self.loc(f["id"]).set_input_files(self.resume)

                        self.loc(f["id"]).evaluate("""el => {

                            el.dispatchEvent(new Event('change', { bubbles: true }));

                            el.dispatchEvent(new Event('input', { bubbles: true }));

                            if (window.angular) {

                                try {

                                    const scope = angular.element(el).scope();

                                    if (scope && scope.onFileSelect && el.files) {

                                        scope.$apply(() => { scope.onFileSelect(el.files); });

                                    }

                                } catch(e) {}

                            }

                        }""")

                        self.uploaded = True
                        try:
                            p.wait_for_selector("text=/uploading/i", state="hidden", timeout=15000)
                        except Exception:
                            pass

                        p.wait_for_timeout(4000)

                        return True

                    except Exception:

                        pass

                    continue

                qq = q + (" *" if f["required"] else "")
                if os.environ.get("WD_TRACE"):
                    print(f"[TRACE] field: id={f.get('id')} type={f.get('type')} label={f.get('label')} val={f.get('value')}")

                if f["type"] in ("text", "email", "tel", "url", "number", "textarea", "search", "date", "password"):

                    if f["value"]:

                        is_tel = f["type"] == "tel" or bool(re.search(r"\b(phone|tel|mobile|cell)\b", q, re.I))

                        if not (is_tel and len(re.sub(r"\D", "", f["value"])) < 7):

                            continue

                    if f["type"] == "password":

                        pw = os.environ.get("APPLY_ACCOUNT_PASSWORD") or env().get("APPLY_ACCOUNT_PASSWORD")

                        if pw:

                            self.set_text(f, pw)

                        continue

                    is_date_field = f["type"] == "date" or bool(re.search(r"\bdate\b|mm/dd|yyyy|available to start|start date", q, re.I))

                    if is_date_field and re.search(r"\bdate\b|available|start|end", q, re.I):

                        nearby = fields[max(0, idx-4):min(len(fields), idx+5)]

                        nearby_text = " ".join([fld.get("label", "") + " " + str(fld.get("value", "")) for fld in nearby]).lower()

                        if re.search(r"available|earliest|start.*work|notice|desired|target", q, re.I):

                            dt_ans = "11/16/2026"

                        elif re.search(r"end|graduat|to\b", q, re.I):

                            if "pune" in nearby_text or "2017" in nearby_text or "civil" in nearby_text or "b.e" in nearby_text:

                                dt_ans = "05/01/2017"

                            elif "mason" in nearby_text or "m.s" in nearby_text:

                                dt_ans = "12/01/2025"

                            elif "pvm" in nearby_text:

                                dt_ans = "10/31/2020"

                            elif "mahindra" in nearby_text:

                                dt_ans = "07/31/2023"

                            else:

                                dt_ans = "12/01/2025"

                        elif re.search(r"start|from|begin", q, re.I):

                            if "pune" in nearby_text or "2017" in nearby_text or "civil" in nearby_text or "b.e" in nearby_text:

                                dt_ans = "08/01/2013"

                            elif "mason" in nearby_text or "m.s" in nearby_text:

                                dt_ans = "08/21/2023"

                            elif "pvm" in nearby_text:

                                dt_ans = "11/01/2017"

                            elif "mahindra" in nearby_text:

                                dt_ans = "12/01/2021"

                            else:

                                dt_ans = "08/21/2023"

                        else:

                            dt_ans = "11/16/2026"

                        if f["type"] == "date":

                            m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", dt_ans)

                            if m:

                                dt_ans = f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"

                        self.loc(f["id"]).fill(dt_ans)

                        continue

                    ans = self.answer_for(qq)

                    if not ans and f["type"] == "email":

                        ans = "<ALERT_GMAIL_ADDRESS>"

                    if ans:

                        if re.search(r"weeks|offer", str(ans), re.I) and is_date_field:

                            ans = "11/16/2026"

                        self.set_text(f, "" if ans == "CHECK" else ans)

                elif f["type"] == "combo":

                    if f["value"]:

                        continue

                    self.pick_combo(f, qq)

                elif f["type"] == "select":

                    texts = [o["text"] for o in f["options"] if o["text"] and not re.match(r"^(select|choose|please|--)", o["text"].lower())]

                    if f["value"] and not re.match(r"^(select|choose|please|--)", next((o["text"] for o in f["options"] if o["value"] == f["value"]), "").lower()) and f["value"] != "":

                        continue

                    ans = self.answer_for(qq, texts)

                    choice = W.best_option(ans, texts) if ans else None

                    if choice:

                        self.loc(f["id"]).select_option(label=choice)

                        try:

                            self.loc(f["id"]).evaluate("e => { e.dispatchEvent(new Event('change', {bubbles: true})); }")

                        except Exception:

                            pass

                    elif ans:

                        self.unanswered.append(f"{q} (no option matches '{ans}')")

                elif f["type"] == "radio":

                    if f["value"]:

                        continue

                    texts = [o["text"] for o in f["options"]]

                    ans = self.answer_for(qq, texts)

                    choice = W.best_option(ans, texts) if ans else None

                    if choice:

                        o = f["options"][texts.index(choice)]

                        self.click_box(o["id"])

                    elif ans:

                        self.unanswered.append(f"{q} (no option matches '{ans}')")

                elif f["type"] == "yesno":

                    if f["value"]:

                        continue

                    ans = self.answer_for(qq, ["Yes", "No"])

                    choice = W.best_option(ans, ["Yes", "No"]) if ans else None

                    if not choice and ans:

                        choice = "No" if "no" in ans.lower() else ("Yes" if "yes" in ans.lower() else None)

                    if choice:

                        self.click_yesno(f["id"], choice)

                    elif ans:

                        self.unanswered.append(f"{q} (no option matches '{ans}')")

                elif f["type"] == "checkbox":

                    if f["value"]:

                        continue

                    ans = self.answer_for(qq, ["Yes", "No"])

                    if ans in ("CHECK", "Yes"):

                        self.click_box(f["id"])

                elif f["type"] == "checkgroup":

                    if f["value"]:

                        continue

                    texts = [o["text"] for o in f["options"]]

                    ans = self.answer_for(qq + " (select all that apply)", texts)

                    picks = [t for t in texts if ans and t.lower() in ans.lower()] or ([W.best_option(ans, texts)] if ans else [])

                    for t in [x for x in picks if x][:3]:

                        self.click_box(f["options"][texts.index(t)]["id"])

            except Exception as e:

                if os.environ.get("WD_TRACE"):

                    print("   error:", q[:50], str(e)[:160], file=sys.stderr)

                if re.search(r"attached|detached|destroyed", str(e)):

                    p.wait_for_timeout(1500)

                    return True

                if f["required"]:

                    self.unanswered.append(f"{q[:70]} (error {str(e)[:50]})")



    def click_yesno(self, fid, choice):

        target = "yes" if choice.lower() == "yes" else "no"

        el = self.loc(fid)

        try:

            container = el.locator("xpath=ancestor::*[contains(@class, 'yesno')][1] | ..")

            btn = container.locator(f'button[data-option="{target}"]')

            if btn.count():

                from workday_apply import real_click

                real_click(self.page, btn.first)

                self.page.wait_for_timeout(400)

                return

        except Exception:

            pass

        try:

            el.evaluate("""(e, t) => {

                const c = e.closest('[class*="yesno"]') || e.parentElement;

                const b = c && c.querySelector(`button[data-option="${t}"]`);

                if (b) { b.click(); b.setAttribute('aria-pressed', 'true'); }

            }""", target)

        except Exception:

            pass



    def click_box(self, fid):

        el = self.loc(fid)

        try:

            el.check(timeout=1000)

        except Exception:

            pass

        try:

            if not el.is_checked():

                el.evaluate("e => { const p = e.closest('label') || e.parentElement || e; p.click(); e.checked = true; e.dispatchEvent(new Event('change', {bubbles: true})); }")

        except Exception:

            pass



    def buttons(self):

        return self.target.evaluate(BUTTONS_JS)



    def errors(self):

        loc = self.target.locator('[role="alert"], .error, [class*="error"]:visible, [class*="invalid"]:visible, [aria-invalid="true"]')

        out = []

        for t in loc.all_inner_texts()[:8]:

            t = t.strip()

            if not t or len(t) >= 200 or not re.search(r'[a-zA-Z0-9]', t) or re.match(r'^[\s*•-]+$', t):

                continue

            t_low = t.lower()

            if any(ign in t_low for ign in ["currently signed in with this email", "sign in with your mobile number", "profile successfully imported", "enter your street name", "dependent drop-down", "due to a disability", "ask for an accommodation", "alternative application process", "uploading", "uploaded successfully", "file is uploaded", "bravo! we have your resume", "got that one", "want to upload another document", "draft application was saved"]):

                continue

            out.append(t)

        return out



    def click_btn(self, b):

        real_click(self.page, self.target.evaluate_handle("i => window.__gb[i]", b["id"]).as_element())

        self.page.wait_for_timeout(4500)





def _captcha_frame_showing(frame):
    """Dec 5 2026: hCaptcha/reCAPTCHA keep invisible iframes parked off-screen (y ~ -9999) on pages that are only normal forms.
    Count a captcha frame only when its iframe is really on screen; if that cannot be told, assume it is showing."""
    try:
        el = frame.frame_element()
        bb = el.bounding_box()
        return bool(el.is_visible() and bb and bb["y"] > -500 and bb["width"] >= 30 and bb["height"] >= 30)
    except Exception:
        return True


def _has_captcha_raw(page):
    """Detect captcha widgets across all frames and visible page text without attempting bypass."""
    cap_url = re.compile(r"hcaptcha\.com|arkoselabs|funcaptcha|challenges\.cloudflare\.com|awswaf|recaptcha/api2/bframe", re.I)
    cap_txt = re.compile(r"let'?s confirm you are human|protected by hcaptcha|verify you are human|drag the correct item|fits the pattern|drag the slider|are you a robot|i am not a robot|i'm not a robot|complete the security check|access is temporarily restricted|unusual activity from your device", re.I)
    for f in page.frames:
        if f.is_detached():
            continue
        if cap_url.search(f.url or "") and _captcha_frame_showing(f):
            return True
        try:
            if cap_txt.search((f.inner_text("body") or "").lower()):
                return True
        except Exception:
            pass
    try:
        if cap_txt.search((page.inner_text("body") or "").lower()):
            return True
    except Exception:
        pass
    return False


ASSIST = os.environ.get("APPLY_ASSIST") == "1"      # Dec 5 2026: assist mode, the applicant solves the captcha, the script does the rest
ASSIST_WAIT_MIN = int(os.environ.get("APPLY_ASSIST_WAIT_MIN", "10"))


def assist_wait(page):
    """Assist mode only: if a captcha is showing, bring the window forward and wait for the human to solve it.
    Returns True once it is gone. Never solves or bypasses anything. Returns False at once when no captcha is
    showing, when assist mode is off, or when the wait times out."""
    if not ASSIST or not _has_captcha_raw(page):
        return False
    print(f"  >>> CAPTCHA: solve it in the open window (waiting up to {ASSIST_WAIT_MIN} min)", flush=True)
    try:
        page.bring_to_front()
    except Exception:
        pass
    try:
        import winsound
        winsound.Beep(1000, 300)
    except Exception:
        pass
    for _ in range(ASSIST_WAIT_MIN * 30):
        page.wait_for_timeout(2000)
        try:
            if not _has_captcha_raw(page):
                page.wait_for_timeout(1500)
                if not _has_captcha_raw(page):
                    print("  >>> captcha cleared, continuing", flush=True)
                    return True
        except Exception:
            return True
    return False


def has_captcha(page):
    if _has_captcha_raw(page):
        return not assist_wait(page)
    return False


def wait_loader(page, max_steps=30):
    """Wait through Kronos/SaaS HR/ADP loading spinners and blank ADP SPA shells."""
    for i in range(max_steps):
        try:
            low = (page.inner_text("body") or "").lower().strip()
        except Exception:
            low = ""
        is_adp_blank = ("adp.com" in (page.url or "").lower()) and (len(low) < 80 or "we're working on it" in low)
        if not is_adp_blank and not re.search(r"hold tight|getting your info|wrapping up|importing resume|loading application", low):
            break
        if i >= 12 and is_adp_blank and len(low) == 0:
            break
        page.wait_for_timeout(1500)


def find_apply(page):

    """Open the application form from a job description page (button or link named Apply)."""

    skip_f = re.compile(r"cookiebot|hcaptcha|recaptcha|arkose|funcaptcha|doubleclick|sitescout|googletagmanager", re.I)
    frames = [page] + [f for f in page.frames if f != page.main_frame and not f.is_detached() and not skip_f.search((f.name or "") + " " + (f.url or ""))]

    bad_txt = re.compile(r"linkedin|indeed|google|apple|facebook|twitter|share|alert|save job|privacy|terms", re.I)

    # RMK / SuccessFactors direct apply link or dropdown ("Apply now »")
    for target in frames:
        try:
            rmk = target.locator('a[href*="/talentcommunity/apply/"]:visible')
            if rmk.count():
                return rmk.first
        except Exception:
            pass

    for target in frames:

        for name in (
            r"^apply( now| for this job| for this position| online| for job| with (my )?resume)?\W*$",
            r"^i'?m interested\W*$",
            r"^begin( your| my)? application\W*$",
            r"^start( your| my)? application\W*$",
            r"^submit( your| my)? application\W*$",
            r"^(quick|express|easy) apply\W*$",
            r"^apply\b",
            r"apply",
        ):

            for role in ("button", "link"):

                loc = target.get_by_role(role, name=re.compile(name, re.I))

                for i in range(min(loc.count(), 4)):

                    el = loc.nth(i)

                    try:

                        txt = (el.inner_text() or "").strip().lower()
                        if el.is_visible() and not bad_txt.search(txt) and not re.search(r"sign ?in|log ?in", txt):

                            return el

                    except Exception:

                        pass

    for target in frames:
        for sel in (
            'a[href*="apply" i]:visible',
            'button[class*="apply" i]:visible',
            'input[type="button"][value*="apply" i]:visible',
            'input[type="submit"][value*="apply" i]:visible',
            '[data-automation*="apply" i]:visible',
            '[data-testid*="apply" i]:visible',
            'sdf-button:visible',
            'ukg-button:visible',
            'a[href*="loginFlowRequired"]:visible',
        ):
            try:
                loc = target.locator(sel)
                for i in range(min(loc.count(), 5)):
                    el = loc.nth(i)
                    txt = (el.inner_text() or el.get_attribute("value") or el.get_attribute("aria-label") or "").strip().lower()
                    if el.is_visible() and not bad_txt.search(txt) and (re.search(r"apply|interested|start|begin|sign in", txt) or "loginFlowRequired" in (el.get_attribute("href") or "")):
                        return el
            except Exception:
                pass

    return None





CONSENT_JS = """() => {

  let n = 0;

  for (const el of document.querySelectorAll('ukg-checkbox, [role="checkbox"], input[type="checkbox"]')) {

    if (el.closest && el.closest('[class*="job-alert"], [id*="job-alert"], [class*="refer"], form[action*="alert"]')) continue;

    const sideCard = el.closest && el.closest('div, section, form, aside');
    if (sideCard && /sign up for job alerts/i.test((sideCard.innerText || '').slice(0, 120))) continue;

    const box = el.getBoundingClientRect();

    if (!box.width || !box.height) continue;

    let a = el.closest('label') || el;

    for (let i = 0; i < 3 && (a.innerText || '').trim().length < 15 && a.parentElement; i++) a = a.parentElement;

    const label = (a.innerText || '').toLowerCase();

    const checked = el.checked || el.getAttribute('aria-checked') === 'true';

    if (!checked && /agree|terms|privacy|consent|acknowledge|i have read|certify/.test(label)

        && !/sms|text message|marketing|newsletter|promotion|contact me|future|updates|receive new job|hear more about|job alert/.test(label)) {

      el.setAttribute('data-consent-target', '1'); n++;

    }

  }

  return n;

}"""





def tick_consent(page):

    """Terms / privacy boxes (including custom elements such as ukg-checkbox) that keep the Next button disabled."""

    try:

        if not page.evaluate(CONSENT_JS):

            return 0

        n = 0

        for el in page.locator("[data-consent-target]").all():

            try:

                real_click(page, el)

                n += 1

            except Exception:

                pass

            el.evaluate("e => e.removeAttribute('data-consent-target')")

        return n

    except Exception:

        return 0





ACCT_FILE = os.path.join(HOME, "queue", "accounts.json")

SIGNUP_RX = re.compile(r"sign ?up|create (an |your )?(new )?(account|profile)|create one( now)?|register|new user|first.time (user|applicant)|join now|don'?t have an account", re.I)

SIGNIN_RX = re.compile(r"sign ?in|log ?in|login|already have an account", re.I)





def acct_key(url, page_url=""):
    """Per-tenant key for shared multi-tenant hosts (UltiPro, SuccessFactors, Paycom, Taleo)."""
    from urllib.parse import parse_qs
    for u in (url or "", page_url or ""):
        if not u:
            continue
        pu = urlparse(u)
        h = pu.netloc.lower()
        qs = parse_qs(pu.query)
        seg = [s for s in pu.path.split("/") if s]
        if any(sh in h for sh in ("ultipro.com", "rec.pro.ukg.net")):
            if seg:
                return f"{h}/{seg[0].lower()}"
        if any(sh in h for sh in ("successfactors.com", "sapsf.com", "sapsf.eu")):
            comp = (qs.get("company") or qs.get("career_company") or [""])[0].lower()
            if comp:
                return f"{h}/{comp}"
        if "paycomonline.net" in h and "portal" in seg:
            idx = seg.index("portal")
            if idx + 1 < len(seg):
                return f"{h}/{seg[idx + 1].lower()}"
        if "taleo.net" in h:
            org = (qs.get("org") or [""])[0].lower()
            if org:
                return f"{h}/{org}"
    return urlparse(url or page_url).netloc.lower()


def known_accounts():

    try:

        return json.load(open(ACCT_FILE, encoding="utf-8"))

    except Exception:

        return {}





def mark_account(host):

    d = known_accounts()

    d[host] = time.strftime("%Y-%m-%d %H:%M")

    try:

        json.dump(d, open(ACCT_FILE, "w", encoding="utf-8"))

    except Exception:

        pass





def mail_proof(e, since, wait=120, filter_str=""):

    """Newest email after `since` with a verify/activate link or a one-time code. Returns ("link", url), ("code", str) or None."""

    try:

        import fetch_verification_code as F

        res = F.poll_email(target_type="both", filter_str=filter_str, since_ts=since, timeout=min(wait, 120), poll_interval=6)

        if res.get("success"):

            if res.get("link"):

                return ("link", res["link"])

            if res.get("code"):

                return ("code", res["code"])

    except Exception:

        F = None

    import imaplib

    import email as em

    user, pw = e["ALERT_GMAIL_ADDRESS"], e["ALERT_GMAIL_APP_PASSWORD"].replace(" ", "")

    end = time.time() + wait

    while time.time() < end:

        M = imaplib.IMAP4_SSL("imap.gmail.com")

        M.login(user, pw)

        M.select("INBOX", readonly=True)

        typ, d = M.search(None, "SINCE", time.strftime("%d-%b-%Y", time.gmtime(since - 86400)))

        for i in reversed(d[0].split()[-15:]):

            msg = em.message_from_bytes(M.fetch(i, "(RFC822)")[1][0][1])

            try:

                if em.utils.parsedate_to_datetime(msg["Date"]).timestamp() < since - 30:

                    continue

            except Exception:

                continue

            head = ((msg.get("Subject") or "") + " " + (msg.get("From") or "")).lower()

            if re.search(r"job ?alert|new jobs|jobs for you|newsletter|linkedin|glassdoor|ziprecruiter", head) and not re.search(r"verif|confirm|activat|code", head):

                continue

            html = ""

            for part in msg.walk():

                if part.get_content_type() in ("text/plain", "text/html"):

                    html += part.get_payload(decode=True).decode("utf-8", "ignore")

            for link in re.findall(r"https?://[^\s\"'<>]+", html):

                link = link.replace("&amp;", "&")

                if re.search(r"verif|activat|confirm|validate|registration|token=", link, re.I) and not re.search(r"unsubscribe|privacy|terms", link, re.I):

                    M.logout()

                    return ("link", link)

            code = F.extract_code(F.extract_body(msg)) if F else None

            if code:

                M.logout()

                return ("code", code)

        M.logout()

        time.sleep(8)

    return None





def _vis(page, sel):

    out = [el for el in page.locator(sel).all() if el.is_visible()]

    if out:

        return out

    skip_f = re.compile(r"cookiebot|hcaptcha|recaptcha|arkose|funcaptcha|doubleclick|sitescout|googletagmanager", re.I)

    for f in page.frames:

        if f != page.main_frame and not f.is_detached() and not skip_f.search((f.name or "") + " " + (f.url or "")):

            try:

                out.extend([el for el in f.locator(sel).all() if el.is_visible()])

            except Exception:

                pass

    return out





def _is_oauth_el(el):

    try:

        t = (el.inner_text() or el.get_attribute("value") or el.get_attribute("aria-label") or el.get_attribute("title") or "").strip()

        return bool(OAUTH_BTN_RX.search(t))

    except Exception:

        return False


def _click_text(page, rx):

    targets = [page] + [f for f in page.frames if f != page.main_frame and not f.is_detached()]

    for t in targets:

        for role in ("link", "button"):

            try:

                loc = t.get_by_role(role, name=rx)

                for i in range(min(loc.count(), 8)):

                    el = loc.nth(i)

                    if el.is_visible() and not _is_oauth_el(el):

                        real_click(page, el)

                        page.wait_for_timeout(4000)

                        return True

            except Exception:

                pass

    return False





def fix_phone(page):
    """Phone boxes with a country flag / +1 prefix mask ignore fill(): type the digits key by key after the prefix."""
    for el in _vis(page, 'input[type="tel"], input[name*="phone" i], input[name*="mobile" i], input[id*="phone" i], input[id*="mobile" i]'):
        try:
            digits = re.sub(r"\D", "", el.input_value())
            if len(digits) < 10:
                el.click()
                el.press("Control+a")
                el.press("Delete")
                el.press_sequentially("7034597416", delay=40)
                el.press("Tab")
        except Exception:
            pass



def retype_inputs(page):

    """Type every filled text box again, key by key: some component libraries (UKG, ADP sdf-input) ignore a plain fill."""
    fix_phone(page)

    for el in _vis(page, 'input[type="text"], input[type="email"], input:not([type])'):

        try:

            val = el.input_value()

            if val and not val.startswith("+"):

                el.click()

                el.fill("")

                el.press_sequentially(val, delay=25)

                el.press("Tab")

        except Exception:

            pass

    page.wait_for_timeout(1500)





def _find_auth_btn(page, creating=False):
    """Find a visible non-OAuth submit/continue/create-account button on auth screens (incl. Taleo TBE arrow link)."""
    names = (
        r"^(create( an)?( new)? (account|profile)|register|sign ?up|continue|next|submit|save)\b"
        if creating else
        r"^(create( an)?( new)? (account|profile)|register|sign ?up|sign ?in|log ?in|login|continue|next|submit|save)\b"
    )
    name_rx = re.compile(names, re.I)
    targets = [page] + [f for f in page.frames if f != page.main_frame and not f.is_detached()]
    for t in targets:
        for sel in (
            'button, input[type="submit"], input[type="button"], [role="button"], ukg-button, sdf-button',
            'a.btn, a[aria-label*="next" i], a[aria-label*="continue" i], a[class*="arrow-nav-next"]',
        ):
            try:
                for el in t.locator(sel).all():
                    if not el.is_visible() or _is_oauth_el(el):
                        continue
                    txt = (el.inner_text() or el.get_attribute("value") or el.get_attribute("aria-label") or el.get_attribute("title") or "").strip()
                    if re.search(r"previous|back|cancel|forgot|show|hide|search", txt, re.I):
                        continue
                    if name_rx.search(txt):
                        return el
            except Exception:
                pass
    return None


def account_wall(page, user, pw, e, host, acct_k=None):

    """Page asks to sign in / create an account: create it, verify by e-mail (link or code), sign in. Returns a reason string or None."""

    acct_k = acct_k or host
    tried_signup = False

    for _ in range(7):

        if has_captcha(page):

            return "captcha blocks the form"

        txt_now = (page.inner_text("body") or "").lower()

        if "too many attempts were detected" in txt_now:

            return "UKG rate limit: too many attempts from this network"

        pwds = _vis(page, 'input[type="password"]')
        emails = [el for el in _vis(page, 'input[type="email"], input[name*="email" i], input[id*="email" i], input[name*="user" i], input[id*="user" i], input[name*="login" i]')
                  if (el.get_attribute("type") or "text").lower() not in ("checkbox", "radio", "hidden", "submit", "button")]
        is_auth_host = bool(re.search(r"signin-us\.(ukg|ultipro)|/u/(login|signup)|flowselection=true", page.url, re.I))

        if not pwds and not (emails and is_auth_host):

            if is_auth_host and _click_text(page, SIGNUP_RX):

                tried_signup = True

                continue

            return None

        creating = len(pwds) > 1 or tried_signup

        known = known_accounts()
        has_saved = (acct_k in known) or (acct_k == host and host in known)

        if not creating and not has_saved and _click_text(page, SIGNUP_RX):

            tried_signup = True

            continue

        # SuccessFactors Create Account privacy statement link
        try:
            priv_lnk = page.locator('a:has-text("data privacy statement"):visible, button:has-text("data privacy statement"):visible')
            if priv_lnk.count():
                real_click(page, priv_lnk.first)
                page.wait_for_timeout(2000)
                acc_b = page.locator('button:has-text("Accept"):visible, a:has-text("Accept"):visible')
                if acc_b.count():
                    real_click(page, acc_b.first)
                    page.wait_for_timeout(1500)
        except Exception:
            pass

        for el in emails:

            if not el.input_value():

                el.fill(user)

        for el in pwds:

            if not el.input_value():

                el.fill(pw)

        for sel, val in (('input[name*="first" i], input[id*="first" i], input[placeholder*="first" i], input[name*="fname" i], input[id*="fname" i]', "the applicant"),

                         ('input[name*="last" i], input[id*="last" i], input[placeholder*="last" i], input[name*="lname" i], input[id*="lname" i]', "<last-name>")):

            for el in _vis(page, sel):

                if not el.input_value():

                    el.fill(val)

        for el in _vis(page, 'input[type="checkbox"]'):

            try:

                lab = (el.evaluate("n => (n.closest('label')||n.parentElement).innerText") or "").lower()
                id_name = ((el.get_attribute("id") or "") + " " + (el.get_attribute("name") or "")).lower()
                is_mkt = bool(re.search(r"sms|text message|marketing|newsletter|promotion|campaign|contact me|future|updates|receive new job|hear more about|job alert|emailenabled", lab + " " + id_name))

                if el.is_checked() and is_mkt:

                    el.uncheck()

                elif not el.is_checked() and not is_mkt and re.search(r"agree|terms|privacy|consent|acknowledge", lab):

                    el.check()

            except Exception:

                pass

        sent = time.time()

        btn = _find_auth_btn(page, creating=creating)

        if not btn and creating and re.search(r"/u/login", page.url, re.I):

            btn = _find_auth_btn(page, creating=False)          # sign-up bounced back to the login page: account exists, sign in (Nov 20)

        if not btn:

            return "account wall without a usable button"

        real_click(page, btn)

        page.wait_for_timeout(6000)

        if has_captcha(page):

            return "captcha on account step"

        txt = page.inner_text("body").lower()

        if "too many attempts were detected" in txt:

            return "UKG rate limit: too many attempts from this network"

        if re.search(r"already (exist|registered|in use|have an account)|is taken|already been", txt):

            mark_account(acct_k)

            tried_signup = True

            _click_text(page, SIGNIN_RX)

            continue

        if re.search(r"verify your (e-?mail|account|identity)|verification (code|e-?mail|link)|confirm your (e-?mail|account)|check your (e-?mail|inbox)|sent (you )?an? (e-?mail|verification|code)|activation (link|e-?mail)|enter the (verification |security )?code", txt):

            hint = "ukg" if re.search(r"ukg|ultipro", page.url + host, re.I) else ("taleo" if "taleo" in page.url else host.split(".")[0])

            proof = mail_proof(e, sent, wait=120, filter_str=hint)

            if not proof:

                return "verification email did not arrive"

            kind, val = proof

            if kind == "link":

                page.goto(val, wait_until="domcontentloaded", timeout=60000)

                page.wait_for_timeout(5000)

            else:

                box = _vis(page, 'input[type="text"], input[type="tel"], input[type="number"], input:not([type])')

                if not box:

                    return "code box not found"

                box[0].fill(val)

                b2 = page.get_by_role("button", name=re.compile(r"verify|confirm|submit|continue|next", re.I))

                if b2.count():

                    real_click(page, b2.first)

                page.wait_for_timeout(5000)

            mark_account(acct_k)

            tried_signup = True

            if not _vis(page, 'input[type="password"]'):

                _click_text(page, SIGNIN_RX)

            continue

        if not _vis(page, 'input[type="password"]') and not (_vis(page, 'input[type="email"]') and re.search(r"signin-us\.(ukg|ultipro)|/u/(login|signup)", page.url, re.I)):

            mark_account(acct_k)

            return None

        if re.search(r"incorrect|invalid (password|credential|email)|wrong|not recogni[sz]ed|no account", txt) and tried_signup:

            return "sign-in rejected (existing account, password unknown)"

        mark_account(acct_k)

        if not creating:

            if _click_text(page, SIGNUP_RX):

                tried_signup = True

                continue

        tried_signup = True

        _click_text(page, SIGNIN_RX)

    return "account step did not complete"





def security_code(e, since, wait=150, portal_hint=None):

    """Greenhouse / ADP / other portals mail a 6-8 digit/character code before accepting the application. Returns it or None."""

    try:

        import fetch_verification_code as F

        if hasattr(F, "get_verification_code"):

            code = F.get_verification_code(filter_str=portal_hint or "", since_ts=since, timeout=min(wait, 120))

            if code:

                return code

    except ImportError:

        F = None

    except Exception:

        F = None

    import imaplib

    import email as em

    user, pw = e["ALERT_GMAIL_ADDRESS"], e["ALERT_GMAIL_APP_PASSWORD"].replace(" ", "")

    end = time.time() + wait

    since_ts = max(0, since - 86400)

    while time.time() < end:

        M = imaplib.IMAP4_SSL("imap.gmail.com")

        M.login(user, pw)

        M.select("INBOX", readonly=True)

        typ, d = M.search(None, "SINCE", time.strftime("%d-%b-%Y", time.gmtime(since_ts)))

        for i in reversed(d[0].split()[-12:]):

            msg = em.message_from_bytes(M.fetch(i, "(RFC822)")[1][0][1])

            subj = msg.get("Subject", "") or ""

            from_ = (msg.get("From") or "").lower()

            if not re.search(r"security code|verification code|verify|passcode|confirm your identity|one-time", subj, re.I) and not any(k in from_ for k in ("greenhouse", "adp", "vitas", "oracle")):

                continue

            if em.utils.parsedate_to_datetime(msg["Date"]).timestamp() < since - 30:

                continue

            if portal_hint:

                ph = str(portal_hint).lower()

                if "adp" in ph and "adp" not in from_ and "adp" not in subj.lower():

                    continue

                if "greenhouse" in ph and "greenhouse" not in from_ and "greenhouse" not in subj.lower():

                    continue

                if "oracle" in ph and "oracle" not in from_ and "oracle" not in subj.lower() and "identity" not in subj.lower():

                    continue

            if F:

                body_txt = F.extract_body(msg)

                code = F.extract_code(body_txt)

                if code:

                    M.logout()

                    return code

            body = ""

            for part in msg.walk():

                if part.get_content_type() in ("text/plain", "text/html"):

                    body += part.get_payload(decode=True).decode("utf-8", "ignore")

            # Numeric code first (e.g. ADP, Workday, etc.)

            num_m = re.search(r"(?:code|passcode)[^\d]{1,80}?([0-9]{6,8})\b", body, re.I)

            if num_m:

                M.logout()

                return num_m.group(1)

            # Alphanumeric code (Greenhouse) - exclude common English words

            m = re.search(r"(?:code|paste|passcode)[:\s]+([A-Za-z0-9]{8})\b", re.sub(r"<[^>]+>", " ", body), re.I)

            if m and m.group(1).lower() not in ("expires", "minutes", "seconds", "service", "services", "security"):

                M.logout()

                return m.group(1)

        M.logout()

        time.sleep(8)

    return None





def run_workday_subprocess(wd_url, resume, jd="", dry=True, headless=False):

    cmd = [

        sys.executable,

        os.path.join(ROOT, "tools", "apply_agent", "workday_apply.py"),

        "--url", wd_url,

        "--resume", resume,

    ]

    if jd:

        cmd.extend(["--jd", jd])

    if dry:

        cmd.append("--dry-run")

    if headless:

        cmd.append("--headless")

    try:

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

        stdout = proc.stdout.strip()

        for line in reversed(stdout.splitlines()):

            line = line.strip()

            if line.startswith("{") and line.endswith("}"):

                try:

                    return json.loads(line)

                except Exception:

                    pass

        s_idx = stdout.find("{")

        e_idx = stdout.rfind("}")

        if s_idx != -1 and e_idx != -1 and e_idx > s_idx:

            try:

                return json.loads(stdout[s_idx:e_idx + 1])

            except Exception:

                pass

        return {"channel": "workday", "url": wd_url, "outcome": "failed", "notes": f"workday subprocess no json: {stdout[-200:]} / {proc.stderr[-200:]}"}

    except Exception as ex:

        return {"channel": "workday", "url": wd_url, "outcome": "failed", "notes": f"workday subprocess error: {str(ex)[:200]}"}





def short_resume_name(path, limit=50):
    """Forms like Paylocity/ADP reject 'File name cannot exceed 50 characters'. If the PDF name is longer, upload a copy
    with a short name in the same folder (cover letters are looked up next to the resume). Same content, short name."""
    try:
        import hashlib, shutil
        base = os.path.basename(path)
        if len(base) <= limit or not os.path.exists(path):
            return path
        ext = os.path.splitext(base)[1]
        h = hashlib.md5(base.encode()).hexdigest()[:6]
        short = os.path.join(os.path.dirname(path), "Applicant_Name_Resume_" + h + ext)
        if not os.path.exists(short):
            shutil.copyfile(path, short)
        return short
    except Exception:
        return path


def apply(url, resume, jd="", dry=True, headless=False):

    if re.search(r"myworkday(jobs|site)\.com", url, re.I):

        return run_workday_subprocess(url, resume, jd, dry, headless)

    from playwright.sync_api import sync_playwright

    resume = short_resume_name(resume)  # Dec 16 2026: some forms reject file names over 50 chars

    e = env()

    pw_ = os.environ.get("APPLY_ACCOUNT_PASSWORD") or e.get("APPLY_ACCOUNT_PASSWORD")

    user = e["ALERT_GMAIL_ADDRESS"]

    md_path = os.path.join(ROOT, ".tmp", "base_resume.md")

    md = open(md_path, encoding="utf-8").read() if os.path.exists(md_path) else ""

    host = urlparse(url).netloc

    res = {"channel": "employer", "url": url, "stuck_questions": [], "answers": [], "notes": ""}

    delegate_to_workday = [None]

    with sync_playwright() as pwr:

        ctx = chrome_main.persistent(pwr, os.environ.get("APPLY_PROFILE_DIR") or os.path.join(HOME, "signup_profile"), headless=(headless or os.environ.get("APPLY_HEADLESS") == "1"), args=([f"--window-position={os.environ['APPLY_WINDOW_POS']}"] if os.environ.get("APPLY_WINDOW_POS") else []),

                                                     viewport={"width": 1280, "height": 950})

        ctx.set_default_timeout(8000)                         # a stuck field must fail fast, not hang for 30 s each

        deadline = time.time() + 300

        page = ctx.new_page()

        try:

            page.goto(url, wait_until="domcontentloaded", timeout=60000)

            page.wait_for_timeout(5000)

            if re.search(r"icims\.com/jobs/\d+(.*/login|/login)", url, re.I) and (re.search(r"403 forbidden|internal-employees", (page.inner_text("body") or "").lower() + " " + page.url.lower())):

                alt_u = re.sub(r"/login(\b|$|\?)", "/job\\1", url, flags=re.I)

                if alt_u != url:

                    page.goto(alt_u, wait_until="domcontentloaded", timeout=60000)

                    page.wait_for_timeout(5000)

            wait_loader(page, max_steps=12)

            for sel in ('#onetrust-accept-btn-handler', '#onetrust-reject-all-handler', '.onetrust-close-btn-handler', 'button#accept-recommended-btn-handler'):

                b = page.locator(sel)

                if b.count() and b.first.is_visible():

                    try:

                        b.first.click(timeout=2000)

                    except Exception:

                        pass

                    break

            for name in (r"accept( all)?( cookies)?", r"allow( all)?", r"reject all", r"got it", r"i agree", r"dismiss", r"ok"):

                b = page.get_by_role("button", name=re.compile(f"^{name}$", re.I))

                if b.count() and b.first.is_visible():

                    try:

                        b.first.click(timeout=2000)

                    except Exception:

                        pass

                    break

            def page_text():

                txts = [page.inner_text("body").lower()]

                for f in page.frames:

                    if f != page.main_frame and not f.is_detached():

                        try:

                            txts.append(f.inner_text("body").lower())

                        except Exception:

                            pass

                return " ".join(txts)

            if re.search(r"myworkday(jobs|site)\.com", page.url, re.I) or re.search(r"myworkday(jobs|site)\.com", url, re.I):

                delegate_to_workday[0] = page.url or url

            else:

                wd_links = page.locator("a[href*='myworkdayjobs.com'], a[href*='myworkdaysite.com']")

                if wd_links.count():

                    try:

                        href = wd_links.first.get_attribute("href")

                        if href:

                            delegate_to_workday[0] = href

                    except Exception:

                        pass

            low = page_text()

            if re.search(CLOSED, low) or "notfound=1" in page.url.lower():

                return {**res, "outcome": "closed", "notes": "posting closed"}

            if re.search(r"already (applied|submitted|completed (your |an |the )?application)", low) or "error=application_complete" in page.url.lower():

                return {**res, "outcome": "skipped", "notes": "already applied"}

            app = Gen(page, resume, jd, dry, md)

            app.tag = host.split(".")[0]

            def has_form():

                fs = app.scan()

                has_resume = any(f["type"] == "file" for f in fs)
                has_name = any(re.search(r"first.*name|last.*name|full.*name", f["label"], re.I) for f in fs)
                has_email = any(f["type"] == "email" or re.search(r"e-?mail", f["label"], re.I) for f in fs)
                has_phone = any(f["type"] == "tel" or re.search(r"phone|mobile|cell", f["label"], re.I) for f in fs)

                return (has_resume and (has_email or has_name)) or (has_name and (has_email or has_phone)) or (has_email and len(fs) >= 4)

            if not has_form():                                    # description page: open the form

                for _ in range(6):

                    page.wait_for_timeout(1000)

                    if has_form():

                        break

            if not has_form():                                    # Taleo privacy notice: I Confirm / I Accept opens the application
                try:
                    ic = page.locator('button:has-text("I Confirm"), input[value="I Confirm"], a:has-text("I Confirm"), button:has-text("I Accept"), input[value="I Accept"], a:has-text("I Accept")')
                    if ic.count() and ic.first.is_visible():
                        real_click(page, ic.first)
                        page.wait_for_timeout(5000)
                except Exception:
                    pass
            if not has_form():

                if has_captcha(page):

                    return {**res, "outcome": "stuck", "stuck_questions": ["captcha blocks the form"], "notes": "captcha blocks the form"}

                btn = find_apply(page)

                has_auth = bool(_vis(page, 'input[type="password"]')) or bool(re.search(r"signin-us\.(ukg|ultipro)|/u/(login|signup)|flowselection=true", page.url, re.I)) or bool(re.search(r"enter your phone number|one-time code|use email instead", page_text()))

                if btn is None and has_auth:

                    btn = page.locator("body")
                elif btn is None:
                    low_now = page_text()
                    if re.search(CLOSED, low_now):
                        return {**res, "outcome": "closed", "notes": "posting closed"}
                    if has_captcha(page):
                        return {**res, "outcome": "stuck", "stuck_questions": ["captcha blocks the form"], "notes": "captcha blocks the form"}
                    return {**res, "outcome": "stuck", "notes": "could not find an Apply button or any form"}

                before = len(ctx.pages)

                try:

                    btn.click(timeout=3000)

                except Exception:

                    real_click(page, btn)

                page.wait_for_timeout(4000)

                if "taleo.net" not in page.url.lower():

                    try:

                        page.wait_for_load_state("networkidle", timeout=8000)

                    except Exception:

                        pass

                wait_loader(page, max_steps=12)

                # RMK SuccessFactors "Apply now >>" opens a small dropdown with "Apply now" / "Start application" link
                try:
                    sub_rmk = page.locator('a[href*="/talentcommunity/apply/"]:visible')
                    if sub_rmk.count() and "apply" not in page.url.lower() and not has_form():
                        real_click(page, sub_rmk.first)
                        page.wait_for_timeout(4000)
                except Exception:
                    pass

                if len(ctx.pages) > before:                       # apply opened a new tab

                    page = ctx.pages[-1]

                    page.wait_for_load_state("domcontentloaded")

                    app.page = page

                    page.wait_for_timeout(4000)

            if re.search(r"myworkday(jobs|site)\.com", page.url, re.I):

                delegate_to_workday[0] = page.url

            elif not delegate_to_workday[0]:

                wd_links = page.locator("a[href*='myworkdayjobs.com'], a[href*='myworkdaysite.com']")

                if wd_links.count():

                    try:

                        href = wd_links.first.get_attribute("href")

                        if href:

                            delegate_to_workday[0] = href

                    except Exception:

                        pass

            seen, sub_try, code_try, retyped = {}, 0, 0, False

            for _ in range(14):

                if delegate_to_workday[0]:

                    break

                if time.time() > deadline:

                    raise W.Stuck("took longer than 5 minutes")

                # Dismiss modal dialogs if any (e.g. Dayforce Privacy Statement)

                try:

                    for d in page.locator('[role="dialog"]:visible, .modal:visible').all():

                        d_txt = (d.inner_text() or "").lower()

                        if re.search(r"privacy|policy|statement|consent|terms", d_txt):

                            for cb in d.locator('input[type="checkbox"], [role="checkbox"]').all():

                                try:

                                    if not cb.is_checked():

                                        cb.click()

                                except Exception:

                                    pass

                            save_btn = d.locator('button:has-text("Save"), button:has-text("Accept"), button:has-text("Agree"), button:has-text("I agree"), button:has-text("Continue")')

                            if save_btn.count() and save_btn.first.is_visible():

                                save_btn.first.click()

                                page.wait_for_timeout(3000)

                except Exception:

                    pass

                try:

                    ag = page.locator('sdf-button:has-text("Agree"), button:has-text("Agree"), [role="button"]:has-text("Agree"), sdf-button:has-text("Consent & Continue"), button:has-text("Consent & Continue")').filter(has_not_text="Disagree")

                    if ag.count() and ag.first.is_visible() and re.search(r"privacy (policy|notice|statement)", page.inner_text("body").lower()):

                        page.evaluate("""() => { const walk = n => { for (const el of n.querySelectorAll('*')) { if (el.scrollHeight > el.clientHeight + 20) el.scrollTop = el.scrollHeight; if (el.shadowRoot) walk(el.shadowRoot); } }; walk(document); }""")

                        page.wait_for_timeout(1000)

                        real_click(page, ag.first)

                        page.wait_for_timeout(2500)

                except Exception:

                    pass

                # Taleo privacy notice page: "I Confirm" / "I Accept" button before the application opens
                try:
                    ic = page.locator('button:has-text("I Confirm"), input[value="I Confirm"], a:has-text("I Confirm"), button:has-text("I Accept"), input[value="I Accept"], a:has-text("I Accept")')
                    if ic.count() and ic.first.is_visible() and re.search(r"privacy (notice|statement|agreement)", page.inner_text("body").lower()):
                        real_click(page, ic.first)
                        page.wait_for_timeout(4000)
                except Exception:
                    pass
                # ADP verification code destination picker ("Where would you like to receive a verification code?")
                try:
                    wfn_radio = page.locator('#emailIdentifierId, wfn-radio-button[value="EMAIL"]')
                    if wfn_radio.count() and wfn_radio.first.is_visible():
                        real_click(page, wfn_radio.first)
                        page.wait_for_timeout(1000)
                        send_btn = page.locator('#recruitment_login_guestLogin, sdf-button[aria-label="Send"], sdf-button:has-text("Send"), button:has-text("Send")')
                        if send_btn.count() and send_btn.first.is_visible():
                            real_click(page, send_btn.first)
                            page.wait_for_timeout(4000)
                except Exception as ex:
                    if os.environ.get("WD_TRACE"):
                        print(f"[TRACE] ADP picker exception: {ex}")

                # ADP Workforce Now draft application ("Saved for Later")
                try:
                    cya = page.locator('a:has-text("Complete Your Application"), button:has-text("Complete Your Application"), [role="button"]:has-text("Complete Your Application")')
                    if cya.count() and cya.first.is_visible():
                        real_click(page, cya.first)
                        page.wait_for_timeout(5000)
                        continue
                except Exception:
                    pass

                # Infosys resume extraction modal
                try:
                    imp = page.locator('button:has-text("Import fields"), [role="button"]:has-text("Import fields"), a:has-text("Import fields"), input[value*="Import fields"]')
                    if imp.count() and imp.first.is_visible():
                        real_click(page, imp.first)
                        page.wait_for_timeout(3000)
                        continue
                except Exception:
                    pass

                low = page.inner_text("body").lower()

                if re.search(r"already (applied|submitted|completed (your |an |the )?application)", low) or "error=application_complete" in page.url.lower():

                    return {**res, "outcome": "skipped", "notes": "already applied"}

                has_err = bool(re.search(r"please correct the errors|please complete all required", low))

                if sub_try and re.search(DONE, low) and not has_err:

                    app.shot("done")

                    return {**res, "outcome": "applied", "notes": f"submitted on {host} by script"}

                upload_trigger = page.locator('.uploadResumeTriggerFile, a:has-text("Upload Resume"), button:has-text("Upload Resume"), a:has-text("Upload CV"), button:has-text("Upload CV")')

                if os.environ.get("WD_TRACE"):

                    print(f"[TRACE] loop page.url={page.url} upload_trigger={upload_trigger.count()} pwds={page.locator('input[type=\"password\"]:visible').count()}")

                if not app.uploaded and upload_trigger.count() and upload_trigger.first.is_visible():

                    uploaded_ok = False
                    try:

                        with page.expect_file_chooser(timeout=4000) as fc_info:

                            upload_trigger.first.click()

                        fc_info.value.set_files(resume)
                        uploaded_ok = True

                    except Exception:

                        # Taleo TBE "Upload File" modal opens first; click "Local Device" inside it or close modal
                        try:
                            ld = page.locator('a:has-text("Local Device"):visible, button:has-text("Local Device"):visible')
                            if ld.count():
                                try:
                                    with page.expect_file_chooser(timeout=5000) as fc2:
                                        ld.first.click()
                                    fc2.value.set_files(resume)
                                    uploaded_ok = True
                                except Exception:
                                    pass
                            if not uploaded_ok:
                                cl_btn = page.locator('[role="dialog"] button:has-text("Close"):visible, .modal button:has-text("Close"):visible, .modal a:has-text("Close"):visible')
                                if cl_btn.count():
                                    cl_btn.first.click()
                        except Exception:
                            pass

                    if uploaded_ok:
                        app.uploaded = True
                        page.wait_for_timeout(3000)
                        cont_btn = page.locator('#uploadFileResume, button:has-text("Continue"):visible, a:has-text("Continue"):visible, .modal button:has-text("Save"):visible')
                        if cont_btn.count():
                            cont_btn.first.click()
                            page.wait_for_timeout(4000)
                        continue

                if _vis(page, 'input[type="password"]') or re.search(r"signin-us\.(ukg|ultipro)|/u/(login|signup)|flowselection=true", page.url, re.I):

                    fs = app.scan()

                    has_app_fields = any(re.search(r"first name|last name|(street|home|mailing|address line)|phone|current.*title|company|resume", f["label"], re.I) for f in fs)

                    if has_app_fields and _vis(page, 'input[type="password"]'):

                        for pw_el in _vis(page, 'input[type="password"]'):

                            if not pw_el.input_value():

                                pw_el.fill(pw_)

                    else:

                        why = account_wall(page, user, pw_, e, host, acct_key(url, page.url))

                        if why:

                            return {**res, "outcome": "stuck", "notes": f"sign-in/account step: {why}", "stuck_questions": [why]}

                        page.wait_for_timeout(3000)

                        continue

                # ApplicantPro / iSolved defaults to Phone SMS OTP; switch to Email OTP if "Use email instead" exists
                try:
                    use_em = page.locator('a:has-text("Use email instead"):visible, button:has-text("Use email instead"):visible')
                    if use_em.count() and re.search(r"enter your phone number|one-time code", low):
                        real_click(page, use_em.first)
                        page.wait_for_timeout(2500)
                        continue
                except Exception:
                    pass

                has_otp_boxes = bool(page.locator('input[aria-label*="Digit 1" i]:visible, input[autocomplete="one-time-code"]:visible').count())
                has_send_code = False
                if not has_otp_boxes:
                    try:
                        for sc_b in page.locator('button:visible, input[type="submit"]:visible, input[type="button"]:visible').all()[:25]:
                            sc_txt = ((sc_b.inner_text() if sc_b.evaluate("e => e.tagName") != "INPUT" else sc_b.get_attribute("value")) or "").strip()
                            if re.match(r"^send\b.*code", sc_txt, re.I):
                                has_send_code = True
                                break
                    except Exception:
                        pass

                if not has_send_code and (has_otp_boxes or (re.search(CODE_ASK, low) and not re.search(r"we'?ll send a one-time code|enter your e-?mail", low) and (not re.search(r"first name.{0,40}last name", low, re.S) or re.search(r"enter the verification code|see the code in your inbox", low)))) and page.locator("input:visible").count():

                    if code_try >= 2:

                        if os.environ.get("WD_TRACE"):

                            app.shot("codebad")

                            print("[TRACE] code rejected:", page.url[:90], "|", low[:500].replace(chr(10), " | ").encode("ascii", "replace").decode())

                        raise W.Stuck("security code was not accepted")

                    code_try += 1

                    hint = ("adp" if "adp" in host.lower() or "adp" in page.url.lower()
                            else "ukg" if re.search(r"ukg|ultipro", host + page.url, re.I)
                            else "isolved" if re.search(r"applicantpro|isolved|applicantlist", host + page.url, re.I)
                            else "taleo" if "taleo" in page.url.lower()
                            else "greenhouse" if "greenhouse" in page.url.lower()
                            else "oracle" if "oracle" in host.lower() or "oracle" in page.url.lower()
                            else host.split(".")[0])

                    code = security_code(e, time.time() - 240, portal_hint=hint)

                    if not code:

                        if os.environ.get("WD_TRACE"):

                            app.shot("nocode")

                            print("[TRACE] code page:", page.url[:100], "|", low[:400].replace(chr(10), " | ").encode("ascii", "replace").decode())

                        raise W.Stuck("security code email did not arrive")

                    digit_boxes = page.locator('input[aria-label*="Digit" i]:visible, input[maxlength="1"]:visible')
                    boxes = digit_boxes if digit_boxes.count() >= len(code) else page.locator('[role="dialog"] input:visible, sdf-dialog input:visible, sdf-modal input:visible, .modal input:visible')
                    if not boxes.count():
                        boxes = page.locator('input[type="text"]:visible, input:not([type]):visible')
                        top = []
                        for i in range(boxes.count()):    # inputs a modal covers cannot be clicked
                            try:
                                if boxes.nth(i).evaluate("n => {const r=n.getBoundingClientRect(); const t=document.elementFromPoint(r.x+r.width/2, r.y+r.height/2); return t===n || n.contains(t);}"):
                                    top.append(i)
                            except Exception:
                                pass
                        if top:
                            boxes = boxes.nth(top[0]) if len(top) == 1 else boxes

                    if boxes.count() >= len(code):                # one box per character

                        for i, ch in enumerate(code):

                            boxes.nth(i).fill(ch)

                    else:

                        boxes.first.click()
                        boxes.first.press_sequentially(code, delay=60)

                    page.wait_for_timeout(500)

                    v_clicked = False
                    for vb in page.locator('sdf-button:has-text("Verify"), button:has-text("Verify"), [role="button"]:has-text("Verify")').all():
                        try:
                            if vb.is_visible():
                                real_click(page, vb)
                                v_clicked = True
                                page.wait_for_timeout(4000)
                                break
                        except Exception:
                            pass

                    if not v_clicked:
                        btns = [b for b in app.buttons() if b["text"] and not SKIP_BTN.search(b["text"])]
                        c_btn = next((b for b in btns if re.search(r"^(continue|verify|submit|next|confirm|log in|sign in)\b", b["text"], re.I)), None)
                        if c_btn:
                            app.click_btn(c_btn)
                            v_clicked = True

                    if not v_clicked:
                        for b in page.locator('button:has-text("Continue"), [role="button"]:has-text("Continue"), button:has-text("Verify"), [role="button"]:has-text("Verify"), sdf-button:has-text("Continue"), sdf-button:has-text("Verify")').all():
                            try:
                                if b.is_visible():
                                    b.click()
                                    break
                            except Exception:
                                pass

                    page.wait_for_timeout(4000)

                    continue

                wait_loader(page, max_steps=30)
                if has_captcha(page):
                    raise W.Stuck("captcha blocks the form")
                low = page_text()
                if re.search(CLOSED, low):
                    return {**res, "outcome": "closed", "notes": "posting closed"}

                # SuccessFactors collapses form sections by default; expand before scanning/filling
                try:
                    exp_all = page.locator('a[id$=":_expandAllSections"]:visible, a:has-text("Expand all sections"):visible')
                    if exp_all.count() and page.locator('button.rcmFormSectionTopBar[aria-expanded="false"]:visible').count():
                        real_click(page, exp_all.first)
                        page.wait_for_timeout(1500)
                except Exception:
                    pass

                try:                                            # saashr/Kronos: "Use my resume" parse stalls on "Hold tight..."; type it in instead (Nov 20)
                    tim = page.locator('button:has-text("Type it in myself"):visible')
                    if tim.count() and not _vis(page, 'input[name="first_name"], input[name*="first" i]'):
                        real_click(page, tim.first)
                        page.wait_for_timeout(3000)
                except Exception:
                    pass

                app.unanswered = []

                app.fill_all()

                if tick_consent(page):

                    page.wait_for_timeout(800)

                sig = "|".join(sorted(f["label"][:30] for f in app.scan()))

                seen[sig] = seen.get(sig, 0) + 1

                if seen[sig] == 3 and app.errors() and not retyped:

                    retyped = True

                    retype_inputs(page)

                if seen[sig] >= 2:                              # Paycom 'Getting You Started' drag puzzle etc. (Nov 8: 38 of 60 stuck cases)
                    try:
                        _cap = page.inner_text("body").lower()
                    except Exception:
                        _cap = ""
                    if re.search(r"drag the correct item|fits the pattern|captcha|verify you are human|i am not a robot|i'm not a robot", _cap) and not assist_wait(page):
                        raise W.Stuck("captcha blocks the form")

                if seen[sig] > 3:

                    if os.environ.get("WD_TRACE"):

                        open(os.path.join(ROOT, ".tmp", "stuck_dom.html"), "w", encoding="utf-8").write(page.content())

                    raise W.Stuck("form will not advance: " + ("; ".join(app.errors())[:200] or "no error shown") +

                                  (" | unanswered: " + "; ".join(app.unanswered[:4]) if app.unanswered else ""))

                btns = [b for b in app.buttons() if b["text"] and not SKIP_BTN.search(b["text"]) and not OAUTH_BTN_RX.search(b["text"])]
                if "draft application was saved" in low:
                    btns = [b for b in btns if b["text"].strip().lower() != "save"]

                modal_btns = [b for b in btns if b.get("inModal")]

                for b_pool in ([modal_btns, btns] if modal_btns else [btns]):
                    final = next((b for b in b_pool if FINAL.search(b["text"])), None)
                    nxt = next((b for b in b_pool if NEXT.search(b["text"])), None)
                    entry = next((b for b in b_pool if ENTRY.search(b["text"])), None)
                    if not final and has_form():
                        app_submit = next((b for b in b_pool if re.match(r"^apply( now)?\W*$", b["text"], re.I)), None)
                        if app_submit and (nxt is None or nxt["text"].strip().lower() in ("save", "accept")):
                            final = app_submit
                    if not final and _vis(page, 'input[type="password"]'):
                        # saashr/Kronos guest apply: "existing account with this email, enter your password" dialog whose button is
                        # the real submit; the form's own Continue behind it would otherwise be clicked in a loop (Nov 20)
                        pw_apply = [b for b in b_pool if re.match(r"^apply( now)?\W*$", b["text"], re.I)]
                        if pw_apply:
                            final = pw_apply[-1]
                    pick = final or nxt or entry
                    if pick:
                        break

                if not pick:

                    page.wait_for_timeout(3000)

                    btns = [b for b in app.buttons() if b["text"] and not SKIP_BTN.search(b["text"]) and not OAUTH_BTN_RX.search(b["text"])]
                    modal_btns = [b for b in btns if b.get("inModal")]
                    for b_pool in ([modal_btns, btns] if modal_btns else [btns]):
                        final = next((b for b in b_pool if FINAL.search(b["text"])), None)
                        nxt = next((b for b in b_pool if NEXT.search(b["text"])), None)
                        entry = next((b for b in b_pool if ENTRY.search(b["text"])), None)
                        pick = final or nxt or entry
                        if not pick and has_form():
                            app_submit = next((b for b in b_pool if re.match(r"^apply( now)?\W*$", b["text"], re.I)), None)
                            if app_submit:
                                final = app_submit
                                pick = final
                        if pick:
                            break

                if not pick and not retyped:

                    retyped = True

                    retype_inputs(page)

                    btns = [b for b in app.buttons() if b["text"] and not SKIP_BTN.search(b["text"]) and not OAUTH_BTN_RX.search(b["text"])]
                    modal_btns = [b for b in btns if b.get("inModal")]
                    for b_pool in ([modal_btns, btns] if modal_btns else [btns]):
                        final = next((b for b in b_pool if FINAL.search(b["text"])), None)
                        nxt = next((b for b in b_pool if NEXT.search(b["text"])), None)
                        entry = next((b for b in b_pool if ENTRY.search(b["text"])), None)
                        pick = final or nxt or entry
                        if not pick and has_form():
                            app_submit = next((b for b in b_pool if re.match(r"^apply( now)?\W*$", b["text"], re.I)), None)
                            if app_submit:
                                final = app_submit
                                pick = final
                        if pick:
                            break

                if not pick:

                    if has_captcha(page) or (re.search(r"captcha|verify you are human|drag the|select all", low) and not assist_wait(page)):

                        raise W.Stuck("captcha blocks the form")

                    if os.environ.get("WD_TRACE"):

                        print("[TRACE] no-button page:", page.url[:100], "|", page.inner_text("body")[:500].replace(chr(10), " | ").encode("ascii", "replace").decode())

                    if os.environ.get("WD_TRACE"):

                        app.shot("nobtn")

                        print("[TRACE] fields:", [(f["label"][:30], f.get("type"), f.get("required"), f.get("value", "")) for f in app.scan()][:8], "unanswered:", app.unanswered[:4])

                        open(os.path.join(ROOT, ".tmp", "stuck_dom.html"), "w", encoding="utf-8").write(page.content())

                    raise W.Stuck("no Submit/Next button found; buttons: " + ", ".join(b["text"][:20] for b in btns[:6]))

                if final and dry:

                    if app.unanswered:

                        raise W.Stuck("could not answer: " + "; ".join(app.unanswered[:5]))

                    app.shot("review")

                    return {**res, "outcome": "ready", "notes": "dry run: filled the form, not submitted"}

                if final and app.unanswered:

                    raise W.Stuck("could not answer: " + "; ".join(app.unanswered[:5]))

                if final:

                    sub_try += 1

                    sent = time.time()

                app.click_btn(pick)

                if final:

                    for _ in range(4):

                        low = page.inner_text("body").lower()

                        if re.search(DONE, low) or re.search(CODE_ASK, low):

                            break

                        page.wait_for_timeout(3000)

                    if re.search(r"captcha|verify you are human", low) and not re.search(DONE, low) and not assist_wait(page):

                        raise W.Stuck("captcha blocks the submit")

                else:

                    page.wait_for_timeout(3000)

            if not delegate_to_workday[0]:

                raise W.Stuck("too many steps")

        except W.Stuck as s:

            save_stuck_case(page, url, str(s))

            return {**res, "outcome": "stuck", "stuck_questions": [str(s)[:200]], "notes": str(s)[:300]}

        except Exception as ex:

            try:

                page.screenshot(path=os.path.join(SHOTS, "gen_error.png"))

            except Exception:

                pass

            return {**res, "outcome": "failed", "notes": f"script error: {str(ex)[:200]}"}

        finally:

            ctx.close()

    if delegate_to_workday[0]:

        return run_workday_subprocess(delegate_to_workday[0], resume, jd, dry, headless)

    return res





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

