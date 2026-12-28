"""Job Tracker v2 settings: searches, employer feeds, freshness and delivery rules."""

# Every relevant job posted within this many hours is collected; each is added once, as soon as it's found.
FRESH_HOURS = 24
# A job is "very fresh" (eligible for the strong-fit email) if posted within this many hours.
VERY_FRESH_HOURS = 3
# Dec 27 2026 (the applicant: "data center jobs addition to our main job tracker sheet"): data center technician titles are no longer
# dropped by the technician word (run.py dc_title / dc_ok); they land in All Jobs plus this tab instead of the day tab.
DC_TAB = "Data Center"

# JobSpy searches (LinkedIn / Glassdoor / Indeed). Hourly runs look back HOURLY_LOOKBACK hours (overlap
# guards against gaps); one daily sweep looks back a full day with more results to catch anything missed.
JOBSPY_QUERIES = [
    "network engineer", "junior network engineer", "network administrator", "network analyst",
    "systems administrator", "systems engineer network", "data center engineer", "infrastructure engineer",
    "noc engineer", "network operations engineer",
    # Oct 18 2026: one-month data-center focus (auto-apply only takes DC / infrastructure roles)
    "data center operations engineer", "infrastructure deployment engineer", "data center network engineer",
]
JOBSPY_SITES = ["linkedin", "glassdoor", "indeed"]
HOURLY_LOOKBACK = 3
HOURLY_RESULTS = 25
SWEEP_HOUR_ET = 5            # daily catch-up sweep before the 7am email
SWEEP_LOOKBACK = 26
SWEEP_RESULTS = 60
EXTRA_LOCATIONS = []   # e.g. ["Austin, TX", "Texas"]   # also searched in the daily sweep

# Google Jobs via SerpAPI: 250 free searches/month -> 8/day, spread by ET hour.
SERPAPI_SCHEDULE = {
    7:  [("network engineer", "United States"), ("network administrator", "United States")],
    11: [("junior network engineer", "United States"), ("data center network engineer", "United States")],
    15: [("network engineer", "United States"), ("systems administrator network", "United States")],
    19: [("infrastructure engineer network", "United States"), ("network engineer", "United States")],
}

