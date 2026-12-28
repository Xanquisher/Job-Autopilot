"""
Draft answers for application questions the scripts could not answer.

generic_apply.py logs every question it could not answer to queue/open_questions.jsonl. This tool sends the new
ones to Claude once (one short `claude -p` call, no browser), together with the applicant's profile, facts and resume, and
saves the drafts to queue/answer_bank.json. generic_apply.py looks the bank up before anything else, so a question
is only ever drafted once.

    python tools/apply_agent/draft_answers.py            # draft everything new
    python tools/apply_agent/draft_answers.py --show     # print the bank

Questions Claude must not answer for him (faith, future sponsorship / H-1B, SSN or government ID, clearances,
demographics, anything it would have to invent) come back as SKIP and stay unanswered, so those jobs stay stuck.
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "apply_agent"))
from make_accounts import HOME  # noqa: E402

BANK = os.path.join(HOME, "queue", "answer_bank.json")
OPEN = os.path.join(HOME, "queue", "open_questions.jsonl")


def norm_q(q):
    return re.sub(r"[^a-z0-9 ]", "", q.lower()).strip()[:160]


PROMPT = """You are drafting answers to job application questions for the applicant.
Read tools/jobs_v2/applicant_profile.yaml, tools/jobs_v2/applicant_facts.md and .tmp/base_resume.md first.
Questions (JSON list of objects with "q" and optional "options"):
{questions}

Rules:
- Use only facts in those files. Never invent numbers, years, tools, certifications or employers.
- If "options" is given, answer with the exact text of one option.
- Free-text answers: first person, under 120 words, short plain sentences with contractions. No em dashes, no
  "not just X but Y", no tidy three-part lists, no words like "genuinely", "passionate", "leverage".
- the applicant's own stated answers (use them): Asian, Male, not a protected veteran, no disability, does not need sponsorship
  now or in the future (answer No to every sponsorship question), no security clearance held.
- Answer SKIP (exactly) for: faith or religion, SSN or any government ID, criminal history, anything the files do not support.
Reply with ONLY a JSON object mapping each question text to its answer (or "SKIP"). No prose, no code fence."""


def load_bank():
    try:
        return json.load(open(BANK, encoding="utf-8"))
    except Exception:
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--max", type=int, default=25)
    a = ap.parse_args()
    bank = load_bank()
    if a.show:
        for k, v in bank.items():
            print(f"{k[:70]} -> {v[:90]}")
        return
    todo, seen = [], set()
    if os.path.exists(OPEN):
        for line in open(OPEN, encoding="utf-8"):
            try:
                d = json.loads(line)
            except Exception:
                continue
            k = norm_q(d["q"])
            if k and k not in bank and k not in seen:
                seen.add(k)
                todo.append(d)
    todo = todo[:a.max]
    if not todo:
        print("no new questions")
        return
    prompt = PROMPT.format(questions=json.dumps(todo, ensure_ascii=False))
    r = subprocess.run(["claude", "-p", "--no-session-persistence", "--allowedTools", "Read"], input=prompt, cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", timeout=600)
    out = (r.stdout or "").strip()
    m = re.search(r"\{.*\}", out, re.S)
    if not m:
        print("no JSON in reply:", out[:300])
        return
    drafts = json.loads(m.group(0))
    added = skipped = 0
    for d in todo:
        ans = drafts.get(d["q"])
        if not isinstance(ans, str) or not ans.strip():
            continue
        if ans.strip().upper() == "SKIP":
            skipped += 1
            continue
        bank[norm_q(d["q"])] = ans.strip()
        added += 1
    json.dump(bank, open(BANK, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"drafted {added}, left for the applicant {skipped}, bank now {len(bank)}")


if __name__ == "__main__":
    main()
