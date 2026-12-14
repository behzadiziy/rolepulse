"""Tests for the unified RemoteYeah source adapter and SQLite incremental crawl."""

import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rolepulse.config import Settings  # noqa: E402
from rolepulse.domain import filters  # noqa: E402
from rolepulse.domain.scoring import enrich  # noqa: E402
from rolepulse.models import make_job  # noqa: E402
from rolepulse.sources import BOARDS, build_sources, enabled  # noqa: E402
from rolepulse.sources.remoteyeah import (  # noqa: E402
    RemoteYeah,
    extract_job_data,
    job_id_from_url,
    parse_listing_html,
)
from rolepulse.storage.repository import JobRepository  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "", headers: dict | None = None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


class FakeHttp:
    def __init__(self, pages: dict[str, FakeResponse]):
        self.pages = pages
        self.calls: list[tuple[str, bool]] = []

    def get(self, url: str, allow_redirects: bool = True, **_kwargs) -> FakeResponse:
        self.calls.append((url, allow_redirects))
        return self.pages.get(url, FakeResponse(status_code=404))


def fixture_html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ── extraction ───────────────────────────────────────────────────────────────


def test_extract_worldwide_job_uses_json_ld():
    url = "https://remoteyeah.com/jobs/remote-devops-engineer-kira-technologies-sdn-bhd"
    data = extract_job_data(fixture_html("job_worldwide.html"), url)

    assert data["job_id"] == "remote-devops-engineer-kira-technologies-sdn-bhd"
    assert data["title"] == "Remote DevOps Engineer"
    assert data["company"] == "Kira Technologies Sdn Bhd"
    assert data["date_posted_iso"] == "2026-08-15T00:36:41+00:00"
    assert data["posted_relative"] == "7 hours ago"
    assert data["locations"] == ["Worldwide"]
    assert data["location_type"] == "TELECOMMUTE"
    assert data["employment_types"] == ["FULL_TIME"]
    assert "Kiratech is seeking a skilled DevOps Engineer" in data["description"]
    assert "\n" in data["description"]
    assert "Docker" in data["skills"]
    assert all("\n" not in tag for tag in data["tags"])


def test_extract_latam_duplicate_is_excluded_by_location():
    url = "https://remoteyeah.com/jobs/remote-devops-engineer-remote-latin-america-bluelight-consulting-62"
    data = extract_job_data(fixture_html("job_latam.html"), url)

    assert data["company"] == "Bluelight Consulting"
    assert data["locations"] == ["Latin America", "Mexico"]
    assert data["date_posted_iso"].startswith("2026-07-06")

    job = make_job(
        "RemoteYeah",
        data["title"],
        data["company"],
        data["job_url"],
        location=", ".join(data["locations"]),
        description=data["description"],
        posted=data["date_posted_iso"] or data["posted_relative"],
        tags=data["tags"],
        raw_locations=data["locations"],
        location_type=data["location_type"],
        employment_types=data["employment_types"],
    )
    reason = filters.check_location(job)
    assert reason is not None and reason.startswith("Location restricted to: Latin America")


# ── listing parser & incremental crawl ───────────────────────────────────────

LISTING_PAGE_1 = """
<html><body>
  <section><h2>What's new?</h2><ul>
    <li><a href="https://remoteyeah.com/jobs/remote-full-stack-rails-engineer-hudu">Rails</a></li>
  </ul></section>
  <article class="job-card">
    <a href="https://remoteyeah.com/jobs/remote-devops-engineer-a">A</a>
    <a href="https://remoteyeah.com/jobs/remote-devops-engineer-a">A again</a>
  </article>
  <article class="job-card"><a href="https://remoteyeah.com/jobs/remote-devops-engineer-b">B</a></article>
  <article class="job-card"><a href="https://remoteyeah.com/jobs/remote-devops-engineer-c">C</a></article>
  <a href="https://remoteyeah.com/remote-devops-engineer-jobs/page/2#jobs">Next</a>
</body></html>
"""

LISTING_PAGE_2 = """
<html><body>
  <article class="job-card"><a href="https://remoteyeah.com/jobs/remote-devops-engineer-d">D</a></article>
</body></html>
"""


def test_listing_follows_only_job_cards_and_ignores_sidebar():
    page_url = "https://remoteyeah.com/remote-devops-engineer-jobs"
    job_urls, next_url = parse_listing_html(LISTING_PAGE_1, page_url)

    assert "https://remoteyeah.com/jobs/remote-full-stack-rails-engineer-hudu" not in job_urls
    assert job_urls.count("https://remoteyeah.com/jobs/remote-devops-engineer-a") == 1
    assert job_urls == [
        "https://remoteyeah.com/jobs/remote-devops-engineer-a",
        "https://remoteyeah.com/jobs/remote-devops-engineer-b",
        "https://remoteyeah.com/jobs/remote-devops-engineer-c",
    ]
    assert next_url == "https://remoteyeah.com/remote-devops-engineer-jobs/page/2#jobs"


