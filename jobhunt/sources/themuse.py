"""The Muse — public jobs API, paged, filtered to engineering categories.

Pages are zero-based here, unlike most of the boards. The category filter is
repeated rather than comma-joined, which is why the query string is built
from a tuple instead of formatted inline.
"""

from ..models import Job, make_job
from .base import PartialFetchMixin, Source

API = "https://www.themuse.com/api/public/jobs"
CATEGORIES = ("Software Engineering", "Data Science", "IT")
PAGES = (0, 1, 2)


class TheMuse(Source, PartialFetchMixin):
    name = "TheMuse"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for page in PAGES:
            params = [("page", page)] + [("category", c) for c in CATEGORIES]
            try:
                payload = self.client.get_json(API, params=params)
            except Exception as exc:  # noqa: BLE001 - reported per sub-request
                errors.append(exc)
                break  # later pages are pointless once one fails
            jobs += [
                make_job(
                    self.name,
                    entry.get("name"),
                    (entry.get("company") or {}).get("name"),
                    (entry.get("refs") or {}).get("landing_page"),
                    ", ".join(loc.get("name", "") for loc in entry.get("locations") or []),
                    entry.get("contents"),
                    entry.get("publication_date"),
                    [tag.get("name") for tag in entry.get("categories") or []],
                )
                for entry in payload.get("results", [])
            ]
        return self.resolve(jobs, errors)
