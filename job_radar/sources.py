"""Fetchers for each kind of careers site.

Each source has a `fetch_*` function (does the HTTP call) and a `parse_*`
function (turns the response into Job objects). Parsers are kept separate so
they can be tested without the network.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urljoin, urlparse

import requests

from .models import Job, stable_id

log = logging.getLogger(__name__)

TIMEOUT = 30
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36 job-radar/1.0 (personal job alerts)"
    ),
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
}


HOST_GAP_SECONDS = 1.5      # politeness: wait this long between requests to one host
RETRY_STATUSES = {429, 500, 502, 503, 504}


class FetchError(Exception):
    """An HTTP error with its status code (0 = network problem)."""

    def __init__(self, url: str, status: int, detail: str = ""):
        self.url, self.status = url, status
        super().__init__(f"{status or 'network error'} for {url}" + (f": {detail}" if detail else ""))


_last_hit: dict[str, float] = {}


def _pace(key: str, gap: float = HOST_GAP_SECONDS):
    wait = gap - (time.time() - _last_hit.get(key, 0))
    if wait > 0:
        time.sleep(wait)
    _last_hit[key] = time.time()


def request(method: str, url: str, *, params=None, json=None, headers=None,
            attempts: int = 3, pace_key: str | None = None, gap: float = HOST_GAP_SECONDS):
    """GET/POST with per-host pacing. On 429/5xx it waits as the site asks
    (Retry-After) and tries again a few times; then gives up for this run.
    Raises FetchError for 4xx/5xx or network failure."""
    hdrs = {**HEADERS, **(headers or {})}
    key = pace_key or urlparse(url).netloc
    for attempt in range(attempts):
        _pace(key, gap)
        try:
            resp = requests.request(method, url, params=params, json=json, headers=hdrs,
                                    timeout=TIMEOUT, allow_redirects=True)
        except requests.RequestException as exc:
            if attempt == attempts - 1:
                raise FetchError(url, 0, str(exc)[:150]) from exc
            time.sleep(3)
            continue
        if resp.status_code in RETRY_STATUSES and attempt < attempts - 1:
            try:
                wait = float(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = 10 * (attempt + 1)
            time.sleep(min(max(wait, 3), 60))
            continue
        if resp.status_code >= 400:
            raise FetchError(resp.url, resp.status_code)
        return resp
    raise FetchError(url, 0, "retries exhausted")


def _get(url: str, **kw):
    return request("GET", url, **kw)


def _plain_text(html: str) -> str:
    """Job descriptions often come as HTML; keep just the words."""
    if not html:
        return ""
    import html as _html
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", html)).split())


# --------------------------------------------------------------------------
# Greenhouse  — careers URL looks like boards.greenhouse.io/<token>
#               or job-boards.greenhouse.io/<token>
# --------------------------------------------------------------------------
def fetch_greenhouse(company: str, token: str) -> list[Job]:
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
                params={"content": "true"}).json()
    return parse_greenhouse(company, data)


def parse_greenhouse(company: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        jobs.append(Job(
            company=company,
            job_id=str(j.get("id")),
            title=j.get("title", "").strip(),
            location=(j.get("location") or {}).get("name", "") or "",
            url=j.get("absolute_url", ""),
            posted=(j.get("updated_at") or "")[:10],
            extra={"desc": _plain_text(j.get("content", ""))},
        ))
    return jobs


# --------------------------------------------------------------------------
# Lever  — careers URL looks like jobs.lever.co/<company>
# --------------------------------------------------------------------------
def fetch_lever(company: str, slug: str, region: str = "global") -> list[Job]:
    host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
    data = _get(f"https://{host}/v0/postings/{slug}", params={"mode": "json"}).json()
    return parse_lever(company, data)


def parse_lever(company: str, data: list) -> list[Job]:
    from datetime import datetime, timezone

    jobs = []
    for j in data or []:
        cats = j.get("categories") or {}
        created = j.get("createdAt")
        posted = ""
        if isinstance(created, (int, float)):
            posted = datetime.fromtimestamp(created / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        location = cats.get("location") or ", ".join(cats.get("allLocations") or [])
        jobs.append(Job(
            company=company,
            job_id=str(j.get("id")),
            title=(j.get("text") or "").strip(),
            location=location or "",
            url=j.get("hostedUrl", ""),
            posted=posted,
            department=cats.get("team") or cats.get("department") or "",
            extra={"desc": " ".join([j.get("descriptionPlain") or "", j.get("additionalPlain") or ""]
                                    + [_plain_text(x.get("content", "")) for x in j.get("lists") or []])},
        ))
    return jobs


# --------------------------------------------------------------------------
# Ashby  — careers URL looks like jobs.ashbyhq.com/<name>
# --------------------------------------------------------------------------
def fetch_ashby(company: str, name: str) -> list[Job]:
    data = _get(f"https://api.ashbyhq.com/posting-api/job-board/{name}").json()
    return parse_ashby(company, data)


def parse_ashby(company: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        jobs.append(Job(
            company=company,
            job_id=str(j.get("id")),
            title=(j.get("title") or "").strip(),
            location=j.get("location") or "",
            url=j.get("jobUrl") or j.get("applyUrl") or "",
            posted=(j.get("publishedAt") or "")[:10],
            department=j.get("department") or "",
            extra={"desc": j.get("descriptionPlain") or _plain_text(j.get("descriptionHtml", ""))},
        ))
    return jobs


# --------------------------------------------------------------------------
# SmartRecruiters  — careers URL looks like jobs.smartrecruiters.com/<CompanyId>
# --------------------------------------------------------------------------
def fetch_smartrecruiters(company: str, company_id: str, max_pages: int = 5) -> list[Job]:
    jobs: list[Job] = []
    offset, limit = 0, 100
    for _ in range(max_pages):
        data = _get(
            f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings",
            params={"limit": limit, "offset": offset},
        ).json()
        page = parse_smartrecruiters(company, company_id, data)
        jobs.extend(page)
        offset += limit
        if offset >= int(data.get("totalFound", 0)) or not page:
            break
    return jobs


def parse_smartrecruiters(company: str, company_id: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("content", []):
        loc = j.get("location") or {}
        location = loc.get("fullLocation") or ", ".join(
            x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x
        )
        if loc.get("remote"):
            location = (location + " (Remote)").strip()
        jid = str(j.get("id"))
        jobs.append(Job(
            company=company,
            job_id=jid,
            title=(j.get("name") or "").strip(),
            location=location,
            url=f"https://jobs.smartrecruiters.com/{company_id}/{jid}",
            posted=(j.get("releasedDate") or "")[:10],
            department=(j.get("department") or {}).get("label", "") or "",
        ))
    return jobs


# --------------------------------------------------------------------------
# Workday  — careers URL looks like
#            https://<tenant>.wd<N>.myworkdayjobs.com/<SiteName>
#            (sometimes with /en-US/ before the site name)
# --------------------------------------------------------------------------
_WD_RE = re.compile(
    r"https://(?P<host>(?P<tenant>[\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?(?P<site>[\w-]+)"
)


def parse_workday_url(url: str) -> tuple[str, str, str]:
    m = _WD_RE.match(url.strip())
    if not m:
        raise ValueError(
            f"Not a Workday careers URL: {url!r}. Expected "
            "https://<tenant>.wd<N>.myworkdayjobs.com/<SiteName>"
        )
    return m["host"], m["tenant"], m["site"]


WORKDAY_GAP_SECONDS = 3.0   # all *.myworkdayjobs.com sites share servers, so pace them together


def fetch_workday(company: str, url: str, search: list[str] | None = None,
                  max_pages: int = 5) -> list[Job]:
    """Workday has no public API, but its careers pages load jobs from a JSON
    endpoint. We call that endpoint directly, slowly. If Workday still answers
    "too many requests", the company is skipped this run and retried next run.
    `search` terms use Workday's own search, which keeps big employers cheap."""
    host, tenant, site = parse_workday_url(url)
    endpoint = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    wd_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    seen: dict[str, Job] = {}
    for term in (search or [""]):
        offset, limit = 0, 20  # Workday caps page size at 20
        for _ in range(max_pages):
            data = request("POST", endpoint, headers=wd_headers, attempts=4,
                           json={"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": term},
                           pace_key="workday", gap=WORKDAY_GAP_SECONDS).json()
            page = parse_workday(company, host, site, data)
            for job in page:
                seen[job.job_id] = job
            offset += limit
            if not page or offset >= int(data.get("total") or 0):
                break
    return list(seen.values())


