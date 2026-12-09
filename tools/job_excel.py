"""
Shared job filtering / enrichment / Excel output used by:
  - tools/job_alert_digest.py   (Sheet A: Google Jobs + company career sites)
  - tools/job_board_alerts.py   (Sheet B: LinkedIn / Indeed / Glassdoor alert emails)

A "job" is a dict with keys:
  title, company, location, url, source, via, posted (text), posted_dt (aware datetime|None),
  salary, job_type, description
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from check_h1b_history import H1B_KNOWN_SPONSORS
except Exception:
    H1B_KNOWN_SPONSORS = {}

MAX_AGE_HOURS = 24

# --- Relevance rules ---------------------------------------------------------

CATEGORIES = [
    ("Data Center", re.compile(r"data ?cent(er|re)|network development engineer", re.I)),
    ("Network", re.compile(r"network|noc\b|networking", re.I)),
    ("Infrastructure", re.compile(r"infrastructure", re.I)),
    ("Systems", re.compile(r"systems?\b", re.I)),
]

INCLUDE = re.compile(
    r"network (engineer|administrator|admin|analyst|development engineer|dev engineer|infrastructure|"
    r"operations engineer|automation|deployment engineer|support engineer|reliability|"
    r"project engineer|security engineer|specialist)"
    r"|networking engineer|noc engineer|cloud network|network/systems|network & systems|network and systems"
    r"|systems? (engineer|administrator|admin)|sysadmin"
    r"|(it |cloud |site )?infrastructure engineer"
    r"|data ?cent(er|re)\b[\w &/-]{0,30}\b(engineer|manager)\b"
    r"|it network engineer|remote .*network engineer|network devops|engineer,? data ?cent(er|re)",
    re.I,
)

EXCLUDE = re.compile(
    r"technician|\btech\b|\bsenior\b|\bsr\.?\b|\bstaff\b|\bprincipal\b|\blead\b|\bdirector\b|"
    r"\barchitect\b|\bhead of\b|\bvp\b|\bintern\b|\binternship\b|\biii\b|\biv\b|\blevel [4-9]\b|\bl[4-9]\b|"
    r"clearance|ts/sci|top secret|\bsecret\b|\bpoly\b|"
    r"mechanical|electrical|thermal|cooling|controls\b|control systems|control engineer|scada|facilit|hvac|construction|critical environment|critical infrastructure|smart ?hands?|\bchief\b|"
    r"aerospace|avionics|satellite|\brf\b|civil|structural|sales|account|recruit|"
    r"broadcast|robotics|software engineer|developer|salesforce|servicenow|sap\b|"
    r"embedded|firmware|hardware design|mission|weapons|missile",
    re.I,
)
MANAGER_OK = re.compile(r"data ?cent(er|re).*manager", re.I)

# Generic titles need networking evidence in the description (when a description exists)
GENERIC_TITLE = re.compile(r"^(?!.*network).*(systems? (engineer|administrator)|infrastructure engineer)", re.I)

SKILLS = [
    "CCNA", "CCNP", "Cisco", "Juniper", "Arista", "Palo Alto", "Fortinet", "BGP", "OSPF", "EIGRP",
    "VLAN", "MPLS", "SD-WAN", "TCP/IP", "DNS", "DHCP", "Firewall", "VPN", "Wireshark", "Linux",
    "Windows Server", "Active Directory", "VMware", "Python", "Ansible", "AWS", "Azure", "Fiber",
]
SKILL_RES = [(s, re.compile(r"(?<![A-Za-z])" + re.escape(s) + r"(?![A-Za-z])", re.I)) for s in SKILLS]

DESC_EXCLUDE = re.compile(
    r"u\.?s\.? citizen(ship)? (is )?required|must be a u\.?s\.? citizen|united states citizen|"
    r"citizenship is required|must be a citizen|active (security )?clearance|security clearance|"
    r"ts/sci|top secret|secret clearance|public trust|"
    r"(not|unable to|cannot|will not|won't) (be able to )?sponsor|no (visa )?sponsorship|"
    r"sponsorship (is )?not (available|provided)|"
    # Nov 16 2026 (the applicant): drop every posting that says it cannot / will not sponsor, or wants citizenship / clearance
    r"sponsorship (cannot|can ?not|can't|will not|won't|is unavailable|is not (offered|available|provided))|"
    r"(unable|not able|cannot|can ?not|do(es)? not|will not|won't|not willing|not in a position) (to )?(provide|offer|extend)s?\s+(\w+\s+){0,2}sponsorship|"
    r"(visa|immigration|employment) sponsorship (is )?(unavailable|not (available|offered|provided))|"
    r"(must be|only|require[sd]?|need) (an? )?u\.?s\.? citizens?|u\.?s\.? citizens? only|"
    r"clearance (is )?required|requires? (an? )?(active |current |valid )?(security )?clearance|"
    r"must (have|hold|possess|obtain) (an? )?(active |current |valid )?(security |dod |top secret |secret )?clearance",
    re.I,
)

STAFFING = re.compile(
    r"staffing|recruit|talent|\bc2c\b|corp.?to.?corp|robert half|kforce|teksystems|insight global|"
    r"apex systems|randstad|addison group|piper companies|compunnel|centraprise|ampcus|stellent|"
    r"matchpoint|tekfortune|kpg99|cybercoders|jobot|motion recruitment|modis|akkodis|adecco|"
    r"manpower|experis|collabera|mindlance|diverse lynx|infojini|cynet|net2source|tanisha|"
    r"\bw2\b|contract to hire|contract-to-hire|consultancy|consulting services|it solutions inc",
    re.I,
)

EXTRA_SPONSORS = [
    "nvidia", "databricks", "coreweave", "datadog", "stripe", "zscaler", "netskope", "anthropic",
    "pure storage", "purestorage", "twilio", "discord", "robinhood", "fastly", "digital realty",
    "johns hopkins", "capital one", "jpmorgan", "goldman", "bloomberg", "intel", "qualcomm",
    "broadcom", "hp inc", "servicenow", "workday", "linkedin", "uber", "lyft", "airbnb", "netflix",
    "together ai", "togetherai", "cognizant", "infosys", "wipro", "hcl", "capgemini", "ntt",
]

US_STATES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC"
).split()
US_LOC = re.compile(
    r"united states|\busa?\b|\bu\.s\.|remote|anywhere|" + r"|".join(rf",\s*{s}\b" for s in US_STATES), re.I
)
NON_US = re.compile(r"canada|\bindia\b|united kingdom|\buk\b|ireland|germany|singapore|australia|mexico|"
                    r"philippines|brazil|poland|japan|netherlands|israel|costa rica", re.I)


# Employers never collected or applied to (e.g. your own employer, which has an internal portal).
# Set EXCLUDED_EMPLOYERS to a regex such as r"\bacme\b". Default: exclude nothing.
# Locations that earn a fit-score bonus: set PREFERRED_LOCATION to a regex such as r",\s*(TX|OK)\b|texas". Default: none.
PREFERRED_LOCATION = re.compile(os.environ.get("PREFERRED_LOCATION", r"(?!x)x"), re.I)
EXCLUDED_COMPANIES = re.compile(os.environ.get("EXCLUDED_EMPLOYERS", r"(?!x)x"), re.I)


def title_ok(title):
    if not INCLUDE.search(title) or EXCLUDE.search(title):
        return False
    if re.search(r"\bmanager\b", title, re.I) and not MANAGER_OK.search(title):
        return False
    return True


def location_ok(loc):
    if not loc:
        return True
    if NON_US.search(loc) and not re.search(r"united states|\busa?\b", loc, re.I):
        return False
    return bool(US_LOC.search(loc)) or bool(re.search(r"\b(US|USA)\b", loc))


def skills_found(text):
    return [s for s, r in SKILL_RES if r.search(text or "")]


def relevance_ok(job):
    """Final gate: title, US location, no clearance/citizenship/no-sponsor, networking evidence."""
    if not title_ok(job["title"]) or not location_ok(job.get("location", "")):
        return False
    if EXCLUDED_COMPANIES.search(job.get("company") or "") or EXCLUDED_COMPANIES.search(job["title"]):
        return False
    desc = job.get("description", "") or ""
    if DESC_EXCLUDE.search(desc) or DESC_EXCLUDE.search(job["title"]):
        return False
    if len(desc) > 400 and GENERIC_TITLE.search(job["title"]) and not skills_found(desc):  # full JD only, not snippets
        return False
    return True


def fresh(job, hours=MAX_AGE_HOURS):
    """Posted within `hours`. Date-only sources get a calendar-day allowance."""
    if job.get("assume_fresh"):  # source query itself was restricted to the last 24h
        return True
    dt = job.get("posted_dt")
    if dt is None:
        return False
    now = datetime.now(timezone.utc)
    if job.get("date_only"):
        return dt.date() >= (now - timedelta(hours=hours)).date()
    return dt >= now - timedelta(hours=hours + 2)  # "1 day ago" granularity on job boards


WINDOW_GRACE = timedelta(minutes=30)  # posting times are approximate ("3 hours ago")


def in_window(job, start):
    """Posted at/after `start` (the previous scheduled update). Unknown posting time -> excluded."""
    dt = job.get("posted_dt")
    return dt is not None and dt >= start - WINDOW_GRACE


def parse_relative_age(text, ref=None):
    """'3 days ago' / '5 hours ago' / '12h' / '1d' / 'Just posted' / 'Today' -> aware datetime, else None.
    ref = when the text was written (an alert email's arrival time); defaults to now (live page/API)."""
    base = ref or datetime.now(timezone.utc)
    t = (text or "").strip().lower()
    if re.search(r"just posted|today|just now|moments? ago|^new$", t):
        return base
    m = re.match(r"^(\d+)\s*([hdw])\+?$", t)  # Glassdoor style
    if m:
        n = int(m.group(1))
        return base - {"h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n)}[m.group(2)]
    m = re.search(r"(\d+)\+?\s*(minute|min|hour|hr|day|week|month)", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    delta = {"minute": timedelta(minutes=n), "min": timedelta(minutes=n), "hour": timedelta(hours=n),
             "hr": timedelta(hours=n), "day": timedelta(days=n), "week": timedelta(weeks=n),
             "month": timedelta(days=30 * n)}[unit]
    return base - delta


# --- Enrichment ----------------------------------------------------------------

def category(title):
    for name, rx in CATEGORIES:
        if rx.search(title):
            return name
    return "Other"


def level(title):
    t = title.lower()
    if re.search(r"junior|\bjr\.?\b|entry|associate|graduate|new grad|\bi\b|\b1\b|level 1|\bl1\b", t):
        return "Entry / Junior"
    if re.search(r"\bii\b|\b2\b|level 2|\bl2\b", t):
        return "Mid (II)"
    return "Mid"


EXP_RX = re.compile(
    r"(?:minimum (?:of )?|at least |)(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?years?"
    r"(?:'s)?(?: of)?[^.;\n]{0,60}?experience"
    r"|experience[^.;\n]{0,25}?(?:minimum (?:of )?|at least )?(\d{1,2})\s*\+?\s*years?", re.I)


def years_required(text):
    """Smallest 'N years ... experience' requirement in the description (None if not stated)."""
    yrs = [int(a or b) for a, b in EXP_RX.findall(text or "") if (a or b)]
    yrs = [y for y in yrs if 0 < y <= 20]
    return min(yrs) if yrs else None


def work_mode(job):
    s = f"{job.get('location', '')} {job.get('title', '')} {job.get('job_type', '')}".lower()
    if re.search(r"remote|anywhere|work from home|wfh", s):
        return "Remote"
    if "hybrid" in s:
        return "Hybrid"
    return "On-site"


def h1b_status(company):
    c = (company or "").lower()
    if any(k in c for k in H1B_KNOWN_SPONSORS) or any(k in c for k in EXTRA_SPONSORS):
        return "Known sponsor"
    return "Unknown - check"


def staffing_flag(job):
    s = f"{job.get('company', '')} {job.get('title', '')} {job.get('job_type', '')} {(job.get('description') or '')[:1500]}"
    if STAFFING.search(s) or re.search(r"contract", job.get("job_type", ""), re.I):
        return "Yes - verify STEM OPT (E-Verify + I-983)"
    return ""


def score(job):
    """0-100 fit score for the applicant (CCNA, early-career network/infra, preferred location, needs sponsor)."""
    s = 40
    t = job["title"].lower()
    if re.search(r"network engineer|network administrator|data ?center network|network development", t):
        s += 20
    elif "network" in t:
        s += 12
    elif re.search(r"infrastructure|systems", t):
        s += 6
    if job["level"].startswith("Entry / Junior"):
        s += 10
    y = job.get("years")
    if y is not None:
        s += 8 if y <= 2 else (0 if y <= 4 else -12)
    s += min(len(job["skills"]), 5) * 3
    if job["h1b"] == "Known sponsor":
        s += 10
    if job["staffing"]:
        s -= 15
    if PREFERRED_LOCATION.search(job.get("location", "")):
        s += 5
    if job["mode"] == "Remote":
        s += 3
    return max(0, min(100, s))


def enrich(job):
    text = f"{job['title']} {job.get('description', '')}"
    job["category"] = category(job["title"])
    job["years"] = years_required(job.get("description"))
    job["level"] = level(job["title"]) + (f" · {job['years']}+ yrs exp" if job["years"] is not None else "")
    job["mode"] = work_mode(job)
    job["skills"] = skills_found(text)
    job["h1b"] = h1b_status(job.get("company"))
    job["staffing"] = staffing_flag(job)
    job["score"] = score(job)
    return job


COMPANY_SUFFIX = re.compile(r"[,.]?\s*\b(inc|llc|l\.l\.c|corp|corporation|co|company|ltd|limited|lp|llp|plc|group|the)\b\.?", re.I)


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def job_key(job):
    """Same posting across boards -> same key. Title is cut at ' - ' / '(' so '(Remote)' suffixes still match."""
    company = _norm(COMPANY_SUFFIX.sub("", job.get("company") or ""))
    title = _norm(re.split(r"\s[-–—|]\s|\(", job["title"])[0])
    return f"{company}|{title}"


def job_key_legacy(job):
    """Key format used before 2026-09-30 (rows already on the sheet)."""
    return f"{_norm(job['company'])}|{_norm(job['title'])}|{_norm(job.get('location'))[:20]}"


def dedupe(jobs):
    out, seen = [], set()
    for j in jobs:
        k = job_key(j)
        if k not in seen:
            seen.add(k)
            j["key"] = k
            out.append(j)
    return out


# --- Excel ---------------------------------------------------------------------

COLUMNS = [
    ("Fit Score", 9), ("Posted", 14), ("Job Title", 44), ("Company", 26), ("Location", 26),
    ("Work Mode", 10), ("Salary", 20), ("Job Type", 13), ("Category", 13), ("Level", 14),
    ("Skills Mentioned", 32), ("H1B Sponsor History", 17), ("Staffing / Contract Flag", 24),
    ("Source", 16), ("Apply Link", 16), ("My Status", 12), ("Notes", 24),
]


def posted_label(job):
    dt = job.get("posted_dt")
    if not dt:
        return job.get("posted") or "Last 24h"
    if job.get("date_only"):
        return dt.strftime("%b %d")
    hrs = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    return "< 1 hour ago" if hrs < 1 else f"{int(hrs)} hours ago"


def write_excel(jobs, path, title):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.formatting.rule import CellIsRule

    wb = Workbook()
    ws = wb.active
    ws.title = "Jobs"
    head_fill = PatternFill("solid", fgColor="1F3864")
    ws.append([c for c, _ in COLUMNS])
    for i, (_, w) in enumerate(COLUMNS, 1):
        cell = ws.cell(row=1, column=i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[cell.column_letter].width = w
    ws.row_dimensions[1].height = 30

    for j in jobs:
        ws.append([
            j["score"], posted_label(j), j["title"], j["company"], j["location"], j["mode"],
            j.get("salary") or "Not listed", j.get("job_type") or "", j["category"], j["level"],
            ", ".join(j["skills"]), j["h1b"], j["staffing"], j.get("via") or j["source"],
            "Apply", "", "",
        ])
        r = ws.max_row
        link = ws.cell(row=r, column=15)
        if j.get("url"):
            link.hyperlink = j["url"]
            link.font = Font(color="0563C1", underline="single")
        ws.cell(row=r, column=3).hyperlink = j.get("url") or None

    n = ws.max_row
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(COLUMNS)).column_letter}{max(n, 2)}"
    if n > 1:
        ws.conditional_formatting.add(f"A2:A{n}", CellIsRule(operator=">=", formula=["75"], fill=PatternFill("solid", fgColor="C6EFCE")))
        ws.conditional_formatting.add(f"A2:A{n}", CellIsRule(operator="between", formula=["55", "74"], fill=PatternFill("solid", fgColor="FFEB9C")))
        dv = DataValidation(type="list", formula1='"To apply,Applied,Skipped,Interview,Rejected"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"P2:P{n}")

    # Summary tab
    sm = wb.create_sheet("Summary")
    sm.column_dimensions["A"].width = 34
    sm.column_dimensions["B"].width = 14
    rows = [
        (title, ""), (f"Generated {datetime.now():%a %b %d, %Y %I:%M %p}", ""), ("", ""),
        ("Total jobs (last 24h, relevant)", len(jobs)),
        ("Strong fit (score 75+)", sum(j["score"] >= 75 for j in jobs)),
        ("Entry / Junior level", sum(j["level"] == "Entry / Junior" for j in jobs)),
        ("Known H1B sponsors", sum(j["h1b"] == "Known sponsor" for j in jobs)),
        ("Remote", sum(j["mode"] == "Remote" for j in jobs)),
        ("Preferred location", sum(bool(PREFERRED_LOCATION.search(j["location"])) for j in jobs)),
        ("Salary listed", sum(bool(j.get("salary")) for j in jobs)),
        ("Staffing / contract (check STEM OPT)", sum(bool(j["staffing"]) for j in jobs)),
        ("", ""), ("By category", ""),
    ]
    for c in ["Network", "Data Center", "Infrastructure", "Systems", "Other"]:
        k = sum(j["category"] == c for j in jobs)
        if k:
            rows.append((f"   {c}", k))
    rows += [("", ""), ("How to read", ""),
             ("Fit Score: title match + junior level + skills (CCNA, Cisco, BGP...) + H1B sponsor + preferred location; minus staffing/contract.", ""),
             ("Filtered out: technician, senior/staff/lead, clearance/citizenship, 'no sponsorship', non-networking titles, older than 24h.", "")]
    for a, b in rows:
        sm.append([a, b])
    sm["A1"].font = Font(bold=True, size=14)
    sm["A13"].font = Font(bold=True)
    wb.move_sheet("Summary", offset=-1)
    wb.active = 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wb.save(path)
    return path


def prepare(jobs):
    """Filter to relevant + fresh, dedupe, enrich, sort best-first."""
    kept = [j for j in jobs if relevance_ok(j) and fresh(j)]
    kept = [enrich(j) for j in dedupe(kept)]
    kept.sort(key=lambda j: (-j["score"], -(j["posted_dt"].timestamp() if j.get("posted_dt") else 0)))
    return kept
