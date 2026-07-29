"""Jobicy — remote board, queried per industry."""

from ..models import Job, make_job
from .base import PartialFetchMixin, Source

API = "https://jobicy.com/api/v2/remote-jobs?count=100&industry={industry}"
INDUSTRIES = ("dev", "devops", "data-science")


class Jobicy(Source, PartialFetchMixin):
    name = "Jobicy"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for industry in INDUSTRIES:
            try:
                payload = self.client.get_json(API.format(industry=industry))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            jobs += [
                make_job(
                    self.name,
                    entry.get("jobTitle"),
                    entry.get("companyName"),
                    entry.get("url"),
                    entry.get("jobGeo"),
                    entry.get("jobExcerpt"),
                    entry.get("pubDate"),
                    entry.get("jobIndustry"),
                )
                for entry in payload.get("jobs", [])
            ]
        return self.resolve(jobs, errors)
