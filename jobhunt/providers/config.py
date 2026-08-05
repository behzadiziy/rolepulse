"""Reading providers.yaml.

Keys never live in this file. Each provider names an environment variable in
`api_key_env` and the value is read from the environment here — a config file
gets committed, copied into a ticket and pasted into a chat window, and a
key in it is a key that leaks.

A missing or unreadable providers.yaml is not an error. It means no providers,
which is the default state of this crawler anyway.
"""

import logging
import os
from pathlib import Path

from .base import ProviderConfig

log = logging.getLogger(__name__)

DEFAULT_FILENAME = "providers.yaml"


def load_providers(path, environ=None) -> tuple:
    """Return ([ProviderConfig], note). Never raises."""
    environ = os.environ if environ is None else environ

    if not path:
        return [], "no providers file configured"
    candidate = Path(path).expanduser()
    if not candidate.exists():
        return [], f"no {candidate.name} (third-party providers are off)"

    try:
        import yaml
    except ImportError:
        return [], ("pyyaml is not installed, so providers.yaml cannot be read "
                    "— run: pip install pyyaml")

    try:
        payload = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 - a bad config disables providers
        return [], f"could not parse {candidate.name}: {type(exc).__name__}: {exc}"

    block = payload.get("providers")
    if not isinstance(block, dict):
        return [], f"{candidate.name} has no 'providers:' mapping"

    configs = []
    for name, raw in block.items():
        if not isinstance(raw, dict):
            log.warning("providers.yaml: %s is not a mapping, ignored.", name)
            continue
        env_name = str(raw.get("api_key_env") or f"{name.upper()}_API_KEY")
        if "api_key" in raw:
            # Refused rather than used: silently ignoring it would leave
            # someone believing a committed secret is in play.
            log.warning("providers.yaml: %s sets api_key directly — ignored. "
                        "Keys are read from %s in the environment.", name, env_name)
        configs.append(ProviderConfig(
            name=str(name),
            enabled=bool(raw.get("enabled", False)),
            api_key=str(environ.get(env_name, "")).strip(),
            api_key_env=env_name,
            monthly_budget=int(raw.get("monthly_budget") or 0),
            max_credits_per_run=int(raw.get("max_credits_per_run") or 0),
            priority=int(raw.get("priority") or 99),
            paid=bool(raw.get("paid", True)),
            base_url=str(raw.get("base_url") or ""),
            options=dict(raw.get("options") or {}),
            field_map=dict(raw.get("field_map") or {}),
        ))

    configs.sort(key=lambda c: (c.priority, c.name))
    return configs, ""
