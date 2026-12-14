"""Optional third-party job-data providers.

Off by default, every one of them. They are the most failure-prone part of
the crawler and the least essential — paid APIs with quotas, rate limits and
schemas that change without notice — so they are wrapped, budgeted and
circuit-broken, and a run in which every single one fails still completes on
the free scrapers alone.

Configuration lives in providers.yaml. Keys never do: each provider names an
environment variable and the value is read from there.
"""

from .base import Provider, ProviderConfig, ProviderError
from .budget import BudgetLedger
from .config import DEFAULT_FILENAME, load_providers
from .generic import FantasticJobs, JobsPipe, LoopCv, Techmap
from .runner import (
    BROKEN, DEGRADED, EXHAUSTED, OK, SKIPPED, ProviderRunReport, ProviderStatus,
    run_providers,
)
from .theirstack import TheirStack

# name in providers.yaml -> adapter
REGISTRY: dict = {
    "theirstack": TheirStack,
    "techmap": Techmap,
    "jobspipe": JobsPipe,
    "loopcv": LoopCv,
    "fantasticjobs": FantasticJobs,
}

__all__ = [
    "REGISTRY", "Provider", "ProviderConfig", "ProviderError", "BudgetLedger",
    "load_providers", "DEFAULT_FILENAME", "run_providers", "ProviderRunReport",
    "ProviderStatus", "OK", "DEGRADED", "SKIPPED", "EXHAUSTED", "BROKEN",
    "TheirStack", "Techmap", "JobsPipe", "LoopCv", "FantasticJobs",
]
