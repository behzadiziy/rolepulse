"""Adzuna — aggregator with the best US coverage of anything free here.

Free tier is generous but rate-limited, so this spends its requests on one
query per track rather than crawling everything and filtering afterwards.
"""

from ..models import Job, make_job
from .base import PartialFetchMixin
from .keyed import KeyedSource

API = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"
QUERIES = ("magento developer", "php developer", "devops engineer", "ai engineer")
RESULTS_PER_QUERY = 50


class Adzuna(KeyedSource, PartialFetchMixin):
    name = "Adzuna"
    env_vars = ("ADZUNA_APP_ID", "ADZUNA_APP_KEY")

    def fetch(self) -> list[Job]:
        country = self.credentials.get("ADZUNA_COUNTRY") or "us"
        jobs: list[Job] = []
        errors: list[Exception] = []
        for query in QUERIES:
            params = {
                "app_id": self.credentials["ADZUNA_APP_ID"],
                "app_key": self.credentials["ADZUNA_APP_KEY"],
                "results_per_page": RESULTS_PER_QUERY,
                "what": query,
                "content-type": "application/json",
            }
            try:
                payload = self.client.get_json(API.format(country=country), params=params)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            jobs += [
                make_job(
                    self.name,
                    entry.get("title"),
                    (entry.get("company") or {}).get("display_name"),
                    entry.get("redirect_url"),
                    (entry.get("location") or {}).get("display_name"),
                    entry.get("description"),
                    entry.get("created"),
                    (entry.get("category") or {}).get("label"),
                )
                for entry in payload.get("results", [])
            ]
        return self.resolve(jobs, errors)

    @classmethod
    def build(cls, client, settings) -> "Adzuna":
        source = super().build(client, settings)
        # Optional, so it is not in env_vars — an unset country is a default,
        # not a missing credential.
        source.credentials["ADZUNA_COUNTRY"] = settings.api_keys.get("ADZUNA_COUNTRY", "")
        return source
