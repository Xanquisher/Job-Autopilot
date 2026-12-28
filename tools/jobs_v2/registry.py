"""
Job Registry: SQLite memory of every job ever seen, so nothing is ever added twice.

A job is matched, in order, by:
  1. a source-native id   (linkedin:4471971033, indeed:d734b04f..., glassdoor:1010284247758, greenhouse:7695702 ...)
  2. a normalized key      (company without Inc/LLC + title before " - " / "(")
  3. a near-duplicate check (same company, very similar title) -> treated as the same job

Jobs are remembered whether they were sent to the sheet, filtered out, or too old, so a
re-listed or re-emailed posting can never come back.
"""

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from difflib import SequenceMatcher

DB_PATH = os.environ.get("JOBS_V2_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "registry.db"))

COMPANY_SUFFIX = re.compile(r"[,.]?\s*\b(inc|llc|l\.l\.c|corp|corporation|co|company|ltd|limited|lp|llp|plc|group|"
                            r"the|holdings|technologies|technology|solutions|services)\b\.?", re.I)


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def company_norm(company):
    return norm(COMPANY_SUFFIX.sub("", company or ""))


def title_norm(title):
    return norm(re.split(r"\s[-–—|]\s|\(", title or "")[0])


def _shared_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def job_key(company, title):
    return f"{company_norm(company)}|{title_norm(title)}"


# Dec 11 2026: the same title at two places ("Data Center Site Manager (Wise, VA)" vs "(Tulsa, OK)") used to share
# one key, so the second posting was treated as a duplicate and never reached the sheet. A job now gets its own
# key (base key + "@" + place) when BOTH its title tail and its place differ from the stored job's.
NO_PLACE = {"", "remote", "unitedstates", "usa", "us", "hybrid", "onsite", "multiplelocations", "anywhere"}
PLACE_TAIL = re.compile(r"[A-Za-z .'-]+,\s*[A-Z]{2}\b")


def _tail(title):
    """The part title_norm drops: after ' - ' / ' | ' or inside the first '('."""
    parts = re.split(r"\s[-–—|]\s|\(", title or "", maxsplit=1)
    return parts[1].strip(" )") if len(parts) > 1 else ""


def place_norm(location):
    city = norm((location or "").split(",")[0])
    return "" if city in NO_PLACE else city


def other_place(job, row):
    """True when a stored row is the same company + title but a different posting location."""
    ta, tb = _tail(job.get("title")), _tail(row["title"])
    if not ta or not tb or norm(ta) == norm(tb):
        return False
    pa, pb = place_norm(job.get("location")), place_norm(row["location"])
    if pa and pb:
        return pa != pb
    return bool(PLACE_TAIL.search(ta) and PLACE_TAIL.search(tb))     # places only in the titles


def place_key(job):
    return job_key(job["company"], job["title"]) + "@" + (place_norm(job.get("location")) or norm(_tail(job["title"])))


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    key          TEXT PRIMARY KEY,
    title        TEXT, company TEXT, location TEXT,
    url          TEXT,            -- best apply link (employer-direct when known)
    sources      TEXT,            -- JSON list of sources that reported it
    posted_at    TEXT,            -- ISO UTC, best estimate
    posted_basis TEXT,            -- how posted_at was determined (exact / relative / query-bound / alert)
    first_seen   TEXT,            -- ISO UTC, when this system first saw it
    status       TEXT,            -- sent | filtered | stale | pending
    reason       TEXT,            -- why filtered / stale
    fit          TEXT, fit_reason TEXT, score INTEGER,
    data         TEXT             -- JSON of the full normalized job
);
CREATE TABLE IF NOT EXISTS source_ids (
    source_id TEXT PRIMARY KEY,   -- e.g. linkedin:4471971033
    key       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_company ON jobs(substr(key, 1, instr(key, '|')));
CREATE TABLE IF NOT EXISTS runs (
    started TEXT, finished TEXT, collected INTEGER, new INTEGER, sent INTEGER, notes TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class Registry:
    def __init__(self, path=DB_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # -- lookups -------------------------------------------------------------
    def find(self, job):
        """Existing key for this job, or None."""
        for sid in job.get("source_ids", []):
            row = self.db.execute("SELECT key FROM source_ids WHERE source_id=?", (sid,)).fetchone()
            if row:
                return row["key"]
        key = job_key(job["company"], job["title"])
        row = self.db.execute("SELECT key, title, location FROM jobs WHERE key=?", (key,)).fetchone()
        if row and not other_place(job, row):
            return key
        if row:                                  # same title, another place: its own job (see other_place)
            pk = place_key(job)
            return pk if self.db.execute("SELECT 1 FROM jobs WHERE key=?", (pk,)).fetchone() else None
        # near-duplicate: title ~same AND company the same or one name a shortened form of the other
        # ("Magna5" vs "Magna5 MS LLC", "Vistra Corp." vs "Vistra Energy", "IT Network Engineer" vs "Network Engineer, IT")
        cn = company_norm(job["company"])
        if len(cn) >= 3:
            tn = title_norm(job["title"])
            for row in self.db.execute("SELECT key, title, location FROM jobs WHERE key LIKE ?", (cn[:4] + "%",)):
                other_co, other_t = row["key"].split("|", 1)
                other_t = other_t.split("@")[0]
                if other_place(job, row):
                    continue
                same_co = other_co == cn or (min(len(other_co), len(cn)) >= 4 and
                                            (other_co.startswith(cn) or cn.startswith(other_co) or
                                             _shared_prefix(other_co, cn) >= 6))
                if same_co and other_t and tn and SequenceMatcher(None, tn, other_t).ratio() >= 0.9:
                    return row["key"]
        return None

    def kv_get(self, k, default=None):
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row["v"]) if row else default

    def kv_set(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (k, json.dumps(v)))
        self.db.commit()

    # -- writes --------------------------------------------------------------
    def add(self, job, status, reason=""):
        """Remember a brand-new job. Returns its key."""
        key = job_key(job["company"], job["title"])
        row = self.db.execute("SELECT key, title, location FROM jobs WHERE key=?", (key,)).fetchone()
        if row and other_place(job, row):
            key = place_key(job)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.db.execute(
            "INSERT OR IGNORE INTO jobs (key,title,company,location,url,sources,posted_at,posted_basis,first_seen,"
            "status,reason,fit,fit_reason,score,data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, job["title"], job["company"], job.get("location", ""), job.get("url", ""),
             json.dumps(job.get("sources", [job.get("source")])),
             job["posted_at"].isoformat() if job.get("posted_at") else None, job.get("posted_basis", ""),
             now, status, reason, job.get("fit"), job.get("fit_reason"), job.get("score"),
             json.dumps({k: v for k, v in job.items() if k != "posted_at"}, default=str)))
        self.link(job, key)
        return key

    def link(self, job, key):
        """Attach this sighting's source ids (and source name) to an existing key."""
        for sid in job.get("source_ids", []):
            self.db.execute("INSERT OR IGNORE INTO source_ids VALUES (?, ?)", (sid, key))
        row = self.db.execute("SELECT sources FROM jobs WHERE key=?", (key,)).fetchone()
        if row:
            srcs = json.loads(row["sources"] or "[]")
            if job.get("source") and job["source"] not in srcs:
                srcs.append(job["source"])
                self.db.execute("UPDATE jobs SET sources=? WHERE key=?", (json.dumps(srcs), key))

    def set_status(self, key, status, reason=""):
        self.db.execute("UPDATE jobs SET status=?, reason=? WHERE key=?", (status, reason, key))

    def log_run(self, started, collected, new, sent, notes=""):
        self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)",
                        (started, datetime.now(timezone.utc).isoformat(timespec="seconds"), collected, new, sent, notes))
        self.db.commit()

    def commit(self):
        self.db.commit()
