"""Himalayas — remote board with explicit location restrictions."""

from ..models import Job, make_job
from .base import Source

API = "https://himalayas.app/jobs/api?limit=100"


class Himalayas(Source):
    name = "Himalayas"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json(API)
        return [
            make_job(
                self.name,
                entry.get("title"),
                entry.get("companyName"),
                entry.get("applicationLink") or entry.get("guid") or "",
                ", ".join(entry.get("locationRestrictions") or []) or "Remote",
                entry.get("excerpt") or entry.get("description"),
                entry.get("pubDate"),
                entry.get("categories"),
            )
            for entry in payload.get("jobs", [])
        ]
