"""Source registry.

`build_sources` is the only thing the pipeline knows about. Register a new
board in BOARDS and it is picked up everywhere — CLI, cron run, exports.

The dict key is the slug used to switch that board on or off:

    ROLEPULSE_SOURCES=themuse,reddit          # only these
    ROLEPULSE_DISABLE_SOURCES=reddit          # everything but these
"""

import logging

from ..config import Settings
from .adzuna import Adzuna
from .arbeitnow import Arbeitnow
from .ats import PROVIDERS as CORE_PROVIDERS, AtsSource
from .ats_extra import EXTRA_PROVIDERS
from .base import Source
from .djinni import Djinni
from .findwork import Findwork
from .hackernews import HackerNews
from .himalayas import Himalayas
from .hnfreelance import HackerNewsFreelance
from .http import HttpClient
from .jobicy import Jobicy
from .landingjobs import LandingJobs
from .reddit import Reddit
from .remoteok import RemoteOK
from .remoteyeah import RemoteYeah, job_id_from_url
from .remotive import Remotive
from .themuse import TheMuse
from .usajobs import USAJobs
from .weworkremotely import WeWorkRemotely
from .workingnomads import WorkingNomads

log = logging.getLogger(__name__)

# slug -> board. Order is fetch order.
BOARDS: dict = {
    # The original eight, untouched.
    "remoteok": RemoteOK,
    "remotive": Remotive,
    "arbeitnow": Arbeitnow,
    "jobicy": Jobicy,
    "himalayas": Himalayas,
    "weworkremotely": WeWorkRemotely,
    "djinni": Djinni,
    "hackernews": HackerNews,
    # Free, no key.
    "themuse": TheMuse,
    "workingnomads": WorkingNomads,
    "landingjobs": LandingJobs,
    "reddit": Reddit,
    "hnfreelance": HackerNewsFreelance,
    "remoteyeah": RemoteYeah,
    # Free, key required — skipped when the key is absent.
    "adzuna": Adzuna,
    "usajobs": USAJobs,
    "findwork": Findwork,
}

# Kept for anything that imported the old name.
PUBLIC_BOARDS: list = list(BOARDS.values())

# Every ATS provider, original four plus the three added later.
PROVIDERS: dict = {**CORE_PROVIDERS, **EXTRA_PROVIDERS}


def build_client(settings: Settings) -> HttpClient:
    return HttpClient(user_agent=settings.user_agent, timeout=settings.timeout)


def enabled(slug: str, settings: Settings) -> bool:
    """Allowlist wins when set, otherwise everything minus the denylist."""
    if settings.enabled_sources:
        return slug in settings.enabled_sources
    return slug not in settings.disabled_sources


def skipped_sources(settings: Settings) -> list:
    """(slug, reason) for every board that will not run this crawl.

    Reported separately from failures so a board you never configured never
    shows up as a board that broke.
    """
    skipped = []
    for slug, board in BOARDS.items():
        if not enabled(slug, settings):
            skipped.append((slug, "disabled"))
            continue
        reason = board.unavailable(settings)
        if reason:
            skipped.append((slug, reason))
    return skipped


def build_sources(
    settings: Settings,
    client: HttpClient,
    # Quoted so the annotation is never evaluated: a bare `list | None` is a
    # runtime expression, and this is the one signature a 3.9 box would hit.
    discovered: "list | None" = None,
    known_urls: "set[str] | None" = None,
) -> list[Source]:
    sources: list[Source] = []
    for slug, board in BOARDS.items():
        if not enabled(slug, settings) or board.unavailable(settings):
            continue
        source = board.build(client, settings)
        if isinstance(source, RemoteYeah) and known_urls:
            source.known_ids = {job_id_from_url(u) for u in known_urls if job_id_from_url(u)}
        sources.append(source)

    ats_config = (
        ("greenhouse", settings.greenhouse_companies),
        ("lever", settings.lever_companies),
        ("ashby", settings.ashby_companies),
        ("workable", settings.workable_companies),
        ("smartrecruiters", settings.smartrecruiters_companies),
        ("recruitee", settings.recruitee_companies),
        ("personio", settings.personio_companies),
    )
    configured = set()
    for provider, tokens in ats_config:
        source_class = PROVIDERS[provider]
        for token in tokens:
            configured.add((provider, token))
            sources.append(source_class(client, token))

    # Boards found by the harvester on an earlier run. Skipping the ones
    # already listed by hand keeps a board from being polled twice.
    for provider, token in discovered or []:
        if (provider, token) in configured:
            continue
        source_class = PROVIDERS.get(provider)
        if source_class:
            sources.append(source_class(client, token))

    return sources


def build_ats_source(client: HttpClient, spec: str) -> AtsSource:
    """Build one ATS source from a 'provider:token' spec, for --check-ats."""
    provider, _, token = spec.partition(":")
    source_class = PROVIDERS.get(provider.strip().lower())
    if not source_class or not token:
        raise ValueError(
            "Use provider:token, e.g. lever:acme. "
            f"Providers: {', '.join(PROVIDERS)}"
        )
    return source_class(client, token.strip())


__all__ = [
    "build_client", "build_sources", "build_ats_source", "skipped_sources",
    "enabled", "Source", "HttpClient", "PROVIDERS", "BOARDS", "PUBLIC_BOARDS",
]
