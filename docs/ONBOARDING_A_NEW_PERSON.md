# Onboarding someone else

Use this when you are setting the system up for another person. It assumes you have read [SETUP.md](SETUP.md).

## Rules that never bend
1. **Their data, their machine.** SSN, date of birth, passwords and the registry live on their devices and their VPS, never yours and never in this repo.
2. **Their answers.** You do not decide their sponsorship, EEO, criminal-history, relatives or conflict-of-interest answers. They do, and every value must be true.
3. **They are warned about account risk** (job boards may restrict automated accounts) before anything runs.

## What you need from them
- A dedicated job-search Gmail and an app password
- A Google account for the tracker sheet
- A machine that stays on with Chrome signed in to their job accounts
- A Claude plan (the AI lane is the only token-spending part)
- Their resume(s), references, and the standing answers listed in `applicant_profile.example.yaml`
- Their exclusions: roles, employers, requirements and pay floor they will not accept

## Process
1. **Intake (about 1 hour).** Walk the profile template with them. Write `candidate_summary.md` from what they actually want and do not want.
2. **Infrastructure.** Their VPS, sheet and webhook, Gmail app password, `.env`.
3. **Calibrate (a few days).** Collector in `--dry-run`; tune titles, queries and exclusions until the sheet looks right.
4. **Dry-run applies.** Review every filled answer with them. Fix the profile and `RULES` tables.
5. **Supervised live runs.** 3 to 5 real applications while they watch.
6. **Turn on the schedule** and publish their own finish page.
7. **First two weeks.** Review the stuck reasons daily. New people hit portals and questions the original never did.

## What still has to be generalized
These ship with the original author's defaults. Review each for the new person:
- `tools/jobs_v2/config.py`: search queries, locations, ATS targets
- `tools/jobs_v2/apply_queue.py`: the role-focus rules and pay filter
- `tools/apply_agent/workday_apply.py` `RULES` and the other drivers' rule tables: standing answers to common questions
- `tools/job_excel.py`: title include list, scoring weights, staffing rules, H-1B/OPT-specific helpers (remove if not relevant)
- `tools/apply_agent/draft_answers.py`: the free-text style rules

The long-term fix is one config file and one profile per person, so a new person is a new folder rather than a code fork.
