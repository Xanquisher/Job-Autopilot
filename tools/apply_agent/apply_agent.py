"""
Auto-apply agent (runs on the applicant's desktop): fills a job application in a dedicated Chrome window.

Answers come ONLY from tools/jobs_v2/applicant_profile.yaml (facts / legal) and the resume (open-ended
questions, real experience only). When a required question isn't covered, the agent stops and reports it
as "stuck" instead of guessing.

Safety: unless --submit is given, a code-level guard blocks every click on a Submit-type button and any
Enter key press, so a dry run can never send an application, whatever the AI decides.

    C:/Users/<you>/job_agent/venv/Scripts/python.exe tools/apply_agent/apply_agent.py \
        --url https://jobs.lever.co/... --company Sophos --title "Network Engineer" --resume path.pdf [--jd jd.txt]
"""
import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime

# keep application data local: no browser-use telemetry / cloud sync
os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
os.environ.setdefault("BROWSER_USE_CLOUD_SYNC", "false")

from browser_use import Agent, BrowserProfile  # noqa: E402
from browser_use.agent.views import ActionResult  # noqa: E402
from browser_use.llm.openai.chat import ChatOpenAI  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROFILE = os.path.join(ROOT, "tools", "jobs_v2", "applicant_profile.yaml")
BASE_RESUME = os.path.join(ROOT, ".tmp", "base_resume.md")
COVER = os.path.join(ROOT, ".tmp", "cover_letter_generic.md")
AGENT_HOME = r"C:/Users/<you>\job_agent"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
from typing import Literal  # noqa: E402
from pydantic import BaseModel  # noqa: E402


class QA(BaseModel):
    question: str
    answer: str


class ApplyReport(BaseModel):
    """What the agent must return when it finishes (browser-use structured output)."""
    status: Literal["ready_to_submit", "submitted", "stuck", "failed"]
    stuck_questions: list[str] = []
    answers_given: list[QA] = []
    notes: str = ""


SUBMIT_TEXT = re.compile(r"\bsubmit\b|send application|complete application|finish application", re.I)


def load_env():
    env = {}
    for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


class NvidiaChat(ChatOpenAI):
    """NVIDIA NIM model with "thinking" switched off. With thinking on, Nemotron spends the reply on reasoning
    and its output often fails browser-use's schema; off, it answers a 4.6K-token agent prompt in ~1 s
    (tested Oct 17 2026; GLM-5.3 took 24 s and returned nothing under load)."""

    def get_client(self):
        client = super().get_client()
        create = client.chat.completions.create
        if not getattr(create, "_no_thinking", False):
            async def no_thinking(*a, **k):
                k.setdefault("extra_body", {})["chat_template_kwargs"] = {"enable_thinking": False}
                return await create(*a, **k)
            no_thinking._no_thinking = True
            client.chat.completions.create = no_thinking
        return client


