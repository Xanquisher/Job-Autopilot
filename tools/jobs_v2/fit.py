"""
AI Fit Checker: does this job match the applicant's background and constraints?

Each job is judged once (results are stored in the registry). If every provider is unavailable the
job is kept as "Unchecked" rather than dropped, so nothing is missed.
"""

import re

from llm import ask_json

import os

_HERE = os.path.dirname(os.path.abspath(__file__))
# The candidate summary the fit checker judges postings against. Copy candidate_summary.example.md to
# candidate_summary.md and fill it in (gitignored: it holds personal details).
try:
    PROFILE = open(os.path.join(_HERE, "candidate_summary.md"), encoding="utf-8").read()
except FileNotFoundError:
    raise SystemExit("Missing tools/jobs_v2/candidate_summary.md. Copy candidate_summary.example.md and fill it in.")

SYSTEM = ("You screen job postings for one specific candidate. Judge strictly from the posting text. "
          "Answer ONLY with a JSON object.")

TEMPLATE = """{profile}

JOB POSTING
Title: {title}
Company: {company}
Location: {location}
Description (may be truncated or empty):
{description}

Return JSON with exactly these keys:
{{"verdict": "Strong" | "Possible" | "No",
  "score": 0-100 integer fit score for THIS candidate,
  "reason": "one sentence, max 22 words, the main reason for the verdict",
  "years_required": integer or null,
  "blockers": list of zero or more of ["clearance","citizenship","no_sponsorship","too_senior","technician",
               "not_networking","sales","facilities","excluded_employer"],
  "evidence": "for a No: the EXACT words copied from the title or description that prove the blocker; else empty"}}
Rules (the candidate does NOT want to miss jobs, so be fair, not harsh):
- "No" ONLY for a blocker the posting itself states: clearance / US citizenship / "US person" required; explicitly
  no visa sponsorship; 6+ years required; a technician / cabling / smart-hands role (by title or as the main duty);
  clearly not a networking/infrastructure job (ERP/SaaS app admin, help desk, developer, sales, facilities);
  an employer on the candidate's exclusion list. Never infer a clearance from the industry or the client. 3-5 years required is NOT a blocker.
- "Strong" = networking/infrastructure engineering role, entry-mid level, that his experience matches well.
- "Possible" = relevant but partial match, mixed duties, or not enough information (e.g. empty description)."""


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


# What the quoted evidence must contain for each hard blocker (judgment blockers need only a real quote)
BLOCKER_PROOF = {
    "clearance": re.compile(r"clearance|secret|ts sci|top secret|public trust|polygraph", re.I),
    "citizenship": re.compile(r"citizen|us person|u s person|green card|permanent resident", re.I),
    "no_sponsorship": re.compile(r"sponsor", re.I),
    "technician": re.compile(r"technician|cabling|smart hands|break fix|rack and stack|racking", re.I),
    "excluded_employer": re.compile(os.environ.get("EXCLUDED_EMPLOYERS", r"(?!x)x"), re.I),
}
JUDGMENT_BLOCKERS = {"not_networking", "sales", "facilities"}


def _rejection_proven(job, data):
    """True only if the AI's quoted evidence is really in the posting AND actually shows a hard blocker."""
    evidence = _norm(data.get("evidence"))
    haystack = _norm(f"{job['title']} {job['company']} {job.get('description') or ''}")
    if len(evidence) < 4 or evidence not in haystack:
        return False
    core_title = CORE_TITLE.search(job["title"]) and not re.search(r"technician|\btech\b|smart ?hands", job["title"], re.I)
    for b in data.get("blockers") or []:
        if b == "technician" and core_title:
            continue          # an engineer/admin title with hands-on duties: the applicant decides, not the AI
        if b in BLOCKER_PROOF and BLOCKER_PROOF[b].search(evidence):
            return True
        if b == "too_senior":
            yrs = [int(n) for n in re.findall(r"\b(\d{1,2})\b", evidence)]
            if any(6 <= y <= 25 for y in yrs) or re.search(r"senior|staff|principal|lead|manager", evidence):
                return True
        if b in JUDGMENT_BLOCKERS and not (b == "not_networking" and core_title):
            return True
    return False


# Titles that are networking / data center / infrastructure roles by name: the AI may flag concerns about
# them, but only a hard, quoted blocker (clearance, citizenship, no sponsorship, 6+ yrs, excluded employer) rejects them.
CORE_TITLE = re.compile(r"network|\bnoc\b|data ?cent(er|re)|infrastructure|datacenter", re.I)


def check_fit(env, job):
    """Returns dict(fit, fit_score, fit_reason, years, blockers, provider)."""
    desc = re.sub(r"\s+", " ", job.get("description") or "")[:3500]
    prompt = TEMPLATE.format(profile=PROFILE, title=job["title"], company=job["company"],
                             location=job.get("location", ""), description=desc or "(none)")
    data, meta = ask_json(env, SYSTEM, prompt)
    if not data:
        return {"fit": "Unchecked", "fit_score": None, "fit_reason": "AI check unavailable this run (kept so nothing is missed)",
                "years": None, "blockers": [], "provider": None}
    verdict = str(data.get("verdict", "")).strip().capitalize()
    if verdict not in ("Strong", "Possible", "No"):
        verdict = "Possible"
    try:
        score = max(0, min(100, int(data.get("score"))))
    except (TypeError, ValueError):
        score = None
    reason = str(data.get("reason", ""))[:200]
    if verdict == "No" and not _rejection_proven(job, data):
        verdict, score = "Possible", max(score or 0, 50)
        reason = f"Kept for review: AI doubted it ({reason[:110]}) but the posting doesn't prove a blocker"
    return {"fit": verdict, "fit_score": score, "fit_reason": reason,
            "years": data.get("years_required"), "blockers": data.get("blockers") or [],
            "provider": meta.get("provider")}
