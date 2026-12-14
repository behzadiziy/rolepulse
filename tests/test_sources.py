"""Tests for the added sources, their toggles, and ATS board discovery.

Every parser is fed a canned payload through a fake client, so the mapping
from each board's field names to ours is pinned without touching the network.
"""

import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rolepulse.config import Settings  # noqa: E402
from rolepulse.models import FREE_SCRAPER  # noqa: E402
from rolepulse.sources import BOARDS, PROVIDERS, enabled, skipped_sources  # noqa: E402
from rolepulse.sources.adzuna import Adzuna  # noqa: E402
from rolepulse.sources.ats_extra import Personio, Recruitee, SmartRecruiters  # noqa: E402
from rolepulse.sources.discovery import (  # noqa: E402
    MAX_VALIDATIONS_PER_RUN, discover, harvest_tokens, validate,
)
from rolepulse.sources.findwork import Findwork  # noqa: E402
from rolepulse.sources.landingjobs import LandingJobs  # noqa: E402
from rolepulse.sources.reddit import SUBREDDITS, Reddit  # noqa: E402
from rolepulse.sources.themuse import TheMuse  # noqa: E402
from rolepulse.sources.usajobs import USAJobs  # noqa: E402
from rolepulse.sources.workingnomads import WorkingNomads  # noqa: E402
from rolepulse.storage.repository import JobRepository  # noqa: E402


