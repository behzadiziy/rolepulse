"""The single data structure that flows through the whole pipeline.

A Job is created raw by a source adapter, enriched by the scoring stage
(track/score/hits), then persisted and exported. Keeping one type end to end
is what lets the stages stay independent of each other.
"""

from dataclasses import dataclass, field
from datetime import datetime

from .common.dates import age_days, age_label, parse_date
from .common.text import clean, clean_multiline, join_tags

DESCRIPTION_LIMIT = 3000

# How the posting was obtained, as opposed to which board it came from.
# Everything the crawler scrapes today is free; the distinction only starts
# paying off when a paid feed sits alongside these and you want to know what
# you are actually getting for the money.
FREE_SCRAPER = "free-scraper"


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

    # An attribute of this crawl, not of the posting — so it is deliberately
    # not persisted. A job read back out of the database gets the default,
    # which is the truth for every row written so far.
    provider: str = FREE_SCRAPER

    # Filled in by the scoring stage.
    track: str | None = None
    score: int = 0
    hits: list[str] = field(default_factory=list)
    fingerprint: str = ""

    # Filled in by the optional LLM stage, and empty without it. `track` above
    # may be replaced by the model's verdict, so the keyword answer is kept
    # here beside it — the point is to be able to compare the two, which you
    # cannot do once one has overwritten the other.
    keyword_track: str | None = None
    keyword_score: int = 0
    llm_track: str = ""
    llm_confidence: float = 0.0
    llm_status: str = ""
    real_location: str = ""
    remote_policy: str = ""
    salary: str = ""
    seniority: str = ""
    visa: str = ""

    # CV fit. `fit_score` is None rather than 0 when it was never scored:
    # 0 is a verdict ("wrong role entirely") and must not be confused with
    # "we never asked", least of all by the sort.
    fit_score: "int | None" = None
    fit_verdict: str = ""
    cv_gaps: list = field(default_factory=list)

    # Structured crawl-time metadata (populated by sources like RemoteYeah, not persisted).
    raw_locations: list[str] = field(default_factory=list)
    location_type: str = ""
    employment_types: list[str] = field(default_factory=list)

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
    *,
    raw_locations=None,
    location_type: str = "",
    employment_types=None,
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
        description=clean_multiline(description)[:DESCRIPTION_LIMIT],
        tags=join_tags(tags),
        posted_raw=str(posted or ""),
        posted_at=parse_date(posted),
        raw_locations=[clean(loc) for loc in (raw_locations or []) if clean(loc)],
        location_type=clean(location_type),
        employment_types=[clean(emp) for emp in (employment_types or []) if clean(emp)],
    )
