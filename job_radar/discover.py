"""Works out which job platform sits behind a company's careers page, so the
watchlist only needs a name and a careers URL.

Run on its own to check the whole watchlist and write discovery_report.md:
    python -m job_radar.discover            (all companies)
    python -m job_radar.discover --only "IndiGo"
"""
from __future__ import annotations

import argparse
import logging
import re
import time
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from . import sources
from .filters import matches
from .sources import FetchError

log = logging.getLogger(__name__)

# (type, regex). Group 1 is the board name, except workday/oracle where the
# whole match is the careers URL.
ATS_RULES = [
    ("workday", re.compile(r"https://[\w-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?(?!wday\b)[\w-]+")),
    ("oracle", re.compile(r"https://[\w.-]+\.oraclecloud\.com/hcmUI/CandidateExperience/[\w-]+/sites/[\w-]+")),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)")),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)")),
]
IGNORE_BOARDS = {"embed", "js", "api", "v0", "v1", "jobs", "job", "search", "static", "assets"}

JOBS_LINK_RE = re.compile(
    r"\b((search|view|see|explore|browse|find|current|all|latest)\s+(all\s+)?"
    r"(jobs|openings|opportunities|roles|vacancies|positions|careers)"
    r"|job\s+(openings|search|opportunities|listings)|open\s+(positions|roles)"
    r"|current\s+(openings|vacancies)|apply\s+now|join\s+(us|our\s+team)|work\s+with\s+us)\b",
    re.I,
)
CAREERS_LINK_RE = re.compile(r"\b(careers?|jobs|join\s+us|work\s+with\s+us|vacancies)\b", re.I)


def detect(text: str) -> dict | None:
    """Find a known job platform in a URL or page HTML. Most-mentioned wins."""
    found: Counter = Counter()
    for kind, rx in ATS_RULES:
        for m in rx.finditer(text):
            if kind in ("workday", "oracle"):
                found[(kind, "url", m.group(0))] += 1
            else:
                board = m.group(1).strip(".")
                if board.lower() not in IGNORE_BOARDS:
                    region = "eu" if kind == "lever" and "jobs.eu.lever.co" in m.group(0) else None
                    found[(kind, "board", board, region)] += 1
    if not found:
        return None
    key = found.most_common(1)[0][0]
    if key[1] == "url":
        return {"type": key[0], "url": key[2]}
    cfg = {"type": key[0], "board": key[2]}
    if key[3]:
        cfg["region"] = key[3]
    return cfg


class Probe:
    """Remembers the most telling failure while trying a company's pages."""

    def __init__(self):
        self.status: int | None = None

    def note(self, exc: Exception):
        status = getattr(exc, "status", 0) or 0
        # keep the most informative: 403/429 beat 404, which beats network errors
        rank = {403: 3, 429: 3, 404: 2, 410: 2}.get(status, 1)
        old = {403: 3, 429: 3, 404: 2, 410: 2}.get(self.status or 0, 0)
        if rank >= old:
            self.status = status

    def plain(self, url: str) -> tuple[str, str] | None:
        try:
            r = sources.request("GET", url, attempts=2)
            return str(r.url), r.text
        except Exception as exc:
            self.note(exc)
            log.info("plain fetch failed for %s: %s", url, exc)
            return None

    def rendered(self, url: str) -> tuple[str, str] | None:
        renderer = sources.get_renderer()
        if not renderer.available:
            return None
        try:
            return renderer.html(url)
        except Exception as exc:
            self.note(exc)
            log.info("render failed for %s: %s", url, str(exc).splitlines()[0][:150])
            return None


def _jobs_link(html: str, base: str, rx=JOBS_LINK_RE) -> str | None:
    _, links = sources.page_text_and_links(html, base)
    for text, href in links:
        if len(text) < 60 and rx.search(text) and href.rstrip("/") != base.rstrip("/"):
            return href
    return None