class FakeClient:
    """Serves canned responses in order and records what was asked for.

    `responses` is always a list of whole responses, one per request the
    source makes — several of these boards answer with a bare JSON array, so
    "a response" and "the list of responses" have to stay distinguishable.
    """

    def __init__(self, responses=None, xml=""):
        self.responses = list(responses or [])
        self.xml = xml
        self.calls = []

    def get_json(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0) if self.responses else {}

    def get_xml(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return ElementTree.fromstring(self.xml)


# ── the no-key boards ────────────────────────────────────────────────────────

def test_themuse_reads_the_nested_company_and_landing_page():
    payload = {"results": [{
        "name": "Senior PHP Engineer",
        "company": {"name": "Acme"},
        "refs": {"landing_page": "https://themuse.com/jobs/acme/php"},
        "locations": [{"name": "Remote"}, {"name": "Berlin"}],
        "contents": "<p>php laravel</p>",
        "publication_date": "2026-08-01T10:00:00Z",
        "categories": [{"name": "Software Engineering"}],
    }]}
    [job] = TheMuse(FakeClient([payload])).fetch()

    assert job.title == "Senior PHP Engineer"
    assert job.company == "Acme"
    assert job.url == "https://themuse.com/jobs/acme/php"
    assert job.location == "Remote, Berlin"
    assert job.description == "php laravel"          # markup stripped on ingest
    assert job.posted_at is not None


def test_themuse_asks_for_every_category_separately():
    """The API repeats the parameter; a comma-joined value silently matches
    nothing and would return the whole board."""
    TheMuse(client := FakeClient([{"results": []}])).fetch()
    _, kwargs = client.calls[0]
    categories = [value for key, value in kwargs["params"] if key == "category"]
    assert categories == ["Software Engineering", "Data Science", "IT"]


def test_workingnomads_accepts_the_bare_list_it_returns():
    payload = [{
        "title": "DevOps Engineer", "company_name": "Nomad Inc",
        "url": "https://workingnomads.com/j/1", "location": "Europe",
        "description": "kubernetes terraform", "pub_date": "2026-08-02T00:00:00Z",
        "tags": "devops,aws",
    }]
    [job] = WorkingNomads(FakeClient([payload])).fetch()
    assert job.company == "Nomad Inc"
    assert job.location == "Europe"


def test_landingjobs_recovers_the_company_from_the_offer_url():
    """The payload has no company field at all, and without one every
    'Backend Developer' on the board fingerprints to the same job."""
    payload = [{
        "title": "Backend Developer",
        "url": "https://landing.jobs/at/some-agency/backend-developer-2026",
        "locations": [{"city": "Lisbon", "country_code": "PT"}],
        "role_description": "build things", "main_requirements": "php",
        "nice_to_have": "laravel", "published_at": "2026-07-01T00:00:00Z",
        "tags": ["PHP"], "remote": True,
    }]
    [job] = LandingJobs(FakeClient([payload, []])).fetch()

    assert job.company == "Some Agency"
    assert job.location == "Remote Lisbon, PT"
    # All three prose fields reach the scorer, not just the first.
    assert "php" in job.description and "laravel" in job.description


def test_landingjobs_admits_when_the_url_carries_no_company():
    payload = [{"title": "Backend Developer", "url": "https://landing.jobs/offers/1"}]
    [job] = LandingJobs(FakeClient([payload, []])).fetch()
    assert job.company == "(see posting)"


REDDIT_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>[Hiring] Acme Corp - Senior PHP Developer</title>
    <link href="https://www.reddit.com/r/forhire/comments/a/"/>
    <updated>2026-08-04T10:00:00+00:00</updated>
    <content type="html">php laravel remote</content>
  </entry>
  <entry>
    <title>[For Hire] I will build your website</title>
    <link href="https://www.reddit.com/r/forhire/comments/b/"/>
    <updated>2026-08-04T11:00:00+00:00</updated>
    <content type="html">hire me</content>
  </entry>
</feed>
"""


def test_reddit_keeps_hiring_posts_and_drops_the_touts():
    # The same feed is served for each subreddit the source reads, so the
    # count scales with that; what matters is which entry survived.
    jobs = Reddit(FakeClient(xml=REDDIT_FEED)).fetch()

    assert {job.title for job in jobs} == {"Senior PHP Developer"}
    assert {job.company for job in jobs} == {"Acme Corp"}
    assert len(jobs) == len(SUBREDDITS)


def test_reddit_does_not_split_a_hyphenated_role_into_a_company():
    """'Junior Full-Stack Developer' is a role, not a company called
    'Junior Full'. The separator has to be spaced to count."""
    title, company = Reddit._split("[Hiring] Junior Full-Stack Developer, $20/hr")
    assert company == "(see posting)"
    assert title.startswith("Junior Full-Stack Developer")


def test_reddit_admits_ignorance_rather_than_inventing_a_company():
    title, company = Reddit._split("[HIRING] turn png into clean vector $15")
    assert company == "(see posting)"
    assert "png" in title


# ── the keyed boards ─────────────────────────────────────────────────────────

def test_keyed_sources_are_unavailable_without_their_keys():
    settings = Settings()
    settings.api_keys = {}
    for source in (Adzuna, USAJobs, Findwork):
        reason = source.unavailable(settings)
        assert reason, f"{source.name} should be unavailable"
        assert "not set" in reason


def test_a_missing_key_names_the_variable_to_set():
    settings = Settings()
    settings.api_keys = {"ADZUNA_APP_ID": "abc"}      # half configured
    assert Adzuna.unavailable(settings) == "ADZUNA_APP_KEY not set"


def test_keyed_source_builds_once_its_keys_are_present():
    settings = Settings()
    settings.api_keys = {"FINDWORK_API_KEY": "secret"}
    assert Findwork.unavailable(settings) == ""
    source = Findwork.build(None, settings)
    assert source.credentials["FINDWORK_API_KEY"] == "secret"


def test_unkeyed_boards_are_always_available():
    settings = Settings()
    for slug in ("themuse", "reddit", "workingnomads", "landingjobs", "hnfreelance"):
        assert BOARDS[slug].unavailable(settings) == ""


# ── per-source toggles ───────────────────────────────────────────────────────

def test_a_board_can_be_switched_off_individually():
    settings = Settings()
    settings.disabled_sources = {"reddit"}
    assert not enabled("reddit", settings)
    assert enabled("themuse", settings)


def test_an_allowlist_wins_over_everything_else():
    settings = Settings()
    settings.enabled_sources = {"themuse"}
    settings.disabled_sources = {"themuse"}          # contradictory on purpose
    assert enabled("themuse", settings)
    assert not enabled("remoteok", settings)


def test_skipped_sources_separates_disabled_from_unconfigured():
    settings = Settings()
    settings.api_keys = {}
    settings.disabled_sources = {"reddit"}
    reasons = dict(skipped_sources(settings))

    assert reasons["reddit"] == "disabled"
    # A key you never set is not an outage, and must not read like one.
    assert "not set" in reasons["adzuna"]
    assert "themuse" not in reasons


def test_every_board_slug_maps_to_a_real_source():
    for slug, board in BOARDS.items():
        assert slug == slug.lower() and " " not in slug
        assert hasattr(board, "fetch") and board.name


# ── the added ATS providers ──────────────────────────────────────────────────

def test_smartrecruiters_builds_the_public_posting_url():
    payload = {"content": [{
        "id": "744000", "name": "PHP Developer",
        "company": {"name": "Acme"},
        "location": {"city": "Austin", "country": "us", "remote": True},
        "releasedDate": "2026-08-01T00:00:00.000Z",
        "department": {"label": "Engineering"},
    }]}
    [job] = SmartRecruiters(FakeClient([payload]), "AcmeInc").fetch()

    assert job.url == "https://jobs.smartrecruiters.com/AcmeInc/744000"
    assert job.location == "Remote Austin, us"
    assert "Engineering" in job.description


def test_recruitee_joins_description_and_requirements():
    payload = {"offers": [{
        "title": "Laravel Developer", "company_name": "Acme",
        "careers_url": "https://acme.recruitee.com/o/laravel",
        "city": "Berlin", "country": "DE",
        "description": "run our shop", "requirements": "php 8 laravel symfony",
        "published_at": "2026-08-01",
    }]}
    [job] = Recruitee(FakeClient([payload]), "acme").fetch()
    # Requirements is where the keywords live; dropping it loses the match.
    assert "laravel" in job.description
    assert job.location == "Berlin, DE"


PERSONIO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<workzag-jobs>
  <position>
    <id>1834171</id>
    <subcompany>Acme SE</subcompany>
    <office>Munich</office>
    <recruitingCategory>Engineering</recruitingCategory>
    <name>Staff Software Engineer</name>
    <jobDescriptions>
      <jobDescription><name>Role</name><value>build the platform</value></jobDescription>
      <jobDescription><name>Stack</name><value>php laravel kubernetes</value></jobDescription>
    </jobDescriptions>
    <createdAt>2026-07-20</createdAt>
  </position>
</workzag-jobs>
"""


def test_personio_joins_every_description_section():
    [job] = Personio(FakeClient(xml=PERSONIO_XML), "acme").fetch()
    assert job.url == "https://acme.jobs.personio.de/job/1834171"
    assert job.company == "Acme SE"
    assert "build the platform" in job.description
    assert "kubernetes" in job.description       # a later section, not just the first


def test_the_added_providers_join_the_original_four():
    assert set(PROVIDERS) == {
        "greenhouse", "lever", "ashby", "workable",
        "smartrecruiters", "recruitee", "personio",
    }


# ── ATS discovery ────────────────────────────────────────────────────────────

class Posting:
    """Just enough of a Job for the harvester, which only reads two fields."""

    def __init__(self, url="", description=""):
        self.url = url
        self.description = description


def test_every_documented_pattern_is_harvested():
    jobs = [
        Posting(url="https://boards.greenhouse.io/acme/jobs/1"),
        Posting(url="https://job-boards.greenhouse.io/beta/jobs/2"),
        Posting(url="https://jobs.lever.co/gamma/abc"),
        Posting(url="https://jobs.ashbyhq.com/delta/xyz"),
        Posting(url="https://apply.workable.com/epsilon/"),
        Posting(url="https://zeta.recruitee.com/o/dev"),
        Posting(url="https://jobs.smartrecruiters.com/Eta/744"),
    ]
    assert harvest_tokens(jobs) == {
        ("greenhouse", "acme"), ("greenhouse", "beta"), ("lever", "gamma"),
        ("ashby", "delta"), ("workable", "epsilon"), ("recruitee", "zeta"),
        ("smartrecruiters", "Eta"),
    }


def test_tokens_are_harvested_out_of_description_text_too():
    """Descriptions quote the apply link far more often than the URL field
    points at one — that is where most of the yield comes from."""
    jobs = [Posting(description="Apply at https://boards.greenhouse.io/stripe/jobs/4 today")]
    assert harvest_tokens(jobs) == {("greenhouse", "stripe")}


def test_url_furniture_is_not_mistaken_for_a_company():
    jobs = [
        Posting(url="https://boards.greenhouse.io/embed/job_board?for=acme"),
        Posting(url="https://apply.workable.com/j/AB12CD34"),
        Posting(url="https://www.recruitee.com/pricing"),
    ]
    tokens = harvest_tokens(jobs)
    assert ("greenhouse", "acme") in tokens       # the real token behind embed
    assert ("workable", "j") not in tokens
    assert ("recruitee", "www") not in tokens


def test_smartrecruiters_tokens_keep_their_capitals():
    """Their company identifiers are case sensitive; lowercasing 404s."""
    assert harvest_tokens([Posting(url="https://jobs.smartrecruiters.com/BoschGroup/1")]) \
        == {("smartrecruiters", "BoschGroup")}


class StubBoard:
    """An ATS source that answers with whatever it was told to."""

    registry: dict = {}

    def __init__(self, client, token):
        self.token = token

    def fetch(self):
        outcome = self.registry[self.token]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_validation_confirms_only_boards_that_answer_with_jobs():
    StubBoard.registry = {
        "real": [object(), object()],
        "empty": [],                              # exists, but nothing to apply to
        "bogus": RuntimeError("404"),
    }
    providers = {"ashby": StubBoard}
    confirmed, rejected = validate(
        None, providers,
        [("ashby", "real"), ("ashby", "empty"), ("ashby", "bogus")],
    )

    assert confirmed == [("ashby", "real", 2)]
    assert len(rejected) == 2


def test_a_dead_candidate_never_escapes_validation():
    """A slug that 404s must not reach the poll list — it would show up as a
    failing source every morning from then on."""
    StubBoard.registry = {"nope": RuntimeError("boom")}
    confirmed, _ = validate(None, {"ashby": StubBoard}, [("ashby", "nope")])
    assert confirmed == []


def test_discovery_skips_boards_already_on_record():
    StubBoard.registry = {"fresh": [object()]}
    report = discover(
        None, {"ashby": StubBoard},
        [Posting(url="https://jobs.ashbyhq.com/known/1"),
         Posting(url="https://jobs.ashbyhq.com/fresh/2")],
        known={("ashby", "known")},
    )
    assert report["seen"] == 2
    assert report["candidates"] == 1
    assert report["confirmed"] == [("ashby", "fresh", 1)]


def test_discovery_caps_validations_and_says_how_many_it_deferred():
    """A silent cap reads as 'we checked everything' when we did not."""
    jobs = [Posting(url=f"https://jobs.ashbyhq.com/c{n}/1") for n in range(40)]
    StubBoard.registry = {f"c{n}": [] for n in range(40)}
    report = discover(None, {"ashby": StubBoard}, jobs, known=set())

    assert report["candidates"] == 40
    assert report["deferred"] == 40 - MAX_VALIDATIONS_PER_RUN


def test_discovery_never_raises_into_the_run():
    """It is a bonus feature; it does not get to fail the crawl."""
    class Exploding:
        def __init__(self, *a):
            raise RuntimeError("boom")

    report = discover(None, {"ashby": Exploding},
                      [Posting(url="https://jobs.ashbyhq.com/x/1")], known=set())
    assert report["confirmed"] == []


# ── the board register ───────────────────────────────────────────────────────

def repo_in(tmp) -> JobRepository:
    return JobRepository(Path(tmp) / "test.db")


def test_a_discovered_board_is_polled_from_then_on():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            assert repo.add_ats_boards([("ashby", "acme")]) == 1
            assert repo.active_ats_boards() == [("ashby", "acme")]
            # Recording it twice does not create a second board.
            assert repo.add_ats_boards([("ashby", "acme")]) == 0


def test_a_board_with_no_matches_after_thirty_days_stops_being_polled():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            repo.add_ats_boards([("ashby", "dud"), ("ashby", "good")])
            repo.record_ats_matches({("ashby", "good"): 3})
            # Age both boards past the cutoff.
            repo.conn.execute("UPDATE ats_boards SET first_seen = '2020-01-01'")
            repo.conn.commit()

            retired = repo.retire_stale_ats_boards(30)

            assert retired == [("ashby", "dud")]
            assert repo.active_ats_boards() == [("ashby", "good")]


def test_a_retired_board_is_not_rediscovered_the_next_morning():
    """The record outliving the polling is the entire point of keeping it."""
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            repo.add_ats_boards([("ashby", "dud")])
            repo.conn.execute("UPDATE ats_boards SET first_seen = '2020-01-01'")
            repo.conn.commit()
            repo.retire_stale_ats_boards(30)

            assert ("ashby", "dud") not in repo.active_ats_boards()
            assert ("ashby", "dud") in repo.known_ats_boards()

            report = discover(None, {"ashby": StubBoard},
                              [Posting(url="https://jobs.ashbyhq.com/dud/1")],
                              known=repo.known_ats_boards())
            assert report["candidates"] == 0


def test_a_young_board_with_no_matches_is_left_alone():
    with tempfile.TemporaryDirectory() as td:
        with repo_in(td) as repo:
            repo.add_ats_boards([("ashby", "newcomer")])
            assert repo.retire_stale_ats_boards(30) == []
            assert repo.active_ats_boards() == [("ashby", "newcomer")]


# ── provider attribution ─────────────────────────────────────────────────────

def test_everything_these_sources_produce_is_marked_a_free_scraper():
    payload = [{"title": "DevOps Engineer", "company_name": "N", "url": "https://x"}]
    [job] = WorkingNomads(FakeClient([payload])).fetch()
    assert job.provider == FREE_SCRAPER == "free-scraper"
