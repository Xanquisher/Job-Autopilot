# Setup

Allow a few hours for a first install. Do every step in order; each one has a way to check it worked.

## 0. Prerequisites
- Python 3.11+ on your computer and on the VPS
- A Chrome profile you are signed in to job sites with
- Claude Code (for the AI apply lane) on a Claude plan
- A Google account, a dedicated Gmail for the job search, and a small Linux VPS (Oracle Always Free is fine)

## 1. Install dependencies
```bash
pip install -r requirements.txt
playwright install chromium
```

## 2. Configure secrets and profile
```bash
cp .env.example .env
cp tools/jobs_v2/applicant_profile.example.yaml tools/jobs_v2/applicant_profile.yaml
cp tools/jobs_v2/candidate_summary.example.md tools/jobs_v2/candidate_summary.md
```
- Fill `.env`. Create a **Gmail app password** for `ALERT_GMAIL_APP_PASSWORD` (Google Account → Security → 2-Step Verification → App passwords).
- Fill the profile with **true** values. Leave `TODO` where unsure.
- Write `candidate_summary.md`: who you are, target roles, and what you do not want. The fit checker judges every posting against it.
- Put your base resume where `tailor.py` and `export_resume_pdf.py` expect it (`.tmp/base_resume.md`, PDFs in `Job Docs/resumes/`), and your applying PDF in `~/job_agent/files/Resume.pdf`.

Check: `python -c "import yaml;print(yaml.safe_load(open('tools/jobs_v2/applicant_profile.yaml'))['identity'])"` prints your details with no `TODO` in the identity block.

## 3. Create the tracker sheet
1. New Google Sheet. Extensions → Apps Script.
2. Paste `tools/jobs_v2/sheet_webhook_v2.gs`. Replace `__SECRET__` with a long random string.
3. Deploy → New deployment → Web app → run as you, access: anyone with the link.
4. Put the `/exec` URL in `SHEET_V2_WEBHOOK_URL` and the same secret in `SHEET_V2_WEBHOOK_SECRET`; put the sheet URL in `SHEET_V2_URL`.

Check: a POST of `{"secret": "...", "action": "ping"}` to the URL returns `{"ok": true, ...}`.

## 4. Provision the VPS
```bash
ssh -i <key> <user>@<host>
mkdir -p ~/job_v2/{logs,.tmp} && cd ~/job_v2
python3 -m venv venv && venv/bin/pip install -r requirements.txt
```
Copy `tools/` and `.env` to `~/job_v2/` (`scp -r`). Then install the cron lines from `scheduling/vps_crontab.example` with `crontab -e`.

Check: `venv/bin/python tools/jobs_v2/run.py --dry-run` collects and decides without writing anything. Read the output and tune filters before going live.

## 5. Tune filters (do not skip)
Run dry runs for a few days. Edit `tools/jobs_v2/config.py` (search queries, ATS targets), the title include list and `DESC_EXCLUDE` in `tools/job_excel.py`, and `EXCLUDED_EMPLOYERS` in `.env` until the sheet contains what you would genuinely apply to.

## 6. Dry-run the apply lanes
```bash
python tools/apply_agent/workday_apply.py --url JOB_URL --resume PDF --dry-run
python tools/apply_agent/run_apply.py --limit 3 --dry-run
```
Dry runs fill the form and stop before Submit. Read every answer. Fix the profile or the `RULES` tables until you would sign off on each one. Then do 3 to 5 live applications while you watch.

## 7. Go live
Edit the two `.cmd` files in `scheduling/` (set `REPO` and `PYTHON`) and register them in Windows Task Scheduler: `run_apply_task.cmd` every 2 hours, `run_sprint_task.cmd` daily at 06:30.

## 8. The finish page
Generate it with `python tools/apply_agent/finish_page.py --out finish_page.html`, then publish it as a Claude Artifact with the `db` capability. Tick Applied or Expired as you go, then run `finish_sync.py` on the VPS (feed it `{"<job key>": "applied"|"expired"}` on stdin).

## Troubleshooting
- **Sheet writes fail:** the secret in `.env` and in the Apps Script must match exactly.
- **IMAP login fails:** use an app password, and enable IMAP in Gmail settings.
- **LinkedIn rate limits (429):** reduce `HOURLY_RESULTS` and `JOBSPY_QUERIES` in `config.py`.
- **A lane keeps getting stuck:** run `python tools/apply_agent/stuck_report.py` to see the reasons grouped.
