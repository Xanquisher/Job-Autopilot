# job-autopilot

An end-to-end job application pipeline: it **finds** new postings, **filters** them against your hard rules, **tracks** them in a Google Sheet, **applies** to them with a mix of deterministic form drivers and an AI browser agent, and hands you a single checklist for the few it cannot finish (captchas, sign-in walls).

It was built for one person's real job search (network and infrastructure roles) and runs at roughly $0/month on free tiers plus a Claude plan. This repo is that system, scrubbed of personal data and being turned into a template anyone can configure.

> **Status:** working in production for its original author. The scrub into a reusable template is new: expect to fix paths and config on a first install. See [Known limitations](#known-limitations).

## How it works

```
        ┌──────────────────────────── VPS (cron, hourly) ────────────────────────────┐
sources │  JobSpy (LinkedIn/Glassdoor/Indeed) · employer ATS feeds · Google Jobs ·    │
        │  job-alert emails (IMAP)                                                    │
        │        │                                                                    │
        │        ▼                                                                    │
        │  registry.db (SQLite): dedupe forever → relevance filters → fit checker     │
        │        │                          (title/desc rules)        (LLM, strict)   │
        │        ▼                                                                    │
        │  Google Sheet "tracker" (Apps Script webhook)  ◄── single source of truth   │
        └────────┼────────────────────────────────────────────────────────────────────┘
                 ▼
   ┌──────── your computer (scheduled every 2h + a daily sprint) ────────┐
   │ apply_queue.py  →  run_apply.py  →  per-platform lanes:             │
   │   Workday · Greenhouse · Lever · Ashby · JazzHR · LinkedIn Easy     │
   │   Apply  (Playwright, zero AI tokens)                               │
   │   everything else → generic_apply.py / Claude Code + Chrome         │
   │ outcomes → registry + sheet ("Applied" / "Skipped" / stuck + reason)│
   └────────────────────────────────┬────────────────────────────────────┘
                                    ▼
              "Jobs to finish" page (Claude Artifact, shared checkboxes)
              you tick Applied / Expired → finish_sync.py updates sheet + registry
```

### Design principles
- **The sheet is the only list.** Nothing is applied to unless it is on the tracker sheet; other sources feed the sheet through the same filters first.
- **Deterministic first, AI last.** Per-platform Playwright drivers handle the common ATSs with no model calls; the AI browser agent only takes what they cannot.
- **Never guess a legal answer.** Facts come only from `applicant_profile.yaml`. An unknown value is `TODO`, and the agent stops and flags it instead of inventing something.
- **Hard drops at collection.** Postings that say no sponsorship, citizens only, clearance required, or are C2C/1099 never reach the queue.
- **Captchas are never solved.** Those jobs are parked on a human checklist.

## Repository layout

| Path | What it is |
|---|---|
| `tools/jobs_v2/` | Collector and registry: `run.py` (hourly run), `sources.py`, `config.py` (searches, feeds), `fit.py` (LLM fit checker), `email_reader.py`, `tailor.py` (resume tailoring), `health.py`, `sheet_webhook_v2.gs` (Apps Script web app) |
| `tools/apply_agent/` | Apply lanes and orchestration: `run_apply.py`, `sprint.py`, `workday_apply.py`, `greenhouse_apply.py`, `lever_apply.py`, `ashby_apply.py`, `jazzhr_apply.py`, `linkedin_easy_apply.py`, `generic_apply.py`, `apply_queue.py`, `stuck_report.py` |
| `tools/apply_agent/finish_page.py`, `finish_sync.py` | The one "Jobs to finish" checklist page and its sync back to the sheet |
| `tools/job_excel.py`, `job_alert_digest.py`, `job_board_alerts.py` | Shared helpers: filters, scoring, IMAP, board alert parsing |
| `workflows/` | Plain-language SOPs the AI agent follows |
| `scheduling/` | Windows Task Scheduler wrappers and a VPS crontab example |
| `docs/` | Architecture, setup, and a guide for onboarding another person |

## Quick start

See [docs/SETUP.md](docs/SETUP.md) for the full walkthrough. The short version:

1. `pip install -r requirements.txt` and `playwright install chromium`.
2. `cp .env.example .env` and fill it in. `cp tools/jobs_v2/applicant_profile.example.yaml tools/jobs_v2/applicant_profile.yaml` and fill in true values. Copy `candidate_summary.example.md` to `candidate_summary.md`.
3. Create the Google Sheet, paste `sheet_webhook_v2.gs` into Apps Script, set its secret, deploy as a web app, and put the URL in `.env`.
4. Provision a VPS, copy `tools/` there, install the crontab from `scheduling/vps_crontab.example`, and do a `python tools/jobs_v2/run.py --dry-run`.
5. Dry-run the apply lanes (`--dry-run` fills the form and stops before Submit) and review the answers before any live run.
6. Enable the scheduled tasks in `scheduling/`.

## Known limitations
- **Not yet a one-command install.** Personal values were moved into `.env` and the profile files, but some defaults (search queries in `config.py`, role-focus rules in `apply_queue.py`, standing answers in `workday_apply.RULES`) still reflect the original network/infrastructure search and **must be reviewed** for a new person.
- **Captchas, sign-in walls and email-code walls** stop a meaningful share of applications (roughly a quarter to a third of board jobs in practice). They go to the finish page.
- **Portals change.** Selectors and flows drift; expect ongoing maintenance.
- **A few known rough edges:** `generic_apply.py` references an undefined `host` in the cover-letter branch (inside a `try`); `apply_agent.py` is a legacy lane that needs `browser-use`.
- **Windows-first** on the apply side (Task Scheduler wrappers, some `~\` paths). The VPS side is plain Linux.

## Responsible use
- **Account risk.** Automating LinkedIn, Indeed or Glassdoor may violate their terms and can get accounts restricted. Use at your own risk, and prefer the employer-site lanes.
- **Truthfulness.** The system answers application questions on your behalf. Every value in your profile must be true, and resume tailoring is built to use real experience only.
- **Privacy.** SSN, date of birth and passwords live only in `.env` on your own machine. Never commit `.env`, `applicant_profile.yaml`, `candidate_summary.md`, `passwords.csv`, or the registry database. The `.gitignore` covers them; check before every push.
- **No guarantees.** This automates paperwork, not judgment. Review what it submits.

## Docs
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): components, data model, and how lanes hand off
- [docs/SETUP.md](docs/SETUP.md): installing it for yourself
- [docs/ONBOARDING_A_NEW_PERSON.md](docs/ONBOARDING_A_NEW_PERSON.md): doing it for someone else
- [workflows/auto_apply.md](workflows/auto_apply.md): the rules the AI apply lane follows

## License
MIT. See [LICENSE](LICENSE).
