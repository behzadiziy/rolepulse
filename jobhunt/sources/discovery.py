"""Finding company ATS boards in text we already fetched.

Aggregators link straight through to the company's own board, and job
descriptions quote the apply URL. Every crawl therefore hands us a list of
Greenhouse/Lever/Ashby/Workable/Recruitee/SmartRecruiters slugs for free —
boards that are higher signal and far less competitive than the aggregator
the link was found on.

A candidate is only ever added after its API has been asked and has answered
with actual postings. An unvalidated slug would otherwise become a permanent
failing source in tomorrow's outage list.
"""

import logging
import re

from ..models import Job

log = logging.getLogger(__name__)

# (provider, pattern). The capture group is the company token.
PATTERNS = (
    ("greenhouse", re.compile(r"boards\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9][\w-]{1,49})")),
    ("greenhouse", re.compile(r"job-boards\.greenhouse\.io/([A-Za-z0-9][\w-]{1,49})")),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9][\w-]{1,49})")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9][\w-]{1,49})")),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9][\w-]{1,49})")),
    ("recruitee", re.compile(r"([A-Za-z0-9][\w-]{1,49})\.recruitee\.com")),
    ("smartrecruiters", re.compile(r"jobs\.smartrecruiters\.com/([A-Za-z0-9][\w-]{1,49})")),
)

# Path segments that belong to the URL's structure rather than to a company.
# Without this the crawler cheerfully tries to poll a board called "embed".
NOT_TOKENS = frozenset({
    "www", "api", "app", "job", "jobs", "joblist", "embed", "search", "careers",
    "career", "apply", "applications", "login", "signup", "about", "index",
    "en", "us", "gb", "de", "companies", "company", "board", "boards", "list",
    "oauth", "static", "assets", "public", "images", "img", "css", "js",
    "help", "support", "privacy", "terms", "blog", "widget", "j",
})

# Validation costs one API call per candidate, serially, inside a run that
# already took a couple of minutes. A busy first crawl can surface hundreds;
# the rest are simply seen again tomorrow.
MAX_VALIDATIONS_PER_RUN = 25


def harvest_tokens(jobs: list[Job]) -> set:
    """Scan URLs and descriptions for ATS board slugs. Pure, no network."""
    found = set()
    for job in jobs:
        haystack = f"{job.url} {job.description}"
        for provider, pattern in PATTERNS:
            for match in pattern.finditer(haystack):
                token = match.group(1)
                if token.lower() in NOT_TOKENS:
                    continue
                found.add((provider, token))
    return found


def validate(client, providers: dict, candidates: list) -> tuple[list, list]:
    """Ask each candidate board's API whether it exists and has postings.

    Returns (confirmed, rejected). Never raises: a board that 404s, times out
    or returns something unparseable is simply not confirmed.
    """
    confirmed, rejected = [], []
    for provider, token in candidates:
        source_class = providers.get(provider)
        if source_class is None:
            continue
        try:
            jobs = source_class(client, token).fetch()
        except Exception as exc:  # noqa: BLE001 - a bad guess is the normal case
            log.debug("  ats candidate %s/%s rejected: %s", provider, token,
                      type(exc).__name__)
            rejected.append((provider, token))
            continue
        # An empty board is real but useless, and confirming it would pin a
        # source that contributes nothing. It gets rediscovered when it hires.
        if jobs:
            confirmed.append((provider, token, len(jobs)))
        else:
            rejected.append((provider, token))
    return confirmed, rejected


def discover(client, providers: dict, jobs: list[Job], known: set) -> dict:
    """Harvest, validate and report. Swallows everything — never fails a run."""
    report = {"seen": 0, "candidates": 0, "confirmed": [], "rejected": 0, "deferred": 0}
    try:
        tokens = harvest_tokens(jobs)
        report["seen"] = len(tokens)

        # `known` holds retired boards too, which is the point: a board we
        # stopped polling must not be rediscovered the next morning.
        fresh = sorted(tokens - known)
        report["candidates"] = len(fresh)

        batch, deferred = fresh[:MAX_VALIDATIONS_PER_RUN], fresh[MAX_VALIDATIONS_PER_RUN:]
        report["deferred"] = len(deferred)
        if deferred:
            log.info("  %d ATS candidates deferred to the next run (cap %d).",
                     len(deferred), MAX_VALIDATIONS_PER_RUN)

        confirmed, rejected = validate(client, providers, batch)
        report["confirmed"] = confirmed
        report["rejected"] = len(rejected)
    except Exception as exc:  # noqa: BLE001 - discovery is a bonus, never a blocker
        log.warning("ATS discovery skipped: %s: %s", type(exc).__name__, exc)
    return report
