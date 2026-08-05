"""Findwork.dev — curated developer board, free key, token auth."""

from ..models import Job, make_job
from .base import PartialFetchMixin
from .keyed import KeyedSource

API = "https://findwork.dev/api/jobs/"
SEARCHES = ("php", "magento", "devops", "python")


class Findwork(KeyedSource, PartialFetchMixin):
    name = "Findwork"
    env_vars = ("FINDWORK_API_KEY",)

    def fetch(self) -> list[Job]:
        headers = {"Authorization": f"Token {self.credentials['FINDWORK_API_KEY']}"}
        jobs: list[Job] = []
        errors: list[Exception] = []
        for search in SEARCHES:
            params = {"search": search, "sort_by": "date"}
            try:
                payload = self.client.get_json(API, params=params, headers=headers)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            jobs += [
                make_job(
                    self.name,
                    entry.get("role"),
                    entry.get("company_name"),
                    entry.get("url"),
                    entry.get("location") or ("Remote" if entry.get("remote") else ""),
                    entry.get("text"),
                    entry.get("date_posted"),
                    entry.get("keywords"),
                )
                for entry in payload.get("results", [])
            ]
        return self.resolve(jobs, errors)