# Employer career sites (ATS feeds verified from the VPS 2026-10-04). Workday "search" = ';'-separated terms.
WD_SEARCH = "network;data center;systems administrator;infrastructure engineer"
ATS_TARGETS = [
    # network vendors / telecom
    {"name": "Cisco", "ats": "workday", "token": "cisco.wd5.myworkdayjobs.com|Cisco_Careers", "search": WD_SEARCH},
    {"name": "Arista Networks", "ats": "smartrecruiters", "token": "AristaNetworks"},
    {"name": "HPE (Juniper/Aruba)", "ats": "workday", "token": "hpe.wd5.myworkdayjobs.com|Jobsathpe", "search": WD_SEARCH},
    {"name": "Ciena", "ats": "workday", "token": "ciena.wd5.myworkdayjobs.com|Careers", "search": WD_SEARCH},
    {"name": "AT&T", "ats": "workday", "token": "att.wd1.myworkdayjobs.com|ATTGeneral", "search": WD_SEARCH},
    {"name": "Verizon", "ats": "workday", "token": "verizon.wd12.myworkdayjobs.com|verizon-careers", "search": WD_SEARCH},
    {"name": "T-Mobile", "ats": "workday", "token": "tmobile.wd1.myworkdayjobs.com|External", "search": WD_SEARCH},
    {"name": "Motorola Solutions", "ats": "workday", "token": "motorolasolutions.wd5.myworkdayjobs.com|Careers", "search": WD_SEARCH},
    # data centers / AI infrastructure
    {"name": "Equinix", "ats": "workday", "token": "equinix.wd1.myworkdayjobs.com|External", "search": WD_SEARCH},
    {"name": "Iron Mountain", "ats": "workday", "token": "ironmountain.wd5.myworkdayjobs.com|iron-mountain-jobs", "search": WD_SEARCH},
    {"name": "EdgeConneX", "ats": "greenhouse", "token": "edgeconnex"},
    {"name": "CoreWeave", "ats": "greenhouse", "token": "coreweave"},
    {"name": "Crusoe", "ats": "ashby", "token": "crusoe"},
    {"name": "Lambda", "ats": "ashby", "token": "lambda"},
    {"name": "Nebius", "ats": "greenhouse", "token": "nebius"},
    {"name": "Fluidstack", "ats": "ashby", "token": "fluidstack"},
    {"name": "TensorWave", "ats": "ashby", "token": "tensorwave"},
    {"name": "Together AI", "ats": "greenhouse", "token": "togetherai"},
    {"name": "NVIDIA", "ats": "workday", "token": "nvidia.wd5.myworkdayjobs.com|NVIDIAExternalCareerSite", "search": WD_SEARCH},
    {"name": "Intel", "ats": "workday", "token": "intel.wd1.myworkdayjobs.com|External", "search": WD_SEARCH},
    # cloud / network & security platforms
    {"name": "Cloudflare", "ats": "greenhouse", "token": "cloudflare"},
    {"name": "Fastly", "ats": "greenhouse", "token": "fastly"},
    {"name": "Zscaler", "ats": "greenhouse", "token": "zscaler"},
    {"name": "Netskope", "ats": "greenhouse", "token": "netskope"},
    {"name": "Kentik", "ats": "greenhouse", "token": "kentik"},
    {"name": "CrowdStrike", "ats": "workday", "token": "crowdstrike.wd5.myworkdayjobs.com|crowdstrikecareers", "search": WD_SEARCH},
    {"name": "Pure Storage", "ats": "greenhouse", "token": "purestorage"},
    {"name": "Rubrik", "ats": "greenhouse", "token": "rubrik"},
    {"name": "Verkada", "ats": "greenhouse", "token": "verkada"},
    {"name": "Samsara", "ats": "greenhouse", "token": "samsara"},
    {"name": "Datadog", "ats": "greenhouse", "token": "datadog"},
    {"name": "Databricks", "ats": "greenhouse", "token": "databricks"},
    {"name": "MongoDB", "ats": "greenhouse", "token": "mongodb"},
    {"name": "Elastic", "ats": "greenhouse", "token": "elastic"},
    {"name": "Okta", "ats": "greenhouse", "token": "okta"},
    {"name": "GitLab", "ats": "greenhouse", "token": "gitlab"},
    {"name": "Twilio", "ats": "greenhouse", "token": "twilio"},
    {"name": "Salesforce", "ats": "workday", "token": "salesforce.wd12.myworkdayjobs.com|External_Career_Site", "search": WD_SEARCH},
    {"name": "ServiceNow", "ats": "smartrecruiters", "token": "ServiceNow"},
    {"name": "OpenAI", "ats": "ashby", "token": "openai"},
    {"name": "Cohere", "ats": "ashby", "token": "cohere"},
    {"name": "Baseten", "ats": "ashby", "token": "baseten"},
    {"name": "Modal", "ats": "ashby", "token": "modal"},
    {"name": "Scale AI", "ats": "greenhouse", "token": "scaleai"},
    {"name": "Zoox", "ats": "lever", "token": "zoox"},
    # large employers with big infrastructure teams (home area and national)
    {"name": "Capital One", "ats": "workday", "token": "capitalone.wd12.myworkdayjobs.com|Capital_One", "search": WD_SEARCH},
    {"name": "Freddie Mac", "ats": "workday", "token": "freddiemac.wd5.myworkdayjobs.com|External", "search": WD_SEARCH},
    {"name": "Fannie Mae", "ats": "workday", "token": "fanniemae.wd1.myworkdayjobs.com|FannieMaeCareers", "search": WD_SEARCH},
    {"name": "Mastercard", "ats": "workday", "token": "mastercard.wd1.myworkdayjobs.com|CorporateCareers", "search": WD_SEARCH},
    {"name": "Accenture", "ats": "workday", "token": "accenture.wd103.myworkdayjobs.com|AccentureCareers", "search": WD_SEARCH},
    {"name": "Target", "ats": "workday", "token": "target.wd5.myworkdayjobs.com|targetcareers", "search": WD_SEARCH},
    {"name": "Lowe's", "ats": "phenom", "token": "talent.lowes.com|page20", "search": WD_SEARCH + ";technology operations"},
]

# Delivery
SUMMARY_HOURS_ET = (7, 13, 19)       # summary email of everything added since the previous summary
STRONG_FIT_SCORE = 75                # rule score until the AI fit checker (phase 2) takes over


# Dec 11 2026 (the applicant): employer boards (Greenhouse / Lever / Ashby / Workday) found by board_discovery.py are collected too.
# ATS_TARGETS_BASE = the hand-picked list above; the discovered file is merged in, never overwriting a hand-picked name.
ATS_TARGETS_BASE = list(ATS_TARGETS)
try:
    import json as _json, os as _os
    _p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "data", "ats_boards.json")
    if _os.path.exists(_p):
        _have = {t["name"].lower() for t in ATS_TARGETS}
        ATS_TARGETS = ATS_TARGETS + [t for t in _json.load(open(_p, encoding="utf8")) if t["name"].lower() not in _have]
except Exception:
    pass
