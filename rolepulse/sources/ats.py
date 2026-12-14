"""Company ATS boards — highest signal, lowest competition.

The token is the slug in the careers URL:
    boards.greenhouse.io/TOKEN    jobs.lever.co/TOKEN
    jobs.ashbyhq.com/TOKEN        apply.workable.com/TOKEN

Verify one before adding it:  python3 -m rolepulse check-ats lever:acme
"""

from datetime import datetime, timezone

from ..models import Job, make_job
from .base import Source


class AtsSource(Source):
    """One company's board on one ATS provider."""

    provider = "ats"

    def __init__(self, client, token: str):
        super().__init__(client)
        self.token = token
        self.name = f"{self.provider}/{token}"


class Greenhouse(AtsSource):
    provider = "Greenhouse"

    def fetch(self) -> list[Job]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{self.token}/jobs?content=true"
        payload = self.client.get_json(url)
        return [
            make_job(
                self.name,
                entry.get("title"),
                self.token,
                entry.get("absolute_url"),
                (entry.get("location") or {}).get("name", ""),
                entry.get("content"),
                entry.get("updated_at"),
            )
            for entry in payload.get("jobs", [])
        ]


class Lever(AtsSource):
    provider = "Lever"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json(f"https://api.lever.co/v0/postings/{self.token}?mode=json")
        return [
            make_job(
                self.name,
                entry.get("text"),
                self.token,
                entry.get("hostedUrl"),
                (entry.get("categories") or {}).get("location", ""),
                entry.get("descriptionPlain") or entry.get("description"),
                self._created(entry.get("createdAt")),
            )
            for entry in payload
        ]

    @staticmethod
    def _created(value) -> str:
        if not value:
            return ""
        return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()


class Ashby(AtsSource):
    provider = "Ashby"

    def fetch(self) -> list[Job]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{self.token}"
        payload = self.client.get_json(url)
        return [
            make_job(
                self.name,
                entry.get("title"),
                self.token,
                entry.get("jobUrl"),
                entry.get("location", ""),
                entry.get("descriptionPlain", ""),
                entry.get("publishedAt"),
            )
            for entry in payload.get("jobs", [])
        ]


class Workable(AtsSource):
    provider = "Workable"

    def fetch(self) -> list[Job]:
        url = f"https://apply.workable.com/api/v1/widget/accounts/{self.token}?details=true"
        payload = self.client.get_json(url)
        jobs = []
        for entry in payload.get("jobs", []):
            location = entry.get("location")
            city = location.get("city", "") if isinstance(location, dict) else ""
            jobs.append(
                make_job(
                    self.name,
                    entry.get("title"),
                    self.token,
                    entry.get("url") or entry.get("shortlink", ""),
                    city,
                    entry.get("description", ""),
                    entry.get("published_on", ""),
                )
            )
        return jobs


PROVIDERS: dict[str, type[AtsSource]] = {
    "greenhouse": Greenhouse,
    "lever": Lever,
    "ashby": Ashby,
    "workable": Workable,
}
