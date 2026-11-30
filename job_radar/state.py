"""Remembers which jobs have been seen, stored in state/seen_jobs.json and
committed back to the repo by the workflow after every run."""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

FORGET_AFTER_DAYS = 60   # drop jobs that vanished from the site this long ago


class State:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        data = {}
        if self.path.exists() and self.path.read_text().strip():
            data = json.loads(self.path.read_text())
        self.companies: dict[str, dict[str, dict]] = data.get("companies", {})
        self.failures: dict[str, int] = data.get("failures", {})
        self.last_run: str = data.get("last_run", "")
        # platform found for each company by discover.resolve(), re-checked every few weeks
        self.resolved: dict[str, dict] = data.get("resolved", {})
        # when "page"-type companies were last read (they're checked less often)
        self.last_checked: dict[str, str] = data.get("last_checked", {})
        self.fail_reason: dict[str, str] = data.get("fail_reason", {})

    def is_new_company(self, company: str) -> bool:
        return company not in self.companies

    def is_seen(self, company: str, job_id: str) -> bool:
        return job_id in self.companies.get(company, {})

    def update_company(self, company: str, found: list, today: str | None = None):
        """`found` is a list of Job objects (or bare job IDs, for older callers)."""
        today = today or date.today().isoformat()
        jobs = self.companies.setdefault(company, {})
        for item in found:
            jid = item if isinstance(item, str) else item.job_id
            entry = jobs.setdefault(jid, {"first_seen": today})
            entry["last_seen"] = today
            if not isinstance(item, str):   # keep details so jobs.md can link to it
                from .filters import is_entry_level
                entry.update({"title": item.title, "url": item.url,
                              "location": item.location, "sector": item.sector,
                              "entry": is_entry_level(item)})
        cutoff = (date.fromisoformat(today) - timedelta(days=FORGET_AFTER_DAYS)).isoformat()
        for jid in [j for j, e in jobs.items() if e.get("last_seen", today) < cutoff]:
            del jobs[jid]

    def record_failure(self, company: str, reason: str = "") -> int:
        self.failures[company] = self.failures.get(company, 0) + 1
        if reason:
            self.fail_reason[company] = reason
        return self.failures[company]

    def record_success(self, company: str):
        self.failures.pop(company, None)
        self.fail_reason.pop(company, None)

    def save(self, today: str | None = None):
        self.last_run = today or date.today().isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"last_run": self.last_run, "failures": self.failures,
                   "resolved": self.resolved, "last_checked": self.last_checked,
                   "fail_reason": self.fail_reason,
                   "companies": self.companies}
        self.path.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n")
