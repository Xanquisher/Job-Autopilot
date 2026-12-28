"""
Job Tracker v2 - hourly run.

  collect (JobSpy LinkedIn/Glassdoor/Indeed + employer career sites + Google Jobs + alert emails)
  -> Registry: drop anything ever seen before (source id, company+title, near-duplicate)
  -> relevance rules -> LinkedIn page check (exact posting time, closed postings) -> full descriptions
  -> keep jobs posted within FRESH_HOURS -> score -> push to the v2 sheet
  -> email: strong fits posted < VERY_FRESH_HOURS right away; summary at 7am / 1pm / 7pm ET

Usage:
    python tools/jobs_v2/run.py                # normal hourly run
    python tools/jobs_v2/run.py --sweep        # force the full-day catch-up sweep
    python tools/jobs_v2/run.py --dry-run      # collect + decide, but don't write the sheet, registry or email
    python tools/jobs_v2/run.py --no-jobspy    # skip JobSpy (testing)

.env: SHEET_V2_WEBHOOK_URL, SHEET_V2_WEBHOOK_SECRET (+ SERPAPI_KEY, ALERT_GMAIL_* used by v1 too)
"""

import argparse
import html
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import config as C  # noqa: E402
import sources as S  # noqa: E402
from registry import Registry  # noqa: E402
from fit import check_fit  # noqa: E402
import h1b  # noqa: E402
import laptop_drop as LD  # noqa: E402  (Dec 27 2026: Workday sites the VPS is refused by, fetched on the laptop)
import pay  # noqa: E402
import job_excel as jx  # noqa: E402
import job_alert_digest as A  # noqa: E402

ET = ZoneInfo("America/New_York")
V1_SHEET_ID = "<drive-id>"  # the v1 Job Tracker; v2 must never write there

# Job-ad aggregators / mirror sites that show up as the "company"
AGGREGATOR = re.compile(r"remote quest|jobgether|talents? by vaia|bebee|lensa|jooble|jobright|virtual vocations|"
                        r"hiring ?cafe|gigfinder|jobs? ?for |salutemyjob|wfzone|learn4good|jobleads|talent\.com|"
                        r"cyberjobs|careerbuilder|ziprecruiter|dice\b|recruit\.net|jobilize|snagajob", re.I)
# v2-only title rules (v1's shared filters stay untouched): numbered senior grades like "Engineer 4"
V2_TITLE_EXCLUDE = re.compile(r"\b(engineer|administrator|analyst|specialist)\s*,?\s*(level\s*)?[4-9]\b|"
                              r"\b(engineer|administrator)\s+(iv|v|vi)\b|"
                              r"tender|quotation|estimator|proposal|pre-?sales|\bsales\b|business development", re.I)
# v2-only extra titles: companies name data-center / infrastructure operations work many ways
# ("Technology Operations Analyst - Data Center Services"). The AI fit check (phase 2) replaces this.
V2_TITLE_INCLUDE = re.compile(r"data ?cent(er|re)|technology operations (analyst|engineer|specialist)|"
                              r"infrastructure (operations|analyst|specialist)|it operations (analyst|engineer)|"
                              r"network (operations|services|deployment|implementation)|noc\b|"
                              r"deployment engineer|hardware (engineer|operations|deployment)|fleet (engineer|operations)|"
                              r"server (engineer|operations)|colocation|dc ?ops\b|"
                              # Nov 16 2026: the sheet ran empty, so the closest adjacent titles are let in (the AI fit check still gates them)
                              r"(cloud|azure|aws|virtualization|vmware|windows|linux|unix) (operations |infrastructure |systems )?"
                              r"(engineer|administrator|admin)|"
                              r"it (infrastructure|systems?|operations|network|engineer|administrator|admin)|"
                              r"(voip|unified communications|collaboration|wireless|wifi|firewall|network security) "
                              r"(engineer|administrator)|infrastructure engineer|"
                              # Dec 3 2026 (the applicant: "more applications"): supply was the bottleneck (queue empty by 8 AM). Adjacent
                              # IT titles are let in; EXCLUDE (senior/lead/intern...) and the AI fit check still gate them.
                              r"\bit (specialist|support (specialist|engineer|analyst))\b|(?<!business )(?<!business\s)systems? analyst|"
                              r"\bnetwork (analyst|specialist)\b|\bit (infrastructure|operations) (specialist|analyst)\b", re.I)
# Dec 3 2026 (the applicant): cloud engineer, DevOps engineer, SRE and security engineer/analyst were tried and removed on request.


def v2_relevant(j):
    """v1 rules, plus the extra infrastructure-operations titles (still subject to every exclusion)."""
    if jx.relevance_ok(j):
        return True
    if not V2_TITLE_INCLUDE.search(j["title"]) or jx.EXCLUDE.search(j["title"]):
        return False
    if jx.EXCLUDED_COMPANIES.search(j.get("company") or "") or not jx.location_ok(j.get("location", "")):
        return False
    # Nov 20 2026: the title is checked too ("...-No sponsorship" slipped through this path)
    return not (jx.DESC_EXCLUDE.search(j.get("description") or "") or jx.DESC_EXCLUDE.search(j["title"]))


