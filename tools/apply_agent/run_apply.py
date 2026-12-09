"""
One auto-apply run on the applicant's desktop (follows workflows/auto_apply.md).

  1. Ask the VPS for the next N jobs (tools/jobs_v2/apply_queue.py: data-center focus, sponsors first).
  2. Make sure each has a tailored resume (tailor.py --key on the VPS), download the PDFs.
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
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
HOME = os.path.expanduser(r"~\job_agent")
QUEUE_DIR = os.path.join(HOME, "queue")
FILES = os.path.join(HOME, "files")
BASE_PDF = os.path.join(FILES, "Resume.pdf")
KEY = os.path.expanduser(os.environ.get("VPS_SSH_KEY_PATH", "~/.ssh/id_ed25519"))
VPS = os.environ.get("VPS_USER", "ubuntu") + "@" + os.environ.get("VPS_HOST", "your.vps.ip")


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(os.path.join(HOME, "logs", "run_apply.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def vps(cmd, timeout=900):
    r = subprocess.run(["ssh", "-o", "ConnectTimeout=20", "-i", KEY, VPS, f"cd ~/job_v2 && {cmd}"],
                       capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"VPS command failed: {cmd[:80]}: {r.stderr[-400:]}")
    return r.stdout


def queue(limit, workday=False, all_roles=False, generic=False):
    flags = (" --workday" if workday else "") + (" --generic" if generic else "") + (" --all-roles" if all_roles else "")
    return json.loads(vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --limit {limit}{flags}"))


def prepare(jobs):
    """Tailor missing resumes on the VPS (free models), then download every PDF."""
    for j in jobs:
        if not j["resume_pdf"]:
            log(f"  tailoring resume: {j['company']} | {j['title']}")
            try:
                vps(f"venv/bin/python tools/jobs_v2/tailor.py --key {shlex.quote(j['key'])}", timeout=600)
            except Exception as e:
                log(f"  tailoring failed ({e}); base resume will be used")
    fresh = {j["key"]: j for j in queue(len(jobs) + 20)}
    for j in jobs:
        j["resume_pdf"] = (fresh.get(j["key"]) or j)["resume_pdf"]
        j["resume_file"] = BASE_PDF
        if j["resume_pdf"]:
            local = os.path.join(FILES, j["resume_pdf"])
            r = subprocess.run(["scp", "-q", "-i", KEY, f"{VPS}:~/job_v2/.tmp/tailored/{j['resume_pdf']}", local],
                               capture_output=True, text=True)
            if r.returncode == 0:
                j["resume_file"] = local
    return jobs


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
Do not ask questions: nobody is watching. When a job is stuck, record why and move on.
When all jobs are done, reply with a one-line summary."""


def run_claude(n, dry_run, timeout_min):
    mode = ("DRY RUN: fill each application completely but do NOT click Submit; record outcome 'ready' instead of "
            "'applied'." if dry_run else "Submit each application once it is complete.")
    prompt = PROMPT.format(queue_file=os.path.join(QUEUE_DIR, "current.json"), n=n, mode=mode,
                           results_file=os.path.join(QUEUE_DIR, "results.jsonl"))
    # --add-dir: Claude in Chrome can only upload files from folders shared with the session (Oct 19 test)
    cmd = ["claude", "-p", "--chrome", "--no-session-persistence", "--add-dir", FILES, "--add-dir", QUEUE_DIR,
           "--allowedTools", "mcp__claude-in-chrome__*,Read,Write,Edit"]
    log(f"  starting Claude ({'dry run' if dry_run else 'submitting'}) for {n} job(s)")
    try:
        r = subprocess.run(cmd, input=prompt, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout_min * 60)
        out = (r.stdout or "").strip() + ("\n" + r.stderr.strip() if r.stderr.strip() else "")
    except subprocess.TimeoutExpired:
        out = f"timed out after {timeout_min} min"
    log("  Claude: " + out[-600:].replace("\n", " | "))
    return out


WORKDAY = re.compile(r"myworkdayjobs\.com", re.I)
GREENHOUSE = re.compile(r"greenhouse\.io|grnh\.se", re.I)
LEVER = re.compile(r"jobs\.lever\.co", re.I)
ASHBY = re.compile(r"jobs\.ashbyhq\.com|ashbyhq\.com", re.I)
JAZZHR = re.compile(r"applytojob\.com", re.I)
OTHER_ATS = re.compile(r"ashbyhq\.com|workable\.com|applytojob\.com|pinpointhq\.com|betterteam\.com|bamboohr\.com|"
                       r"smartrecruiters\.com|icims\.com|taleo\.net|jobvite\.com|oraclecloud\.com|adp\.com|"
                       r"paycom|paycor|rippling\.com|recruitee\.com", re.I)
WORKDAY_EXTRA = 8      # extra script-applied Workday jobs added to each normal run
GENERIC_EXTRA = 8      # same for other portals with a plain employer form (generic_apply.py)
# Token budget: script lanes are free, the Claude lane is not. Run the scripts every time, Claude only now and then.
CLAUDE_MAX_PER_DAY = 60    # Claude lane runs per calendar day
CLAUDE_MIN_GAP_H = 0.25       # hours between Claude lane runs
CLAUDE_BATCH = 12          # jobs handed to Claude per run (9 jobs took 5 minutes on Oct 31)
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


