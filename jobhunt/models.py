"""The single data structure that flows through the whole pipeline.

A Job is created raw by a source adapter, enriched by the scoring stage
(track/score/hits), then persisted and exported. Keeping one type end to end
is what lets the stages stay independent of each other.
"""

from dataclasses import dataclass, field
from datetime import datetime

from .common.dates import age_days, age_label, parse_date
from .common.text import clean, join_tags

DESCRIPTION_LIMIT = 3000


@dataclass(slots=True)
class Job:
    source: str
    title: str
    company: str
    url: str
    location: str = ""
    description: str = ""
    tags: str = ""
    posted_raw: str = ""
    posted_at: datetime | None = None

    # Filled in by the scoring stage.
    track: str | None = None
    score: int = 0
    hits: list[str] = field(default_factory=list)
    fingerprint: str = ""

    @property
    def age_days(self) -> int:
        return age_days(self.posted_at)

    @property
    def age_label(self) -> str:
        return age_label(self.posted_at)

    @property
    def haystack(self) -> str:
        """Lowercased text that filtering and scoring both match against."""
        return f"{self.title} {self.tags} {self.location} {self.description}".lower()


def make_job(
    source: str,
    title,
    company,
    url,
    location="",
    description="",
    posted="",
    tags=None,
) -> Job:
    """Normalise one raw source payload into a Job.

    Source adapters call this instead of building a Job directly so that
    cleaning and date parsing happen in exactly one place.
    """
    return Job(
        source=source,
        title=clean(title),
        company=clean(company),
        url=(url or "").strip(),
        location=clean(location),
        description=clean(description)[:DESCRIPTION_LIMIT],
        tags=join_tags(tags),
        posted_raw=str(posted or ""),
        posted_at=parse_date(posted),
    )
