"""Arbeitnow — paged job board API, heavy on the DACH market."""

from ..models import Job, make_job
from .base import PartialFetchMixin, Source

API = "https://www.arbeitnow.com/api/job-board-api?page={page}"
PAGES = (1, 2, 3)


class Arbeitnow(Source, PartialFetchMixin):
    name = "Arbeitnow"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for page in PAGES:
            try:
                payload = self.client.get_json(API.format(page=page))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                break  # later pages are pointless once one fails
            jobs += [
                make_job(
                    self.name,
                    entry.get("title"),
                    entry.get("company_name"),
                    entry.get("url"),
                    entry.get("location"),
                    entry.get("description"),
                    entry.get("created_at"),
                    entry.get("tags"),
                )
                for entry in payload.get("data", [])
            ]
        return self.resolve(jobs, errors)
