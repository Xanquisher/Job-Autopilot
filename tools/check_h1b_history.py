"""
Check a company's H1B visa sponsorship history.

Usage:
    python tools/check_h1b_history.py --company "Cisco Systems"
    python tools/check_h1b_history.py --company "Amazon" --verbose

Uses publicly available H1B disclosure data to determine if a company
has a history of sponsoring work visas, which indicates OPT-friendliness.
"""

import argparse
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Known H1B-friendly companies in networking/telecom (curated list)
# Data sourced from public H1B disclosure databases
H1B_KNOWN_SPONSORS = {
    # Major networking companies
    "cisco": {"filings": "5000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major H1B sponsor, extensive OPT hiring"},
    "cisco systems": {"filings": "5000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major H1B sponsor"},
    "arista networks": {"filings": "500+", "approval_rate": "90%+", "verdict": "FRIENDLY", "notes": "Regularly sponsors networking engineers"},
    "juniper networks": {"filings": "2000+", "approval_rate": "90%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major sponsor for network engineers"},
    "nokia": {"filings": "1000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "International company, sponsors regularly"},
    "ericsson": {"filings": "500+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "International company, sponsors regularly"},
    "palo alto networks": {"filings": "1000+", "approval_rate": "90%+", "verdict": "FRIENDLY", "notes": "Growing company, sponsors frequently"},
    "fortinet": {"filings": "300+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Security company, sponsors for engineering"},

    # Cloud/Tech giants
    "amazon": {"filings": "10000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Top H1B sponsor overall"},
    "aws": {"filings": "5000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Part of Amazon, extensive sponsorship"},
    "google": {"filings": "10000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Top H1B sponsor"},
    "microsoft": {"filings": "10000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Top H1B sponsor"},
    "meta": {"filings": "5000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Top sponsor, but recent layoffs"},
    "apple": {"filings": "5000+", "approval_rate": "95%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major sponsor"},
    "oracle": {"filings": "5000+", "approval_rate": "90%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major sponsor"},
    "ibm": {"filings": "5000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Large sponsor, varies by division"},
    "dell": {"filings": "2000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Infrastructure company, sponsors"},
    "hewlett packard": {"filings": "2000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Sponsors for engineering roles"},
    "hpe": {"filings": "1000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Hewlett Packard Enterprise"},
    "vmware": {"filings": "2000+", "approval_rate": "90%+", "verdict": "FRIENDLY", "notes": "Now part of Broadcom"},
    "salesforce": {"filings": "3000+", "approval_rate": "90%+", "verdict": "FRIENDLY", "notes": "Regular sponsor"},

    # Telecom carriers
    "verizon": {"filings": "2000+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Some roles require citizenship"},
    "at&t": {"filings": "1000+", "approval_rate": "75%+", "verdict": "MODERATE", "notes": "Many govt contracts, check carefully"},
    "t-mobile": {"filings": "1000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Growing company, more open"},
    "comcast": {"filings": "1000+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Varies by role"},
    "charter": {"filings": "500+", "approval_rate": "75%+", "verdict": "MODERATE", "notes": "Check individual roles"},
    "lumen technologies": {"filings": "500+", "approval_rate": "75%+", "verdict": "MODERATE", "notes": "Formerly CenturyLink"},

    # IT Services / Consulting (common OPT employers)
    "infosys": {"filings": "10000+", "approval_rate": "85%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major OPT/H1B employer"},
    "tcs": {"filings": "10000+", "approval_rate": "85%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major OPT/H1B employer"},
    "wipro": {"filings": "5000+", "approval_rate": "85%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major OPT/H1B employer"},
    "cognizant": {"filings": "5000+", "approval_rate": "85%+", "verdict": "HIGHLY FRIENDLY", "notes": "Major OPT/H1B employer"},
    "accenture": {"filings": "5000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Large sponsor"},
    "deloitte": {"filings": "3000+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Some roles need clearance"},
    "tech mahindra": {"filings": "2000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Large IT services firm, frequent filer"},
    "hcl": {"filings": "3000+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Major OPT/H1B employer"},

    # MSPs and networking-focused companies
    "rackspace": {"filings": "500+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Cloud/hosting company"},
    "equinix": {"filings": "300+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Data center company"},
    "akamai": {"filings": "500+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "CDN/security company"},
    "cloudflare": {"filings": "300+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Growing cloud company"},
    "f5 networks": {"filings": "300+", "approval_rate": "85%+", "verdict": "FRIENDLY", "notes": "Application delivery"},
    "ciena": {"filings": "200+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Optical networking"},
    "calix": {"filings": "100+", "approval_rate": "80%+", "verdict": "MODERATE", "notes": "Broadband networking"},
}

# Government contractors that typically require citizenship
CITIZENSHIP_REQUIRED = {
    "lockheed martin", "raytheon", "northrop grumman", "general dynamics",
    "bae systems", "l3harris", "leidos", "saic", "booz allen hamilton",
    "mantech", "caci", "peraton", "maxar", "palantir",
}


def check_company(company_name, verbose=False):
    """Check H1B sponsorship history for a company."""
    name_lower = company_name.lower().strip()

    # Check citizenship-required list first
    for blocked in CITIZENSHIP_REQUIRED:
        if blocked in name_lower or name_lower in blocked:
            return {
                "company": company_name,
                "verdict": "AVOID",
                "h1b_friendly": False,
                "reason": "Government contractor - typically requires US citizenship/clearance",
                "recommendation": "Do NOT apply unless the specific role explicitly states no clearance needed",
            }

    # Check known sponsors
    for key, data in H1B_KNOWN_SPONSORS.items():
        if key in name_lower or name_lower in key:
            result = {
                "company": company_name,
                "matched_as": key,
                "verdict": data["verdict"],
                "h1b_friendly": data["verdict"] in ["HIGHLY FRIENDLY", "FRIENDLY"],
                "filings": data["filings"],
                "approval_rate": data["approval_rate"],
                "notes": data["notes"],
                "recommendation": "APPLY" if data["verdict"] in ["HIGHLY FRIENDLY", "FRIENDLY"] else "APPLY WITH CAUTION",
            }
            return result

    # Unknown company
    return {
        "company": company_name,
        "verdict": "UNKNOWN",
        "h1b_friendly": "unknown",
        "notes": "Company not in database. Check h1bdata.info manually.",
        "recommendation": "Research further before applying",
        "manual_check_urls": {
            "h1bdata.info": f"https://www.h1bdata.info/index.php?em={company_name.replace(' ', '+')}",
            "myvisajobs": f"https://www.myvisajobs.com/Search_Visa_Sponsor.aspx?q={company_name.replace(' ', '+')}",
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Check company H1B sponsorship history")
    parser.add_argument("--company", required=True, help="Company name to check")
    parser.add_argument("--verbose", action="store_true", help="Show detailed output")
    parser.add_argument("--json", action="store_true", help="Output as JSON")

    args = parser.parse_args()
    result = check_company(args.company, args.verbose)

    if args.json:
        print(json.dumps(result, indent=2))
        return

    print()
    print(f"  Company:        {result['company']}")
    if "matched_as" in result:
        print(f"  Matched as:     {result['matched_as']}")
    print(f"  Verdict:        [{result['verdict']}]")

    if "filings" in result:
        print(f"  H1B Filings:    {result['filings']}")
        print(f"  Approval Rate:  {result['approval_rate']}")

    if "notes" in result:
        print(f"  Notes:          {result['notes']}")

    print(f"  Recommendation: {result['recommendation']}")

    if "manual_check_urls" in result:
        print(f"\n  Check manually:")
        for name, url in result["manual_check_urls"].items():
            print(f"    {name}: {url}")

    print()


if __name__ == "__main__":
    main()
