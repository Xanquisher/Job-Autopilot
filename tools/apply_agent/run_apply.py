"""
One auto-apply run on the applicant's desktop (follows workflows/auto_apply.md).

  1. Ask the VPS for the next N jobs (tools/jobs_v2/apply_queue.py: data-center focus, sponsors first).
  2. Make sure each has a tailored resume before anything is applied (tailor.py --keys on the VPS, one retry for a
     weak draft), download the PDFs. A job with no tailored resume is not applied (never the generic resume).
  3. Hand the batch to Claude Code running unattended with Claude in Chrome (the applicant's subscription, no API bills).
  4. Record outcomes: VPS registry + sheet My Status for applied jobs; email the applicant the stuck ones.

    python tools/apply_agent/run_apply.py --limit 5            # real run (submits)
    python tools/apply_agent/run_apply.py --limit 1 --dry-run  # fills, stops before Submit
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import time
import sponsor_answer
import sys
from datetime import datetime

import claude_gate      # Dec 16 2026: Claude lane = last-resort backup (claude_gate.json)
import idle_guard      # Dec 16 2026: run only while the applicant is away (idle_guard.json); see idle_guard.py

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
HOME = r"C:/Users/<you>\job_agent"
QUEUE_DIR = os.path.join(HOME, "queue")
FILES = os.path.join(HOME, "files")
BASE_PDF = os.path.join(FILES, "Applicant_Name_Resume.pdf")
KEY = r"<VPS_SSH_KEY_PATH>"
VPS = "ubuntu@<ip>"


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(os.path.join(HOME, "logs", "run_apply.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


LOCK_WAITS = (15, 30, 60, 90, 120)      # Dec 16: "database is locked" on the VPS (the hourly collector holds the registry) -> wait and retry


def vps(cmd, timeout=900):
    """Run a command on the VPS. A registry lock ("database is locked") is retried (the marks / sheet updates / reads
    sent through here can all be repeated safely); any other failure raises at once, as before."""
    waits = list(LOCK_WAITS)
    while True:
        r = subprocess.run(["ssh", "-o", "ConnectTimeout=20", "-i", KEY, VPS, f"cd ~/job_v2 && {cmd}"],
                           capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        if r.returncode and "database is locked" in (r.stderr or "") and waits:
            wait = waits.pop(0)
            log(f"  VPS registry is locked, retrying in {wait}s: {cmd[:60]}")
            time.sleep(wait)
            continue
        if r.returncode:
            raise RuntimeError(f"VPS command failed: {cmd[:80]}: {r.stderr[-400:]}")
        return r.stdout


def queue(limit, workday=False, all_roles=False, generic=False):
    flags = (" --workday" if workday else "") + (" --generic" if generic else "") + (" --all-roles" if all_roles else "")
    return json.loads(vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --limit {limit}{flags}"))


def prepare(jobs, dry_run=False):
    """Make sure every job has its tailored resume BEFORE anything is applied, then download the PDFs.

    Dec 10 2026 (the applicant): the generic resume is never sent. The hourly tailor.py cron makes queued jobs' resumes ahead
    of the runs; anything it has not reached yet is tailored here in ONE batch before the first application (a weak
    draft gets one retry inside tailor.py). A job still without a resume is left out of this run: tailor.py marks it
    "needs_resume" (kept out of the queue) when both drafts were weak; an AI outage just leaves it for a later run.
    """
    missing = [j for j in jobs if not j["resume_pdf"]]
    if missing and dry_run:
        log(f"  dry run: {len(missing)} job(s) would be tailored first: " + "; ".join(f"{j['company']} | {j['title']}" for j in missing))
    elif missing:
        log(f"  tailoring {len(missing)} resume(s) before applying: " + "; ".join(f"{j['company']} | {j['title']}" for j in missing))
        try:
            vps("venv/bin/python tools/jobs_v2/tailor.py --keys " + " ".join(shlex.quote(j["key"]) for j in missing),
                timeout=300 + 420 * len(missing))
        except Exception as e:
            log(f"  tailoring step failed ({str(e)[:200]}); those jobs wait for a later run")
    fresh = {j["key"]: j for j in queue(len(jobs) + 400, False, True)}
    ready = []
    for j in jobs:
        j["resume_pdf"] = (fresh.get(j["key"]) or j)["resume_pdf"]
        j["resume_file"] = ""
        if j["resume_pdf"]:
            local = os.path.join(FILES, j["resume_pdf"])
            r = subprocess.run(["scp", "-q", "-i", KEY, f"{VPS}:~/job_v2/.tmp/tailored/{j['resume_pdf']}", local],
                               capture_output=True, text=True)
            if r.returncode == 0:
                j["resume_file"] = local
        if j["resume_file"]:
            ready.append(j)
        else:
            log(f"  no tailored resume, not applied this run: {j['company']} | {j['title']}")
    return ready


PROMPT = """You are running unattended to submit job applications for the applicant.
Read workflows/auto_apply.md and follow it exactly. Then read tools/jobs_v2/applicant_profile.yaml,
.tmp/base_resume.md and .tmp/cover_letter_generic.md.
The batch for this run is in {queue_file} ({n} jobs). Process every job, one at a time, using the Claude in Chrome
browser tools (the applicant's own Chrome; it is already signed in to his job accounts).
{mode}
Append one JSON line per job to {results_file} as the workflow describes, right after finishing that job.
On Glassdoor / Indeed, never click "Apply on employer site": it opens a tab outside your tab group. Read the button's
link target instead (read_page or find, then the href), open that address in your own tab with navigate, and carry on
from there. Put the employer page address you reached in the "url" field of the result line.
Only skip a job (outcome "skipped") when the posting requires a security clearance, U.S. citizenship or a green card /
permanent residency, when the apply link is gone or the posting is closed, or when Indeed / LinkedIn already shows it as
Applied. Every other job gets applied to, whatever else the posting asks for (years of experience, a license, military
status, location preferences): answer each question truthfully from the profile and submit anyway.
Sponsorship questions: for a job whose entry in the batch file has "sponsor": true, answer a question that asks whether he
will (now or in the future) require sponsorship with "Yes, I will require sponsorship" (or the Yes option). For every other job
keep the answer from the profile (No). Never answer Yes for a job with "sponsor": false.
Do not ask questions: nobody is watching. When a job is stuck, record why and move on.
Tabs: at the very start call tabs_context_mcp and note which tabs are already open; never touch those. For each job,
close every tab you opened (tabs_close_mcp) as soon as its result line is written, whether it was applied, stuck or
skipped. Keep at most 2 of your own tabs open at any moment. When all jobs are done, close the rest of your tabs.
When all jobs are done, reply with a one-line summary."""


_CLAUDE_QUOTA_HIT = [False]


def run_claude(n, dry_run, timeout_min):
    _CLAUDE_QUOTA_HIT[0] = False
    mode = ("DRY RUN: fill each application completely but do NOT click Submit; record outcome 'ready' instead of "
            "'applied'." if dry_run else "Submit each application once it is complete.")
    prompt = PROMPT.format(queue_file=os.path.join(QUEUE_DIR, "current.json"), n=n, mode=mode,
                           results_file=os.path.join(QUEUE_DIR, "results.jsonl"))
    # --add-dir: Claude in Chrome can only upload files from folders shared with the session (Oct 19 test)
    cmd = ["claude", "-p", "--chrome", "--no-session-persistence", "--add-dir", FILES, "--add-dir", QUEUE_DIR,
           # Dec 3 2026: the code fetcher is the only shell command the lane may run (emailed verification codes / links)
           "--allowedTools", "mcp__claude-in-chrome__*,Read,Write,Edit,Bash(*fetch_verification_code.py*)"]
    log(f"  starting Claude ({'dry run' if dry_run else 'submitting'}) for {n} job(s)")
    try:
        r = subprocess.run(cmd, input=prompt, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout_min * 60)
        out = (r.stdout or "").strip() + ("\n" + r.stderr.strip() if r.stderr.strip() else "")
    except subprocess.TimeoutExpired:
        out = f"timed out after {timeout_min} min"
    if re.search(r"hit your weekly limit|usage limit reached|rate limit.*reset", out, re.I):
        _CLAUDE_QUOTA_HIT[0] = True
        log("  Claude weekly/usage limit reached; will skip missing-attempt parking for unattempted batch")
    try:      # Dec 24 2026: keep the whole reply (the log keeps only the last 600 chars), so a block can be traced to its layer
        with open(os.path.join(QUEUE_DIR, "claude_last_output.txt"), "a", encoding="utf-8") as _f:
            _f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====\n{out}\n")
    except OSError:
        pass
    log("  Claude: " + out[-600:].replace("\n", " | "))
    return out


WORKDAY = re.compile(r"myworkday(jobs|site)\.com", re.I)
GREENHOUSE = re.compile(r"greenhouse\.io|grnh\.se", re.I)
LEVER = re.compile(r"jobs\.lever\.co", re.I)
ASHBY = re.compile(r"jobs\.ashbyhq\.com|ashbyhq\.com", re.I)
JAZZHR = re.compile(r"applytojob\.com", re.I)
ICIMS = re.compile(r"icims\.com", re.I)
UKG = re.compile(r"ultipro\.com|rec\.pro\.ukg\.net|saashr\.com|mykronos\.com", re.I)
APPLICANTPRO = re.compile(r"applicantpro\.com", re.I)
DAYFORCE = re.compile(r"dayforcehcm\.com", re.I)
OTHER_ATS = re.compile(r"ashbyhq\.com|workable\.com|applytojob\.com|pinpointhq\.com|betterteam\.com|bamboohr\.com|"
                       r"smartrecruiters\.com|icims\.com|taleo\.net|jobvite\.com|oraclecloud\.com|adp\.com|"
                       r"paycom|paycor|rippling\.com|recruitee\.com", re.I)
WORKDAY_EXTRA = 8      # extra script-applied Workday jobs added to each normal run
GENERIC_EXTRA = 8      # same for other portals with a plain employer form (generic_apply.py)
# Token budget: script lanes are free, the Claude lane is not. Run the scripts every time, Claude only now and then.
CLAUDE_MAX_PER_DAY = 60    # Claude lane runs per calendar day
CLAUDE_MIN_GAP_H = 0.25       # hours between Claude lane runs
MAIN_ONLY = os.environ.get("APPLY_MAIN_ONLY") == "1"   # Dec 12 2026: every browser job through Claude in Chrome on the applicant's MAIN profile (no Playwright bot profiles); rollback: unset APPLY_MAIN_ONLY
CLAUDE_BATCH = int(os.environ.get("APPLY_CLAUDE_BATCH") or 12)          # jobs handed to Claude per run (9 jobs took 5 minutes on Oct 31)
BUDGET_FILE = os.path.join(QUEUE_DIR, "claude_budget.json")


def claude_allowed():
    try:
        b = json.load(open(BUDGET_FILE))
    except (OSError, ValueError):
        return True
    today = datetime.now().strftime("%Y-%m-%d")
    runs = [t for t in b.get("runs", []) if t.startswith(today)]
    if len(runs) >= CLAUDE_MAX_PER_DAY:
        return False
    return not runs or (datetime.now() - datetime.fromisoformat(runs[-1])).total_seconds() >= CLAUDE_MIN_GAP_H * 3600


def claude_used():
    try:
        b = json.load(open(BUDGET_FILE))
    except (OSError, ValueError):
        b = {}
    b["runs"] = (b.get("runs", []) + [datetime.now().isoformat(timespec="seconds")])[-20:]
    json.dump(b, open(BUDGET_FILE, "w"))


_SCRIPT_FAILED = set()      # keys a free script tried and could not finish (only these may reach Claude, see claude_gate.py)
_LEFT_FOR_CLAUDE = set()    # Dec 25 2026: keys a script left for a later Claude run in a script-only pass (burst); such a pass is
                            # not a try of the job, so record() must not count it toward "no result" parking (see bump_attempts)

LANES = [WORKDAY, GREENHOUSE, LEVER, ASHBY, JAZZHR, ICIMS, UKG, APPLICANTPRO, DAYFORCE]
LANDING_CACHE = os.path.join(QUEUE_DIR, "landing_cache.json")


def landing_url(url):
    """Dec 24 2026 (smarter lane choice): an employer link that matches no script lane is often a careers page that redirects to
    Workday / UKG / iCIMS / Greenhouse... Follow the HTTP redirects once (no browser, 12 s) and, when the landing page is one a
    script lane drives, apply there directly instead of generic -> Claude -> sweeper. Cached per URL for 7 days. Never raises."""
    if not url or any(p.search(url) for p in LANES):
        return url
    try:
        cache = json.load(open(LANDING_CACHE, encoding="utf-8"))
    except Exception:
        cache = {}
    hit = cache.get(url)
    if hit and (datetime.now() - datetime.fromisoformat(hit["at"])).days < 7:
        return hit["final"] or url
    final = ""
    try:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131 Safari/537.36"})
        with urllib.request.urlopen(req, timeout=12) as r:
            landed = r.geturl()
            if any(p.search(landed) for p in LANES):
                final = landed
            else:                                               # meta refresh / JS "window.location" to an ATS, first 60 KB only
                head = r.read(60000).decode("utf-8", "ignore")
                m = re.search(r"""(?:url=|location(?:\.href)?\s*=\s*)['"]?(https?://[^'"\s>]+)""", head, re.I)
                if m and any(p.search(m.group(1)) for p in LANES):
                    final = m.group(1)
    except Exception:
        pass
    cache[url] = {"final": final, "at": datetime.now().isoformat(timespec="seconds")}
    try:
        json.dump(cache, open(LANDING_CACHE, "w", encoding="utf-8"))
    except OSError:
        pass
    if final:
        log(f"    landing page is a script lane: {url[:60]} -> {final[:70]}")
    return final or url


def _guard_apply(mod):
    """Wrap mod.apply so any unexpected exception becomes a 'failed' result (kept in the queue, parked after 3 fails by the
    existing attempts rule) instead of killing the whole run. KeyboardInterrupt / SystemExit still pass through."""
    fn = mod.apply
    if getattr(fn, "_guarded", False):
        return

    def safe(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as ex:
            log(f"    {mod.__name__} crashed ({type(ex).__name__}: {str(ex)[:120]}); job skipped, run continues")
            return {"outcome": "failed", "notes": f"script crash (skipped): {type(ex).__name__}: {str(ex)[:120]}", "stuck_questions": []}
    safe._guarded = True
    mod.apply = safe


def _log_failure(j, url, channel, res):
    """Separate file (no existing reader): one line per failed/stuck script attempt with host, final URL and page title, so
    the failure groups in AGENT_SYNC.md 0c can be traced to the site that breaks. Never raises, never alters res."""
    try:
        if res.get("outcome") not in ("failed", "stuck"):
            return
        from urllib.parse import urlparse
        from datetime import datetime
        pages = []
        try:
            lp = json.load(open(os.path.join(QUEUE_DIR, "last_pages.json"), encoding="utf-8"))
            if lp.get("key") == j["key"] and (datetime.now() - datetime.fromisoformat(lp["at"])).total_seconds() < 900:
                pages = lp.get("pages") or []
        except Exception:
            pass
        last = pages[-1] if pages else {}
        row = {"at": datetime.now().isoformat(timespec="seconds"), "key": j["key"], "company": j.get("company", "")[:60],
               "title": j.get("title", "")[:80], "channel": channel, "host": urlparse(url).netloc, "url": url[:300],
               "outcome": res.get("outcome"), "notes": str(res.get("notes", ""))[:200],
               "final_url": last.get("url", res.get("url", ""))[:300], "page_title": last.get("title", ""),
               "tabs": len(pages)}
        with open(os.path.join(QUEUE_DIR, "failures.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass


def script_lane(jobs, dry_run, claude_fallback=True):
    """Direct ATS jobs applied by dedicated Playwright scripts (Workday, Greenhouse, Lever).
    Free models/rules only, no Claude tokens. Returns the jobs left for the Claude agent;
    results go to results.jsonl in the same shape."""
    if MAIN_ONLY:    # Chrome 159 blocks Playwright/CDP on the main profile, so no script lane: all jobs go to the Claude in Chrome lane
        log("  main-profile mode: script lanes skipped, all jobs go to the Claude in Chrome lane")
        return list(jobs)
    import workday_apply
    import greenhouse_apply
    import lever_apply
    import ashby_apply
    import jazzhr_apply
    import icims_apply
    import ukg_apply
    import applicantpro_apply
    import dayforce_apply
    for _m in (workday_apply, greenhouse_apply, lever_apply, ashby_apply, jazzhr_apply, icims_apply, ukg_apply,
               applicantpro_apply, dayforce_apply):
        _guard_apply(_m)                                 # Dec 16: an unexpected crash in one script skips that job, the run goes on
    rest = []
    path = os.path.join(QUEUE_DIR, "results.jsonl")
    for j in jobs:
        idle_guard.mark_progress(j["key"])               # the job a stop would park
        sponsor_answer.set_job(j)                        # Dec 16: sponsorship answer = Yes for jobs from H-1B sponsors
        url = next((u for u in (j.get("employer_url"), j.get("board_url")) if u), "")
        if j.get("employer_url"):
            url = landing_url(url)                       # Dec 24: careers page -> ATS redirect decides the lane
        res = None
        channel = ""

        if WORKDAY.search(url) and workday_down(url):
            log(f"  workday down (maintenance page), skipped for now: {j['company'][:25]} | {j['title'][:45]}")
            continue                                     # left in the queue; tried again next cycle
        if WORKDAY.search(url):
            channel = "workday"
            log(f"  workday script: {j['company'][:25]} | {j['title'][:45]}")
            res = workday_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry=dry_run)
        elif GREENHOUSE.search(url):
            channel = "greenhouse"
            log(f"  greenhouse script: {j['company'][:25]} | {j['title'][:45]}")
            res = greenhouse_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif LEVER.search(url):
            channel = "lever"
            log(f"  lever script: {j['company'][:25]} | {j['title'][:45]}")
            res = lever_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif ASHBY.search(url):
            channel = "ashby"
            log(f"  ashby script: {j['company'][:25]} | {j['title'][:45]}")
            res = ashby_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif JAZZHR.search(url):
            channel = "jazzhr"
            log(f"  jazzhr script: {j['company'][:25]} | {j['title'][:45]}")
            res = jazzhr_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif ICIMS.search(url):
            channel = "icims"
            log(f"  icims script: {j['company'][:25]} | {j['title'][:45]}")
            res = icims_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif UKG.search(url):
            channel = "ukg"
            log(f"  ukg script: {j['company'][:25]} | {j['title'][:45]}")
            res = ukg_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif APPLICANTPRO.search(url):
            channel = "applicantpro"
            log(f"  applicantpro script: {j['company'][:25]} | {j['title'][:45]}")
            res = applicantpro_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif DAYFORCE.search(url):
            channel = "dayforce"
            log(f"  dayforce script: {j['company'][:25]} | {j['title'][:45]}")
            res = dayforce_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry_run=dry_run)
        elif j.get("employer_url"):                      # any other employer form: generic filler
            channel = "generic"
            log(f"  generic script: {j['company'][:25]} | {j['title'][:45]}")
            try:
                import generic_apply
                res = generic_apply.apply(url, j["resume_file"], j.get("job_description") or "", dry=dry_run)
            except Exception as ex:
                res = {"outcome": "failed", "notes": f"generic script crash: {str(ex)[:150]}", "stuck_questions": []}
        else:
            rest.append(j)
            continue

        res["channel"] = channel
        _log_failure(j, url, channel, res)               # Dec 16: host/title of every failed or stuck attempt -> queue/failures.jsonl
        idle_guard.close_job_tabs(j["key"], res.get("outcome"))      # finished / dead job: close its leftover tabs
        dead = dead_end(res) if res["outcome"] in ("failed", "stuck") else None
        if dead:                                          # Nov 8: dead ends are parked at once, no Claude hand-off, no retries
            log(f"    {channel} script dead end ({dead[1]}); {dead[0]}")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": j["key"], **res, "outcome": dead[0], "notes": dead[1]}) + "\n")
            continue
        if res["outcome"] in ("failed", "stuck") and claude_fallback:
            log(f"    {channel} script {res['outcome']} ({res['notes'][:80]}); handing to Claude")
            _SCRIPT_FAILED.add(j["key"])
            rest.append(j)
            continue
        if res["outcome"] in ("failed", "stuck"):
            log(f"    {channel} script {res['outcome']} ({res['notes'][:80]}); left in queue for Claude")
            _LEFT_FOR_CLAUDE.add(j["key"])
            continue
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": j["key"], **res}) + "\n")
    return rest


ATTEMPTS_FILE = os.path.join(QUEUE_DIR, "attempts.json")
MAX_ATTEMPTS = 3     # Nov 8: a job that gets no result / fails this many times is parked as stuck, so cycles stay on fresh jobs
                     # Dec 24 2026: was 2. Browser faults no longer count (see _browser_fault) and retry_sweeper.py re-opens
                     # "no result" parks once more a day later, so a job gets script -> Claude -> sweeper before it is final.


ATTEMPT_COOLDOWN_H = 2    # Dec 25 2026: a burst runs three script passes within minutes; each counted as a try, so a job the
                          # scripts could not finish was parked "no result after 2 tries" before any Claude run saw it (29 jobs
                          # on Dec 24 23:36 and Dec 25 07:00). One try per job per ATTEMPT_COOLDOWN_H counts.


def bump_attempts(key):
    """Count a no-result / failed try for this job; return the new count. At most one count per ATTEMPT_COOLDOWN_H.
    File values are {"n": count, "at": iso} (older entries are plain ints and still read)."""
    try:
        d = json.load(open(ATTEMPTS_FILE, encoding="utf-8"))
    except Exception:
        d = {}
    v = d.get(key, 0)
    n, at = (v.get("n", 0), v.get("at")) if isinstance(v, dict) else (v, None)
    now = datetime.now()
    try:
        if at and (now - datetime.fromisoformat(at)).total_seconds() < ATTEMPT_COOLDOWN_H * 3600:
            return n                                      # same try window: not counted again
    except ValueError:
        pass
    d[key] = {"n": n + 1, "at": now.isoformat(timespec="seconds")}
    json.dump(d, open(ATTEMPTS_FILE, "w", encoding="utf-8"))
    return n + 1


def _browser_fault(key, minutes=90):
    """Dec 23 2026: True when this job's latest logged failure was the browser (CDP attach), not the job. Such a try must not
    count toward parking: 56 jobs were parked as 'no result' on Dec 23 although none of them had a real attempt."""
    try:
        from datetime import datetime as _dt
        for line in reversed(open(os.path.join(QUEUE_DIR, "failures.jsonl"), encoding="utf-8").readlines()[-400:]):
            r = json.loads(line)
            if r.get("key") == key:
                age = (_dt.now() - _dt.fromisoformat(r["at"])).total_seconds() / 60
                return age < minutes and "CDP" in (r.get("notes") or "")
    except Exception:
        pass
    return False


def park(key, why):
    try:
        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(key)} stuck {shlex.quote(why)}")
    except Exception as ex:
        log(f"  could not park {key} ({ex})")


_WD_DOWN = {}


def workday_down(url):
    """True when this Workday tenant redirects to Workday's 'currently unavailable' maintenance page (outage, Nov 14)."""
    import urllib.request
    from urllib.parse import urlparse
    host = urlparse(url).netloc
    if host in _WD_DOWN:
        return _WD_DOWN[host]
    try:
        req = urllib.request.Request(f"https://{host}/", headers={"User-Agent": "Mozilla/5.0"})
        down = "maintenance-page" in urllib.request.urlopen(req, timeout=20).geturl()
    except Exception:
        down = False
    _WD_DOWN[host] = down
    return down


DEAD_ENDS = [   # (regex on the script's stuck note, outcome, reason) - nothing Claude or a retry can do about these
    (r"search for jobs page is loaded", "closed", "link lands on the employer's job search page, posting is gone"),
    # Dec 24 2026: final on the first try, no lane can change these
    (r"(active|secret|top secret|ts/sci|security) clearance|u\.?s\.? citizen(ship)? (is )?required|citizens only|must be a u\.?s\.? citizen",
     "skipped", "posting requires a clearance or U.S. citizenship"),
    (r"no longer (accepting|available|open)|position (has been )?filled|job (has )?expired|posting (has )?expired", "closed", "posting closed"),
    (r"captcha|turnstile|verify you are human|aws waf|access denied", "stuck", "captcha, needs the applicant"),
    (r"limit of 3 applications|3 applications in (?:a )?30|3-in-30", "stuck", "Google Careers 3-in-30-days limit"),
    (r"verification email did not arrive", "stuck", "verification email never arrived"),
    (r"account wall without a usable button", "stuck", "account wall the script cannot use"),
    # Dec 28 2026: UKG's one Auth0 account got locked after repeated wrong-password tries; every retry extends the lock
    (r"account locked after too many incorrect sign-in attempts", "stuck", "UKG account locked, needs the applicant (password reset)"),
    # Dec 24 2026: "could not find an Apply button or any form" is NO LONGER a dead end: the script reads the DOM once, but many
    # employer pages render the apply widget with JS; Claude in Chrome can read those. It is handed to Claude (once, gate rule 3).
]

SCRIPTED = [WORKDAY, GREENHOUSE, LEVER, ASHBY, JAZZHR, ICIMS, UKG, APPLICANTPRO, DAYFORCE]


def _reroute_to_script(reached, had):
    """Dec 24 2026: Claude reached a page one of the SCRIPT lanes drives (Workday, UKG, iCIMS...) and it differs from the link the
    scripts tried (a careers page that redirects to the ATS). The scripts create the account and upload with Playwright, which the
    Claude lane cannot do, so the reached page becomes the job's direct link (apply_queue --set-url requeues it once)."""
    from urllib.parse import urlparse
    try:
        return any(p.search(reached) for p in SCRIPTED) and urlparse(reached).netloc != urlparse(had or "").netloc
    except Exception:
        return False


def dead_end(res):
    note = (res.get("notes") or "").lower()
    for pat, outcome, why in DEAD_ENDS:
        if re.search(pat, note):
            return outcome, why + " (auto-parked)"
    return None


def record(jobs, dry_run, skip_missing=False):
    path = os.path.join(QUEUE_DIR, "results.jsonl")
    results = []
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            try:
                results.append(json.loads(line))
            except ValueError:
                pass
    by_key = {j["key"]: j for j in jobs}
    stuck = []
    for res in results:
        k, outcome = res.get("key"), res.get("outcome", "failed")
        job = by_key.get(k)
        if not job:
            continue
        note = f"{outcome} via {res.get('channel', '?')}: {res.get('notes', '')}"[:400]
        log(f"  {outcome:8s} {job['company'][:25]} | {job['title'][:45]}")
        if dry_run:
            continue
        if outcome == "failed":      # tool trouble (e.g. Chrome extension offline), not a verdict on the job: keep it in the queue
            if _browser_fault(k):
                log("    browser fault, not counted toward parking")
            elif bump_attempts(k) >= MAX_ATTEMPTS + 1:
                park(k, "failed 3 times in a row (auto-parked): " + str(res.get("notes", ""))[:150])
            continue
        vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --mark {shlex.quote(k)} {shlex.quote(outcome)} {shlex.quote(note)}")
        already = outcome == "skipped" and "already applied" in (res.get("notes") or "").lower()
        if outcome == "applied" or already:
            payload = json.dumps({"action": "set_status", "key": k, "status": "Applied",
                                  "note": (f"Applied (auto) {datetime.now():%b %d} via {res.get('channel', '?')}" if not already
                                           else f"Applied (found already submitted, {datetime.now():%b %d})")})
            vps("venv/bin/python -c " + shlex.quote(
                "import sys,json; sys.path.insert(0,'tools/jobs_v2'); import run as R; "
                f"print(R.post_sheet(R.A.load_env(), json.loads({payload!r})))"))
        elif outcome == "stuck":
            stuck.append((job, res))
            reached = res.get("url") or ""
            if reached.startswith("http") and (not job.get("employer_url") or _reroute_to_script(reached, job.get("employer_url"))):
                # Claude found the employer page (or the real ATS behind a careers link): let the scripts retry it
                try:
                    vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(reached)}")
                except Exception as ex:
                    log(f"  could not save employer link ({ex})")
    missing = [] if skip_missing else [j for j in jobs if j["key"] not in {r.get("key") for r in results}]
    for j in missing:
        if not dry_run and j["key"] in _LEFT_FOR_CLAUDE:
            log(f"  no result {j['company'][:25]} | {j['title'][:45]} (left for a Claude run, not counted toward parking)")
        elif not dry_run and _browser_fault(j["key"]):
            log(f"  no result {j['company'][:25]} | {j['title'][:45]} (browser fault, not counted toward parking)")
        elif not dry_run and bump_attempts(j["key"]) >= MAX_ATTEMPTS:
            park(j["key"], "no result after 2 tries (auto-parked: scripts and Claude both could not finish it)")
            log(f"  parked   {j['company'][:25]} | {j['title'][:45]} (no result twice, moved to stuck)")
        else:
            log(f"  no result {j['company'][:25]} | {j['title'][:45]} (left in queue for the next run)")
    if stuck and not dry_run:
        email_stuck(stuck)
    return results


