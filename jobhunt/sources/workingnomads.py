"""Working Nomads — one flat JSON array of every current listing."""

from ..models import Job, make_job
from .base import Source

API = "https://www.workingnomads.com/api/exposed_jobs/"


class WorkingNomads(Source):
    name = "WorkingNomads"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json(API)
        # The endpoint returns a bare list; a dict here means the shape
        # changed, and guessing at the new one would invent jobs.
        entries = payload if isinstance(payload, list) else payload.get("jobs", [])
        return [
            make_job(
                self.name,
                entry.get("title"),
                entry.get("company_name"),
                entry.get("url"),
                entry.get("location") or "Remote",
                entry.get("description"),
                entry.get("pub_date"),
                entry.get("tags"),
            )
            for entry in entries
        ]
