# Architecture

## Two machines, one shared state

| Machine | Runs | Why |
|---|---|---|
| **VPS** (always on, Linux) | Collector: `tools/jobs_v2/run.py`, `email_reader.py`, `tailor.py`, `health.py` | Hourly collection must not depend on your laptop being awake |
| **Your computer** (Windows/Mac, Chrome signed in) | Apply lanes: `run_apply.py`, `sprint.py`, platform drivers | Applications run in a real browser with your own sessions |

They share state through two things: the **registry** (SQLite on the VPS, reached over SSH) and the **tracker sheet** (Google Sheet behind an Apps Script web app).

## Registry (`tools/jobs_v2/data/registry.db`)

- `jobs`: `key` (stable id from company+title+source), `title`, `company`, `location`, `url`, `posted_at`, `first_seen`, `status`, `fit`, `data` (JSON: description, direct apply URL, source details).
- `kv`: key/value. `auto_apply` holds `{job_key: {outcome, note, at}}` for every apply attempt.
- Dedupe is permanent: a job seen once (by source id, company+title, or near-duplicate text) is never added again.

`status = sent` means the job passed every filter and is on the sheet.

## Collection and filtering (VPS)

1. **Sources** (`sources.py`): JobSpy for LinkedIn/Glassdoor/Indeed (public endpoints), employer ATS feeds listed in `config.ATS_TARGETS`, Google Jobs via SerpAPI, and job-alert emails.
2. **Relevance** (`run.py: v2_relevant`): title include list, title and description exclusion regexes (`job_excel.DESC_EXCLUDE`: no sponsorship, citizens only, clearance), staffing/contract rules.
3. **Fit checker** (`fit.py`): an LLM judges the posting against `candidate_summary.md` and returns strict JSON. Only a hard, quoted blocker rejects a job; judgment calls are left to the human.
4. **Sheet** (`sheet_webhook_v2.gs`): jobs are pushed to the tracker. The sheet never downgrades a status (rank: blank < To apply < Skipped < Applied < Rejected < Interview < Offer).
5. **Email**: strong, very fresh fits trigger an immediate email; a summary goes out a few times a day.

## Apply queue (local)

`apply_queue.py` builds the next batch from registry jobs that are on the sheet and not done. It drops:
non-W2 postings, `NO_AUTH` wording (no sponsorship / citizens only / clearance), excluded employers, and bad pay. A job leaves the queue once its sheet status is one of `applied, skipped, rejected, interview, offer`, or it has used `MAX_ATTEMPTS`.

## Apply lanes

Order of preference, cheapest first:

1. **Deterministic Playwright drivers** (no AI tokens): Workday, Greenhouse, Lever, Ashby, JazzHR, LinkedIn Easy Apply. Each reads `applicant_profile.yaml` and a regex rule table (`RULES`) that maps question text to answers.
2. **`generic_apply.py`**: an adaptive driver for other portals (handles "use email instead" sign-in, OAuth skip, some spinner and account flows).
3. **Claude Code + Chrome** (`run_apply.py` hands a batch to `claude -p --chrome`): for everything the scripts cannot read. This is the only lane that spends model tokens.

Outcomes are recorded as `applied`, `skipped` (with reason), `closed`, or `stuck` (with reason). Anything unknown in the profile is `TODO` and makes the lane stop and flag it.

## Stuck handling and the finish page

`stuck_report.py` summarizes why jobs stall. `finish_page.py` selects the stuck jobs that need a human (captcha, human check, or a question only you should answer), drops anything the sheet already shows as done and anything matching `NO_AUTH`, dedupes by company+title, and writes one HTML page with two boxes per job: **Applied** and **Expired**.

The page is published as a Claude Artifact with the `db` capability, so ticks are shared and survive republishing (collection `done`, doc id = key with `|` replaced by `__`). When you say "sync", `finish_sync.py` (run on the VPS) turns ticks into sheet and registry updates: applied → Applied; expired → Skipped with a note and registry `closed`.

## Scheduling

- VPS cron: see `scheduling/vps_crontab.example` (`flock` prevents overlapping runs).
- Local: Task Scheduler runs `run_apply.py` every 2 hours and `sprint.py` once a day for a long unattended session. Both are wrapped by the `.cmd` files in `scheduling/`.

## Secrets

Everything sensitive is in `.env` (see `.env.example`). The profile YAML holds facts but never passwords, SSN or date of birth. Private answers are used only on the employer's own portal and never typed into job boards.
