"""Optional Gemini helpers. Everything works without them; with a free
GEMINI_API_KEY the agent can (1) read job lists off any careers page and
(2) check whether new jobs actually fit your profile.

Only public job data and the short `profile` text from config.yaml are sent.
Free-tier prompts may be used by Google to improve its products, so keep
personal details (phone, CV, etc.) out of the profile.
"""
from __future__ import annotations

import json
import logging
import os
import time

import requests

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_PAGE_CHARS = 20_000   # smaller prompts go further on the free quota
MAX_LINKS = 250


def _error_message(resp) -> str:
    try:
        return resp.json()["error"]["message"][:300]
    except Exception:
        return resp.text[:300]


class Gemini:
    def __init__(self, model: str | None = None, api_key: str | None = None,
                 max_calls: int = 40, min_gap_seconds: float = 5.0):
        self.api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self.model = model or os.getenv("GEMINI_MODEL") or "gemini-flash-latest"
        self.calls = 0
        self.max_calls = max_calls            # per run, to stay inside the free daily quota
        self.min_gap = min_gap_seconds        # spacing between calls (free tier is ~10-15/min)
        self.exhausted = False                # set when Google says the quota is used up
        self._last_call = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def available(self) -> bool:
        """Enabled and still has quota this run. When not, callers fall back to no-AI mode."""
        return self.enabled and not self.exhausted and self.calls < self.max_calls

    def _ask_json(self, prompt: str):
        if self.exhausted:
            raise RuntimeError("Gemini quota already used up this run")
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }
        for attempt in range(2):
            wait = self.min_gap - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()
            resp = requests.post(
                API.format(model=self.model),
                headers={"x-goog-api-key": self.api_key},
                json=body,
                timeout=90,
            )
            self.calls += 1
            if resp.status_code == 429:
                reason = _error_message(resp)
                daily_or_zero = ("PerDay" in resp.text or "limit: 0" in resp.text
                                 or "per day" in reason.lower())
                if attempt == 0 and not daily_or_zero:
                    time.sleep(15)          # per-minute limit: one short wait, then one retry
                    continue
                # Daily quota used up (or this project has no free quota): stop asking
                # for the rest of the run so nothing else waits on Gemini.
                self.exhausted = True
                log.warning("Gemini quota reached; AI is off for the rest of this run. Google says: %s", reason)
                raise RuntimeError("Gemini quota reached")
            if resp.status_code in (400, 401, 403, 404):
                self.exhausted = True       # bad key or model name: no point retrying
                log.warning("Gemini error %s; AI is off for this run. Google says: %s",
                            resp.status_code, _error_message(resp))
                raise RuntimeError(f"Gemini error {resp.status_code}")
            resp.raise_for_status()
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        raise RuntimeError("Gemini: no answer")

    # ------------------------------------------------------------------
    def extract_jobs(self, company: str, url: str, page_text: str,
                     links: list[tuple[str, str]]) -> list[dict]:
        link_lines = "\n".join(f"- {t} -> {h}" for t, h in links[:MAX_LINKS])
        prompt = f"""You are reading the careers page of {company} ({url}).
List every individual job opening shown on the page.
Return a JSON array; each item: {{"title": str, "location": str, "url": str}}.
- "url" must be one of the links listed below (the link for that specific job), or "" if none fits.
- Do not invent jobs. Ignore navigation, team/department headings, blog posts and generic "apply" links.
- If the page shows no individual openings, return [].

PAGE TEXT:
{page_text[:MAX_PAGE_CHARS]}

LINKS ON PAGE:
{link_lines}
"""
        result = self._ask_json(prompt)
        return result if isinstance(result, list) else []

    def score_jobs(self, profile: str, jobs: list) -> dict[str, dict]:
        """Returns {job.key: {"fit": 1-5, "reason": str}}. One call for the batch."""
        if not jobs:
            return {}
        items = [
            {"key": j.key, "company": j.company, "title": j.title,
             "location": j.location, "department": j.department}
            for j in jobs
        ]
        prompt = f"""Rate how well each job matches this candidate.
CANDIDATE PROFILE:
{profile}

JOBS (JSON):
{json.dumps(items, ensure_ascii=False)}

Return a JSON object mapping each "key" to {{"fit": integer 1-5, "reason": "max 12 words"}}.
5 = squarely matches target roles and level; 1 = clearly wrong function or seniority.
Judge only from title, department and location."""
        result = self._ask_json(prompt)
        return result if isinstance(result, dict) else {}