class GuardedAgent(Agent):
    """Agent whose clicks on Submit-type buttons are blocked in code unless allow_submit=True."""

    MAX_TRIES_PER_FIELD = 3

    def __init__(self, *a, allow_submit=False, **k):
        super().__init__(*a, **k)
        self.allow_submit = allow_submit
        self.blocked = []
        self.field_tries = {}

    async def multi_act(self, actions):
        # browser-use drops actions queued after a navigate ("terminates sequence"), which skipped the
        # code prefill: run a navigate + follow-up batch one action at a time instead
        if len(actions) > 1 and "navigate" in actions[0].model_dump(exclude_unset=True):
            results = []
            for a in actions:
                results += await self.multi_act([a])
            return results
        # Loop breaker in code: the model ignored "max 2 tries" and retyped Lever's Location box 14 times (Oct 17)
        for a in actions:
            data = a.model_dump(exclude_unset=True)
            name = next(iter(data), "")
            params = data.get(name) or {}
            if name == "input" and isinstance(params, dict) and params.get("index") is not None:
                n = self.field_tries[params["index"]] = self.field_tries.get(params["index"], 0) + 1
                if n > self.MAX_TRIES_PER_FIELD:
                    return [ActionResult(error=f"Field {params['index']} was already attempted {n - 1} times. Leave it "
                                               "as it is, do not touch it again, and continue with the other fields.")]
        if not self.allow_submit:
            try:
                smap = await self.browser_session.get_selector_map()
            except Exception:
                smap = {}
            for a in actions:
                data = a.model_dump(exclude_unset=True)
                name = next(iter(data), "")
                params = data.get(name) or {}
                if "click" in name:
                    node = smap.get(params.get("index")) if isinstance(params, dict) else None
                    label, is_link = "", False
                    if node is not None:
                        attrs = getattr(node, "attributes", {}) or {}
                        is_link = (getattr(node, "tag_name", "") or "").lower() == "a"   # links open pages, never submit
                        # visible label only: class names like "template-btn-submit" are not what the button says
                        label = " ".join([node.get_all_children_text() or ""] +
                                         [str(attrs.get(k, "")) for k in ("value", "aria-label", "title")])
                    if not is_link and SUBMIT_TEXT.search(label):
                        self.blocked.append(label.strip()[:120])
                        return [ActionResult(is_done=True, success=True,
                                             extracted_content="DRY RUN GUARD: stopped at the final submit button. "
                                                               "Report status ready_to_submit.")]
                if name == "send_keys" and "enter" in json.dumps(params).lower():
                    return [ActionResult(error="DRY RUN GUARD: Enter key is blocked (it could submit the form).")]
        return await super().multi_act(actions)


RULES = """You are applying to a job on behalf of the applicant. You fill the online application form.

ABSOLUTE RULES
1. Factual, legal and personal answers (name, contact, address, work authorization, sponsorship, salary, start
   date, relocation, travel, EEO, how-did-you-hear, education, GPA, certifications, employment history) come ONLY
   from the PROFILE below. Never invent or guess them. Use the profile's exact values.
   - "Job title" fields in employment-history sections use profile current_title (the OFFICIAL title).
   - Sponsorship questions: read the exact wording. "Require sponsorship now / to start?" -> require_sponsorship_now.
     "Now OR IN THE FUTURE?" -> require_sponsorship_future. If there is a comment box, paste sponsorship_explanation.
2. Open-ended questions ("Why this company?", "Describe your experience with X"): write a truthful answer from
   the RESUME only, under 150 words unless a minimum is stated. No invented numbers, years, tools or certifications.
3. If a REQUIRED question cannot be answered from the profile or resume (or the profile value is TODO), do NOT
   guess: skip it and add it to stuck_questions. Optional questions you can't answer: leave blank.
4. Upload the resume file given in the task wherever a resume/CV upload exists. Do not use "autofill from LinkedIn"
   or sign in with LinkedIn/Google. Do not create accounts unless the task says you may.
5. If you hit a CAPTCHA, a login wall, or an account-creation requirement, stop and report status "stuck".
6. Never click Submit / Send unless the task explicitly says SUBMIT=YES.
7. Standard fields (name, email, phone, links, current company) were already filled by code before you started:
   check them, don't retype them.
8. Autocomplete / suggestion fields (e.g. Location, School): type the value, wait 1 second, then click the
   first matching suggestion. If that fails twice, leave the field as typed and move on: never retry one field
   more than twice, and never use JavaScript to force values.
9. Work efficiently: fill several fields per step, and go through the form top to bottom only once.

When the form is fully filled (or you are stuck), call done with the report: status (ready_to_submit /
submitted / stuck / failed), stuck_questions (exact question texts), answers_given (every question you
answered and the answer), notes.
"""


def form_url(url):
    """Open the application form directly (skips a slow AI step): Lever /apply, Ashby /application."""
    if "jobs.lever.co" in url and not url.rstrip("/").endswith("/apply"):
        return url.split("?")[0].rstrip("/") + "/apply"
    if "jobs.ashbyhq.com" in url and "/application" not in url:
        return url.split("?")[0].rstrip("/") + "/application"
    return url


