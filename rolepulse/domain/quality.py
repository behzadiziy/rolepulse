"""How much to trust a posting's date.

Several boards stamp jobs with their own crawl time instead of the employer's
publication date, so "posted today" from those sources means "we saw it today"
— which is not the same claim. Recording that distinction beside the date
keeps a stale row from reading as fresh.
"""

from ..models import Job
from .tracks import UNRELIABLE_DATE_SOURCES

OK = "ok"
APPROX = "approx"
MISSING = "missing"

UNKNOWN_DATE = "unknown"

# Only the "posted today / yesterday" claims from the unreliable boards are
# suspect. An older date from the same source was a real timestamp that has
# since aged, so it is left alone.
APPROX_MAX_AGE_DAYS = 1


def date_accuracy(job: Job) -> str:
    """Return 'ok', 'approx' or 'missing' for this job's posting date."""
    if job.posted_at is None:
        return MISSING
    if job.source in UNRELIABLE_DATE_SOURCES and job.age_days <= APPROX_MAX_AGE_DAYS:
        return APPROX
    return OK


def posted_date(job: Job) -> str:
    """Absolute posting date as YYYY-MM-DD, or 'unknown'.

    Stored alongside the relative age because a relative label goes stale the
    moment it is written to a file — a row saved last Tuesday reading "today"
    is worse than no information.
    """
    if job.posted_at is None:
        return UNKNOWN_DATE
    return job.posted_at.date().isoformat()
