"""USAJobs — the US federal government's own board.

The API wants the registered email address as the User-Agent and the key in
its own header; sending the crawler's usual browser User-Agent gets a 403,
which is why the headers are set explicitly here.
"""

from ..models import Job, make_job
from .base import PartialFetchMixin
from .keyed import KeyedSource

API = "https://data.usajobs.gov/api/search"
KEYWORDS = ("software developer", "devops engineer", "php developer")
RESULTS_PER_QUERY = 100


class USAJobs(KeyedSource, PartialFetchMixin):
    name = "USAJobs"
    env_vars = ("USAJOBS_EMAIL", "USAJOBS_API_KEY")

    def fetch(self) -> list[Job]:
        headers = {
            "Host": "data.usajobs.gov",
            "User-Agent": self.credentials["USAJOBS_EMAIL"],
            "Authorization-Key": self.credentials["USAJOBS_API_KEY"],
        }
        jobs: list[Job] = []
        errors: list[Exception] = []
        for keyword in KEYWORDS:
            params = {"Keyword": keyword, "ResultsPerPage": RESULTS_PER_QUERY}
            try:
                payload = self.client.get_json(API, params=params, headers=headers)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            items = (payload.get("SearchResult") or {}).get("SearchResultItems", [])
            for item in items:
                entry = item.get("MatchedObjectDescriptor") or {}
                jobs.append(
                    make_job(
                        self.name,
                        entry.get("PositionTitle"),
                        entry.get("OrganizationName"),
                        entry.get("PositionURI"),
                        entry.get("PositionLocationDisplay"),
                        self._summary(entry),
                        entry.get("PublicationStartDate"),
                        [c.get("Name") for c in entry.get("JobCategory") or []],
                    )
                )
        return self.resolve(jobs, errors)

    @staticmethod
    def _summary(entry: dict) -> str:
        details = (entry.get("UserArea") or {}).get("Details") or {}
        return details.get("JobSummary") or entry.get("QualificationSummary") or ""
