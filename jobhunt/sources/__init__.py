"""Source registry.

`build_sources` is the only thing the pipeline knows about. Register a new
board here and it is picked up everywhere — CLI, cron run, exports.
"""

from ..config import Settings
from .arbeitnow import Arbeitnow
from .ats import PROVIDERS, AtsSource
from .base import Source
from .djinni import Djinni
from .hackernews import HackerNews
from .himalayas import Himalayas
from .http import HttpClient
from .jobicy import Jobicy
from .remoteok import RemoteOK
from .remotive import Remotive
from .weworkremotely import WeWorkRemotely

PUBLIC_BOARDS: list[type[Source]] = [
    RemoteOK,
    Remotive,
    Arbeitnow,
    Jobicy,
    Himalayas,
    WeWorkRemotely,
    Djinni,
    HackerNews,
]


def build_client(settings: Settings) -> HttpClient:
    return HttpClient(user_agent=settings.user_agent, timeout=settings.timeout)


def build_sources(settings: Settings, client: HttpClient) -> list[Source]:
    sources: list[Source] = [board(client) for board in PUBLIC_BOARDS]

    ats_config = (
        ("greenhouse", settings.greenhouse_companies),
        ("lever", settings.lever_companies),
        ("ashby", settings.ashby_companies),
        ("workable", settings.workable_companies),
    )
    for provider, tokens in ats_config:
        source_class = PROVIDERS[provider]
        sources += [source_class(client, token) for token in tokens]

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


__all__ = ["build_client", "build_sources", "build_ats_source", "Source", "HttpClient", "PROVIDERS"]