# ---- Dec 12 2026 (the applicant): matching rule for jobs from the Greenhouse / Lever / Ashby / Workday board feeds -----------
# 1) location + level/non-IT title exclusions + Amazon; 2) once the full description is known: drop citizenship / clearance /
# no-sponsorship (the existing DESC_EXCLUDE rules); 3) keep any job whose description shows networking alignment, scored with
# keywords only (no AI). The old include-list of titles is NOT used for these jobs.
BOARD_ATS = ("greenhouse", "lever", "ashby", "workday", "smartrecruiters", "workable", "bamboohr", "recruitee")
NET_STRONG = re.compile(r"tcp/?ip|\brouting\b|\brouters?\b|\bswitching\b|\bswitch(es)?\b|\bbgp\b|\bospf\b|\beigrp\b|\bvlans?\b|\bmpls\b|"
                        r"\bcisco\b|\bjuniper\b|\barista\b|palo alto|fortinet|\bf5\b|sd-?wan|load balanc|\bnoc\b|network operations|"
                        r"cabling|\bccna\b|\bccnp\b|\bsubnet|\blan\b|\bwan\b|wi-?fi|wireless (network|access)|network (infrastructure|engineer|administr|security|monitoring|device|design|troubleshoot)", re.I)
NET_WEAK = re.compile(r"(?<!social )(?<!professional )\bnetwork(s|ing)?\b(?! of| effect| event)|\bdns\b|\bdhcp\b|\bvpn\b|\bfirewalls?\b|"
                      r"data ?cent(er|re)|\bfiber\b|\bfibre\b|packet|bandwidth|\bwireshark\b|\bnetflow\b|\bsnmp\b|\bipv[46]\b|\bnat\b|"
                      r"\bhypervisor|\bvmware\b|\bcolocation\b|\bcolo\b", re.I)


def is_board_job(j):
    return j.get("source") == "Company site" and any((s or "").split(":")[0] in BOARD_ATS for s in j.get("source_ids", []))


def net_score(text):
    """(strong keyword kinds, weak keyword kinds) found in a description."""
    strong = {m.group(0).lower() for m in NET_STRONG.finditer(text or "")}
    weak = {m.group(0).lower() for m in NET_WEAK.finditer(text or "")}
    return len(strong), len(weak)


def net_aligned(text):
    s, w = net_score(text)
    return s >= 2 or (s >= 1 and w >= 2) or w >= 4     # tightened after the Dec 12 dry run: (1 strong, 1 weak) let sellers / testers in


def board_ok(j):
    """Gate for board-feed jobs. Before a description exists only location / level / company rules apply; with one,
    citizenship-clearance-sponsorship rules and the networking score apply too. Sets j['_why'] when it says no."""
    j.pop("_why", None)
    if jx.EXCLUDED_COMPANIES.search(j.get("company") or "") or not jx.location_ok(j.get("location", "")):
        j["_why"] = "board job: location / company rules"; return False
    if jx.EXCLUDE.search(j["title"]) or V2_TITLE_EXCLUDE.search(j["title"]) or re.search(r"\b(seller|producer|marketing|designer|penetration|recruiter)\b", j["title"], re.I):
        j["_why"] = "board job: senior level or non-IT title"; return False
    desc = re.sub(r"\s+", " ", j.get("description") or "").strip()
    if len(desc) < 400:
        return True                      # no real description yet: the no-description filter decides
    if jx.DESC_EXCLUDE.search(desc) or jx.DESC_EXCLUDE.search(j["title"]):
        j["_why"] = "description rules (clearance / citizenship / no sponsorship)"; return False
    if not net_aligned(desc + " " + j["title"]):
        j["_why"] = "board job: not enough networking in the description"; return False
    return True


# ---- Dec 27 2026 (the applicant: "data center jobs addition to our main job tracker sheet") -----------------------------------
# Data center technician titles ("Data Center Technician", "Network & Data Center Field Technician", "Data Center Tech")
# used to be dropped by the technician / tech words in job_excel.EXCLUDE. On this path only those two words are relaxed:
# every other exclusion (senior / lead / staff / director / intern / clearance / facilities / mechanical / electrical ...),
# the location, company, description and no-description rules, the networking score for board-feed jobs and the AI fit
# check (fit.py treats these titles like network / data center engineer titles) all still apply. Matching jobs carry
# j["_dc"] = True and are delivered to the C.DC_TAB tab (and All Jobs) instead of the day tab.
DC_TITLE = re.compile(r"data ?cent(er|re)|datacenter|colocation", re.I)
DC_TECH_WORD = re.compile(r"\btechnician\b|\btech\b", re.I)
_EXCLUDE_DC_PATTERN = jx.EXCLUDE.pattern.replace(r"technician|\btech\b|", "").replace(r"smart ?hands?|", "")
assert "technician" not in _EXCLUDE_DC_PATTERN and r"\bsenior\b" in _EXCLUDE_DC_PATTERN and "facilit" in _EXCLUDE_DC_PATTERN
EXCLUDE_DC = re.compile(_EXCLUDE_DC_PATTERN, re.I)


