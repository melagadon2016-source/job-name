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

import requests

from . import sources
from .filters import matches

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


def _plain(url: str) -> tuple[str, str] | None:
    try:
        r = requests.get(url, headers=sources.HEADERS, timeout=sources.TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        return r.url, r.text
    except Exception as exc:
        log.info("plain fetch failed for %s: %s", url, exc)
        return None


def _rendered(url: str) -> tuple[str, str] | None:
    renderer = sources.get_renderer()
    if not renderer.available:
        return None
    try:
        return renderer.html(url)
    except Exception as exc:
        log.info("render failed for %s: %s", url, exc)
        return None


def _jobs_link(html: str, base: str) -> str | None:
    _, links = sources.page_text_and_links(html, base)
    for text, href in links:
        if len(text) < 60 and JOBS_LINK_RE.search(text) and href.rstrip("/") != base.rstrip("/"):
            return href
    return None


def _probe(url: str) -> tuple[dict | None, str | None, str | None, bool]:
    """Returns (detected_cfg, final_url, html, needed_render)."""
    hit = detect(url)
    if hit:
        return hit, url, None, False
    plain = _plain(url)
    if plain:
        hit = detect(plain[0]) or detect(plain[1])
        if hit:
            return hit, plain[0], plain[1], False
    rendered = _rendered(url)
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


def resolve(comp: dict) -> dict:
    """Returns a fetchable config for one watchlist entry. Raises if the page can't be read."""
    if comp.get("type") and comp["type"] != "auto":
        return {k: v for k, v in comp.items() if k != "sector"}
    url = comp["url"]
    hit, final_url, html, rendered = _probe(url)
    if hit:
        return {"name": comp["name"], **hit, "via": "detected"}
    if html is None:
        raise RuntimeError(f"couldn't open {url}")
    # The careers page may be a landing page; follow its "search jobs" link once.
    nxt = _jobs_link(html, final_url)
    if nxt:
        hit2, final2, html2, rendered2 = _probe(nxt)
        if hit2:
            return {"name": comp["name"], **hit2, "via": "detected via jobs link"}
        if html2 is not None:
            return {"name": comp["name"], "type": "page", "url": final2, "render": rendered2,
                    "via": "jobs link"}
    return {"name": comp["name"], "type": "page", "url": final_url, "render": rendered, "via": "page"}


# ------------------------------------------------------------------- report
def main(argv: list[str] | None = None) -> int:
    from .__main__ import load_config
    from .ai import Gemini
    from .state import State

    p = argparse.ArgumentParser(prog="job_radar.discover")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--state", default="state/seen_jobs.json")
    p.add_argument("--report", default="discovery_report.md")
    p.add_argument("--only", metavar="NAME")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    cfg = load_config(args.config)
    state = State(args.state)
    ai = Gemini(model=cfg["ai"].get("model"), max_calls=10_000,
                min_gap_seconds=float(cfg["ai"].get("min_seconds_between_calls", 5)))
    filters = cfg["filters"]
    companies = [c for c in cfg["companies"] if c.get("enabled", True)]
    if args.only:
        companies = [c for c in companies if c["name"].lower() == args.only.lower()]

    rows, started = [], time.time()
    try:
        for comp in companies:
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
                rows.append((sector, name, how, len(jobs), n_match, status, res.get("url") or res.get("board", "")))
            except Exception as exc:
                rows.append((sector, name, "—", 0, 0, f"❌ {type(exc).__name__}: {str(exc)[:80]}", comp.get("url", "")))
            log.info("%s: %s", name, rows[-1][5])
    finally:
        sources.get_renderer().close()
        state.save()

    ok = sum(r[5].startswith("✅") for r in rows)
    lines = [
        f"# Discovery report — {date.today().isoformat()}",
        "",
        f"{ok} of {len(rows)} companies readable. Took {int(time.time() - started)}s.",
        "",
        "Fix ❌ and ⚠️ rows by putting the company's actual job-search page in `url:` "
        "(the page that lists openings, not the 'life at' page), then run discovery again.",
        "",
        "| Sector | Company | Read as | Jobs | Match filters | Status | Source |",
        "|---|---|---|---:|---:|---|---|",
    ]
    order = {"❌": 0, "⚠": 1, "✅": 2}
    for r in sorted(rows, key=lambda r: (order.get(r[5][0], 3), r[0], r[1])):
        lines.append("| " + " | ".join(str(x).replace("|", "/") for x in r) + " |")
    Path(args.report).write_text("\n".join(lines) + "\n")
    log.info("Wrote %s (%d/%d OK)", args.report, ok, len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
