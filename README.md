# Job-Autopilot

A set of Python tools that finds new job postings, filters them with your own rules, keeps track of them in a Google Sheet, fills in the application forms for you, and gives you one short checklist for the few it cannot finish alone.

## Table of contents

1. [Overview](#1-overview)
2. [What you will learn](#2-what-you-will-learn)
3. [How it works](#3-how-it-works)
4. [Prerequisites](#4-prerequisites)
5. [Quick start](#5-quick-start)
6. [Project layout](#6-project-layout)
7. [Key terms in plain words](#7-key-terms-in-plain-words)
8. [Limits of this project](#8-limits-of-this-project)
9. [Responsible use](#9-responsible-use)
10. [More documents](#10-more-documents)
11. [License](#11-license)

## 1. Overview

### The problem
Looking for a job means repeating the same work many times: searching several job sites, ignoring postings that do not fit, remembering which ones you already applied to, and typing the same details into one form after another.

### What this project does
It automates that routine in five steps:

1. **Find.** It collects new postings from job sites, company career pages, Google Jobs and job-alert emails.
2. **Filter.** It drops postings that break your hard rules (for example, wrong type of role or an employer you excluded) and never shows you the same posting twice.
3. **Track.** Everything that passes goes into one Google Sheet. That sheet is the only list of what to apply to.
4. **Apply.** It fills in application forms. For the common application systems it uses fixed scripts. For everything else it uses an AI-driven browser helper.
5. **Hand off.** For forms it cannot finish (captchas, sign-in walls), it puts the job on a single checklist for you to do by hand.

### Where this came from
It was built for one person's real job search in network and infrastructure roles, and it runs at close to zero cost on free tiers plus a Claude plan. This repository is that system with personal data removed, being turned into a template anyone can set up.

> **Status:** working for its original author. The step of turning it into a reusable template is new, so expect to fix some paths and settings on a first install. See [Limits](#8-limits-of-this-project).

## 2. What you will learn

- How to build a small pipeline: collect, filter, store, act, report
- How to avoid duplicates with a local database (SQLite)
- How to drive a web browser with a script (Playwright)
- How to combine fixed, predictable scripts with an AI helper, using the AI only when needed
- How to use a Google Sheet and Apps Script as a simple tracker
- How to schedule jobs on a server (cron) and on a Windows computer (Task Scheduler)
- How to design a tool so it stops and asks instead of guessing

## 3. How it works

```mermaid
flowchart TB
    subgraph VPS["Small Linux server, runs every hour"]
      S["Sources<br/>job sites, company feeds,<br/>Google Jobs, alert emails"] --> R["Registry (SQLite)<br/>remembers every posting,<br/>removes duplicates"]
      R --> F["Filters<br/>your title and description rules"]
      F --> FIT["Fit checker<br/>an AI judge compares the<br/>posting with your summary"]
      FIT --> SHEET["Google Sheet tracker<br/>the one list of jobs"]
    end
    SHEET --> Q["Your computer, every 2 hours<br/>apply queue"]
    Q --> L["Apply lanes<br/>Workday, Greenhouse, Lever, Ashby,<br/>JazzHR, LinkedIn Easy Apply<br/>(scripts, no AI cost)"]
    Q --> G["Everything else<br/>AI browser helper"]
    L --> O["Outcome written back:<br/>Applied, Skipped, or Stuck with a reason"]
    G --> O
    O --> CHK["Jobs to finish page<br/>you tick Applied or Expired"]
    CHK --> SHEET
```

### Design rules
- **The sheet is the only list.** Nothing is applied to unless it is on the sheet. Every other source goes through the same filters first.
- **Fixed scripts first, AI last.** Common application systems use predictable scripts with no AI calls. The AI helper only takes what the scripts cannot.
- **Never guess a legal or personal answer.** Facts come only from your profile file. If a value is unknown it is marked `TODO`, and the tool stops and flags it instead of making something up.
- **Hard rules drop postings early.** Postings that say no sponsorship, citizens only, clearance required, or contract-through-agency never reach the queue.
- **Captchas are never solved.** Those jobs go to your checklist for you to do.

## 4. Prerequisites

| You need | Why |
|---|---|
| Python 3.11 or newer, on your computer and on the server | Runs the tools |
| A Chrome profile where you are signed in to the job sites | The browser scripts use it |
| Claude Code on a Claude plan | Powers the AI apply helper |
| A Google account, plus a separate Gmail address for the job search | Holds the tracker sheet and receives job alerts |
| A small Linux server (VPS) | Runs the collector every hour. A free tier such as Oracle Always Free is enough. |
| Git | Downloads this project |

Plan a few hours for the first setup.

## 5. Quick start

The short version is below. The full, step-by-step guide with a check after each step is in [docs/SETUP.md](docs/SETUP.md).

1. **Install the libraries.**
   ```bash
   pip install -r requirements.txt
   playwright install chromium
   ```
2. **Fill in your settings.** Copy `.env.example` to `.env` and fill it in. Copy `tools/jobs_v2/applicant_profile.example.yaml` to `applicant_profile.yaml` and fill in **true** values. Copy `candidate_summary.example.md` to `candidate_summary.md`.
3. **Create the tracker sheet.** Make a Google Sheet, paste `sheet_webhook_v2.gs` into Apps Script, set its secret, deploy it as a web app and put the address in `.env`.
4. **Set up the server.** Put the tools on a small server, install the schedule from `scheduling/vps_crontab.example`, and run `python tools/jobs_v2/run.py --dry-run`. A dry run changes nothing.
5. **Test the apply scripts safely.** Run them with `--dry-run`. They fill the form and stop before Submit, so you can read the answers first.
6. **Switch on the schedules** in `scheduling/` once you are happy.

## 6. Project layout

| Path | What it is |
|---|---|
| `tools/jobs_v2/` | The collector and registry: the hourly run, the sources, searches, the fit checker, the email reader, the resume tailoring helper and the Google Sheet web app code |
| `tools/apply_agent/` | The apply scripts for Workday, Greenhouse, Lever, Ashby, JazzHR and LinkedIn Easy Apply, the general helper, and the queue that runs them |
| `tools/apply_agent/finish_page.py`, `finish_sync.py` | The "Jobs to finish" checklist and the code that syncs it back to the sheet |
| `tools/job_excel.py`, `job_alert_digest.py`, `job_board_alerts.py` | Shared helpers for filtering, scoring and reading alert emails |
| `workflows/` | Plain-language instructions the AI helper follows |
| `scheduling/` | Windows Task Scheduler files and a sample server schedule |
| `docs/` | Architecture, setup and onboarding guides |

## 7. Key terms in plain words

| Term | What it means |
|---|---|
| **Pipeline** | A chain of steps where each step passes its result to the next. |
| **Posting** | One job advertisement. |
| **Application system (ATS)** | The software a company uses to take applications, such as Workday or Greenhouse. |
| **Registry** | The small database that remembers every posting so none is handled twice. |
| **Fit checker** | A step where an AI model judges how well a posting matches what you want. |
| **Playwright** | A tool that controls a web browser from a script. |
| **Lane** | One way of applying, for one kind of application system. |
| **Dry run** | A practice run that does everything except the final action. |
| **VPS** | A small rented server that runs all the time. |
| **Cron** | The scheduler on Linux that runs a command at set times. |
| **Apps Script** | Google's way of adding code to a Google Sheet. |

## 8. Limits of this project

- **Not a one-command install yet.** Personal values moved into `.env` and the profile files, but some defaults (search queries, role rules, standing answers) still reflect the original search and **must be reviewed** by a new user.
- **Captchas, sign-in walls and email-code walls** stop a good share of applications, often a quarter to a third of the jobs found on job boards. Those go to your checklist.
- **Websites change.** Page layouts shift, so expect ongoing maintenance.
- **Some rough edges remain.** One general script has a known variable bug in the cover-letter branch, and one older script needs an extra library.
- **Windows first on the apply side.** The server side is plain Linux.

## 9. Responsible use

- **Account risk.** Automating LinkedIn, Indeed or Glassdoor may break their terms and can get your accounts restricted. Use at your own risk and prefer the company-site scripts.
- **Truthfulness.** The tool answers questions on your behalf, so every value in your profile must be true. Resume tailoring is built to use only real experience.
- **Privacy.** Your ID number, date of birth and passwords live only in `.env` on your own computer. Never commit `.env`, your profile files, password files or the registry database. The `.gitignore` covers them, but check before every push.
- **No guarantees.** This automates paperwork, not judgment. Review what it submits.

## 10. More documents

- [docs/SETUP.md](docs/SETUP.md): installing it for yourself, step by step
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the parts, the data and how they hand work to each other
- [docs/ONBOARDING_A_NEW_PERSON.md](docs/ONBOARDING_A_NEW_PERSON.md): setting it up for someone else
- [workflows/auto_apply.md](workflows/auto_apply.md): the rules the AI apply helper follows

## 11. License

MIT. See [LICENSE](LICENSE).
