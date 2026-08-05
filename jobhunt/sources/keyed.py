"""Sources that need a free API key.

The key is read from the environment via Settings, never hard-coded, and a
source whose key is missing is skipped before it is ever built. That is a
deliberate distinction from a source that fails: an unconfigured board is not
an outage, and reporting it as one teaches you to ignore the outage list.
"""

from .base import Source


class KeyedSource(Source):
    """A source gated on one or more environment variables."""

    # The env var names this source cannot run without.
    env_vars: tuple = ()

    def __init__(self, client, credentials: dict):
        super().__init__(client)
        self.credentials = credentials

    @classmethod
    def unavailable(cls, settings) -> str:
        missing = [name for name in cls.env_vars if not settings.api_keys.get(name)]
        if not missing:
            return ""
        return f"{' and '.join(missing)} not set"

    @classmethod
    def build(cls, client, settings) -> "KeyedSource":
        return cls(client, {name: settings.api_keys.get(name, "") for name in cls.env_vars})