def dc_title(j):
    """A data center technician title that only the technician/tech words would have excluded."""
    t = j.get("title") or ""
    if not (DC_TITLE.search(t) and DC_TECH_WORD.search(t)):
        return False
    if EXCLUDE_DC.search(t) or V2_TITLE_EXCLUDE.search(t) or re.search(r"\b(manager|supervisor|leader)\b", t, re.I):
        return False
    return True


def dc_ok(j):
    """Gate for dc_title jobs: the same rules as board_ok minus the technician word. Sets j['_why'] when it says no."""
    j.pop("_why", None)
    if jx.EXCLUDED_COMPANIES.search(j.get("company") or "") or jx.EXCLUDED_COMPANIES.search(j["title"]):
        j["_why"] = "data center path: company rules"; return False
    if not jx.location_ok(j.get("location", "")):
        j["_why"] = "data center path: location rules"; return False
    desc = re.sub(r"\s+", " ", j.get("description") or "").strip()
    if jx.DESC_EXCLUDE.search(j["title"]) or (desc and jx.DESC_EXCLUDE.search(desc)):
        j["_why"] = "description rules (clearance / citizenship / no sponsorship)"; return False
    if len(desc) >= 400 and is_board_job(j) and not net_aligned(desc + " " + j["title"]):
        j["_why"] = "board job: not enough networking in the description"; return False
    return True


def rel(j):
    """v2_relevant for ordinary jobs; board_ok for Greenhouse / Lever / Ashby / Workday feed jobs;
    dc_ok for data center technician titles (Dec 27 2026)."""
    if dc_title(j):
        j["_dc"] = True
        return dc_ok(j)
    return board_ok(j) if is_board_job(j) else v2_relevant(j)


TRUSTED_APPLY = re.compile(r"myworkdayjobs|greenhouse|lever\.co|ashbyhq|icims|smartrecruiters|taleo|successfactors|"
                           r"jobvite|workable|bamboohr|paylocity|adp\.com|dayforce|ultipro|oraclecloud|linkedin\.com|"
                           r"indeed\.com|glassdoor\.com", re.I)


def best_apply_link(job):
    """Employer-direct link when we have one; avoid scraper-mirror sites from Google Jobs."""
    if job.get("direct_url") and not AGGREGATOR.search(job["direct_url"]):
        return job["direct_url"]
    company = re.sub(r"[^a-z0-9]", "", (job.get("company") or "").lower())[:8]
    for link in job.get("apply_options") or []:
        host = urllib.parse.urlparse(link).netloc.lower()
        if "adzuna." in host:
            continue                      # Dec 12 2026: Adzuna is only a redirect, never collected
        if (company and company in host.replace("-", "").replace(".", "")) or TRUSTED_APPLY.search(host):
            return link
    return job.get("url", "")


_LI = {"last": 0.0, "fails": 0, "tripped": False}


def linkedin_verify(job):
    """Exact posting time + closed check from LinkedIn's public job page (reuses v1 logic)."""
    import job_board_alerts as B
    lid = next((s.split(":", 1)[1] for s in job.get("source_ids", []) if s.startswith("linkedin:")), None)
    if not lid:
        return True
    probe = {"linkedin_id": lid, "posted": "", "posted_dt": None, "salary": job.get("salary", ""), "job_type": "",
             "description": "", "company": job["company"], "location": job["location"]}
    if _LI["tripped"]:
        return None        # LinkedIn already refused 3 jobs in a row this run: leave the rest for the next hourly run
    # Dec 11 2026: slow, polite fetching. >= 3-5 s between jobs, then one extra retry after a 30 s pause (linkedin_check
    # itself already retries 3 times with 4/8/12 s backoff). Three failed jobs in a row stop LinkedIn for this run.
    gap = 3.0 + random.random() * 2.0 - (time.time() - _LI["last"])
    if gap > 0:
        time.sleep(gap)
    status = None
    for pause in (0, 30):
        if pause:
            time.sleep(pause)
        status = B.linkedin_check(probe)
        _LI["last"] = time.time()
        if status is not None:
            break
    if status is None:
        _LI["fails"] += 1
        _LI["tripped"] = _LI["fails"] >= 3
    else:
        _LI["fails"] = 0
    if status is False:
        return False
    if status is None:
        return None       # LinkedIn throttled the check: caller retries next run if the posting time is unknown
    if probe.get("posted_dt"):
        job["posted_at"], job["posted_basis"] = probe["posted_dt"], "linkedin page"
    for f in ("description", "job_type", "salary"):
        if probe.get(f) and not job.get(f):
            job[f] = probe[f]
    time.sleep(1.0)
    return True