def parse_workday(company: str, host: str, site: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobPostings", []):
        path = j.get("externalPath") or ""
        bullets = j.get("bulletFields") or []
        job_id = bullets[0] if bullets else stable_id(path or j.get("title", ""))
        jobs.append(Job(
            company=company,
            job_id=str(job_id),
            title=(j.get("title") or "").strip(),
            location=j.get("locationsText") or "",
            url=f"https://{host}/{site}{path}" if path else f"https://{host}/{site}",
            posted=j.get("postedOn") or "",   # e.g. "Posted Today", "Posted 3 Days Ago"
        ))
    return jobs


# --------------------------------------------------------------------------
# Amazon  — amazon.jobs has its own JSON search
# --------------------------------------------------------------------------
def fetch_amazon(company: str, country: str = "IND", max_pages: int = 5) -> list[Job]:
    jobs: list[Job] = []
    offset, limit = 0, 100
    for _ in range(max_pages):
        data = _get("https://www.amazon.jobs/en/search.json", params={
            "normalized_country_code[]": country, "result_limit": limit,
            "offset": offset, "sort": "recent"}).json()
        page = parse_amazon(company, data)
        jobs.extend(page)
        offset += limit
        if not page or offset >= int(data.get("hits") or 0):
            break
    return jobs


def parse_amazon(company: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        jid = str(j.get("id_icims") or j.get("id") or "")
        if not jid:
            continue
        path = j.get("job_path") or ""
        jobs.append(Job(
            company=company,
            job_id=jid,
            title=(j.get("title") or "").strip(),
            location=j.get("normalized_location") or j.get("location") or "",
            url=f"https://www.amazon.jobs{path}" if path else "https://www.amazon.jobs",
            posted=j.get("posted_date") or "",
            department=j.get("job_category") or "",
            extra={"desc": _plain_text(j.get("basic_qualifications") or "")},
        ))
    return jobs


# --------------------------------------------------------------------------
# Oracle Recruiting Cloud  — careers URL looks like
#   https://<host>.oraclecloud.com/hcmUI/CandidateExperience/en/sites/<SiteNumber>
# --------------------------------------------------------------------------
_ORACLE_RE = re.compile(
    r"https://(?P<host>[\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/(?P<lang>[\w-]+)/sites/(?P<site>[\w-]+)"
)


def parse_oracle_url(url: str) -> tuple[str, str, str]:
    m = _ORACLE_RE.search(url)
    if not m:
        raise ValueError(f"Not an Oracle careers URL: {url!r}")
    return m["host"], m["lang"], m["site"]


def fetch_oracle(company: str, url: str, max_pages: int = 5) -> list[Job]:
    host, lang, site = parse_oracle_url(url)
    jobs: list[Job] = []
    offset, limit = 0, 100
    for _ in range(max_pages):
        finder = f"findReqs;siteNumber={site},limit={limit},offset={offset},sortBy=POSTING_DATES_DESC"
        data = _get(
            f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
            params={"onlyData": "true", "expand": "requisitionList.secondaryLocations",
                    "finder": finder},
        ).json()
        page, total = parse_oracle(company, host, lang, site, data)
        jobs.extend(page)
        offset += limit
        if not page or offset >= total:
            break
    return jobs


def parse_oracle(company: str, host: str, lang: str, site: str, data: dict) -> tuple[list[Job], int]:
    items = data.get("items") or []
    if not items:
        return [], 0
    search = items[0]
    jobs = []
    for r in search.get("requisitionList") or []:
        jid = str(r.get("Id") or r.get("RequisitionNumber") or "")
        if not jid:
            continue
        jobs.append(Job(
            company=company,
            job_id=jid,
            title=(r.get("Title") or "").strip(),
            location=r.get("PrimaryLocation") or "",
            url=f"https://{host}/hcmUI/CandidateExperience/{lang}/sites/{site}/job/{jid}",
            posted=(r.get("PostedDate") or "")[:10],
            department=r.get("JobFamily") or r.get("Organization") or "",
            extra={"desc": _plain_text(r.get("ShortDescriptionStr") or "")},
        ))
    return jobs, int(search.get("TotalJobsCount") or len(jobs))


# --------------------------------------------------------------------------
# Generic careers page  — any other site. Reads the page and either
#   (a) asks Gemini to pull out the job list (if GEMINI_API_KEY is set), or
#   (b) falls back to links whose text matches your keywords.
# --------------------------------------------------------------------------
class Renderer:
    """One shared headless browser for JavaScript-heavy careers pages.
    Opened on first use and reused, because starting Chromium per page is slow."""

    def __init__(self):
        self._pw = self._browser = None
        self.available = True

    def html(self, url: str) -> tuple[str, str]:
        """Returns (final_url, html) after the page's scripts have run."""
        if self._browser is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError:
                self.available = False
                raise RuntimeError("Playwright not installed; can't render JavaScript pages")
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch()
        page = self._browser.new_page(user_agent=HEADERS["User-Agent"])
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            if resp is not None and resp.status >= 400:
                raise FetchError(url, resp.status)
            try:
                page.wait_for_load_state("networkidle", timeout=12_000)
            except Exception:
                pass  # some sites never go idle; what has loaded is enough
            return page.url, page.content()
        finally:
            page.close()

    def close(self):
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._pw = self._browser = None


_RENDERER = Renderer()


def get_renderer() -> Renderer:
    return _RENDERER


def fetch_page_html(url: str, render: bool = False) -> str:
    if not render:
        return _get(url).text
    return _RENDERER.html(url)[1]


def page_text_and_links(html: str, base_url: str) -> tuple[str, list[tuple[str, str]]]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "header", "footer"]):
        tag.decompose()
    links = []
    for a in soup.find_all("a", href=True):
        text = " ".join(a.get_text(" ").split())
        href = urljoin(base_url, a["href"])
        if text and urlparse(href).scheme in ("http", "https"):
            links.append((text, href))
    text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
    return text, links