def email_stuck(stuck):
    import job_alert_digest as A
    env = A.load_env()
    lines = [f"{j['title']} at {j['company']}\n  {r.get('url') or j.get('employer_url') or j.get('linkedin_url')}\n"
             f"  Stuck on: {'; '.join(r.get('stuck_questions') or []) or r.get('notes', '')}" for j, r in stuck]
    text = ("The auto-apply run got stuck on these applications. Reply in the chat with the answers (or apply "
            "manually); answers get saved so the agent won't stop on them again.\n\n" + "\n\n".join(lines))
    A.send_email(env, f"🛠 Help needed: {len(stuck)} application(s) stuck", text,
                 "<pre style='font-family:Arial'>" + text.replace("<", "&lt;") + "</pre>")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--timeout-min", type=int, default=90)
    ap.add_argument("--workday-only", action="store_true",
                    help="only Workday jobs, applied by the script (no Claude tokens); stuck ones are left for the next normal run")
    ap.add_argument("--easy-only", action="store_true",
                    help="only simple forms (Greenhouse, Lever, Ashby, JazzHR, Pinpoint) applied by the scripts, any role, no Claude")
    ap.add_argument("--generic-only", action="store_true",
                    help="every other employer form (generic_apply.py), any role, script only, no Claude")
    ap.add_argument("--all-roles", action="store_true", default=True, help="include all eligible collected roles from Job Tracker")
    ap.add_argument("--key", help="apply to this one registry key only (it must be in the queue); used for 'apply this job now'")
    a = ap.parse_args()
    for d in (QUEUE_DIR, FILES, os.path.join(HOME, "logs")):
        os.makedirs(d, exist_ok=True)
    if idle_guard.should_supervise(a):      # Dec 16 2026: wait for 20 min idle, stop + park on any mouse/keyboard input
        sys.exit(idle_guard.supervise(sys.argv[1:]))
    # One run at a time: the scheduled task fires every 2 h, a run can take longer
    lock = os.path.join(QUEUE_DIR, "run.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        # A run killed mid-way (window closed, PC restart) leaves its lock behind: only honour a live owner
        try:
            pid = int(open(lock).read().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        alive = pid and str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                                   capture_output=True, text=True).stdout
        if alive and datetime.now().timestamp() - os.path.getmtime(lock) < 3 * 3600:
            log("another run is still going; skipping this one")
            return
        if alive:
            # Dec 24 2026: a run over 3 h old is hung. Until now only its lock was removed and the process lived on: pid 34824
            # (Dec 23 10:44) sat for 35 h holding the sprint log open, so the 06:30 sprint launcher could not write it and
            # never started python. Kill the whole tree first, then take the lock.
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            time.sleep(2)
        log(f"stale lock removed (pid {pid} {'over 3 h old, killed' if alive else 'not running'})")
        os.remove(lock)
        return main()
    try:
        log(f"run start (limit {a.limit}{', dry run' if a.dry_run else ''})")
        if os.environ.get("APPLY_CDP_URL") and not a.dry_run:      # Dec 23: close frozen Chrome tabs before attaching
            try:
                import recovery
                log(f"  browser preflight: {recovery.preflight()}")
            except Exception as ex:
                log(f"  browser preflight skipped ({str(ex)[:80]})")
        stale = idle_guard.unrecorded_batch()          # an earlier run was stopped (idle guard / crash) before recording its results
        if stale and not a.dry_run:
            log("  recording results left by the stopped run")
            record(stale, False, skip_missing=True)
            idle_guard.batch_recorded()
        use_claude = os.environ.get("APPLY_NO_CLAUDE") != "1" and not a.workday_only and not a.easy_only and not a.generic_only and claude_allowed()
        if not a.workday_only and not a.easy_only and not a.generic_only and not use_claude:
            log("Claude lane over budget for now: script lanes only")
        # without Claude the script lanes take bigger batches, so no run is wasted
        mult = 1 if use_claude else 2
        jobs = queue(a.limit if a.workday_only else CLAUDE_BATCH, a.workday_only, True)   # all roles since Nov 3: the data-center-only month is over
        if a.easy_only:             # simple forms first: the scripts finish these in about a minute each
            easy = re.compile(r"greenhouse\.io|grnh\.se|lever\.co|ashbyhq\.com|applytojob\.com|pinpointhq\.com", re.I)
            jobs = [j for j in queue(400, False, True, True) if easy.search(j.get("employer_url") or "")][:a.limit]
        elif a.generic_only:
            jobs = queue(a.limit, False, True, True)
        elif not a.workday_only and not MAIN_ONLY:      # Workday jobs cost no Claude tokens, so top every run up with some (all roles)
            have = {j["key"] for j in jobs}
            jobs += [j for j in queue(WORKDAY_EXTRA * mult, True, True) if j["key"] not in have]
            have = {j["key"] for j in jobs}
            jobs += [j for j in queue(GENERIC_EXTRA * mult, False, True, True) if j["key"] not in have]
        if a.key:
            jobs = [j for j in jobs if j["key"] == a.key]
            if not jobs:
                log(f"--key {a.key}: not in the apply queue (already attempted, or not on the tracker)")
                return
        if not a.key and not a.dry_run:                 # the application that was parked mid-form goes first
            jobs = idle_guard.parked_first(jobs, [lambda: queue(400, False, True, True), lambda: queue(400, True, True)])
        if not jobs:
            log("queue empty")
            return
        jobs = prepare(jobs, a.dry_run)
        if not jobs:
            log("no job in this batch has a tailored resume yet")
            return
        if not a.dry_run:
            idle_guard.save_batch(jobs)
        open(os.path.join(QUEUE_DIR, "results.jsonl"), "w").close()
        rest = script_lane(jobs, a.dry_run, claude_fallback=use_claude)
        if rest and use_claude and not a.dry_run:    # free page check first; Claude only for a clean form the scripts failed on
            try:
                rest = claude_gate.gate(rest, _SCRIPT_FAILED, os.path.join(QUEUE_DIR, "results.jsonl"), vps, log)
            except Exception as ex:      # Dec 24 2026: a gate error must not end the run; the jobs go to the Claude lane unprobed
                log(f"  claude gate error ({str(ex)[:120]}); sending the batch to Claude unprobed")
        if rest and use_claude:
            with open(os.path.join(QUEUE_DIR, "current.json"), "w", encoding="utf-8") as f:
                json.dump([{k: j[k] for k in ("key", "title", "company", "location", "employer_url", "linkedin_url",
                                              "board_url", "resume_file", "job_description")} | {"sponsor": sponsor_answer.set_job(j)} for j in rest], f, indent=1)
            before_tabs = idle_guard.tab_ids()
            run_claude(len(rest), a.dry_run, a.timeout_min)
            if not a.dry_run:      # Dec 24: jobs the Claude run left without any result line were not tried (see claude_gate.untry)
                try:
                    _got = {json.loads(l).get("key") for l in open(os.path.join(QUEUE_DIR, "results.jsonl"), encoding="utf-8") if l.strip()}
                    _n = claude_gate.untry([j["key"] for j in rest if j["key"] not in _got])
                    if _n:
                        log(f"  {_n} job(s) got no result from Claude: not counted as tried")
                except Exception as _ex:
                    log(f"  untry skipped ({str(_ex)[:80]})")
            if not a.dry_run and not _CLAUDE_QUOTA_HIT[0]:
                claude_used()
        res_all = record(jobs, a.dry_run, skip_missing=_CLAUDE_QUOTA_HIT[0])
        if not a.dry_run:
            idle_guard.batch_recorded()
        if rest and use_claude:
            idle_guard.close_leaked_claude(before_tabs, res_all)
        log("run end")
    finally:
        idle_guard.clear_progress()
        os.remove(lock)


if __name__ == "__main__":
    main()
