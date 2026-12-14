"""The contract every source adapter implements.

Adding a board means writing one `fetch()` that returns Jobs and registering
it — nothing else in the codebase changes.
"""

from abc import ABC, abstractmethod

from ..models import Job


class Source(ABC):
    """A single job board, feed or ATS endpoint."""

    name: str = "unnamed"

    def __init__(self, client):
        self.client = client

    @abstractmethod
    def fetch(self) -> list[Job]:
        """Return every posting this source currently offers.

        Raise on failure — the pipeline catches per-source errors so one dead
        board never takes down the run.
        """

    @classmethod
    def unavailable(cls, settings) -> str:
        """Why this source cannot run at all, or "" when it can.

        A source that needs an API key answers here instead of failing at
        fetch time: a key you never configured is not a board that went down,
        and reporting it as one trains you to ignore the outage list.
        """
        return ""

    @classmethod
    def build(cls, client, settings) -> "Source":
        """Construct from settings. Overridden by sources needing a key."""
        return cls(client)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name}>"


class PartialFetchMixin:
    """Helper for sources that page or fan out over several endpoints.

    Tolerates individual sub-request failures but still raises when every
    single one failed, so a genuinely dead source is reported as dead rather
    than silently returning zero jobs.
    """

    @staticmethod
    def resolve(results: list[Job], errors: list[Exception]) -> list[Job]:
        if errors and not results:
            raise errors[0]
        return results
