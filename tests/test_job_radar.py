"""Offline tests: parsers use sample responses shaped like the real APIs."""
import json

import pytest

from job_radar import sources
from job_radar.__main__ import run
from job_radar.filters import matches
from job_radar.models import Job
from job_radar.notify import Notifier, chunk_messages, format_job
from job_radar.state import State

FILTERS = {
    "include_keywords": ["consultant", "strategy", "product manager", "supply chain", "marketing"],
    "exclude_keywords": ["director", "intern", "vp"],
    "locations": ["india", "mumbai", "remote"],
}


# ---------------------------------------------------------------- parsers
def test_parse_greenhouse():
    data = {"jobs": [{"id": 4970739101, "title": "Strategy Associate ",
                      "location": {"name": "Bengaluru-VTP, India"},
                      "absolute_url": "https://job-boards.eu.greenhouse.io/groww/jobs/4970739101",
                      "updated_at": "2026-09-14T03:52:53-04:00"}], "meta": {"total": 1}}
    [j] = sources.parse_greenhouse("Groww", data)
    assert (j.job_id, j.title, j.location, j.posted) == (
        "4970739101", "Strategy Associate", "Bengaluru-VTP, India", "2026-09-14")


def test_parse_lever():
    data = [{"id": "af4c", "text": "Product Manager - Payments",
             "categories": {"location": "mumbai", "team": "Product", "allLocations": ["mumbai"]},
             "createdAt": 1764000000000, "hostedUrl": "https://jobs.lever.co/cred/af4c"}]
    [j] = sources.parse_lever("CRED", data)
    assert j.location == "mumbai" and j.department == "Product" and j.posted.startswith("2025")


def test_parse_ashby_skips_unlisted():
    data = {"jobs": [
        {"id": "1", "title": "Strategy Lead", "location": "Remote", "isListed": True,
         "jobUrl": "https://jobs.ashbyhq.com/x/1", "publishedAt": "2026-11-25T20:53:40.125+00:00"},
        {"id": "2", "title": "Hidden", "location": "Remote", "isListed": False, "jobUrl": "u"},
    ]}
    jobs = sources.parse_ashby("X", data)
    assert [j.job_id for j in jobs] == ["1"] and jobs[0].posted == "2026-11-25"


def test_parse_smartrecruiters():
    data = {"totalFound": 1, "content": [{"id": "744", "name": "Supply Chain Analyst",
            "releasedDate": "2026-11-01T10:00:00.000Z",
            "location": {"city": "Mumbai", "country": "in", "remote": False}}]}
    [j] = sources.parse_smartrecruiters("Co", "CoId", data)
    assert j.url == "https://jobs.smartrecruiters.com/CoId/744" and j.location == "Mumbai, in"


def test_workday_url_and_parse():
    host, tenant, site = sources.parse_workday_url(
        "https://acme.wd3.myworkdayjobs.com/en-US/Global_Careers")
    assert (host, tenant, site) == ("acme.wd3.myworkdayjobs.com", "acme", "Global_Careers")
    data = {"total": 1, "jobPostings": [{"title": "Consultant - Strategy",
            "externalPath": "/job/Mumbai/Consultant_R123", "locationsText": "2 Locations",
            "postedOn": "Posted Today", "bulletFields": ["R123"]}]}
    [j] = sources.parse_workday("Acme", host, site, data)
    assert j.job_id == "R123"
    assert j.url == "https://acme.wd3.myworkdayjobs.com/Global_Careers/job/Mumbai/Consultant_R123"
    with pytest.raises(ValueError):
        sources.parse_workday_url("https://example.com/careers")


def test_generic_page_link_fallback():
    html = """<html><body><nav><a href="/about">About us</a></nav>
      <a href="/jobs/1">Marketing Manager, Mumbai</a>
      <a href="/jobs/2">Software Engineer</a>
      <a href="https://other.com/x">Strategy &amp; Ops Lead</a></body></html>"""
    _, links = sources.page_text_and_links(html, "https://co.com/careers")
    jobs = sources.parse_generic_links("Co", "https://co.com/careers", links, ["marketing", "strategy"])
    assert [j.url for j in jobs] == ["https://co.com/jobs/1", "https://other.com/x"]


