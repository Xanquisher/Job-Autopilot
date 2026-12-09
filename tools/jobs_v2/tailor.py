"""
Tailored resume for each Strong-fit job: AI rewrites the wording, code guards the facts.

Rules (applicant decision,  2026): real experience only, but the job description's skill keywords may be
added to the bullet descriptions and the Skills section.

What the AI may change: headline, summary, Technical / Tools skill lists, and the wording of each bullet.
What code keeps fixed: name, contact line, employers, job titles, dates, certifications, education,
and the number of bullets per role. A rewritten line is rejected (the original is kept) if it
contains any number that isn't in the base resume — so no invented metrics, years or team sizes.

Output per job: Markdown + DOCX + PDF (LibreOffice), uploaded to Google Drive by the sheet webhook,
linked in the sheet's "Resume" column with the ATS keyword match before/after and a prep list.

    python tools/jobs_v2/tailor.py                 # cron: tailor new Strong jobs (max --limit per run)
    python tools/jobs_v2/tailor.py --key "acme|networkengineer" --local   # one job, files only, no upload
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from llm import ask_json  # noqa: E402
from registry import Registry  # noqa: E402

BASE_RESUME = os.path.join(ROOT, ".tmp", "base_resume.md")
OUT_DIR = os.path.join(ROOT, ".tmp", "tailored")
MAX_AGE_HOURS = 30          # only tailor jobs that are still worth applying to
NUM = re.compile(r"\d+(?:\.\d+)?")
YEARS = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\+?\s*(years?|yrs)\b", re.I)
# Certifications must never be added; only the ones already on the base resume may appear
CERT = re.compile(r"\b(ccnp|ccie|ccna|ccda|comptia|security\+|network\+|a\+|jncia|jncis|jncip|pcnsa|pcnse|cissp|"
                  r"nse ?\d|aws certified|azure administrator|az-\d+|rhcsa|rhce|vcp|itil (v4 )?foundation|certif)", re.I)


# ---------------------------------------------------------------- base resume -> editable parts
def parse_base(md):
    """Split the base resume into fixed lines and editable slots (kept in order for rebuilding)."""
    lines = md.splitlines()
    parts = {"lines": lines, "headline_idx": None, "summary_idx": None, "skills": {}, "roles": [],
             "project_bullets": [], "stack_idx": None}
    section, role = None, None
    for i, raw in enumerate(lines):
        s = raw.strip()
        if s.startswith("## "):
            section, role = s[3:].strip().lower(), None
            continue
        if section is None and s.startswith("**") and "|" in s and parts["headline_idx"] is None:
            parts["headline_idx"] = i
        elif section == "summary" and s and s != "---" and parts["summary_idx"] is None:
            parts["summary_idx"] = i
        elif section == "skills":
            m = re.match(r"\*\*(.+?):\*\*\s*(.*)", s)
            if m:
                parts["skills"][m.group(1)] = (i, [x.strip() for x in m.group(2).split("·") if x.strip()])
        elif "experience" in (section or ""):
            if s.startswith("**") and "|" in s:
                role = {"company": re.sub(r"\*", "", s.split("|")[0]).strip(), "title": "", "bullets": []}
                parts["roles"].append(role)
            elif role and s.startswith("*") and not s.startswith("**") and not role["title"]:
                role["title"] = s.strip("*").split("*")[0].strip()
            elif role and s.startswith("- "):
                role["bullets"].append(i)
        elif section == "projects":
            if s.startswith("- **GitHub"):
                parts["stack_idx"] = i
            elif s.startswith("- "):
                parts["project_bullets"].append(i)
    return parts


def editable(parts):
    L = parts["lines"]
    head = L[parts["headline_idx"]].strip().strip("*").split(" | ")
    loc_at = next((k for k, x in enumerate(head) if re.search(r", [A-Z]{2}$", x)), 1)
    return {
        "headline": " | ".join(head[:loc_at]),
        "summary": L[parts["summary_idx"]].strip(),
        "technical": parts["skills"].get("Technical", (None, []))[1],
        "tools": parts["skills"].get("Tools & Platforms", (None, []))[1],
        "roles": [{"company": r["company"], "title": r["title"],
                   "bullets": [L[i].strip()[2:] for i in r["bullets"]]} for r in parts["roles"]],
        "project_bullets": [L[i].strip()[2:] for i in parts["project_bullets"]],
    }


# ---------------------------------------------------------------- AI rewrite
SYSTEM = """You tailor a real candidate's resume to one job description so it passes ATS keyword screening.
Return JSON only.

