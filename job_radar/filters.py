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


_COUNTRY_CODES = {"ind": "india", "in": "india"}


def _expand_location(loc: str) -> str:
    """Spell out country codes so "Hyderabad, Telangana, IND" or "Pune, MH, IN"
    match a filter of "india"."""
    parts = [p.strip() for p in re.split(r"[,/|]", loc)]
    extra = [_COUNTRY_CODES[p.lower()] for p in parts if p.lower() in _COUNTRY_CODES]
    return loc + (" " + " ".join(extra) if extra else "")


# "5+ years", "3-5 yrs", "3 to 5 years", "minimum 4 years" ... near the word experience
_YEARS_RE = re.compile(
    r"(?:minimum|min\.?|at\s+least|over)?\s*(\d{1,2})\s*(?:\+|plus)?\s*"
    r"(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)\b", re.I)
_EXP_WORD = re.compile(r"experien|\bexp\b|work\s*ex", re.I)
_FRESHER = re.compile(r"\b(fresher|freshers|graduate|trainee|entry[- ]level|campus|"
                      r"new\s+grad|0\s*(?:-|–|to)\s*\d\s*(?:years?|yrs?)|no\s+experience)\b", re.I)


def min_years_required(text: str, need_context: bool = True) -> int | None:
    """Smallest 'N years of experience' the text asks for, or None if it doesn't say.
    Only counts numbers that sit near the word 'experience' (so '20 years of
    history' doesn't count)."""
    found = []
    for m in _YEARS_RE.finditer(text or ""):
        window = text[max(0, m.start() - 80): m.end() + 80]
        if not need_context or _EXP_WORD.search(window):
            n = int(m.group(1))
            if n <= 25:
                found.append(n)
    return min(found) if found else None


def is_entry_level(job: Job) -> bool:
    return bool(_FRESHER.search(f"{job.title} {job.extra.get('desc', '')[:3000]}"))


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
    max_years = filters.get("max_experience_years")
    if max_years is not None:
        needed = min_years_required(job.title, need_context=False)   # e.g. "Analyst (5+ years)"
        if needed is None and not _FRESHER.search(job.title):
            needed = min_years_required(job.extra.get("desc", ""))
        if needed is not None and needed > int(max_years):
            return False
    vague_location = bool(re.fullmatch(r"\s*\d+\s+locations?\s*", job.location, re.I))  # Workday "2 Locations"
    if (locations and job.location and not vague_location
            and not _contains_any(_expand_location(job.location), locations)):
        return False
    # A job with no location listed is kept: better a false alarm than a miss.
    return True
