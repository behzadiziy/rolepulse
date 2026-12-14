"""RemoteOK — single JSON endpoint. The first element is a legal notice,
not a job, which is why entries are required to carry a "position" key."""

from ..models import Job, make_job
from .base import Source

API = "https://remoteok.com/api"


class RemoteOK(Source):
    name = "RemoteOK"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json(API)
        return [
            make_job(
                self.name,
                entry.get("position"),
                entry.get("company"),
                entry.get("url") or f"https://remoteok.com/l/{entry.get('id')}",
                entry.get("location"),
                entry.get("description"),
                entry.get("date"),
                entry.get("tags"),
            )
            for entry in payload
            if isinstance(entry, dict) and "position" in entry
        ]
