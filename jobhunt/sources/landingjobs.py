"""Landing.jobs — EU tech roles, public paged API.

Listings carry no company field: Landing.jobs fronts for the employer and
only names them on the posting page. The company slug does appear in the
offer URL (/at/SLUG/role-...), and that is worth digging out — the
fingerprint is company plus title, so without it every "Backend Developer"
on the board would collapse into a single job.
"""

import re

from ..models import Job, make_job
from .base import PartialFetchMixin, Source

API = "https://landing.jobs/api/v1/jobs?page={page}&limit=100"
PAGES = (1, 2)

UNKNOWN_COMPANY = "(see posting)"

_COMPANY_IN_URL_RE = re.compile(r"landing\.jobs/at/([^/]+)/")


class LandingJobs(Source, PartialFetchMixin):
    name = "Landing.jobs"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for page in PAGES:
            try:
                payload = self.client.get_json(API.format(page=page))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                break
            entries = payload if isinstance(payload, list) else payload.get("offers", [])
            if not entries:
                break  # ran off the end of the listing
            for entry in entries:
                url = entry.get("url") or ""
                jobs.append(
                    make_job(
                        self.name,
                        entry.get("title"),
                        self._company(url),
                        url,
                        self._where(entry),
                        self._description(entry),
                        entry.get("published_at") or entry.get("created_at"),
                        entry.get("tags"),
                    )
                )
        return self.resolve(jobs, errors)

    @staticmethod
    def _company(url: str) -> str:
        match = _COMPANY_IN_URL_RE.search(url)
        # Slugs are hyphenated; the display name is not recoverable, but a
        # consistent one is all the fingerprint needs.
        return match.group(1).replace("-", " ").title() if match else UNKNOWN_COMPANY

    @staticmethod
    def _where(entry: dict) -> str:
        places = [
            ", ".join(filter(None, (loc.get("city"), loc.get("country_code"))))
            for loc in entry.get("locations") or []
            if isinstance(loc, dict)
        ]
        where = " / ".join(p for p in places if p)
        if entry.get("remote"):
            where = f"Remote {where}".strip()
        return where or "Europe"

    @staticmethod
    def _description(entry: dict) -> str:
        """The posting is split across three fields; scoring wants all of it."""
        return " ".join(
            entry.get(key) or ""
            for key in ("role_description", "main_requirements", "nice_to_have")
        )