# ---------------------------------------------------------------- filters
@pytest.mark.parametrize("title,location,expected", [
    ("Strategy Consultant", "Mumbai, India", True),
    ("Director, Strategy", "Mumbai", False),                 # excluded word
    ("Software Engineer", "Mumbai", False),                  # no include word
    ("Product Manager", "London, UK", False),                # wrong location
    ("Product Manager", "", True),                           # unknown location kept
    ("Supply Chain Consultant", "3 Locations", True),        # Workday vague location kept
    ("MVP Marketing Associate", "Remote", True),             # 'vp' must not match 'MVP'
    ("Marketing Intern", "Mumbai", False),
])
def test_filters(title, location, expected):
    assert matches(Job("C", "1", title, location), FILTERS) is expected


def test_company_keyword_override():
    job = Job("C", "1", "Category Manager", "Mumbai")
    assert not matches(job, FILTERS)
    assert matches(job, FILTERS, {"keywords": ["category"]})


# ---------------------------------------------------------------- state
def test_state_roundtrip_and_forgetting(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{}\n")
    s = State(p)
    s.update_company("A", ["1", "2"], today="2026-01-01")
    s.update_company("A", ["2"], today="2026-03-15")     # job 1 gone > 60 days
    s.save(today="2026-03-15")
    s2 = State(p)
    assert not s2.is_seen("A", "1") and s2.is_seen("A", "2") and s2.last_run == "2026-03-15"


# ---------------------------------------------------------------- notify
def test_format_escapes_html():
    out = format_job(Job("A&B", "1", "Ops <Lead>", "Mumbai", "https://x.com/?a=1&b=2"))
    assert "A&amp;B" in out and "Ops &lt;Lead&gt;" in out and 'href="https://x.com/?a=1&amp;b=2"' in out


def test_chunking_respects_limit():
    blocks = [f"job {i} " + "x" * 300 for i in range(40)]
    msgs = chunk_messages("header", blocks, limit=1000)
    assert all(len(m) <= 1000 for m in msgs) and sum(m.count("job ") for m in msgs) == 40


# ---------------------------------------------------------------- end to end
class FakeAI:
    enabled = False
    available = False
    calls = 0


class CapturingNotifier(Notifier):
    def __init__(self):
        super().__init__(dry_run=True)
        self.sent = []

    def send(self, header, blocks):
        self.sent.append((header, blocks))


def test_run_seeds_then_alerts_only_new(tmp_path, monkeypatch):
    listings = [[Job("Acme", "1", "Strategy Consultant", "Mumbai", "u1")]]
    monkeypatch.setattr("job_radar.__main__.fetch_company", lambda c, k, ai: listings[0])
    cfg = {"filters": FILTERS, "ai": {}, "schedule": {},
           "companies": [{"name": "Acme", "type": "lever", "board": "acme"}]}
    p = tmp_path / "s.json"

    st, n = State(p), CapturingNotifier()
    assert run(cfg, st, n, FakeAI()) == 0
    st.save()
    assert len(n.sent) == 1 and "Now tracking" in n.sent[0][0]          # first run: summary only

    listings[0] = listings[0] + [Job("Acme", "2", "Marketing Manager", "Mumbai", "u2"),
                                 Job("Acme", "3", "Software Engineer", "Mumbai", "u3")]
    st, n = State(p), CapturingNotifier()
    run(cfg, st, n, FakeAI())
    st.save()
    assert len(n.sent) == 1 and "1 new job" in n.sent[0][0]
    assert "Marketing Manager" in n.sent[0][1][0]

    st, n = State(p), CapturingNotifier()                                # nothing new
    run(cfg, st, n, FakeAI())
    assert n.sent == []


def test_failure_warning_after_three_runs(tmp_path, monkeypatch):
    def boom(*a):
        raise ConnectionError("blocked")
    monkeypatch.setattr("job_radar.__main__.fetch_company", boom)
    cfg = {"filters": FILTERS, "ai": {}, "schedule": {},
           "companies": [{"name": "Acme", "type": "lever", "board": "a"}]}
    p = tmp_path / "s.json"
    warnings = []
    for _ in range(4):
        st, n = State(p), CapturingNotifier()
        assert run(cfg, st, n, FakeAI()) == 1
        st.save()
        warnings += [h for h, _ in n.sent if "attention" in h]
    assert len(warnings) == 1                                            # warned once, not every run
    assert json.loads(p.read_text())["failures"]["Acme"] == 4


def test_config_file_is_valid():
    from job_radar.__main__ import load_config
    cfg = load_config("config.yaml")
    assert cfg["companies"] and all("name" in c for c in cfg["companies"])
    assert matches(Job("X", "1", "Supply Chain Planning Manager", "Mumbai, India"), cfg["filters"])


# ---------------------------------------------------------------- platform detection
from job_radar.discover import detect, _jobs_link  # noqa: E402


@pytest.mark.parametrize("text,expected", [
    ('<a href="https://acme.wd3.myworkdayjobs.com/en-US/Acme_Careers/job/x">Jobs</a>',
     {"type": "workday", "url": "https://acme.wd3.myworkdayjobs.com/en-US/Acme_Careers"}),
    ("https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001",
     {"type": "oracle", "url": "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001"}),
    ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>',
     {"type": "greenhouse", "board": "acme"}),
    ('<a href="https://job-boards.eu.greenhouse.io/groww/jobs/49">x</a>',
     {"type": "greenhouse", "board": "groww"}),
    ('<a href="https://jobs.eu.lever.co/acme/123">x</a>', {"type": "lever", "board": "acme", "region": "eu"}),
    ('<a href="https://jobs.ashbyhq.com/notion">x</a>', {"type": "ashby", "board": "notion"}),
    ('<a href="https://jobs.smartrecruiters.com/Visa/744">x</a>', {"type": "smartrecruiters", "board": "Visa"}),
    ("<html>no platform here</html>", None),
])
def test_detect(text, expected):
    assert detect(text) == expected