def prefill_js(p):
    """Fill the standard fields by code (seconds, no AI): matched by field name / id / label / placeholder.
    Uses the native value setter + input/change events so React-based forms (Greenhouse, Ashby) register it."""
    ident = p["identity"]
    full = " ".join(x for x in (ident["legal_first_name"], ident["legal_last_name"]) if x)
    pairs = [
        (r"^(full.?name|name|candidate.?name|_systemfield_name)$|full name", full),
        (r"first.?name|given.?name", ident["legal_first_name"]),
        (r"last.?name|family.?name|surname", ident["legal_last_name"]),
        (r"preferred.?name", ident["preferred_name"]),
        (r"e-?mail", ident["email"]),
        (r"phone|mobile", ident["phone"]),
        (r"linkedin", ident["linkedin"]),
        (r"github", ident["github"]),
        (r"current.?(company|employer)|^org$|organization", p["experience_and_education"]["current_employer"]),
    ]
    rules = json.dumps([[pat, val] for pat, val in pairs if val])
    return """(() => {
  const rules = %s.map(([p, v]) => [new RegExp(p, 'i'), v]);
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const filled = [];
  for (const el of document.querySelectorAll('input[type=text], input[type=email], input[type=tel], input[type=url], input:not([type])')) {
    if (el.value || el.disabled || el.readOnly || el.offsetParent === null) continue;
    const lab = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : null;
    const keys = [el.name, el.id, el.getAttribute('aria-label'), el.placeholder, lab && lab.innerText,
                  el.closest('label') && el.closest('label').innerText].filter(Boolean);
    if (keys.some(k => /location|city|address/i.test(k))) continue;   // autocomplete widgets: left to the agent
    for (const [re, v] of rules) {
      if (keys.some(k => re.test(String(k).trim()))) {
        setter.call(el, v);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        filled.push(keys[0] + '=' + v);
        break;
      }
    }
  }
  return 'prefilled: ' + filled.join('; ');
})()""" % rules


async def apply(url, company, title, resume_pdf, jd="", submit=False, model="nvidia/nemotron-3-super-120b-a12b", max_steps=40,
                time_limit=600):
    import yaml
    env = load_env()
    profile = open(PROFILE, encoding="utf-8").read()
    resume = open(BASE_RESUME, encoding="utf-8").read()
    cover = open(COVER, encoding="utf-8").read()
    # NVIDIA free tier (doesn't train on inputs). Tested Oct 17 2026: glm-5.3 and nemotron-3-super answer for this
    # account; kimi-k2.6 / mistral-large are listed but return 404 "Not found for account".
    # No fallback model: browser-use stays on the fallback for the rest of the run after one 502, and nemotron's
    # output often fails browser-use's schema (Oct 17 test). Retrying GLM on 502 works better.
    llm = NvidiaChat(model=model, base_url="https://integrate.api.nvidia.com/v1", api_key=env["NVIDIA_API_KEY"],
                     temperature=0.1, dont_force_structured_output=True, add_schema_to_system_prompt=True,
                     timeout=120, max_retries=6)
    url = form_url(url)
    initial = [{"navigate": {"url": url, "new_tab": False}},
               {"evaluate": {"code": prefill_js(yaml.safe_load(profile))}}]
    task = (f"Apply to the job '{title}' at {company}. Application page: {url}\n"
            f"Resume file to upload: {resume_pdf}\n"
            f"SUBMIT={'YES' if submit else 'NO (dry run: fill everything, then stop at the final submit button)'}\n\n"
            f"PROFILE (YAML):\n{profile}\n\nRESUME (text):\n{resume}\n\n"
            f"COVER LETTER (use only if there is a cover-letter field; replace 'this opportunity' with the role "
            f"and company):\n{cover}\n\nJOB DESCRIPTION (for open-ended answers):\n{jd[:4000]}")
    browser = BrowserProfile(executable_path=CHROME, user_data_dir=os.path.join(AGENT_HOME, "chrome_profile"),
                             headless=False, keep_alive=True)   # kept open so the filled form can be recorded
    agent = GuardedAgent(task=task, llm=llm, browser_profile=browser, available_file_paths=[resume_pdf],
                         extend_system_message=RULES, use_vision=False, allow_submit=submit,
                         initial_actions=initial, directly_open_url=False, output_model_schema=ApplyReport,
                         save_conversation_path=os.path.join(AGENT_HOME, "logs", "conversations"),
                         max_failures=4, llm_timeout=60)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{company}_{title}")[:60]
    history, result = None, None
    try:
        history = await asyncio.wait_for(agent.run(max_steps=max_steps), timeout=time_limit)
    except asyncio.TimeoutError:
        # Too slow: park it for the applicant rather than burning the night on one form
        result = {"status": "stuck", "stuck_questions": [], "notes": f"timed out after {time_limit // 60} min"}
    if result is None:
        report = getattr(history, "structured_output", None)
        if report is not None:
            result = report.model_dump()
        else:
            final = history.final_result() or ""
            m = re.search(r"\{.*\}", final, re.S)
            try:
                result = json.loads(m.group(0)) if m else {"status": "failed", "notes": final[:500]}
            except ValueError:
                result = {"status": "failed", "notes": final[:500]}
    # Record exactly what is in the form (every question + value) and a full-page screenshot, for review
    shots = os.path.join(AGENT_HOME, "logs", "shots")
    os.makedirs(shots, exist_ok=True)
    try:
        page = await agent.browser_session.get_current_page()
        result["form_values"] = json.loads(await page.evaluate(FORM_DUMP_JS))
        result["screenshot"] = os.path.join(shots, f"{stamp}_{tag}.png")
        await agent.browser_session.take_screenshot(path=result["screenshot"], full_page=True)
    except Exception as e:
        result["record_error"] = f"{type(e).__name__}: {e}"[:200]
    try:
        await agent.browser_session.kill()
    except Exception:
        pass
    result.update(blocked_submit_clicks=agent.blocked, steps=agent.state.n_steps,
                  url_at_end=(history.urls() or [""])[-1] if history else "", model=model,
                  at=datetime.now().isoformat(timespec="seconds"))
    return result


