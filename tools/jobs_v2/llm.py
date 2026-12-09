"""
Free open-weight LLM router (no paid APIs).

Tries providers in order; a provider that rate-limits (429) or errors is put on cooldown and the next
one is used. All are OpenAI-compatible chat-completions endpoints serving open-weight models.

    from llm import ask_json
    data, meta = ask_json(env, system_prompt, user_prompt)   # -> (dict | None, {"provider":..., "tokens":...})
"""

import json
import re
import time
import urllib.error
import urllib.request

# (name, base_url, env key, model). All open-weight models. Each Groq model has its own daily quota, so
# three Groq models act as three pools. Verified 2026-10-05: Groq + Google Gemma work; Cerebras (402 payment
# required: personal accounts moved to PayGo 2026-10, free tier gone, removed), SambaNova (401) and NVIDIA (403)
# keys need renewing. They stay listed and are skipped until fixed.
# "private_ok": False = provider may train on inputs (Mistral free tier), so never send personal email there.
PROVIDERS = [
    ("groq-gptoss120", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b", True),
    ("nvidia", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "nvidia/nemotron-3-ultra-550b-a55b", True),   # Oct 27: super-120b now 404s; ultra works, ~15 s/call
    ("groq-qwen", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "qwen/qwen3.8-27b", True),
    ("groq-gptoss20", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-20b", True),
    ("nvidia-lightning", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY", "nvidia/nemotron-3.5-lightning-30b-a3b", True),
    ("google-gemma", "https://generativelanguage.googleapis.com/v1beta/openai", "GOOGLE_AI_KEY", "gemma-4-26b-a4b-it", True),
    ("mistral-small", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "mistral-small-latest", False),
]
AUTH_ERRORS = (401, 402, 403)   # bad/expired key or no free quota: skip for the rest of the run
_cooldown = {}   # provider -> unix time when it may be tried again
usage = {}       # provider -> tokens used this process (caller persists if wanted)


def _post(url, key, payload, timeout=90):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "jobs-v2/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _extract_json(text):
    text = (text or "").strip()
    if "</thought>" in text:                       # Gemma writes its reasoning first
        text = text.split("</thought>")[-1]
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def ask_json(env, system, user, max_tokens=900, reasoning="low", private=False, json_mode=True):
    """First provider that answers with valid JSON wins. Returns (dict | None, meta).
    private=True (e.g. personal emails) skips providers that may train on inputs.
    json_mode=False for long outputs: Groq's strict JSON mode rejects them (json_validate_failed, tested
    2026-10-12 on resume rewrites); the reply is parsed with _extract_json instead."""
    errors = []
    for name, base, key_name, model, private_ok in PROVIDERS:
        key = env.get(key_name)
        if not key or _cooldown.get(name, 0) > time.time() or (private and not private_ok):
            continue
        payload = {"model": model, "temperature": 0,
                   "max_tokens": max_tokens * 3 if "gemma" in model else max_tokens,   # room for Gemma's reasoning
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if "gpt-oss" in model:
            payload["reasoning_effort"] = reasoning
        if base.startswith("https://integrate.api.nvidia.com"):
            # Nemotron otherwise spends the whole token budget thinking and returns nothing (tested 2026-10-05);
            # with thinking off it answers in ~1s with the same verdicts
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        elif json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            res = _post(f"{base}/chat/completions", key, payload)
        except urllib.error.HTTPError as e:
            wait = 3600 if e.code in AUTH_ERRORS else 90 if e.code == 429 else 600
            _cooldown[name] = time.time() + wait
            errors.append(f"{name}: HTTP {e.code}")
            continue
        except Exception as e:
            _cooldown[name] = time.time() + 300
            errors.append(f"{name}: {type(e).__name__}")
            continue
        text = ((res.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        data = _extract_json(text)
        tokens = (res.get("usage") or {}).get("total_tokens", 0)
        usage[name] = usage.get(name, 0) + tokens
        if data is not None:
            return data, {"provider": name, "model": model, "tokens": tokens, "errors": errors}
        errors.append(f"{name}: non-JSON answer")
    return None, {"provider": None, "errors": errors}
