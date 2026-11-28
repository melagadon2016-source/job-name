"""Keyword and location filters from config.yaml."""
from __future__ import annotations

import re

from .models import Job


def _contains_any(text: str, words: list[str]) -> bool:
    text = text.lower()
    for w in words:
        w = w.lower().strip()
        if not w:
            continue
        # whole-word match so "PM" doesn't match "Development", "VP" doesn't match "MVP"
        if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", text):
            return True
    return False


def matches(job: Job, filters: dict, company_cfg: dict | None = None) -> bool:
    company_cfg = company_cfg or {}
    include = company_cfg.get("keywords") or filters.get("include_keywords") or []
    exclude = filters.get("exclude_keywords") or []
    locations = company_cfg.get("locations", filters.get("locations")) or []

    haystack = f"{job.title} {job.department}"
    if include and not _contains_any(haystack, include):
        return False
    if exclude and _contains_any(job.title, exclude):
        return False
    vague_location = bool(re.fullmatch(r"\s*\d+\s+locations?\s*", job.location, re.I))  # Workday "2 Locations"
    if (locations and job.location and not vague_location
            and not _contains_any(job.location, locations)):
        return False
    # A job with no location listed is kept: better a false alarm than a miss.
    return True