HARD RULES (a violation means your line is thrown away):
- Never invent experience: no new employers, job titles, degrees, certifications, projects, team sizes,
  budgets, years-of-experience claims, or metrics. Every number you write must already appear in the
  original resume, in the same context.
- Keep every bullet's underlying fact and metric. You may reword it, reorder clauses, and weave in the job
  description's exact keywords (tools, protocols, platforms, methods) where they plausibly fit that work.
- A bullet must still describe WHAT THE CANDIDATE ACTUALLY DID in that role, with its original action and
  object (e.g. "commissioning and validating server, network, and power deployments" stays). Never replace a
  bullet with the job's duties (e.g. "Configured core service provider devices", "participated in on-call
  rotation") — that is fabrication. Keywords that don't fit any real bullet go in the skills lists instead.
  Bullets that keep less than ~60% of their original words are thrown away automatically.
- Keep the same number of bullets for each role and the project, in the same order.
- Use the job description's exact spelling of keywords (ATS does exact matching): e.g. "Palo Alto",
  "Cisco Meraki", "SD-WAN", "ITIL", "Juniper".
- Bullets stay concise: at most ~35 words each. The summary is 3-4 sentences, at most 85 words.

WHAT TO PRODUCE:
- roles / project_bullets: REWRITE the bullets (do not return them unchanged). Each bullet should carry 1-3 of
  the job's exact keywords where they honestly fit that work (e.g. "troubleshooting" -> "Tier III
  troubleshooting of escalated network issues" for an escalation-handling bullet; "documentation" ->
  "network documentation and diagrams"). The most recent roles matter most. Aim for every important job
  keyword to appear somewhere in the resume (skills, summary or a bullet).
- headline: the job's exact title, then " | " and 2-3 short focus areas taken from the job description.
- summary: start with the job's title; mirror the job's top requirements; mention the current role.
- technical / tools: the candidate's lists, re-ordered so the job's keywords come first. You MAY add the
  job's hard-skill keywords (protocols to `technical`, products/tools/platforms to `tools`) even if new.
  At most 18 items each. Never add certifications.
- jd_keywords: the 15-25 most important hard keywords in the job description, exact strings from it,
  each 1-3 words (e.g. "IOS-XR", "carrier-grade", "network monitoring", "Tier III") — not sentences.