def _site_roots(url: str) -> list[str]:
    host = urlparse(url).netloc
    parts = host.split(".")
    n = 3 if len(parts) >= 3 and ".".join(parts[-2:]) in ("co.in", "co.uk", "com.au", "co.jp") else 2
    base = ".".join(parts[-n:])
    return list(dict.fromkeys([f"https://{host}/", f"https://www.{base}/"]))


def _probe(url: str, pr: Probe) -> tuple[dict | None, str | None, str | None, bool]:
    """Returns (detected_cfg, final_url, html, needed_render)."""
    hit = detect(url)
    if hit:
        return hit, url, None, False
    plain = pr.plain(url)
    if plain:
        hit = detect(plain[0]) or detect(plain[1])
        if hit:
            return hit, plain[0], plain[1], False
    rendered = pr.rendered(url)
    if rendered:
        hit = detect(rendered[0]) or detect(rendered[1])
        if hit:
            return hit, rendered[0], rendered[1], True
    if plain and rendered:
        n_plain = len(sources.page_text_and_links(plain[1], plain[0])[1])
        n_rend = len(sources.page_text_and_links(rendered[1], rendered[0])[1])
        if n_rend > n_plain * 1.5 + 5:
            return None, rendered[0], rendered[1], True
        return None, plain[0], plain[1], False
    if rendered:
        return None, rendered[0], rendered[1], True
    if plain:
        return None, plain[0], plain[1], False
    return None, None, None, False


def resolve(comp: dict, pr: Probe | None = None) -> dict:
    """Returns a fetchable config for one watchlist entry. Raises if the page can't be read."""
    if comp.get("type") and comp["type"] != "auto":
        return {k: v for k, v in comp.items() if k != "sector"}
    pr = pr or Probe()
    name, url = comp["name"], comp["url"]
    hit, final_url, html, rendered = _probe(url, pr)

    if html is None and not hit and pr.status != 403:
        # Wrong or moved address: look for a "Careers" link on the company's homepage.
        for root in _site_roots(url):
            h_hit, h_url, h_html, _ = _probe(root, pr)
            if h_hit:
                return {"name": name, **h_hit, "via": "found from homepage"}
            if h_html:
                careers = _jobs_link(h_html, h_url, CAREERS_LINK_RE)
                if careers:
                    hit, final_url, html, rendered = _probe(careers, pr)
                    if hit or html:
                        break
    if hit:
        return {"name": name, **hit, "via": "detected"}
    if html is None:
        raise FetchError(url, pr.status or 0, "couldn't open the careers page")
    # The careers page may be a landing page; follow its "search jobs" link once.
    nxt = _jobs_link(html, final_url)
    if nxt:
        hit2, final2, html2, rendered2 = _probe(nxt, pr)
        if hit2:
            return {"name": name, **hit2, "via": "detected via jobs link"}
        if html2 is not None:
            return {"name": name, "type": "page", "url": final2, "render": rendered2,
                    "via": "jobs link"}
    return {"name": name, "type": "page", "url": final_url, "render": rendered, "via": "page"}


# ------------------------------------------------------------------- report
STATUS_HELP = {
    "✅": "Working.",
    "⚠️": "Page opens but no job list was found. Usually the url is a 'life at' page: "
          "open the site, click through to its job search, and paste that address.",
    "⏳": "The site said 'too many requests'. Nothing to fix: it's retried automatically, "
          "at a slower pace, on the next runs.",
    "🚫": "The site blocks automated visitors (403). Job Radar respects that, so set "
          "`enabled: false` and sign up for the company's own job-alert emails instead.",
    "❌": "Couldn't open the page (wrong address, site down, or certificate problem). "
          "Fix the url or set `enabled: false`.",
}


def _status_for(exc: Exception) -> str:
    status = getattr(exc, "status", 0)
    if status == 429:
        return "⏳ rate-limited, will retry"
    if status == 403:
        return "🚫 blocks automated visitors"
    if status in (404, 410):
        return "❌ page not found (404)"
    return f"❌ {type(exc).__name__}: {str(exc).splitlines()[0][:70]}"