def fit_label(score):
    return "Strong" if score >= C.STRONG_FIT_SCORE else "Possible" if score >= 55 else "Low"


def to_row(j, found_iso):
    desc = re.sub(r"\n{3,}", "\n\n", (j.get("description") or "").strip())
    safe = lambda s: ("'" + s) if str(s)[:1] in "=+-@" else str(s or "")
    link = lambda url, label: f'=HYPERLINK("{url.replace(chr(34), "%22")}","{label.replace(chr(34), chr(39))[:200]}")' if url else label
    srcs = ", ".join(j.get("sources") or [j["source"]])
    # Order must match HEADERS in sheet_webhook_v2.gs: #, Title, Company, My Status (pinned), then the rest
    return [
        "", link(j["apply"], j["title"]), safe(j["company"]), "",
        safe(j["location"]), safe(j.get("salary") or "Not listed"), j.get("job_type") or "",
        j["posted_at"].astimezone(ET).isoformat(timespec="minutes") if j.get("posted_at") else "",
        "", link(j["apply"], "Apply"),
        "",                                   # Resume: filled later by tailor.py
        j["score"], j["fit"], j["fit_reason"], j["mode"], j["level"],
        ", ".join(j["skills"]), j["h1b"], j["staffing"], srcs, safe(desc[:6000]), "", found_iso, j["key"],
    ]


SHEET_MAX_AGE_DAYS = 21  # Dec 11 2026 (the applicant): only touch sheet rows for jobs from the last 3 weeks


def _too_old_keys(keys):
    """Keys whose job (posted_at, else first_seen) is older than SHEET_MAX_AGE_DAYS. Unknown keys pass."""
    keys = [k for k in keys if k and not str(k).startswith("__")]
    if not keys:
        return set()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SHEET_MAX_AGE_DAYS)).isoformat()
    old = set()
    try:
        db = Registry().db
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            q = f"SELECT key, COALESCE(posted_at, first_seen) FROM jobs WHERE key IN ({','.join('?' * len(chunk))})"
            for k, d in db.execute(q, chunk):
                if d and d < cutoff:
                    old.add(k)
    except Exception as e:  # never block a sheet write because the age check failed
        print(f"  sheet age check skipped: {e}")
    return old


def post_sheet(env, payload):
    act = payload.get("action")
    if act in ("set_status", "save_resume") and payload.get("key") in _too_old_keys([payload.get("key")]):
        return {"ok": True, "skipped": "older than 3 weeks, sheet not updated"}
    if act == "h1b_sync" and isinstance(payload.get("updates"), dict):
        old = _too_old_keys(list(payload["updates"]))
        payload["updates"] = {k: v for k, v in payload["updates"].items() if k not in old}
    url = env.get("SHEET_V2_WEBHOOK_URL")
    if not url:
        raise RuntimeError("SHEET_V2_WEBHOOK_URL not set")
    payload["secret"] = env.get("SHEET_V2_WEBHOOK_SECRET", "")
    data, last = json.dumps(payload).encode(), None
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode())
        except (ValueError, OSError) as e:
            last = e
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"sheet webhook failed: {last}")


def visa_tag(h):
    h = h or ""
    if "CAP-EXEMPT" in h:
        return ' <b style="color:#0a7d32">· cap-exempt</b>'
    if "network/sys" in h:
        return ' <b style="color:#0a7d32">· sponsors network roles</b>'
    if h.startswith("Sponsors"):
        return ' <span style="color:#555">· H-1B sponsor</span>'
    return ""


def email_jobs(env, subject, heading, jobs, sheet_url, note=""):
    rows = "".join(
        f'<tr><td style="padding:4px 10px 4px 0;font-weight:700">{j["score"]}</td><td style="padding:4px 0">'
        f'<a href="{html.escape(j["apply"])}">{html.escape(j["title"])}</a> '
        f'<span style="color:#555">· {html.escape(j["company"])} · {html.escape(j["location"])}'
        f'{" · " + html.escape(j["salary"]) if j.get("salary") else ""} · posted {html.escape(j["posted_label"])}</span>'
        f'{visa_tag(j.get("h1b"))}'
        f'{" · <a href=" + chr(34) + html.escape(j["resume"]) + chr(34) + ">tailored resume</a>" if j.get("resume") else ""}</td></tr>'
        for j in jobs[:30])
    more = f"<p>…and {len(jobs) - 30} more in the sheet.</p>" if len(jobs) > 30 else ""
    body = (f'<div style="font-family:Arial,sans-serif;max-width:720px"><h2 style="margin:0 0 6px">{html.escape(heading)}</h2>'
            f'<p><a href="{sheet_url}" style="font-weight:700">Open Job Tracker v2 →</a> {html.escape(note)}</p>'
            f'<table>{rows}</table>{more}</div>')
    text = f"{heading}\n{sheet_url}\n\n" + "\n".join(f"[{j['score']}] {j['title']} | {j['company']} | {j['apply']}" for j in jobs)
    return A.send_email(env, subject, text, body)