# Every field on the page with its label and current value (radio/checkbox: only checked ones)
FORM_DUMP_JS = r"""() => {
  const out = [];
  const labelOf = el => {
    const l = el.id ? document.querySelector('label[for="' + CSS.escape(el.id) + '"]') : null;
    const t = (l && l.innerText) || (el.closest('label') && el.closest('label').innerText) ||
      el.getAttribute('aria-label') || el.placeholder || el.name || '';
    const q = el.closest('li, .application-question, .field, fieldset, [class*="question"]');
    return ((q && q.innerText.split('\n')[0]) || t).trim().slice(0, 160);
  };
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button'].includes(type) || el.offsetParent === null && type !== 'file') continue;
    let v;
    if (type === 'radio' || type === 'checkbox') { if (!el.checked) continue; v = (el.closest('label') && el.closest('label').innerText.trim()) || el.value; }
    else if (type === 'file') v = el.files && el.files.length ? 'FILE: ' + el.files[0].name : '';
    else if (el.tagName === 'SELECT') v = el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : '';
    else v = el.value;
    out.push({question: labelOf(el), value: String(v || '').slice(0, 400), required: el.required});
  }
  return JSON.stringify(out);
}"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--company", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--resume", required=True)
    ap.add_argument("--jd", help="file with the job description")
    ap.add_argument("--submit", action="store_true", help="actually submit (default: dry run, guarded)")
    ap.add_argument("--model", default="nvidia/nemotron-3-super-120b-a12b")
    a = ap.parse_args()
    jd = open(a.jd, encoding="utf-8").read() if a.jd else ""
    os.makedirs(os.path.join(AGENT_HOME, "logs"), exist_ok=True)
    res = asyncio.run(apply(a.url, a.company, a.title, os.path.abspath(a.resume), jd, a.submit, a.model))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    with open(os.path.join(AGENT_HOME, "logs", "results.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"company": a.company, "title": a.title, "url": a.url, **res}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