def write_report(path: str, rows: list, total: int, started: float, ai, finished: bool):
    counts = Counter(r[5].split(" ")[0] for r in rows)
    order = {"❌": 0, "🚫": 1, "⚠️": 2, "⏳": 3, "✅": 4}
    lines = [
        f"# Discovery report — {date.today().isoformat()}",
        "",
        ("Finished." if finished else f"**In progress or stopped early:** {len(rows)} of {total} checked.")
        + f" Took {int(time.time() - started) // 60} min.",
        "",
        " · ".join(f"{k} {counts.get(k, 0)}" for k in order),
        "",
    ]
    if ai.enabled:
        lines.append("Gemini: " + ("quota reached during this run (pages were read without AI)."
                                   if ai.exhausted else f"{ai.calls} calls, working."))
        lines.append("")
    lines += ["What the symbols mean:", ""] + [f"- {k} {v}" for k, v in STATUS_HELP.items()]
    lines += ["", "| Sector | Company | Read as | Jobs | Match filters | Status | Source |",
              "|---|---|---|---:|---:|---|---|"]
    for r in sorted(rows, key=lambda r: (order.get(r[5].split(" ")[0], 5), r[0], r[1])):
        lines.append("| " + " | ".join(str(x).replace("|", "/") for x in r) + " |")
    Path(path).write_text("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    from .__main__ import load_config
    from .ai import Gemini
    from .state import State

    p = argparse.ArgumentParser(prog="job_radar.discover")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--state", default="state/seen_jobs.json")
    p.add_argument("--report", default="discovery_report.md")
    p.add_argument("--only", metavar="NAME")
    p.add_argument("--max-minutes", type=float, default=160,
                   help="stop cleanly before GitHub's time limit (report is still written)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    cfg = load_config(args.config)
    state = State(args.state)
    ai = Gemini(model=cfg["ai"].get("model"), max_calls=int(cfg["ai"].get("max_calls_per_run", 40)),
                min_gap_seconds=float(cfg["ai"].get("min_seconds_between_calls", 5)))
    filters = cfg["filters"]
    companies = [c for c in cfg["companies"] if c.get("enabled", True)]
    if args.only:
        companies = [c for c in companies if c["name"].lower() == args.only.lower()]

    rows, started = [], time.time()
    deadline = started + 60 * args.max_minutes
    finished = False
    try:
        for i, comp in enumerate(companies):
            if time.time() > deadline:
                log.warning("Time limit reached after %d companies; writing report", i)
                break
            name, sector = comp["name"], comp.get("sector", "")
            try:
                res = resolve(comp)
                if comp.get("type", "auto") == "auto":
                    state.resolved[name] = {**res, "source_url": comp.get("url"),
                                            "checked": date.today().isoformat()}
                jobs = sources.fetch_company(res, filters.get("include_keywords", []),
                                             ai if res["type"] == "page" else None)
                n_match = sum(matches(j, filters, comp) for j in jobs)
                status = "✅ OK" if jobs else "⚠️ 0 jobs found"
                how = res["type"] + (" (rendered)" if res.get("render") else "")
                rows.append((sector, name, how, len(jobs), n_match, status,
                             res.get("url") or res.get("board", "")))
            except Exception as exc:
                rows.append((sector, name, "—", 0, 0, _status_for(exc), comp.get("url", "")))
            log.info("%s: %s", name, rows[-1][5])
            if i % 10 == 9:   # save progress so a timeout never loses everything
                write_report(args.report, rows, len(companies), started, ai, False)
                state.save()
        else:
            finished = True
    finally:
        sources.get_renderer().close()
        write_report(args.report, rows, len(companies), started, ai, finished)
        state.save()
    log.info("Wrote %s", args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
