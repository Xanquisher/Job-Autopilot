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
DB_PATH = os.path.join(HERE, "h1b.sqlite")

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

COLS = ("CASE_STATUS", "VISA_CLASS", "JOB_TITLE", "SOC_CODE", "EMPLOYER_NAME", "TRADE_NAME_DBA",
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
    idx = {c: head.index(c) for c in COLS}
    for r in it:
        yield {c: r[i] for c, i in idx.items()}
    wb.close()


def build(files=None):
    files = files or sorted(glob.glob(os.path.join(DATA_DIR, "*.xlsx")))
    if not files:
        sys.exit(f"no .xlsx files in {DATA_DIR}")
    emp = {}
    first = last = None
    for path in files:
        n = 0
        for r in _rows(path):
            if r["VISA_CLASS"] != "H-1B" or not str(r["CASE_STATUS"] or "").startswith("Certified"):
                continue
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
            if dba and company_norm(dba) not in ("", cn):
                e["aliases"].add(company_norm(dba))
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
        print(f"{os.path.basename(path)}: {n} certified H-1B LCAs", flush=True)

    tmp = DB_PATH + ".new"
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
    os.replace(tmp, DB_PATH)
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
    cands = list(db.execute("SELECT * FROM employers WHERE cn=?", (cn,)))
    for a in db.execute("SELECT cn FROM aliases WHERE alias=?", (cn,)):
        cands += list(db.execute("SELECT * FROM employers WHERE cn=?", (a["cn"],)))
    if len(cn) >= 4:
        for row in db.execute("SELECT * FROM employers WHERE cn LIKE ?", (cn[:4] + "%",)):
            o = row["cn"]
            long_, short = (o, cn) if len(o) > len(cn) else (cn, o)
            if long_ != short and long_.startswith(short) and LEGAL_TAIL.fullmatch(long_[len(short):]):
                cands.append(row)
    r = max(cands, key=lambda row: row["total"], default=None)
    return dict(r) if r else None


def label(company):
    """(text for the H1B Sponsor column, score bonus). Bonus favours employers that can realistically sponsor."""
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
    a = ap.parse_args()
    if a.build:
        build()
    for c in a.company:
        print(c, "->", label(c), json.dumps(detail(c), default=str))
