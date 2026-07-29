"""WeWorkRemotely — RSS per category.

Feed titles arrive as "Company: Job Title", so the company is split off the
front rather than read from a dedicated field.
"""

from ..models import Job, make_job
from .base import PartialFetchMixin, Source

FEEDS = (
    "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
)


class WeWorkRemotely(Source, PartialFetchMixin):
    name = "WeWorkRemotely"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for feed in FEEDS:
            try:
                root = self.client.get_xml(feed)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            for item in root.iter("item"):
                raw_title = item.findtext("title") or ""
                company, _, title = raw_title.partition(":")
                jobs.append(
                    make_job(
                        self.name,
                        title or raw_title,
                        company,
                        item.findtext("link") or "",
                        item.findtext("region") or "Remote",
                        item.findtext("description"),
                        item.findtext("pubDate"),
                    )
                )
        return self.resolve(jobs, errors)