- added_keywords: keywords you added that were NOT in the original resume (the candidate will prep these).
"""

SCHEMA = """{"headline": str, "summary": str, "technical": [str], "tools": [str],
 "roles": [{"company": str, "bullets": [str]}], "project_bullets": [str],
 "jd_keywords": [str], "added_keywords": [str]}"""


def ai_rewrite(env, job, base, missing=None):
    """missing: keywords a first draft left out -> second pass works them in where they honestly fit."""
    jd = re.sub(r"\s+", " ", job.get("description") or "")[:7000]
    extra = ""
    if missing:
        extra = ("\n\nThis is a DRAFT you already tailored. These important job keywords are still missing: "
                 f"{json.dumps(missing)}. Work each one in (skills list, summary or a bullet) wherever it "
                 "honestly fits the candidate's real work; skip any that would misrepresent it. "
                 "Keep everything else as good as it is.")
    user = (f"JOB TITLE: {job['title']}\nCOMPANY: {job['company']}\nJOB DESCRIPTION:\n{jd}\n\n"
            f"{'DRAFT' if missing else 'ORIGINAL'} RESUME (JSON):\n{json.dumps(base, ensure_ascii=False)}{extra}\n\n"
            f"Return JSON with exactly this shape:\n{SCHEMA}")
    # private: the resume is personal data, so skip providers that may train on inputs
    # gpt-oss-120b at low reasoning: ~5K tokens, fits Groq's free 8K tokens/minute; medium overflows it
    ai, meta = ask_json(env, SYSTEM, user, max_tokens=6000, reasoning="low", private=True, json_mode=False)
    return (_normalize(ai) if ai else ai), meta


def _normalize(obj):
    """Unicode hyphens / spaces -> ASCII, so ATS exact matching sees "carrier-grade", not "carrier‑grade"."""
    if isinstance(obj, str):
        return re.sub(r"[‐‑‒]", "-", obj).replace(" ", " ").replace(" ", " ")
    if isinstance(obj, list):
        return [_normalize(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _normalize(v) for k, v in obj.items()}
    return obj


# ---------------------------------------------------------------- guards
def _nums(text):
    return set(NUM.findall(text or ""))


STOP = set("a an the and or of to in on for by with at from into across within under per via as is are was "
           "while using through that this their its all any each".split())
MIN_RETAINED = 0.6


def retained(orig, new):
    """Share of the original bullet's substance words (5-letter stems) still present in the rewrite.
    Low = the bullet was replaced rather than reworded (e.g. with the job posting's duties)."""
    stems = lambda t: {w[:5] for w in re.findall(r"[a-z][a-z0-9+/-]*", t.lower()) if w not in STOP and len(w) > 2}
    o = stems(orig)
    return len(o & stems(new)) / len(o) if o else 1.0


def guard(base, ai, base_text, job_title=""):
    """Merge the AI draft into the base, keeping the original wherever a rule is broken. Returns (merged, log)."""
    allowed = _nums(base_text)
    title_nums = _nums(job_title)          # e.g. "Network Engineer 2" in the headline / summary
    have_certs = {m.group(0).lower() for m in CERT.finditer(base_text)}
    log, out = [], json.loads(json.dumps(base))

    def ok_text(new, orig, max_len, extra=frozenset()):
        if not isinstance(new, str) or not new.strip():
            return False, "empty"
        bad = _nums(new) - allowed - set(extra)
        if bad:
            return False, f"new number(s) {sorted(bad)}"
        certs = {m.group(0).lower() for m in CERT.finditer(new)} - have_certs
        if certs:
            return False, f"claims certification {sorted(certs)}"
        if YEARS.search(new) and not YEARS.search(orig):
            return False, "claims years of experience"
        if len(new) > max_len:
            return False, f"too long ({len(new)} chars)"
        return True, ""

    h = (ai.get("headline") or "").strip().strip("*")
    ok, why = ok_text(h, base["headline"], 110, title_nums)
    if ok and "|" not in h[:3]:
        out["headline"] = h
    else:
        log.append(f"headline kept ({why or 'format'})")
    ok, why = ok_text(ai.get("summary"), base["summary"], 700, title_nums)
    if ok:
        out["summary"] = ai["summary"].strip()
    else:
        log.append(f"summary kept ({why})")
    for k in ("technical", "tools"):
        items, seen = [], set()
        for x in (ai.get(k) or []):
            x = re.sub(r"\s+", " ", str(x)).strip(" ·,;")
            new_cert = {m.group(0).lower() for m in CERT.finditer(x)} - have_certs
            if x and len(x) <= 40 and x.lower() not in seen and not new_cert:
                seen.add(x.lower())
                items.append(x)
        if len(items) >= max(6, len(base[k]) // 2):
            out[k] = items[:18]
        else:
            log.append(f"{k} kept (AI list too short)")
    ai_roles = ai.get("roles") or []
    for i, role in enumerate(base["roles"]):
        new = ai_roles[i].get("bullets") if i < len(ai_roles) and isinstance(ai_roles[i], dict) else None
        if not isinstance(new, list) or len(new) != len(role["bullets"]):
            log.append(f"{role['company']}: bullets kept (count mismatch)")
            continue
        for j, (nb, ob) in enumerate(zip(new, role["bullets"])):
            # each bullet may only use the numbers of the bullet it replaces
            bad = _nums(nb) - _nums(ob) if isinstance(nb, str) else {"?"}
            ok, why = ok_text(nb, ob, max(260, int(len(ob) * 1.4)))
            if ok and bad:
                ok, why = False, "number " + str(sorted(bad))
            if ok and retained(ob, nb) < MIN_RETAINED:
                ok, why = False, f"replaced, not reworded ({retained(ob, nb):.0%} kept)"
            if ok:
                out["roles"][i]["bullets"][j] = nb.strip()
            else:
                log.append(f"{role['company']} bullet {j + 1} kept ({why})")
    pb = ai.get("project_bullets")
    if isinstance(pb, list) and len(pb) == len(base["project_bullets"]):
        for j, (nb, ob) in enumerate(zip(pb, base["project_bullets"])):
            ok, why = ok_text(nb, ob, max(260, int(len(ob) * 1.4)))
            if ok and not (_nums(nb) - _nums(ob)) and retained(ob, nb) >= MIN_RETAINED:
                out["project_bullets"][j] = nb.strip()
            else:
                log.append(f"project bullet {j + 1} kept ({why or 'new number'})")
    else:
        log.append("project bullets kept (count mismatch)")
    return out, log


# ---------------------------------------------------------------- rebuild markdown
def rebuild(parts, t):
    L = list(parts["lines"])
    head = L[parts["headline_idx"]].strip().strip("*").split(" | ")
    loc_at = next((k for k, x in enumerate(head) if re.search(r", [A-Z]{2}$", x)), 1)
    L[parts["headline_idx"]] = "**" + " | ".join([t["headline"]] + head[loc_at:]) + "**"
    L[parts["summary_idx"]] = t["summary"]
    for label, key in (("Technical", "technical"), ("Tools & Platforms", "tools")):
        if label in parts["skills"]:
            L[parts["skills"][label][0]] = f"**{label}:** " + " · ".join(t[key])
    for role, new in zip(parts["roles"], t["roles"]):
        for i, b in zip(role["bullets"], new["bullets"]):
            L[i] = "- " + b
    for i, b in zip(parts["project_bullets"], t["project_bullets"]):
        L[i] = "- " + b
    md = "\n".join(x for x in L if x is not None)   # None = bullet dropped for the page limit
    # "Professional Experience" gets the company-line styling in export_resume_pdf
    return re.sub(r"^## Work Experience$", "## Professional Experience", md, flags=re.M)


def drop_last_bullet(parts, t):
    """Shorten for the page limit: drop the last bullet of the oldest role that still has 2+."""
    for k in range(len(t["roles"]) - 1, -1, -1):
        if len(t["roles"][k]["bullets"]) > 2:
            t["roles"][k]["bullets"].pop()
            idx = parts["roles"][k]["bullets"].pop()
            parts["lines"][idx] = None
            return True
    return False


# ---------------------------------------------------------------- ATS keyword match
def coverage(keywords, text):
    t = text.lower()
    hit = [k for k in keywords if k.lower() in t]
    return (round(100 * len(hit) / len(keywords)) if keywords else 0), [k for k in keywords if k not in hit]


# ---------------------------------------------------------------- files
def export(md, name, out_dir):
    import export_resume_pdf as E
    os.makedirs(out_dir, exist_ok=True)
    md_path, docx_path = (os.path.join(out_dir, name + ext) for ext in (".md", ".docx"))
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    E.build_document(md).save(docx_path)
    with tempfile.TemporaryDirectory() as profile:   # own profile: safe if another soffice is running
        subprocess.run(["soffice", f"-env:UserInstallation=file://{profile}", "--headless", "--convert-to", "pdf",
                        "--outdir", out_dir, docx_path], check=True, capture_output=True, timeout=180)
    pdf_path = os.path.join(out_dir, name + ".pdf")
    info = subprocess.run(["pdfinfo", pdf_path], capture_output=True, text=True).stdout
    pages = int(re.search(r"Pages:\s+(\d+)", info).group(1))
    return md_path, docx_path, pdf_path, pages


def file_name(job):
    clean = lambda s, n: re.sub(r"[^A-Za-z0-9]+", "", (s or "").title())[:n]
    return f"Applicant_{clean(job['company'], 24)}_{clean(job['title'], 40)}"


# ---------------------------------------------------------------- one job
def tailor_job(env, job, out_dir=OUT_DIR):
    base_md = open(BASE_RESUME, encoding="utf-8").read()
    parts = parse_base(base_md)
    base = editable(parts)
    ai, meta = ai_rewrite(env, job, base)
    if not ai:
        return {"ok": False, "error": f"AI unavailable: {meta}"}
    merged, log = guard(base, ai, base_md, job["title"])
    jd = job.get("description") or ""
    kws = [k for k in dict.fromkeys(str(x).strip() for x in (ai.get("jd_keywords") or []))
           if k and k.lower() in jd.lower()][:25]
    before, _ = coverage(kws, base_md)
    added_all = list(ai.get("added_keywords") or [])
    draft_pct, missing = coverage(kws, json.dumps(merged, ensure_ascii=False))
    if draft_pct < 75 and missing:
        # Second pass on the guarded draft; the guard still compares against the ORIGINAL base resume
        if str(meta.get("provider", "")).startswith("groq"):
            time.sleep(61)                         # Groq free tier: ~8K tokens per minute
        ai2, meta2 = ai_rewrite(env, job, merged, missing)
        if ai2:
            merged2, log2 = guard(base, ai2, base_md, job["title"])
            if coverage(kws, json.dumps(merged2, ensure_ascii=False))[0] > draft_pct:
                merged, log = merged2, log + ["pass 2: " + x for x in log2]
                added_all += list(ai2.get("added_keywords") or [])
    unchanged = sum(nb == ob for r1, r2 in zip(merged["roles"], base["roles"])
                    for nb, ob in zip(r1["bullets"], r2["bullets"]))
    if unchanged > len([b for r in base["roles"] for b in r["bullets"]]) // 2:
        log.append(f"AI left {unchanged} bullets unchanged")
    # the same item in both skill lists wastes space
    tech = {x.lower() for x in merged["technical"]}
    merged["tools"] = [x for x in merged["tools"] if x.lower() not in tech]
    name = file_name(job)
    base_pages = None
    for _ in range(4):
        md = rebuild(parts, merged)
        md_path, docx_path, pdf_path, pages = export(md, name, out_dir)
        if base_pages is None:
            base_pages = export(re.sub(r"^## Work Experience$", "## Professional Experience", base_md, flags=re.M),
                                "_base_check", out_dir)[3]
        if pages <= base_pages or not drop_last_bullet(parts, merged):
            break
        log.append("dropped a bullet to keep the page count")
    after, missing = coverage(kws, md)
    added = [k for k in dict.fromkeys(added_all) if isinstance(k, str) and k.lower() not in base_md.lower()
             and k.lower() in md.lower()]
    return {"ok": True, "name": name, "md": md_path, "docx": docx_path, "pdf": pdf_path, "pages": pages,
            "match_before": before, "match_after": after, "missing": missing, "added": added[:20],
            "guard_log": log, "provider": meta}


MIN_JD = 400            # chars; shorter "descriptions" are just a title/location line


def fetch_jd(job):
    """~30% of jobs arrive without a description (Glassdoor/LinkedIn cards). LinkedIn's public job page has it.
    Returns 'ok', 'closed' or 'none'."""
    if len(job.get("description") or "") >= MIN_JD:
        return "ok"
    ids = [s.split(":", 1)[1] for s in job.get("source_ids", []) if s.startswith("linkedin:")]
    lid = job.get("linkedin_id") or (ids[0] if ids else None)
    if not lid:
        return "none"
    import job_board_alerts as B
    probe = {"linkedin_id": lid, "posted_dt": None, "salary": job.get("salary") or "", "job_type": "",
             "description": "", "company": job.get("company") or "", "location": job.get("location") or ""}
    state = B.linkedin_check(probe)
    if state is False:
        return "closed"
    if len(probe.get("description") or "") >= MIN_JD:
        job["description"] = re.sub(r"\s+", " ", probe["description"]).strip()
        return "ok"
    return "none"


def good_enough(res):
    """Don't put a resume in front of the applicant that is barely different from the base one."""
    lazy = any(x.startswith("AI left") for x in res["guard_log"])
    return res["match_after"] >= 40 and res["match_after"] > res["match_before"] and not lazy


# ---------------------------------------------------------------- cron entry
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", help="tailor this registry key only")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--local", action="store_true", help="write files only; no upload, no registry update")
    a = ap.parse_args()
    import job_alert_digest as A
    import run as R
    env = A.load_env()
    reg = Registry()
    done = reg.kv_get("tailored", {})
    if a.key:
        rows = reg.db.execute("SELECT * FROM jobs WHERE key=?", (a.key,)).fetchall()
    else:
        since = (datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_HOURS)).isoformat()
        # pending = never tried, or a weak draft that gets one more attempt
        pending = lambda k: k not in done or (not done[k].get("url") and not done[k].get("skipped")
                                              and done[k].get("attempts", 0) < 2)
        rows = [r for r in reg.db.execute(
            "SELECT * FROM jobs WHERE status='sent' AND fit='Strong' AND posted_at >= ? ORDER BY score DESC",
            (since,)) if pending(r["key"])][:a.limit]
    print(f"[{datetime.now():%Y-%m-%d %H:%M}] tailoring {len(rows)} job(s)")

    def remember(key, **info):
        if a.local:
            return
        done[key] = {**done.get(key, {}), **info, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        reg.kv_set("tailored", done)
        reg.commit()

    for n, r in enumerate(rows):
        job = json.loads(r["data"] or "{}")
        job.update(title=r["title"], company=r["company"], key=r["key"])
        jd = fetch_jd(job)
        if jd != "ok":
            print(f"  {r['key']}: skipped ({'posting closed' if jd == 'closed' else 'no job description available'})")
            remember(r["key"], skipped="closed" if jd == "closed" else "no job description")
            continue
        if n:
            time.sleep(61)                         # keep each job's AI calls in a fresh Groq minute
        res = tailor_job(env, job)
        if not res["ok"]:
            print(f"  {r['key']}: {res['error']}")
            break                                    # AI busy: try again next run
        print(f"  {r['key']}: ATS match {res['match_before']}% -> {res['match_after']}%, {res['pages']} page(s), "
              f"added {res['added'][:8]}, missing {res['missing'][:8]}, guard: {res['guard_log'][:6]}")
        if a.local:
            print(f"    {res['pdf']}")
            continue
        if not good_enough(res):
            tries = done.get(r["key"], {}).get("attempts", 0) + 1
            print(f"    weak draft, not uploaded (attempt {tries} of 2)")
            remember(r["key"], attempts=tries, **({"skipped": "AI drafts too weak"} if tries >= 2 else {}))
            continue
        payload = {"action": "save_resume", "key": r["key"], "name": res["name"],
                   "pdf": base64.b64encode(open(res["pdf"], "rb").read()).decode(),
                   "docx": base64.b64encode(open(res["docx"], "rb").read()).decode(),
                   "match_before": res["match_before"], "match_after": res["match_after"],
                   "prep": res["added"], "missing": res["missing"]}
        try:
            out = R.post_sheet(env, payload)
        except Exception as e:
            print(f"  upload failed, retry next run: {e}")
            break
        if not out.get("ok"):
            print(f"  sheet refused: {out}")
            break
        remember(r["key"], url=out.get("pdf_url"), match=[res["match_before"], res["match_after"]], prep=res["added"])
        print(f"    uploaded: {out.get('pdf_url')} (rows updated: {out.get('updated')})")


if __name__ == "__main__":
    main()
