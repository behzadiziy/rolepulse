"""Hard include/exclude rules, applied before anything is scored.

Filtering is deliberately cheap and runs first: roughly 95% of everything
pulled from the boards is irrelevant, and there is no point scoring it.
"""

from ..models import Job
from .tracks import ALL_KEYWORDS, DACH_TITLE_MARKERS, EXCLUDE, REGION_LOCKS


def is_relevant(job: Job) -> bool:
    """At least one tracked keyword appears somewhere in the posting."""
    return any(keyword in job.haystack for keyword in ALL_KEYWORDS)


def is_excluded(job: Job) -> bool:
    return any(term in job.haystack for term in EXCLUDE)


def region_ok(job: Job, region: str) -> bool:
    """Drop postings explicitly locked to a region we are not targeting.

    Only the location, title and the head of the description are searched —
    scanning the full body produced false drops on boilerplate like
    "we also have an office in Canada only for support staff".
    """
    locks = REGION_LOCKS.get(region, [])
    if not locks:
        return True
    text = f"{job.location} {job.title} {job.description[:800]}".lower()
    if any(lock in text for lock in locks):
        return False
    # German-language job titles (m/w/d, m/f/d, etc.) are DACH-region roles
    # that would never be relevant for US targeting.
    if region == "us":
        title_lower = job.title.lower()
        if any(marker in title_lower for marker in DACH_TITLE_MARKERS):
            return False
    return True


def location_ok(job: Job, required: list[str]) -> bool:
    if not required:
        return True
    text = f"{job.location} {job.title} {job.tags}".lower()
    return any(term in text for term in required)


def passes(job: Job, region: str = "us", required_locations: list[str] | None = None) -> bool:
    return (
        is_relevant(job)
        and not is_excluded(job)
        and region_ok(job, region)
        and location_ok(job, required_locations or [])
    )
