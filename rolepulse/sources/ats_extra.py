"""Three more per-company ATS providers.

A separate module from ats.py so the original four stay byte-for-byte the
baseline; the registry in sources/__init__.py merges the two into one set of
providers, and nothing else can tell them apart.

    api.smartrecruiters.com/v1/companies/TOKEN/postings
    TOKEN.recruitee.com/api/offers
    TOKEN.jobs.personio.de/xml

Verify one before adding it:  python3 -m rolepulse check-ats recruitee:acme
"""

from ..models import Job, make_job
from .ats import AtsSource

SMARTRECRUITERS = "https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=100"
RECRUITEE = "https://{token}.recruitee.com/api/offers/"
PERSONIO = "https://{token}.jobs.personio.de/xml"


class SmartRecruiters(AtsSource):
    provider = "SmartRecruiters"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json(SMARTRECRUITERS.format(token=self.token))
        jobs = []
        for entry in payload.get("content", []):
            location = entry.get("location") or {}
            where = ", ".join(
                part for part in (location.get("city"), location.get("country")) if part
            )
            if location.get("remote"):
                where = f"Remote {where}".strip()
            jobs.append(
                make_job(
                    self.name,
                    entry.get("name"),
                    (entry.get("company") or {}).get("name") or self.token,
                    f"https://jobs.smartrecruiters.com/{self.token}/{entry.get('id', '')}",
                    where,
                    # The list endpoint carries no description; fetching one
                    # per posting would multiply a single request by a hundred.
                    " ".join(filter(None, [
                        entry.get("name"),
                        (entry.get("department") or {}).get("label"),
                        (entry.get("industry") or {}).get("label"),
                        (entry.get("experienceLevel") or {}).get("label"),
                    ])),
                    entry.get("releasedDate") or entry.get("createdOn"),
                    (entry.get("function") or {}).get("label"),
                )
            )
        return jobs


class Recruitee(AtsSource):
    provider = "Recruitee"

    def fetch(self) -> list[Job]:
        payload = self.client.get_json(RECRUITEE.format(token=self.token))
        return [
            make_job(
                self.name,
                entry.get("title"),
                entry.get("company_name") or self.token,
                entry.get("careers_url") or entry.get("careers_apply_url"),
                entry.get("location") or ", ".join(
                    part for part in (entry.get("city"), entry.get("country")) if part
                ),
                f"{entry.get('description') or ''} {entry.get('requirements') or ''}",
                entry.get("published_at") or entry.get("created_at"),
                entry.get("tags"),
            )
            for entry in payload.get("offers", [])
        ]


class Personio(AtsSource):
    provider = "Personio"

    def fetch(self) -> list[Job]:
        root = self.client.get_xml(PERSONIO.format(token=self.token))
        jobs = []
        for position in root.iter("position"):
            job_id = position.findtext("id") or ""
            jobs.append(
                make_job(
                    self.name,
                    position.findtext("name"),
                    position.findtext("subcompany") or self.token,
                    f"https://{self.token}.jobs.personio.de/job/{job_id}",
                    position.findtext("office"),
                    self._description(position),
                    position.findtext("createdAt"),
                    position.findtext("recruitingCategory"),
                )
            )
        return jobs

    @staticmethod
    def _description(position) -> str:
        """Personio splits the posting into named sections; join them all."""
        return " ".join(
            (block.findtext("value") or "")
            for block in position.iter("jobDescription")
        )


EXTRA_PROVIDERS: dict = {
    "smartrecruiters": SmartRecruiters,
    "recruitee": Recruitee,
    "personio": Personio,
}
