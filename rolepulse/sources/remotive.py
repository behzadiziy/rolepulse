"""Remotive — one request per category."""

from ..models import Job, make_job
from .base import PartialFetchMixin, Source

API = "https://remotive.com/api/remote-jobs?category={category}&limit=200"
CATEGORIES = ("software-dev", "devops", "data")


class Remotive(Source, PartialFetchMixin):
    name = "Remotive"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for category in CATEGORIES:
            try:
                payload = self.client.get_json(API.format(category=category))
            except Exception as exc:  # noqa: BLE001 - reported per sub-request
                errors.append(exc)
                continue
            jobs += [
                make_job(
                    self.name,
                    entry.get("title"),
                    entry.get("company_name"),
                    entry.get("url"),
                    entry.get("candidate_required_location"),
                    entry.get("description"),
                    entry.get("publication_date"),
                    entry.get("tags"),
                )
                for entry in payload.get("jobs", [])
            ]
        return self.resolve(jobs, errors)
