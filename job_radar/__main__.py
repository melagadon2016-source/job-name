"""Entry point:  python -m job_radar [--dry-run] [--only NAME] [--show-all] [--test-notify]"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from . import sources
from .ai import Gemini
from .discover import resolve
from .filters import matches
from .notify import Notifier, format_job
from .sources import fetch_company
from .state import State

log = logging.getLogger("job_radar")
FAILURE_ALERT_AFTER = 3     # warn once a company has failed this many runs in a row
REDETECT_AFTER_DAYS = 21    # re-check which platform a company uses this often


def load_config(path: str) -> dict:
    cfg = yaml.safe_load(Path(path).read_text()) or {}
    cfg.setdefault("filters", {})
    cfg.setdefault("ai", {})
    cfg.setdefault("schedule", {})
    cfg.setdefault("companies", [])
    return cfg


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _resolved_cfg(comp: dict, state: State) -> dict:
    """Company entry -> fetchable config, using the cached platform when fresh."""
    if comp.get("type") and comp["type"] != "auto":
        return comp
    name = comp["name"]
    cached = state.resolved.get(name)
    fresh = (cached and cached.get("source_url") == comp.get("url")
             and date.fromisoformat(cached.get("checked", "2000-01-01"))
             > date.today() - timedelta(days=REDETECT_AFTER_DAYS)
             and state.failures.get(name, 0) < 2)
    if not fresh:
        res = resolve(comp)
        cached = {**res, "source_url": comp.get("url"), "checked": date.today().isoformat()}
        state.resolved[name] = cached
        log.info("%s: detected %s", name, cached["type"])
    # per-company overrides from config.yaml still apply
    extra = {k: comp[k] for k in ("keywords", "locations", "search", "max_pages") if k in comp}
    return {**cached, **extra, "name": name}


def _page_due(name: str, state: State, every_hours: float) -> bool:
    last = state.last_checked.get(name)
    if not last:
        return True
    return _now() - datetime.fromisoformat(last) >= timedelta(hours=every_hours - 0.5)


def run(cfg: dict, state: State, notifier: Notifier, ai: Gemini,
        only: str | None = None, show_all: bool = False) -> int:
    filters = cfg["filters"]
    ai_cfg = cfg["ai"]
    sched = cfg["schedule"]
    page_every = float(sched.get("page_sites_every_hours", 24))
    deadline = time.time() + 60 * float(sched.get("max_run_minutes", 45))
    page_ai = ai if (ai.enabled and ai_cfg.get("extract_pages", True)) else None

    new_jobs, seeded, warnings = [], [], []
    companies = [c for c in cfg["companies"] if c.get("enabled", True)]
    if only:
        companies = [c for c in companies if c["name"].lower() == only.lower()]
        if not companies:
            log.error("No enabled company named %r in config", only)
            return 2

    def _slow(c):  # API-based companies first; slower page reading after
        t = c.get("type") or "auto"
        if t == "auto":
            t = (state.resolved.get(c["name"]) or {}).get("type", "page")
        return t == "page"
    companies.sort(key=_slow)

    ok_count = skipped = 0
    for comp in companies:
        name = comp["name"]
        if time.time() > deadline:
            log.warning("Time budget reached; remaining companies wait for the next run")
            break
        try:
            rcfg = _resolved_cfg(comp, state)
            if rcfg["type"] == "page" and not only and not _page_due(name, state, page_every):
                skipped += 1
                continue
            jobs = fetch_company(rcfg, filters.get("include_keywords", []), page_ai)
        except Exception as exc:  # one broken site must not stop the rest
            log.warning("%s: fetch failed: %s", name, exc)
            if state.record_failure(name) == FAILURE_ALERT_AFTER:
                warnings.append(f"⚠️ Couldn't read <b>{name}</b> for {FAILURE_ALERT_AFTER} runs "
                                f"in a row ({type(exc).__name__}). Check its url in config.yaml.")
            continue

        if rcfg["type"] == "page":
            state.last_checked[name] = _now().isoformat(timespec="minutes")
        if not jobs and state.companies.get(name):
            # A site that suddenly shows zero jobs has usually changed, not emptied.
            log.warning("%s: 0 jobs returned (had some before); treating as a failure", name)
            if state.record_failure(name) == FAILURE_ALERT_AFTER:
                warnings.append(f"⚠️ <b>{name}</b> has returned 0 jobs for {FAILURE_ALERT_AFTER} "
                                "runs. The site may have changed.")
            continue

        ok_count += 1
        state.record_success(name)
        for j in jobs:
            j.sector = comp.get("sector", "")
        matched = [j for j in jobs if matches(j, filters, comp)]
        log.info("%s: %d jobs, %d match filters (%s)", name, len(jobs), len(matched), rcfg["type"])
        if show_all:
            for j in jobs:
                flag = "✓" if j in matched else " "
                print(f"  [{flag}] {j.title} | {j.location} | {j.url}")

        first_time = state.is_new_company(name)
        fresh = [j for j in matched if not state.is_seen(name, j.job_id)]
        if first_time and not cfg.get("alert_existing_on_first_run", False):
            if matched:
                seeded.append(f"• {name}: {len(matched)} matching of {len(jobs)} open roles")
        else:
            new_jobs.extend(fresh)
        state.update_company(name, [j.job_id for j in matched])

    sources.get_renderer().close()

    # Optional AI fit check on new jobs (batched, a few Gemini calls per run).
    scores: dict = {}
    if new_jobs and ai.enabled and ai_cfg.get("score_jobs") and ai_cfg.get("profile"):
        try:
            for i in range(0, len(new_jobs), 60):
                scores.update(ai.score_jobs(ai_cfg["profile"], new_jobs[i:i + 60]))
            min_fit = int(ai_cfg.get("min_fit", 3))
            kept = [j for j in new_jobs if int(scores.get(j.key, {}).get("fit", 5)) >= min_fit]
            log.info("AI fit check dropped %d of %d new jobs", len(new_jobs) - len(kept), len(new_jobs))
            new_jobs = kept
        except Exception as exc:
            log.warning("AI scoring failed, sending new jobs unscored: %s", exc)
    new_jobs.sort(key=lambda j: (-int(scores.get(j.key, {}).get("fit", 0)), j.sector, j.company))

    if new_jobs:
        header = f"<b>🆕 {len(new_jobs)} new job{'s' if len(new_jobs) != 1 else ''}</b>"
        notifier.send(header, [format_job(j, scores.get(j.key)) for j in new_jobs])
    if seeded:
        notifier.send("<b>👀 Now tracking</b> (current openings saved; you'll get alerts for new ones)",
                      seeded)
    if warnings:
        notifier.send("<b>Job Radar needs attention</b>", warnings)

    log.info("Done: %d/%d companies read (%d page sites not due yet), %d new jobs, %d Gemini calls",
             ok_count, len(companies), skipped, len(new_jobs), ai.calls)
    return 0 if ok_count or skipped or not companies else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="job_radar", description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--state", default="state/seen_jobs.json")
    p.add_argument("--dry-run", action="store_true",
                   help="print alerts instead of sending, and don't save state")
    p.add_argument("--only", metavar="NAME", help="check just one company")
    p.add_argument("--show-all", action="store_true",
                   help="list every job fetched (✓ = matches your filters); handy for tuning")
    p.add_argument("--test-notify", action="store_true",
                   help="send a test message to check Telegram/email setup, then exit")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    notifier = Notifier(dry_run=args.dry_run)

    if args.test_notify:
        if not notifier.channels:
            log.error("No channel configured. Set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID "
                      "and/or EMAIL_ADDRESS + EMAIL_APP_PASSWORD.")
            return 1
        notifier.send("<b>✅ Job Radar test</b>", ["Notifications are working."])
        log.info("Test message sent via %s", ", ".join(notifier.channels))
        return 0

    cfg = load_config(args.config)
    state = State(args.state)
    ai = Gemini(model=cfg["ai"].get("model"),
                max_calls=int(cfg["ai"].get("max_calls_per_run", 40)),
                min_gap_seconds=float(cfg["ai"].get("min_seconds_between_calls", 5)))
    code = run(cfg, state, notifier, ai, only=args.only, show_all=args.show_all)
    if not args.dry_run:
        state.save()
    return code


if __name__ == "__main__":
    sys.exit(main())
