# Workflow: Auto-apply

**Objective:** submit applications for jobs on the tracker sheet, using the applicant's profile only, and record every outcome.

**Inputs:** `~/job_agent/queue/current.json` (the batch, built by `tools/apply_agent/run_apply.py`), `tools/jobs_v2/applicant_profile.yaml`, `tools/jobs_v2/applicant_facts.md`, the resume PDF named in the batch.

**Tools:** `run_apply.py` (orchestrator), the per-platform drivers, `generic_apply.py`, `apply_queue.py --mark KEY OUTCOME 'NOTE'`.

## Procedure
1. For each job in the batch, open its apply link. If a platform driver exists (Workday, Greenhouse, Lever, Ashby, JazzHR, LinkedIn Easy Apply), the orchestrator already tried it; handle only what it could not.
2. Fill the form from the profile and facts files. Use the batch's tailored resume if one is given, otherwise the base resume.
3. Answer exactly from the profile. Free-text answers: first person, short, plain words, no invented numbers, tools, certifications or employers.
4. Submit when the form is complete and the profile covered every required question.
5. Record one line per job in `~/job_agent/queue/results.jsonl`: `{key, outcome, note}`.

## Outcomes
- `applied`: submitted and confirmed.
- `skipped`: with a reason (closed posting, excluded employer, non-W2, requires clearance or citizenship, already applied).
- `stuck`: with a reason the human can act on (captcha, sign-in wall, email-code wall, a question only the applicant can answer).

## Never
- Never solve a captcha. Mark the job `stuck` with the word "captcha" so it reaches the finish page.
- Never guess a legal, immigration, criminal-history, EEO or ID answer. If the profile says `TODO` or has no answer, mark `stuck`.
- Never apply twice to the same job, or to an excluded employer (`EXCLUDED_EMPLOYERS` in `.env`).
- Never type SSN or date of birth anywhere except the employer's own portal, and only when the profile says to.

## Edge cases and lessons (add to this list as you learn)
- "Use email instead" sign-in options and OAuth buttons: choose email, skip OAuth.
- Resume parsers often mangle the current job title or dates. Re-enter them from the profile field `current_title` and the real start date.
- Autofill features (for example MyGreenhouse) can attach an older resume or the wrong city. Check before submitting.
- Employer sites that require an account: create one with `APPLY_ACCOUNT_PASSWORD` from `.env`, read the verification email over IMAP, and record the account in `accounts.json` (gitignored).
- Questions that cannot be answered from the profile are the most common reason for `stuck`. Add the answer to the profile once and it stops recurring.

## Keeping this current
When a run teaches you something durable (a portal quirk, a rate limit, a wording that trips a filter), add it above and, if it can be deterministic, move it into a driver's `RULES` table.