def script_lane(jobs, dry_run, claude_fallback=True):
    """Direct ATS jobs applied by dedicated Playwright scripts (Workday, Greenhouse, Lever).
    Free models/rules only, no Claude tokens. Returns the jobs left for the Claude agent;
    results go to results.jsonl in the same shape."""
    import workday_apply
    import greenhouse_apply
    import lever_apply
    import ashby_apply
    import jazzhr_apply
    rest = []
    path = os.path.join(QUEUE_DIR, "results.jsonl")
    for j in jobs:
        url = next((u for u in (j.get("employer_url"), j.get("board_url")) if u), "")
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
        dead = dead_end(res) if res["outcome"] in ("failed", "stuck") else None
        if dead:                                          # Nov 8: dead ends are parked at once, no Claude hand-off, no retries
            log(f"    {channel} script dead end ({dead[1]}); {dead[0]}")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": j["key"], **res, "outcome": dead[0], "notes": dead[1]}) + "\n")
            continue
        if res["outcome"] in ("failed", "stuck") and claude_fallback:
            log(f"    {channel} script {res['outcome']} ({res['notes'][:80]}); handing to Claude")
            rest.append(j)
            continue
        if res["outcome"] in ("failed", "stuck"):
            log(f"    {channel} script {res['outcome']} ({res['notes'][:80]}); left in queue for Claude")
            continue
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": j["key"], **res}) + "\n")
    return rest


ATTEMPTS_FILE = os.path.join(QUEUE_DIR, "attempts.json")
MAX_ATTEMPTS = 2     # Nov 8: a job that gets no result / fails this many times is parked as stuck, so cycles stay on fresh jobs


def bump_attempts(key):
    """Count a no-result / failed try for this job; return the new count."""
    try:
        d = json.load(open(ATTEMPTS_FILE, encoding="utf-8"))
    except Exception:
        d = {}
    d[key] = d.get(key, 0) + 1
    json.dump(d, open(ATTEMPTS_FILE, "w", encoding="utf-8"))
    return d[key]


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
    (r"captcha", "stuck", "captcha, left for the applicant"),
    (r"verification email did not arrive", "stuck", "verification email never arrived"),
    (r"account wall without a usable button", "stuck", "account wall the script cannot use"),
    (r"could not find an apply button or any form", "stuck", "no apply button or form on the page"),
]


def dead_end(res):
    note = (res.get("notes") or "").lower()
    for pat, outcome, why in DEAD_ENDS:
        if re.search(pat, note):
            return outcome, why + " (auto-parked)"
    return None


def record(jobs, dry_run):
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
            if bump_attempts(k) >= MAX_ATTEMPTS + 1:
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
            if reached.startswith("http") and not job.get("employer_url"):     # Claude found the employer page: let the scripts retry it
                try:
                    vps(f"venv/bin/python tools/jobs_v2/apply_queue.py --set-url {shlex.quote(k)} {shlex.quote(reached)}")
                except Exception as ex:
                    log(f"  could not save employer link ({ex})")
    missing = [j for j in jobs if j["key"] not in {r.get("key") for r in results}]
    for j in missing:
        if not dry_run and bump_attempts(j["key"]) >= MAX_ATTEMPTS:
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
    a = ap.parse_args()
    for d in (QUEUE_DIR, FILES, os.path.join(HOME, "logs")):
        os.makedirs(d, exist_ok=True)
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
        log(f"stale lock removed (pid {pid} {'over 3 h old' if alive else 'not running'})")
        os.remove(lock)
        return main()
    try:
        log(f"run start (limit {a.limit}{', dry run' if a.dry_run else ''})")
        use_claude = not a.workday_only and not a.easy_only and not a.generic_only and claude_allowed()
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
        elif not a.workday_only:      # Workday jobs cost no Claude tokens, so top every run up with some (all roles)
            have = {j["key"] for j in jobs}
            jobs += [j for j in queue(WORKDAY_EXTRA * mult, True, True) if j["key"] not in have]
            have = {j["key"] for j in jobs}
            jobs += [j for j in queue(GENERIC_EXTRA * mult, False, True, True) if j["key"] not in have]
        if not jobs:
            log("queue empty")
            return
        jobs = prepare(jobs)
        open(os.path.join(QUEUE_DIR, "results.jsonl"), "w").close()
        rest = script_lane(jobs, a.dry_run, claude_fallback=use_claude)
        if rest and use_claude:
            with open(os.path.join(QUEUE_DIR, "current.json"), "w", encoding="utf-8") as f:
                json.dump([{k: j[k] for k in ("key", "title", "company", "location", "employer_url", "linkedin_url",
                                              "board_url", "resume_file", "job_description")} for j in rest], f, indent=1)
            run_claude(len(rest), a.dry_run, a.timeout_min)
            if not a.dry_run:
                claude_used()
        record(jobs, a.dry_run)
        log("run end")
    finally:
        os.remove(lock)


if __name__ == "__main__":
    main()
