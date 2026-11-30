"""Writes jobs.md: every currently open job that matches your filters, with
links, grouped by sector and company. GitHub shows it as a clickable page."""
from __future__ import annotations

import os
from datetime import date, timedelta
from urllib.parse import quote_plus

from .state import State

STILL_OPEN_DAYS = 2     # a job not seen for this long is treated as closed (or filtered out)
NEW_DAYS = 3            # jobs first seen this recently get a 🆕


def page_url() -> str:
    """Link to jobs.md on GitHub (works when running inside GitHub Actions)."""
    server, repo = os.getenv("GITHUB_SERVER_URL"), os.getenv("GITHUB_REPOSITORY")
    branch = os.getenv("GITHUB_REF_NAME") or "main"
    return f"{server}/{repo}/blob/{branch}/jobs.md" if server and repo else ""


def _md(text: str) -> str:
    return (text or "").replace("|", "/").replace("[", "(").replace("]", ")").replace("\n", " ").strip()


def search_links(company: str, careers_url: str = "") -> str:
    """One-tap links for checking a company's openings by hand."""
    q = quote_plus(company)
    links = []
    if careers_url:
        links.append(f"[Careers page]({careers_url})")
    links.append(f"[Google]({'https://www.google.com/search?q=' + q + '+jobs+India'})")
    links.append(f"[LinkedIn Jobs]({'https://www.linkedin.com/jobs/search/?keywords=' + q + '&location=India'})")
    return " · ".join(links)


def write_jobs_page(state: State, sectors: dict[str, str], path: str = "jobs.md",
                    today: str | None = None, companies: list | None = None,
                    manual_after: int = 3) -> int:
    today_d = date.fromisoformat(today) if today else date.today()
    open_cutoff = (today_d - timedelta(days=STILL_OPEN_DAYS)).isoformat()
    new_cutoff = (today_d - timedelta(days=NEW_DAYS)).isoformat()

    rows = []   # (sector, company, entry)
    for company, jobs in state.companies.items():
        for jid, e in jobs.items():
            if e.get("last_seen", "") < open_cutoff:
                continue
            sector = e.get("sector") or sectors.get(company, "") or "Other"
            rows.append((sector, company, {**e, "id": jid}))

    def line(company, e, show_company=False):
        title = _md(e.get("title")) or f"Job {e['id']}"
        link = f"[{title}]({e['url']})" if e.get("url") else title
        new = "🆕 " if e.get("first_seen", "") >= new_cutoff else ""
        new += "🎓 " if e.get("entry") else ""
        who = f"**{_md(company)}** — " if show_company else ""
        loc = f" · {_md(e.get('location'))}" if e.get("location") else ""
        return f"- {new}{who}{link}{loc} · since {e.get('first_seen', '?')}"

    new_rows = sorted((r for r in rows if r[2].get("first_seen", "") >= new_cutoff),
                      key=lambda r: (r[2].get("first_seen", ""), r[1]), reverse=True)
    n_companies = len({r[1] for r in rows})
    out = [
        "# Job Radar — open jobs matching your filters",
        "",
        f"Updated {today_d.isoformat()} · **{len(rows)} jobs** at {n_companies} companies "
        f"· 🆕 = found in the last {NEW_DAYS} days · 🎓 = says fresher / trainee / graduate / entry-level.",
        "",
        "Tip: press Ctrl+F (or Find in page on your phone) to search for a company, city or role.",
        "",
        f"## 🆕 New in the last {NEW_DAYS} days ({len(new_rows)})",
        "",
    ]
    out += [line(c, e, show_company=True) for _, c, e in new_rows] or ["_Nothing new yet._"]

    entry_rows = sorted((r for r in rows if r[2].get("entry")),
                        key=lambda r: (r[2].get("first_seen", ""), r[1]), reverse=True)
    out += ["", f"## 🎓 Fresher-friendly ({len(entry_rows)})", ""]
    out += [line(c, e, show_company=True) for _, c, e in entry_rows] or [
        "_None flagged right now. Everything below already excludes senior roles and "
        "jobs asking for more experience than your limit._"]

    # Companies the agent can't read: give one-tap links to check them by hand.
    by_name = {c["name"]: c for c in (companies or [])}
    manual = sorted((n for n, k in state.failures.items() if k >= manual_after and
                     by_name.get(n, {}).get("enabled", True)), key=str.lower)
    if manual:
        out += ["", f"## 🔎 Check these yourself ({len(manual)})", "",
                "Job Radar can't read these sites automatically (they block bots, or their "
                "page changed). Tap a link to see their openings. Tip: on LinkedIn, tap "
                "**Set alert** to get their new jobs by email.", ""]
        for n in manual:
            c = by_name.get(n, {})
            sector = c.get("sector", "")
            why = state.fail_reason.get(n, "")
            out.append(f"- **{_md(n)}**" + (f" ({_md(sector)})" if sector else "")
                       + (f" — _{why}_" if why else "") + " — " + search_links(n, c.get("url", "")))

    by_sector: dict[str, dict[str, list]] = {}
    for sector, company, e in rows:
        by_sector.setdefault(sector, {}).setdefault(company, []).append(e)
    for sector in sorted(by_sector):
        companies = by_sector[sector]
        out += ["", f"## {sector} ({sum(len(v) for v in companies.values())})"]
        for company in sorted(companies, key=str.lower):
            jobs = sorted(companies[company], key=lambda e: (bool(e.get("entry")), e.get("first_seen", "")),
                          reverse=True)
            out += ["", f"### {_md(company)} ({len(jobs)})", ""]
            out += [line(company, e) for e in jobs]
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")
    return len(rows)
