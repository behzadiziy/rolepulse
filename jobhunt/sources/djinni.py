"""Djinni — RSS per primary keyword.

The feed has no company field. Titles are usually "Role at Company"; when
that pattern is missing we fall back to the leading proper noun of the
description, and otherwise admit we don't know.
"""

import re

from ..common.text import clean
from ..models import Job, make_job
from .base import PartialFetchMixin, Source

FEED = "https://djinni.co/jobs/rss/?primary_keyword={keyword}"
KEYWORDS = ("PHP", "DevOps", "Python")
UNKNOWN_COMPANY = "Undisclosed (Djinni)"

_LEADING_COMPANY_RE = re.compile(r"^([A-Z][\w&.\- ]{2,40}?)\s*(?:—|–|-|\||,)")


class Djinni(Source, PartialFetchMixin):
    name = "Djinni"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for keyword in KEYWORDS:
            try:
                root = self.client.get_xml(FEED.format(keyword=keyword))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            for item in root.iter("item"):
                description = item.findtext("description")
                title, company = self._split_title(item.findtext("title") or "", description)
                jobs.append(
                    make_job(
                        self.name,
                        title,
                        company,
                        item.findtext("link") or "",
                        "Remote / Europe",
                        description,
                        item.findtext("pubDate"),
                    )
                )
        return self.resolve(jobs, errors)

    @staticmethod
    def _split_title(raw_title: str, description) -> tuple[str, str]:
        if " at " in raw_title:
            title, company = raw_title.rsplit(" at ", 1)
            return title, company
        match = _LEADING_COMPANY_RE.match(clean(description))
        return raw_title, match.group(1).strip() if match else UNKNOWN_COMPANY
