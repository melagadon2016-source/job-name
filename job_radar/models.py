"""Shared data types."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


@dataclass
class Job:
    company: str
    job_id: str
    title: str
    location: str = ""
    url: str = ""
    posted: str = ""          # date string as the source gives it, may be empty
    department: str = ""
    sector: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Stable identifier used to remember which jobs have been seen."""
        return f"{self.company}::{self.job_id}"


def stable_id(*parts: str) -> str:
    """Make an ID for sources that don't give one (e.g. generic HTML pages)."""
    raw = "|".join(p.strip().lower() for p in parts if p)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