def test_detect_prefers_most_mentioned():
    html = ('<a href="https://jobs.lever.co/acme/1">a</a><a href="https://jobs.lever.co/acme/2">b</a>'
            '<a href="https://jobs.ashbyhq.com/partner">c</a>')
    assert detect(html)["type"] == "lever"


def test_jobs_link_found_on_landing_page():
    html = '<a href="/life">Life at Acme</a><a href="/search?q=">Search Jobs</a>'
    assert _jobs_link(html, "https://acme.com/careers") == "https://acme.com/search?q="


def test_parse_oracle():
    data = {"items": [{"TotalJobsCount": 1, "requisitionList": [
        {"Id": "210500", "Title": "Associate - Strategy", "PrimaryLocation": "Mumbai, Maharashtra, India",
         "PostedDate": "2026-11-20"}]}]}
    jobs, total = sources.parse_oracle("JPMC", "jpmc.fa.oraclecloud.com", "en", "CX_1001", data)
    assert total == 1 and jobs[0].job_id == "210500"
    assert jobs[0].url.endswith("/sites/CX_1001/job/210500")


def test_resolution_is_cached_and_sector_shown(tmp_path, monkeypatch):
    calls = []

    def fake_resolve(comp):
        calls.append(comp["name"])
        return {"name": comp["name"], "type": "greenhouse", "board": "acme"}
    monkeypatch.setattr("job_radar.__main__.resolve", fake_resolve)
    monkeypatch.setattr("job_radar.__main__.fetch_company",
                        lambda c, k, ai: [Job("Acme", str(len(calls)) + "x", "Brand Manager", "Mumbai", "u")])
    cfg = {"filters": {**FILTERS, "include_keywords": ["brand"]}, "ai": {}, "schedule": {},
           "alert_existing_on_first_run": True,
           "companies": [{"name": "Acme", "sector": "FMCG", "url": "https://acme.com/careers"}]}
    p = tmp_path / "s.json"
    for _ in range(2):
        st, n = State(p), CapturingNotifier()
        run(cfg, st, n, FakeAI())
        st.save()
    assert calls == ["Acme"]                                  # detected once, then cached
    st, n = State(p), CapturingNotifier()
    cfg["companies"][0]["url"] = "https://acme.com/jobs"      # url changed -> re-detect
    run(cfg, st, n, FakeAI())
    assert calls == ["Acme", "Acme"]


def test_page_sites_checked_once_a_day(tmp_path, monkeypatch):
    fetched = []
    monkeypatch.setattr("job_radar.__main__.fetch_company",
                        lambda c, k, ai: fetched.append(c["name"]) or [Job("P", "1", "Marketing Lead", "", "u")])
    cfg = {"filters": FILTERS, "ai": {}, "schedule": {"page_sites_every_hours": 24},
           "companies": [{"name": "P", "type": "page", "url": "https://p.com/careers"}]}
    p = tmp_path / "s.json"
    for _ in range(3):
        st = State(p)
        run(cfg, st, CapturingNotifier(), FakeAI())
        st.save()
    assert fetched == ["P"]


def test_format_includes_sector():
    j = Job("IndiGo", "1", "Network Planning Manager", "Gurugram", "u", sector="Aviation & Aerospace")
    assert "[Aviation &amp; Aerospace]" in format_job(j)


def test_big_config_is_valid():
    from job_radar.__main__ import load_config
    cfg = load_config("config.yaml")
    assert len(cfg["companies"]) > 200
    for c in cfg["companies"]:
        assert c.get("url", "").startswith("https://") or c.get("board"), c