def fetch_generic(company: str, url: str, render: bool = False,
                  keywords: list[str] | None = None, ai=None) -> list[Job]:
    try:
        html = fetch_page_html(url, render=render)
    except FetchError:
        if render:
            raise
        html = fetch_page_html(url, render=True)   # some sites refuse plain requests
    text, links = page_text_and_links(html, url)
    if ai is not None and ai.available:
        try:
            items = ai.extract_jobs(company, url, text, links)
        except Exception as exc:   # quota hit or bad reply: use the keyword fallback instead
            log.warning("%s: AI page reading failed (%s); using link matching", company, exc)
            items = None
        if items is not None:
            return [
                Job(
                    company=company,
                    job_id=(stable_id(it["url"]) if it.get("url") and it["url"].rstrip("/") != url.rstrip("/")
                            else stable_id(it.get("title", ""), it.get("location", ""))),
                    title=it.get("title", "").strip(),
                    location=it.get("location", "") or "",
                    url=it.get("url") or url,
                )
                for it in items if it.get("title")
            ]
    return parse_generic_links(company, url, links, keywords or [])


def parse_generic_links(company: str, page_url: str, links: list[tuple[str, str]],
                        keywords: list[str]) -> list[Job]:
    """No-AI fallback: treat links whose text contains a keyword as job posts."""
    kws = [k.lower() for k in keywords]
    jobs, seen = [], set()
    for text, href in links:
        if len(text) > 150 or not any(k in text.lower() for k in kws):
            continue
        if href in seen:
            continue
        seen.add(href)
        jobs.append(Job(company=company, job_id=stable_id(href), title=text, url=href))
    return jobs


# --------------------------------------------------------------------------
def fetch_company(cfg: dict, include_keywords: list[str], ai=None) -> list[Job]:
    """Dispatch on the `type` field of one company entry in config.yaml."""
    name = cfg["name"]
    kind = cfg["type"].lower()
    if kind == "greenhouse":
        return fetch_greenhouse(name, cfg["board"])
    if kind == "lever":
        return fetch_lever(name, cfg["board"], cfg.get("region", "global"))
    if kind == "ashby":
        return fetch_ashby(name, cfg["board"])
    if kind == "smartrecruiters":
        return fetch_smartrecruiters(name, cfg["board"])
    if kind == "amazon":
        return fetch_amazon(name, cfg.get("country", "IND"), cfg.get("max_pages", 5))
    if kind == "oracle":
        return fetch_oracle(name, cfg["url"], cfg.get("max_pages", 5))
    if kind == "workday":
        return fetch_workday(name, cfg["url"], cfg.get("search"), cfg.get("max_pages", 5))
    if kind in ("page", "generic"):
        return fetch_generic(name, cfg["url"], cfg.get("render", False),
                             cfg.get("keywords") or include_keywords, ai)
    raise ValueError(f"{name}: unknown type {kind!r}")
