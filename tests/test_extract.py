from datetime import date
from pathlib import Path

from scrapy.http import HtmlResponse, Request

from remoteyeah.extract import extract_job
from remoteyeah.filters import Job, check_location
from remoteyeah.spiders.remoteyeah_spider import RemoteYeahSpider

FIXTURES = Path(__file__).parent / "fixtures"


def response(name: str, url: str) -> HtmlResponse:
    return HtmlResponse(url=url, body=(FIXTURES / name).read_bytes(), encoding="utf-8")


def test_extract_worldwide_job_uses_json_ld():
    data = extract_job(response("job_worldwide.html", "https://remoteyeah.com/jobs/remote-devops-engineer-kira-technologies-sdn-bhd"))
    assert data["job_id"] == "remote-devops-engineer-kira-technologies-sdn-bhd"
    assert data["title"] == "Remote DevOps Engineer"
    assert data["company"] == "Kira Technologies Sdn Bhd"
    assert data["date_posted_iso"] == "2026-08-15T00:36:41+00:00"
    assert data["posted_relative"] == "7 hours ago"
    assert data["locations"] == ["Worldwide"]
    assert data["location_type"] == "TELECOMMUTE"
    assert data["employment_types"] == ["FULL_TIME"]
    assert "Kiratech is seeking a skilled DevOps Engineer" in data["description"]
    assert "\n" in data["description"]  # list items stay separate sentences
    assert "Docker" in data["skills"]
    assert all("\n" not in tag for tag in data["tags"])


def test_extract_latam_duplicate_is_excluded_by_location():
    data = extract_job(response("job_latam.html", "https://remoteyeah.com/jobs/remote-devops-engineer-remote-latin-america-bluelight-consulting-62"))
    assert data["company"] == "Bluelight Consulting"
    assert data["locations"] == ["Latin America", "Mexico"]
    assert data["date_posted_iso"].startswith("2026-07-06")
    job = Job(job_id=data["job_id"], title=data["title"], company=data["company"], locations=data["locations"],
              location_type=data["location_type"], description=data["description"], posted_date=date(2026, 7, 6))
    assert check_location(job).startswith("Location restricted to: Latin America")


LISTING = """
<html><body>
  <section><h2>What's new?</h2><ul>
    <li><a href="https://remoteyeah.com/jobs/remote-full-stack-rails-engineer-hudu">Rails</a></li>
  </ul></section>
  <article class="job-card"><a href="https://remoteyeah.com/jobs/remote-devops-engineer-a">A</a>
     <a href="https://remoteyeah.com/jobs/remote-devops-engineer-a">A again</a></article>
  <article class="job-card"><a href="https://remoteyeah.com/jobs/remote-devops-engineer-b">B</a></article>
  <article class="job-card"><a href="https://remoteyeah.com/jobs/remote-devops-engineer-c">C</a></article>
  <a href="https://remoteyeah.com/remote-devops-engineer-jobs/page/2#jobs">Next</a>
</body></html>
"""


def make_spider(mode: str, existing: set, monkeypatch) -> RemoteYeahSpider:
    monkeypatch.setenv("EXECUTION_MODE", mode)
    monkeypatch.setattr("remoteyeah.spiders.remoteyeah_spider.SyncManager.get_existing_job_ids", lambda self: existing)
    return RemoteYeahSpider()


def listing_response() -> HtmlResponse:
    url = "https://remoteyeah.com/remote-devops-engineer-jobs"
    return HtmlResponse(url=url, body=LISTING.encode(), encoding="utf-8", request=Request(url, meta={"role": "devops engineer"}))


def test_listing_follows_only_job_cards_and_ignores_sidebar(monkeypatch):
    spider = make_spider("BACKFILL", set(), monkeypatch)
    urls = [r.url for r in spider.parse(listing_response())]
    assert "https://remoteyeah.com/jobs/remote-full-stack-rails-engineer-hudu" not in urls
    assert urls.count("https://remoteyeah.com/jobs/remote-devops-engineer-a") == 1
    assert urls[-1] == "https://remoteyeah.com/remote-devops-engineer-jobs/page/2#jobs"


def test_listing_stops_paginating_at_saved_job(monkeypatch):
    spider = make_spider("HOURLY", {"remote-devops-engineer-b"}, monkeypatch)
    urls = [r.url for r in spider.parse(listing_response())]
    assert urls == ["https://remoteyeah.com/jobs/remote-devops-engineer-a", "https://remoteyeah.com/jobs/remote-devops-engineer-c"]


def test_redirected_role_is_reported(monkeypatch, caplog):
    spider = make_spider("BACKFILL", set(), monkeypatch)
    url = "https://remoteyeah.com/remote-magento-jobs"
    resp = HtmlResponse(url=url, status=302, headers={"Location": "https://remoteyeah.com"}, body=b"",
                        request=Request(url, meta={"role": "magento"}))
    with caplog.at_level("ERROR"):
        assert list(spider.parse(resp)) == []
    assert "Role 'magento' has no RemoteYeah category page" in caplog.text
