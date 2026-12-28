"""
H-1B sponsorship intelligence from public US Department of Labor LCA disclosure data.

Every H-1B petition starts with a certified Labor Condition Application (LCA), so the
DOL disclosure files show which employers actually file for which job titles.

Build (one-time, then whenever new quarterly files are added to h1b_data/):
    python h1b.py --build            # reads h1b_data/*.xlsx -> h1b.sqlite
    python h1b.py "Equinix"          # look up one company

Files: https://www.dol.gov/agencies/eta/foreign-labor/performance (LCA_Disclosure_Data_FYxxxx_Qx.xlsx).
dol.gov blocks scripts, so download them in a browser (or from web.archive.org) into h1b_data/.

Used by run.py: label(company) -> (text for the "H1B Sponsor" column, score bonus).
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import statistics
import sys

from registry import company_norm

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "h1b_data")
DB_PATH = os.environ.get("H1B_DB") or os.path.join(HERE, "h1b.sqlite")   # H1B_DB: test a rebuilt DB without swapping it in

# Network / systems roles: SOC codes plus a title check (many employers file these under 15-1299 or 15-1211)
NETWORK_SOC = ("15-1241", "15-1244", "15-1231")
NETWORK_TITLE = re.compile(
    r"network|system(s)? (admin|engineer)|sysadmin|infrastructure|data ?cent(er|re)|\bnoc\b|"
    r"cloud (ops|operations|infrastructure)|site reliability|\bsre\b|unified communications|voip",
    re.I)
# Cap-exempt employers can file H-1B any time of year with no lottery: universities and colleges,
# their affiliated nonprofits (e.g. university hospitals), and nonprofit / government research orgs.
CAP_EXEMPT_NAME = re.compile(
    r"\buniversity\b|\bcollege\b|institute of technology|polytechnic|\bschool of medicine\b|"
    r"research (institute|foundation|corporation)|national laborator|\bnational lab\b", re.I)
NOT_CAP_EXEMPT = re.compile(r"college board|university (federal )?credit union|college hunks|staffing", re.I)

COLS = ("CASE_NUMBER", "CASE_STATUS", "VISA_CLASS", "JOB_TITLE", "SOC_CODE", "EMPLOYER_NAME", "TRADE_NAME_DBA",
        "NAICS_CODE", "NEW_EMPLOYMENT", "PW_WAGE_LEVEL", "WAGE_RATE_OF_PAY_FROM", "WAGE_UNIT_OF_PAY",
        "DECISION_DATE")
YEARLY = {"Year": 1, "Month": 12, "Bi-Weekly": 26, "Week": 52, "Hour": 2080}


def cap_exempt(name, naics=""):
    if NOT_CAP_EXEMPT.search(name or ""):
        return False
    return bool(CAP_EXEMPT_NAME.search(name or "")) or str(naics or "").startswith("6113")


def is_network(title, soc):
    return str(soc or "")[:7] in NETWORK_SOC or bool(NETWORK_TITLE.search(title or ""))


def _rows(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    it = wb.active.iter_rows(values_only=True)
    head = next(it)
    idx = {c: head.index(c) for c in COLS if c in head}      # older files may lack a column (e.g. CASE_NUMBER)
    for r in it:
        yield {c: (r[idx[c]] if c in idx else None) for c in COLS}
    wb.close()


def build(files=None, out=None):
    """Dec 10 2026: reads every quarter in h1b_data (FY2024-FY2026). A case can appear in more than one quarterly
    file (DOL files are year-to-date for some quarters), so filings are counted once per CASE_NUMBER."""
    files = files or sorted(glob.glob(os.path.join(DATA_DIR, "*.xlsx")))
    if not files:
        sys.exit(f"no .xlsx files in {DATA_DIR}")
    out = out or DB_PATH
    emp = {}
    seen_cases = set()
    first = last = None
    for path in files:
        n = dup = 0
        for r in _rows(path):
            if r["VISA_CLASS"] != "H-1B" or not str(r["CASE_STATUS"] or "").startswith("Certified"):
                continue
            case = str(r["CASE_NUMBER"] or "").strip()
            if case:
                if case in seen_cases:
                    dup += 1
                    continue
                seen_cases.add(case)
            name = str(r["EMPLOYER_NAME"] or "").strip()
            cn = company_norm(name)
            if not cn:
                continue
            n += 1
            d = r["DECISION_DATE"]
            if d:
                first = min(first or d, d)
                last = max(last or d, d)
            e = emp.setdefault(cn, {"name": name, "aliases": set(), "total": 0, "net": 0, "net_new": 0,
                                    "net_entry": 0, "wages": [], "titles": {}, "naics": str(r["NAICS_CODE"] or "")})
            dba = str(r["TRADE_NAME_DBA"] or "").strip()
            for v in name_variants(name) | (name_variants(dba) if dba else set()):
                if v != cn:
                    e["aliases"].add(v)
            e["total"] += 1
            if is_network(r["JOB_TITLE"], r["SOC_CODE"]):
                e["net"] += 1
                e["net_new"] += 1 if (r["NEW_EMPLOYMENT"] or 0) > 0 else 0
                e["net_entry"] += 1 if r["PW_WAGE_LEVEL"] in ("I", "II") else 0
                t = re.sub(r'^="?|"$', "", str(r["JOB_TITLE"] or "").strip()).strip().title()   # Excel ="..." artifacts
                e["titles"][t] = e["titles"].get(t, 0) + 1
                try:
                    w = float(r["WAGE_RATE_OF_PAY_FROM"]) * YEARLY.get(r["WAGE_UNIT_OF_PAY"], 0)
                    if 20000 < w < 500000:
                        e["wages"].append(w)
                except (TypeError, ValueError):
                    pass
        print(f"{os.path.basename(path)}: {n} certified H-1B LCAs ({dup} already counted from another file)", flush=True)

    tmp = out + ".new"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.execute("CREATE TABLE employers (cn TEXT PRIMARY KEY, name TEXT, total INT, net INT, net_new INT,"
               " net_entry INT, wage INT, titles TEXT, cap_exempt INT)")
    db.execute("CREATE TABLE aliases (alias TEXT PRIMARY KEY, cn TEXT)")
    db.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    for cn, e in emp.items():
        top = sorted(e["titles"].items(), key=lambda kv: -kv[1])[:4]
        db.execute("INSERT INTO employers VALUES (?,?,?,?,?,?,?,?,?)",
                   (cn, e["name"], e["total"], e["net"], e["net_new"], e["net_entry"],
                    int(statistics.median(e["wages"])) if e["wages"] else None,
                    json.dumps([t for t, _ in top]), int(cap_exempt(e["name"], e["naics"]))))
        for a in e["aliases"]:
            db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?)", (a, cn))
    span = f"{first:%b %Y}-{last:%b %Y}" if first else ""
    db.execute("INSERT INTO meta VALUES ('span', ?)", (span,))
    db.execute("INSERT INTO meta VALUES ('files', ?)", (json.dumps([os.path.basename(f) for f in files]),))
    db.commit()
    db.close()
    os.replace(tmp, out)
    print(f"{len(emp)} employers, {sum(e['net'] > 0 for e in emp.values())} with network/systems LCAs, data {span}")


_db = None


def _conn():
    global _db
    if _db is None and os.path.exists(DB_PATH):
        _db = sqlite3.connect(DB_PATH)
        _db.row_factory = sqlite3.Row
    return _db


# Job-board names whose legal (LCA) name looks different
KNOWN_AS = {
    "meta": "Meta Platforms", "amd": "Advanced Micro Devices", "usaa": "United Services Automobile Association",
    "ibm": "International Business Machines", "hpe": "Hewlett Packard Enterprise", "jpmorgan": "JPMorgan Chase",
    "jpmorganchase": "JPMorgan Chase", "ge": "General Electric", "gevernova": "GE Vernova", "att": "AT&T Services",
    "google": "Google", "x": "X Corp", "pwc": "PricewaterhouseCoopers", "ey": "Ernst & Young",
    "kpmg": "KPMG", "digitalrealty": "DLR LLC, a subsidiary of Digital Realty Trust, Inc.", "bny": "Bank of New York Mellon", "tmobile": "T-Mobile USA", "nvidia": "Nvidia",
}


# "Bank of America" ~ "Bank of America N.A.", "Meta" ~ "Meta Platforms" — but not "Apple" ~ "Applebee"
LEGAL_TAIL = re.compile(
    r"(na|usa|us|america|americas|north ?america|services?|group|holdings?|technolog(y|ies)|international|"
    r"platforms?|systems?|networks?|solutions?|enterprises?|global|company|co|labs?|software|"
    r"health|healthcare|financial|bank|federal|operations|management|consulting|digital|cloud|"
    r"partners|trust|associates|corp|corporation|incorporated|inc|llc|lp|llp|ltd|limited)"
    r"{1,2}")


# Dec 10 2026: legal-name wrappers on LCA filings ("The Trustees of the University of Pennsylvania",
# "Board of Regents of the University of ...", "President and Fellows of Harvard College") and "and" vs "&".
LEGAL_PREFIX = re.compile(
    r"^\s*(the\s+)?((trustees|board of (trustees|regents|governors|supervisors|visitors))( of)?|regents( of)?|"
    r"president and fellows( of)?|rector and visitors( of)?|members( of)?)\s+(the\s+)?", re.I)
DBA = re.compile(r"\s+(d/?b/?a|doing business as|a/?k/?a)\s+.*$", re.I)


def name_variants(name):
    """Normalized keys a company may be known by: as written, without a legal wrapper or a d/b/a tail,
    and with "and" written as "&" (both normalize the same way afterwards)."""
    name = str(name or "")
    out = set()
    for n in {name, DBA.sub("", name), LEGAL_PREFIX.sub("", DBA.sub("", name))}:
        for m in (n, re.sub(r"\s+and\s+", " & ", n, flags=re.I)):
            cn = company_norm(m)
            if len(cn) >= 3:
                out.add(cn)
    return out


def lookup(company):
    """Best matching employer record (dict) or None.

    Candidates: the exact name, DBA aliases, and legal-name variants ("Bank of America" vs
    "Bank of America N.A."); the biggest filer wins, since tiny same-name entities are usually noise.
    """
    db = _conn()
    cn = company_norm(company)
    if not db or len(cn) < 2:
        return None
    cn = company_norm(KNOWN_AS.get(cn, "")) or cn
    keys = {cn} | name_variants(company)
    cands = []
    for k in keys:
        cands += list(db.execute("SELECT * FROM employers WHERE cn=?", (k,)))
        for a in db.execute("SELECT cn FROM aliases WHERE alias=?", (k,)):
            cands += list(db.execute("SELECT * FROM employers WHERE cn=?", (a["cn"],)))
    if len(cn) >= 4:
        for row in db.execute("SELECT * FROM employers WHERE cn LIKE ?", (cn[:4] + "%",)):
            o = row["cn"]
            long_, short = (o, cn) if len(o) > len(cn) else (cn, o)
            if long_ != short and long_.startswith(short) and LEGAL_TAIL.fullmatch(long_[len(short):]):
                cands.append(row)
    r = max(cands, key=lambda row: row["total"], default=None)
    return dict(r) if r else None


# Dec 10 2026: staffing-agency posts are labelled by the end client when the posting names it.
STAFFING_POSTER = re.compile(
    r"staffing|recruit|talent|personnel|placement|workforce|search (group|partners)|inspyr|teksystems|robert half|kforce|"
    r"insight global|aerotek|randstad|adecco|apex systems|cybercoders|jobot|motion recruitment|beacon hill|kelly services|"
    r"manpower|experis|akkodis|modis|collabera|tek ?ninjas|judge group|actalent|vaco|brooksource|system one|matlen silver|"
    r"diverse lynx|mindlance|pyramid consulting|russell tobin|yoh\b|hays\b|ciber|softpath|compunnel|kforce", re.I)
CLIENT_CUE = re.compile(r"\b(our|a|the) client\b|\bon behalf of\b|\bclient (is|name)\b|\bend client\b", re.I)
NAME = r"([A-Z][A-Za-z0-9&.'\-]*(?:\s+(?:of|and|&|[A-Z][A-Za-z0-9&.'\-]*)){0,4})"
CLIENT_PATTERNS = [re.compile(p) for p in (
    r"\b(?:[Oo]ur|[Tt]he|[Aa]) (?:[Cc]lient|[Ee]nd [Cc]lient)(?:\s+is)?[,:]?\s+" + NAME,
    r"\b[Oo]n behalf of (?:our client,?\s+)?" + NAME,
    r"\b(?:[Cc]lient|[Ee]nd [Cc]lient|[Cc]ustomer)(?: [Nn]ame)?\s*:\s*" + NAME,
    NAME + r"\s+will consider (?:qualified )?applicants",
    NAME + r",? (?:is|are) (?:an equal opportunity|seeking|looking for|hiring)",
    r"\b(?:on-?site|onsite|work(?:ing)?) (?:at|with|for) " + NAME)]
NOT_A_CLIENT = {"we", "our", "the", "this", "company", "client", "employer", "equal", "eeo", "applicants", "all",
                "candidates", "inclusion", "location", "duration", "responsibilities", "qualifications", "you",
                "rapidly", "growing", "leading", "global", "fortune", "national", "this role", "they", "he", "she"}
# Dec 11 2026: words that make a "name" generic ("Financial Services Company", "Systems Engineer", "Layer", "Act")
GENERIC = {"financial", "services", "service", "company", "companies", "systems", "system", "engineer", "engineering",
           "layer", "act", "technology", "technologies", "solutions", "healthcare", "health", "government", "federal",
           "agency", "bank", "banking", "insurance", "energy", "utility", "manufacturing", "retail", "client",
           "customer", "organization", "firm", "team", "group", "partner", "partners", "department", "it", "data",
           "cloud", "security", "support", "administrator", "analyst", "manager", "director", "enterprise", "project",
           "program", "major", "large", "top", "industry", "industries", "network", "networks", "infrastructure",
           "operations", "consulting", "corporation", "corporate", "inc", "llc", "us", "usa", "america", "american",
           "state", "county", "city", "public", "private", "sector", "hospital", "university", "school", "local",
           "regional", "international", "worldwide", "fortune", "500", "100", "a", "an", "the", "of", "and", "&",
           "prime", "premier", "new", "north", "south", "east", "west", "central", "york", "carolina", "dakota",
           "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
           "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
           "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
           "nevada", "hampshire", "jersey", "mexico", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode", "island",
           "tennessee", "texas", "utah", "vermont", "virginia", "washington", "wisconsin", "wyoming", "dc"}


def end_client(poster, description):
    """Name of the employer a staffing agency is hiring for, if the posting names one that has H-1B filings."""
    d = description or ""
    if not d or not (STAFFING_POSTER.search(poster or "") or CLIENT_CUE.search(d)):
        return None
    own = name_variants(poster)
    staffing = bool(STAFFING_POSTER.search(poster or ""))
    for i, pat in enumerate(CLIENT_PATTERNS):
        if i >= 3 and not staffing:                      # loose patterns only for real staffing agencies
            continue
        before_cue = i in (3, 4)                         # "<Name> will consider ..." / "<Name> is seeking ..."
        for m in pat.finditer(d):
            text = re.split(r"[.;:!?]\s+", m.group(1))
            words = (text[-1] if before_cue else text[0]).split()
            spans = ([words[k:] for k in range(len(words))] if before_cue        # longest name first,
                     else [words[:n] for n in range(len(words), 0, -1)])        # "Bank of America" before "Bank"
            for span in spans:
                if not span:
                    continue
                cand = " ".join(span).strip(" .,'&-")
                cv = name_variants(cand)
                if cand.lower() in NOT_A_CLIENT or len(company_norm(cand)) < 3 or                         any(c in o or o in c for o in own for c in cv):   # "Apex" or "Systems" is Apex Systems itself
                    continue
                if span[-1].lower() in ("of", "and", "&") or span[0].lower() in ("of", "and", "&"):
                    continue
                if all(w.lower().strip(".,'") in GENERIC for w in span) or (len(span) == 1 and len(cand) < 4):
                    continue
                if lookup(cand):
                    return cand
    return None


def label(company, description=""):
    """(text for the H1B Sponsor column, score bonus). Bonus favours employers that can realistically sponsor.
    description (optional): lets a staffing-agency post be labelled by its named end client."""
    client = end_client(company, description) if description else None
    if client:
        text, bonus = label(client)
        own_text, own_bonus = label(company)
        if own_bonus > bonus:                         # the agency itself sponsors more: keep its label, note the client
            return f"{own_text} (posted for end client {client})", own_bonus
        return f"{text} (end client {client}, posted by {company})", bonus
    e = lookup(company)
    exempt = cap_exempt(company) or bool(e and e["cap_exempt"])
    if not _conn() or len(company_norm(company)) < 2:
        return "Unknown - check", 0
    parts, bonus = [], 0
    if exempt:
        parts.append("CAP-EXEMPT (no lottery)")
        bonus += 12
    if e and e["net"]:
        entry = f", {e['net_entry']} entry-level" if e["net_entry"] else ""
        parts.append(f"Sponsors network/sys roles: {e['net']} filing{'s' * (e['net'] != 1)}{entry}")
        bonus += 10 if e["net"] >= 5 else 6
        bonus += 3 if e["net_entry"] else 0
    elif e:
        parts.append(f"Sponsors H-1B ({e['total']} filing{'s' * (e['total'] != 1)}), no network roles")
        bonus += 3
    elif not exempt:
        parts.append("No H-1B filings found")
        bonus -= 5
    return " | ".join(parts), bonus


def detail(company):
    e = lookup(company)
    if not e:
        return None
    e["titles"] = json.loads(e["titles"] or "[]")
    return e


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("company", nargs="*")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--out", help="with --build: write the DB here instead of replacing the live one")
    a = ap.parse_args()
    if a.build:
        build(out=a.out)
    for c in a.company:
        print(c, "->", label(c), json.dumps(detail(c), default=str))