def test_fetch_builds_jobs_and_stops_paginating_at_known_url():
    worldwide_html = fixture_html("job_worldwide.html")
    client = FakeHttp({
        "https://remoteyeah.com/remote-devops-engineer-jobs": FakeResponse(200, LISTING_PAGE_1),
        "https://remoteyeah.com/remote-devops-engineer-jobs/page/2#jobs": FakeResponse(200, LISTING_PAGE_2),
        "https://remoteyeah.com/jobs/remote-devops-engineer-a": FakeResponse(200, worldwide_html),
        "https://remoteyeah.com/jobs/remote-devops-engineer-c": FakeResponse(200, worldwide_html),
        "https://remoteyeah.com/jobs/remote-devops-engineer-d": FakeResponse(200, worldwide_html),
    })

    source = RemoteYeah(
        client,
        roles=["DevOps Engineer"],
        max_pages=5,
        delay=0,
        known_urls={"https://remoteyeah.com/jobs/remote-devops-engineer-b"},
        use_impersonate=False,
    )
    jobs = source.fetch()

    fetched_urls = [j.url for j in jobs]
    assert fetched_urls == [
        "https://remoteyeah.com/jobs/remote-devops-engineer-a",
        "https://remoteyeah.com/jobs/remote-devops-engineer-c",
    ]
    assert all(j.source == "RemoteYeah" for j in jobs)
    assert jobs[0].raw_locations == ["Worldwide"]
    assert jobs[0].location_type == "TELECOMMUTE"
    assert jobs[0].employment_types == ["FULL_TIME"]
    assert jobs[0].posted_at is not None
    assert "Docker" in jobs[0].tags
    assert "Kiratech" in jobs[0].description
    # Page 2 must never be requested once a known job was reached on page 1.
    assert "https://remoteyeah.com/remote-devops-engineer-jobs/page/2#jobs" not in [u for u, _ in client.calls]


def test_redirected_role_is_logged_and_other_roles_continue(caplog):
    worldwide_html = fixture_html("job_worldwide.html")
    client = FakeHttp({
        "https://remoteyeah.com/remote-nonexistent-jobs": FakeResponse(
            302, "", headers={"Location": "https://remoteyeah.com"}
        ),
        "https://remoteyeah.com/remote-devops-engineer-jobs": FakeResponse(200, LISTING_PAGE_2),
        "https://remoteyeah.com/jobs/remote-devops-engineer-d": FakeResponse(200, worldwide_html),
    })
    source = RemoteYeah(
        client,
        roles=["NonExistent", "DevOps Engineer"],
        max_pages=2,
        delay=0,
        use_impersonate=False,
    )

    with caplog.at_level(logging.ERROR):
        jobs = source.fetch()

    assert "Role 'NonExistent' has no RemoteYeah category page" in caplog.text
    assert [j.url for j in jobs] == ["https://remoteyeah.com/jobs/remote-devops-engineer-d"]


# ── registry & repository wiring ─────────────────────────────────────────────


def test_remoteyeah_registered_in_boards_and_toggleable():
    assert BOARDS["remoteyeah"] is RemoteYeah
    settings = Settings()
    assert RemoteYeah.unavailable(settings) == ""
    assert enabled("remoteyeah", settings)

    settings.disabled_sources = {"remoteyeah"}
    assert not enabled("remoteyeah", settings)

    settings.enabled_sources = {"remoteyeah"}
    settings.greenhouse_companies = []
    settings.lever_companies = []
    assert enabled("remoteyeah", settings)

    built = build_sources(
        settings,
        FakeHttp({}),
        known_urls={"https://remoteyeah.com/jobs/remote-devops-engineer-b"},
    )
    assert len(built) == 1
    assert isinstance(built[0], RemoteYeah)
    assert job_id_from_url("https://remoteyeah.com/jobs/remote-devops-engineer-b") in built[0].known_ids


def test_repository_known_urls_filters_by_source():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "jobs.db"
        ry_job = enrich(
            make_job(
                "RemoteYeah",
                "Remote DevOps Engineer",
                "Acme",
                "https://remoteyeah.com/jobs/remote-devops-engineer-acme",
                description="devops kubernetes",
            )
        )
        other_job = enrich(
            make_job(
                "RemoteOK",
                "Senior PHP Developer",
                "Globex",
                "https://remoteok.com/jobs/123",
                description="php laravel",
            )
        )
        with JobRepository(db_path) as repo:
            repo.record([ry_job, other_job])
            assert repo.known_urls("RemoteYeah") == {
                "https://remoteyeah.com/jobs/remote-devops-engineer-acme"
            }
            assert repo.known_urls() == {
                "https://remoteyeah.com/jobs/remote-devops-engineer-acme",
                "https://remoteok.com/jobs/123",
            }