def posted_label(dt):
    if not dt:
        return "time unknown"
    h = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    return "< 1h ago" if h < 1 else f"{int(h)}h ago"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-jobspy", action="store_true")
    ap.add_argument("--no-email", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    env = A.load_env()
    for k in ("SHEET_V2_WEBHOOK_URL", "SHEET_V2_WEBHOOK_SECRET"):
        env.setdefault(k, os.environ.get(k, ""))
    reg = Registry()
    now = datetime.now(timezone.utc)
    now_et = now.astimezone(ET)
    started = now.isoformat(timespec="seconds")
    sweep = args.sweep or now_et.hour == C.SWEEP_HOUR_ET
    print(f"[{now_et:%Y-%m-%d %H:%M} ET] v2 run{' (daily sweep)' if sweep else ''}")

    # ---------------------------------------------------------------- collect
    t0 = time.time(); stage = {}
    raw, errors = [], []
    if not args.no_jobspy:
        lb, n = (C.SWEEP_LOOKBACK, C.SWEEP_RESULTS) if sweep else (C.HOURLY_LOOKBACK, C.HOURLY_RESULTS)
        _t = time.time(); got, err = S.jobspy_jobs(C.JOBSPY_QUERIES, C.JOBSPY_SITES, lb, n); stage["c_jobspy"] = time.time() - _t
        raw += got; errors += err
        if sweep:
            for loc in C.EXTRA_LOCATIONS:
                got, err = S.jobspy_jobs(C.JOBSPY_QUERIES[:4], ["linkedin"], lb, 30, location=loc)
                raw += got; errors += err
    _t = time.time(); got, err = S.ats_jobs(C.ATS_TARGETS, max_age_hours=C.FRESH_HOURS + 6); stage["c_company_sites"] = time.time() - _t
    raw += got; errors += err
    # Dec 27 2026: Workday sites that answer 429 to this VPS are fetched by the laptop (wd_laptop_collect.py) and
    # dropped in .tmp/laptop_workday.json; same dedupe / rules / sheet path as every other collected job
    _t = time.time(); got, err = LD.laptop_drop_jobs(max_age_hours=C.FRESH_HOURS + 6); stage["c_laptop_drop"] = time.time() - _t
    raw += got; errors += err
    if got:
        print(f"  laptop workday drop: {len(got)} job(s) from the laptop collector")
    hour_key = now_et.strftime("%Y-%m-%d %H")
    # SerpAPI is shared with v1 (250 free searches/month): v2 only uses it once V2_USE_SERPAPI=1 (after v1 retires)
    if (env.get("V2_USE_SERPAPI") == "1" and now_et.hour in C.SERPAPI_SCHEDULE and env.get("SERPAPI_KEY")
            and reg.kv_get("serpapi_last") != hour_key):
        got, err = S.serpapi_jobs(env["SERPAPI_KEY"], C.SERPAPI_SCHEDULE[now_et.hour])
        raw += got; errors += err
        if not args.dry_run:
            reg.kv_set("serpapi_last", hour_key)
    # Alert emails already processed in earlier runs are skipped (only a header fetch): re-downloading
    # 2-3 days of alerts every hour took 10-12 min. IDs are saved only after this run finishes.
    alert_seen = reg.kv_get("alert_mids", {})
    new_mids = []
    _t = time.time(); got, err = S.alert_jobs(env, hours=30, skip_ids=set(alert_seen), seen_out=new_mids)
    stage["c_alert_emails"] = time.time() - _t
    raw += got; errors += err
    # Jobs found in ordinary emails (recruiter / employer openings): same filters, then the sheet (the applicant, Nov 9 2026)
    email_seen = reg.kv_get("email_job_mids", {})
    new_email_mids = []
    try:
        import email_job_source as EJ
        _t = time.time(); got, err = EJ.email_jobs(env, hours=30, skip_ids=set(email_seen), seen_out=new_email_mids)
        stage["c_email_jobs"] = time.time() - _t
        raw += got; errors += err
    except Exception as e:
        errors.append(f"email jobs: {e}")
    stage['collect'] = time.time() - t0
    counts = {}
    for j in raw:
        counts[j["source"]] = counts.get(j["source"], 0) + 1
    print("  collected:", counts or "nothing", "| errors:", len(errors))
    for e in errors[:8]:
        print("   !", e)
    if len(errors) > 8:   # Dec 27 2026: the rest were invisible (157 Workday sites 429 every run, only 8 shown)
        import collections as _cl
        grp = _cl.Counter(re.sub(r"\d+", "N", e.split(": ", 1)[-1])[:60] + " (" + e.split("/")[0] + ")" for e in errors[8:])
        print("   ! ... and", len(errors) - 8, "more:", "; ".join(f"{v}x {k}" for k, v in grp.most_common(4)))
    try:   # Dec 27 2026: the full error list tells the laptop collector which Workday sites refuse this VPS
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), ".tmp", "collect_errors.json"), "w", encoding="utf-8") as _f:
            json.dump({"at": now.isoformat(timespec="seconds"), "errors": errors}, _f)
    except Exception:
        pass

    # ---------------------------------------------------------------- decide
    t1 = time.time(); ai_secs = 0.0; li_secs = 0.0
    fresh_cut = now - timedelta(hours=C.FRESH_HOURS)
    batch, seen_now, stats = [], {}, {"dup": 0, "irrelevant": 0, "stale": 0, "closed": 0, "unknown_age": 0}
    for j in raw:
        if not j.get("title") or not j.get("company"):
            continue
        j.setdefault("sources", [j["source"]])
        key = reg.find(j)
        if key:                                  # seen in an earlier run (sent, filtered or stale): never again
            if not args.dry_run:
                reg.link(j, key)
            stats["dup"] += 1
            continue
        k2 = (re.sub(r"[^a-z0-9]", "", j["company"].lower()), re.sub(r"[^a-z0-9]", "", j["title"].lower()))
        if k2 in seen_now:                       # same job from two sources in this run: merge
            m = seen_now[k2]
            if j["source"] not in m["sources"]:
                m["sources"].append(j["source"])
            m["source_ids"] = list(dict.fromkeys(m.get("source_ids", []) + j.get("source_ids", [])))
            if j.get("gh") and not m.get("gh"):
                m["gh"] = j["gh"]            # Greenhouse board id: lets the description be fetched for a merged job
            for f in ("salary", "description", "direct_url", "job_type"):
                if j.get(f) and len(str(j[f])) > len(str(m.get(f) or "")):
                    m[f] = j[f]
            if j.get("posted_basis") in ("exact", "linkedin page") and m.get("posted_basis") not in ("exact", "linkedin page"):
                m["posted_at"], m["posted_basis"] = j["posted_at"], j["posted_basis"]
            continue
        seen_now[k2] = j

    for j in seen_now.values():
        status, reason = "sent", ""
        if AGGREGATOR.search(j["company"]):
            status, reason = "filtered", "job-ad aggregator, not the employer"
        elif not rel(j):
            status, reason = "filtered", j.pop("_why", "not a matching networking/infra role (rules)")
        if status == "sent" and V2_TITLE_EXCLUDE.search(j["title"]):
            status, reason = "filtered", "senior level (numbered grade)"
        if status == "sent" and "LinkedIn" in j["sources"]:
            _t = time.time(); _ok = linkedin_verify(j); li_secs += time.time() - _t
            if _ok is None and len(re.sub(r"\s+", " ", j.get("description") or "").strip()) < 400:
                # Dec 11 2026: description fetch failed/throttled -> keep it off the sheet, try again next hourly run
                status, reason = "retry", "LinkedIn description fetch throttled"; stats["li_desc_retry"] = stats.get("li_desc_retry", 0) + 1
            elif _ok is None and not j.get("posted_at"):
                # Unverified and no posting time: don't record it, so the next hourly run tries again
                status, reason = "retry", "LinkedIn check throttled"; stats["li_retry"] = stats.get("li_retry", 0) + 1
            elif _ok is False:
                status, reason = "filtered", "closed on LinkedIn"; stats["closed"] += 1
            elif not rel(j):  # the page's full description can reveal clearance / no-sponsorship
                status, reason = "filtered", j.pop("_why", "description rules (clearance / citizenship / no sponsorship)")
        if status == "sent" and j.get("gh") and not j.get("description"):
            j["description"] = S.greenhouse_description(j)
            if not rel(j):
                status, reason = "filtered", j.pop("_why", "description rules (clearance / citizenship / no sponsorship)")
        # Dec 11 2026: employer-board jobs (Workday / SmartRecruiters / Phenom list pages carry no description): read the posting's own page
        if status == "sent" and j["source"] == "Company site" and not j.get("gh") and len(re.sub(r"\s+", " ", j.get("description") or "").strip()) < 400:
            try:
                _d, _where = S.employer_description(j)
            except Exception:
                _d, _where = "", ""
            if len(_d.strip()) >= 400:
                j["description"] = _d[:8000]; stats["site_desc"] = stats.get("site_desc", 0) + 1
                if not rel(j):
                    status, reason = "filtered", j.pop("_why", "description rules (clearance / citizenship / no sponsorship)")
        # Dec 11 2026 (the applicant): Glassdoor jobs with no description -> same posting on the employer's own ATS / careers page.
        # glassdoor.com itself is never fetched (no captcha / bot-check workarounds). Not found = dropped by the filter below.
        if status == "sent" and "Glassdoor" in j["sources"] and len(re.sub(r"\s+", " ", j.get("description") or "").strip()) < 400:
            try:
                _d, _where = S.employer_description(j)
            except Exception:
                _d, _where = "", ""
            if len(_d.strip()) >= 400:
                j["description"] = _d[:8000]; stats["gd_found"] = stats.get("gd_found", 0) + 1
                if not rel(j):
                    status, reason = "filtered", j.pop("_why", "description rules (clearance / citizenship / no sponsorship)")
            else:
                stats["gd_missing"] = stats.get("gd_missing", 0) + 1
        # Dec 11 2026 (the applicant): no job description = never on the sheet (no tailored resume possible, the
        # citizenship/clearance rules can't see it, and these are often redirects that waste apply time)
        if status == "sent" and len(re.sub(r"\s+", " ", j.get("description") or "").strip()) < 400:
            status, reason = "filtered", "no job description"; stats["no_jd"] = stats.get("no_jd", 0) + 1
        if status == "sent":
            if not j.get("posted_at"):
                status, reason = "stale", "posting time unknown"; stats["unknown_age"] += 1
            elif j["posted_at"] < fresh_cut:
                status, reason = "stale", f"posted {posted_label(j['posted_at'])}"; stats["stale"] += 1
        if status == "filtered" and "closed" not in reason:
            stats["irrelevant"] += 1
        j["status"], j["reason"] = status, reason
        if status == "sent":
            if not j.get("salary"):     # Dec 12 2026: pay stated only in the description goes into the Salary column (feeds the High Pay tab)
                _lab = pay.pay_label(j.get("description"))
                if _lab:
                    j["salary"] = _lab + " (from description)"
            jx.enrich(j)
            _t = time.time(); ai = check_fit(env, j); ai_secs += time.time() - _t   # judged once
            stats["ai_" + ai["fit"].lower()] = stats.get("ai_" + ai["fit"].lower(), 0) + 1
            if ai["fit"] == "No":
                status, reason = "filtered", f"AI fit check: {ai['fit_reason']}"
                j.update(fit="No", fit_reason=ai["fit_reason"], score=ai["fit_score"] or 0)
            else:
                j["fit"], j["fit_reason"] = ai["fit"], ai["fit_reason"]
                if ai["fit_score"] is not None:
                    j["score"] = ai["fit_score"]   # AI score replaces the keyword score
                elif ai["fit"] == "Unchecked":
                    j["fit"] = "Unchecked"
                # Visa reality: rank proven H-1B sponsors (DOL LCA filings) and cap-exempt employers higher
                j["h1b"], bonus = h1b.label(j.get("company"), j.get("description") or "")
                j["score"] = max(0, min(100, (j["score"] or 0) + bonus))
                j["apply"] = best_apply_link(j)
                j["posted_label"] = posted_label(j["posted_at"])
                if "adzuna." in urllib.parse.urlparse(j["apply"]).netloc.lower():     # Dec 12 2026 (the applicant): no Adzuna jobs
                    stats["adzuna"] = stats.get("adzuna", 0) + 1
                    status, reason = "adzuna", "only link is an Adzuna redirect (not collected)"
                    reg.add(j, status, reason) if not args.dry_run else None
                    continue
                # Final freshness gate after every enrichment step (alert dates, page checks, merges)
                if j["posted_at"] < datetime.now(timezone.utc) - timedelta(hours=C.FRESH_HOURS, minutes=30):
                    status, reason = "stale", f"posted {posted_label(j['posted_at'])} (final gate)"
                    stats["stale"] += 1
                else:
                    batch.append(j)
        if status not in ("sent", "retry") and not args.dry_run:
            reg.add(j, status, reason)
    stage['decide'] = time.time() - t1; stage['linkedin_checks'] = li_secs; stage['ai'] = ai_secs
    batch.sort(key=lambda j: (-j["score"], j["posted_at"]), reverse=False)
    print(f"  new relevant jobs posted in the last {C.FRESH_HOURS}h: {len(batch)} | skipped: {stats}")
    for j in batch:
        print(f"   [{j['score']}] {j['title'][:55]} | {j['company'][:25]} | {j['location'][:22]} | {j['posted_label']} | {', '.join(j['sources'])}")

    if args.dry_run:
        return

    # ---------------------------------------------------------------- deliver
    t2 = time.time()
    found_iso = now_et.isoformat(timespec="minutes")
    tab = now_et.strftime("%b %d").replace(" 0", " ")
    sheet_url, sent = env.get("SHEET_V2_URL", ""), []
    pending = reg.kv_get("pending_rows", [])           # rows from runs where the sheet was unreachable
    if batch or pending:
        # Safety: never write v2 rows into the v1 sheet (happened once when the script was pasted into v1's project)
        try:
            ping = post_sheet(env, {"action": "ping"})
        except RuntimeError as e:
            ping = {"url": ""}   # sheet hiccup: the write below fails too and queues the rows for the next run
            print(f"  sheet ping failed ({e}); rows will be queued if the write also fails")
        if V1_SHEET_ID in (ping.get("url") or ""):
            print("  ABORT: SHEET_V2_WEBHOOK_URL points at the v1 Job Tracker sheet; nothing written.")
            reg.log_run(started, len(raw), len(seen_now), 0, "aborted: v2 webhook points at v1 sheet")
            return
        for j in batch:
            j["key"] = reg.add(j, "pending")
        # Same company + title from two sources or locations in one run -> one key; keep the best-scored row only
        seen_keys = {r[-1] for r in pending}
        batch = [j for j in batch if not (j["key"] in seen_keys or seen_keys.add(j["key"]))]
        # Dec 27 2026: data center technician jobs (j["_dc"]) go to the C.DC_TAB tab (+ All Jobs); the rest to the day tab
        dc_rows = [to_row(j, found_iso) for j in batch if j.get("_dc")]
        rows = pending + [to_row(j, found_iso) for j in batch if not j.get("_dc")]
        try:
            res = post_sheet(env, {"tab": tab, "rows": rows}) if rows else {}
            if dc_rows:
                res_dc = post_sheet(env, {"tab": C.DC_TAB, "rows": dc_rows})
                print(f"  sheet: {len(dc_rows)} data center row(s) -> tab '{C.DC_TAB}' ({len(res_dc.get('addedAll') or [])} written)")
                res = res or res_dc
            sheet_url = res.get("url", sheet_url) + (f"#gid={res.get('dayTabGid')}" if res.get("dayTabGid") else "")
            reg.kv_set("sheet_url", sheet_url)
            for j in batch:
                reg.set_status(j["key"], "sent")
            reg.kv_set("pending_rows", [])
            sent = batch
            # addedAll can be short if a slow first attempt already wrote the rows and the retry found them
            print(f"  sheet: {len(rows)} rows delivered ({len(res.get('addedAll') or [])} written by the final attempt)")
        except Exception as e:
            reg.kv_set("pending_rows", rows + dc_rows)       # appendNew skips keys already written, so a re-send is safe
            print(f"  sheet unreachable, {len(rows) + len(dc_rows)} rows queued for next run: {e}")
    reg.commit()
    sheet_url = sheet_url or reg.kv_get("sheet_url", "")

    if not args.no_email and env.get("ALERT_GMAIL_ADDRESS"):
        hot = [j for j in sent if j.get("fit") == "Strong" and j["posted_at"] >= now - timedelta(hours=C.VERY_FRESH_HOURS)]
        if hot:
            ok, msg = email_jobs(env, f"⚡ {len(hot)} strong-fit job(s) posted in the last {C.VERY_FRESH_HOURS}h",
                                 f"Strong fits, posted under {C.VERY_FRESH_HOURS} hours ago: apply early", hot, sheet_url,
                                 "A tailored resume for each appears in the sheet's Resume column within ~20 min.")
            print("  strong-fit email:", msg)
        backlog = reg.kv_get("summary_backlog", []) + [
            {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in j.items()
             if k in ("score", "title", "company", "location", "salary", "apply", "posted_label", "h1b", "key")} for j in sent]
        if now_et.hour in C.SUMMARY_HOURS_ET and reg.kv_get("summary_last") != hour_key:
            if backlog:
                backlog.sort(key=lambda j: -j["score"])
                tailored = reg.kv_get("tailored", {})
                for j in backlog:
                    j["resume"] = (tailored.get(j.get("key")) or {}).get("url")
                ok, msg = email_jobs(env, f"📋 {len(backlog)} new jobs since the last summary ({tab})",
                                     f"{len(backlog)} new jobs posted in the last 24h", backlog, sheet_url,
                                     "All rows are in the sheet, best fit first.")
                print("  summary email:", msg)
            backlog = []
            reg.kv_set("summary_last", hour_key)
        reg.kv_set("summary_backlog", backlog)

    stage['deliver'] = time.time() - t2
    print('  timing (s): ' + ', '.join(f'{k} {v:.0f}' for k, v in stage.items()))
    stats['timing'] = {k: round(v) for k, v in stage.items()}
    reg.log_run(started, len(raw), len(seen_now), len(sent), json.dumps(stats))
    # If a LinkedIn check was throttled, those jobs must be re-collected next run: don't mark this run's emails read
    if not args.dry_run and not stats.get("li_retry"):
        keep = (now - timedelta(days=5)).isoformat()
        alert_seen = {m: d for m, d in alert_seen.items() if d >= keep}
        alert_seen.update({m: now.isoformat() for m in new_mids})
        reg.kv_set("alert_mids", alert_seen)
        email_seen.update({m: now.isoformat() for m in new_email_mids})
        reg.kv_set("email_job_mids", email_seen)


if __name__ == "__main__":
    main()
