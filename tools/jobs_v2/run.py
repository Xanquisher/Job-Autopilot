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
import job_excel as jx  # noqa: E402
import job_alert_digest as A  # noqa: E402

ET = ZoneInfo("America/New_York")
V1_SHEET_ID = "1oLs15fejSB4GjTht76_nlejCeRwr50Qyyt37pbHV1dw"  # the v1 Job Tracker; v2 must never write there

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
                              r"(engineer|administrator)|infrastructure engineer", re.I)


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
        if (company and company in host.replace("-", "").replace(".", "")) or TRUSTED_APPLY.search(host):
            return link
    return job.get("url", "")


def linkedin_verify(job):
    """Exact posting time + closed check from LinkedIn's public job page (reuses v1 logic)."""
    import job_board_alerts as B
    lid = next((s.split(":", 1)[1] for s in job.get("source_ids", []) if s.startswith("linkedin:")), None)
    if not lid:
        return True
    probe = {"linkedin_id": lid, "posted": "", "posted_dt": None, "salary": job.get("salary", ""), "job_type": "",
             "description": "", "company": job["company"], "location": job["location"]}
    status = B.linkedin_check(probe)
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


def post_sheet(env, payload):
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
    # Jobs found in ordinary emails (recruiter / employer openings): same filters, then the sheet (applicant decision,  2026)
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
        elif not v2_relevant(j):
            status, reason = "filtered", "not a matching networking/infra role (rules)"
        if status == "sent" and V2_TITLE_EXCLUDE.search(j["title"]):
            status, reason = "filtered", "senior level (numbered grade)"
        if status == "sent" and "LinkedIn" in j["sources"]:
            _t = time.time(); _ok = linkedin_verify(j); li_secs += time.time() - _t
            if _ok is None and not j.get("posted_at"):
                # Unverified and no posting time: don't record it, so the next hourly run tries again
                status, reason = "retry", "LinkedIn check throttled"; stats["li_retry"] = stats.get("li_retry", 0) + 1
            elif _ok is False:
                status, reason = "filtered", "closed on LinkedIn"; stats["closed"] += 1
            elif not v2_relevant(j):  # the page's full description can reveal clearance / no-sponsorship
                status, reason = "filtered", "description rules (clearance / citizenship / no sponsorship)"
        if status == "sent" and j.get("gh") and not j.get("description"):
            j["description"] = S.greenhouse_description(j)
            if not v2_relevant(j):
                status, reason = "filtered", "description rules (clearance / citizenship / no sponsorship)"
        if status == "sent":
            if not j.get("posted_at"):
                status, reason = "stale", "posting time unknown"; stats["unknown_age"] += 1
            elif j["posted_at"] < fresh_cut:
                status, reason = "stale", f"posted {posted_label(j['posted_at'])}"; stats["stale"] += 1
        if status == "filtered" and "closed" not in reason:
            stats["irrelevant"] += 1
        j["status"], j["reason"] = status, reason
        if status == "sent":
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
                j["h1b"], bonus = h1b.label(j.get("company"))
                j["score"] = max(0, min(100, (j["score"] or 0) + bonus))
                j["apply"] = best_apply_link(j)
                j["posted_label"] = posted_label(j["posted_at"])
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
        rows = pending + [to_row(j, found_iso) for j in batch]
        try:
            res = post_sheet(env, {"tab": tab, "rows": rows})
            sheet_url = res.get("url", sheet_url) + (f"#gid={res.get('dayTabGid')}" if res.get("dayTabGid") else "")
            reg.kv_set("sheet_url", sheet_url)
            for j in batch:
                reg.set_status(j["key"], "sent")
            reg.kv_set("pending_rows", [])
            sent = batch
            # addedAll can be short if a slow first attempt already wrote the rows and the retry found them
            print(f"  sheet: {len(rows)} rows delivered ({len(res.get('addedAll') or [])} written by the final attempt)")
        except Exception as e:
            reg.kv_set("pending_rows", rows)
            print(f"  sheet unreachable, {len(rows)} rows queued for next run: {e}")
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
