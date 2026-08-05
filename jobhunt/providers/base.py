"""What a third-party provider is, and what it is allowed to do.

The contract is deliberately narrow. A provider is handed an HTTP client and
a credit allowance, and returns Jobs. It may not read the environment, touch
the database, or decide its own budget — those belong to the runner, which is
the only thing that can enforce them consistently across five providers whose
APIs it does not control.

Anything a provider raises is caught by the runner and turned into a degraded
status. That is the whole design: these are the most failure-prone parts of
the crawler and the least essential, so they get to fail loudly in the report
and change nothing else about the run.
"""

from dataclasses import dataclass, field


@dataclass
class ProviderConfig:
    """One provider's block from providers.yaml, plus its key from the env."""

    name: str
    enabled: bool = False
    api_key: str = ""
    api_key_env: str = ""
    monthly_budget: int = 0
    max_credits_per_run: int = 0
    priority: int = 99
    paid: bool = True
    base_url: str = ""
    options: dict = field(default_factory=dict)
    field_map: dict = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.api_key)

    def why_not(self) -> str:
        if not self.enabled:
            return "disabled in providers.yaml"
        if not self.api_key:
            return f"{self.api_key_env or 'API key'} not set in the environment"
        return ""


class ProviderError(RuntimeError):
    """Anything a provider could not do. Always caught by the runner."""


class Provider:
    """One third-party job-data API."""

    name = "unnamed"
    # Credits are what the vendor bills; for most of these one job is one
    # credit, which is why the runner counts returned jobs by default.
    credits_per_job = 1

    def __init__(self, config: ProviderConfig, client):
        self.config = config
        self.client = client

    def fetch(self, allowance: int) -> list:
        """Return at most `allowance` credits' worth of Jobs.

        Implementations must respect the allowance themselves — the runner
        checks afterwards, but by then the credits are already spent.
        """
        raise NotImplementedError

    def credits_used(self, jobs: list) -> int:
        return len(jobs) * self.credits_per_job

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name}>"
