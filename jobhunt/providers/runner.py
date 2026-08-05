"""Running the providers, and surviving all of them failing.

The guarantee this module owns: a crawl completes on the free scrapers alone
no matter what any provider does. Auth rejected, rate limited, timed out,
returned HTML, renamed every field — each of those is a line in the report
and nothing more.

Three things stand between a bad provider and a bad run:

    the wrapper        every call is caught, per provider, per attempt
    the circuit        3 consecutive failures and it is skipped for this run
    the ledger         budget is checked before calling, never after failing
"""

import logging
from dataclasses import dataclass, field

from .base import ProviderError
from .budget import BudgetLedger

log = logging.getLogger(__name__)

CIRCUIT_BREAKER_FAILURES = 3

OK = "ok"
DEGRADED = "degraded"
SKIPPED = "skipped"
EXHAUSTED = "budget-exhausted"
BROKEN = "circuit-open"


@dataclass
class ProviderStatus:
    name: str
    state: str = SKIPPED
    jobs: int = 0
    credits_used: int = 0
    requests: int = 0
    budget_used: int = 0
    budget_monthly: int = 0
    budget_remaining: "int | None" = None
    reason: str = ""
    errors: list = field(default_factory=list)

    @property
    def budget_label(self) -> str:
        if not self.budget_monthly:
            return "untracked"
        return f"{self.budget_remaining}/{self.budget_monthly}"


@dataclass
class ProviderRunReport:
    statuses: list = field(default_factory=list)
    jobs: list = field(default_factory=list)
    note: str = ""

    @property
    def total_jobs(self) -> int:
        return len(self.jobs)

    @property
    def total_credits(self) -> int:
        return sum(s.credits_used for s in self.statuses)

    @property
    def any_ran(self) -> bool:
        return any(s.state in (OK, DEGRADED) for s in self.statuses)

    def format(self) -> str:
        if not self.statuses:
            return f"Providers: none ({self.note})" if self.note else "Providers: none"
        lines = ["── Providers " + "─" * 48]
        lines.append(f"  {'provider':<16} {'state':<16} {'jobs':>5} {'credits':>8} "
                     f"{'budget left':>12}")
        for status in sorted(self.statuses, key=lambda s: s.name):
            lines.append(
                f"  {status.name:<16} {status.state:<16} {status.jobs:>5} "
                f"{status.credits_used:>8} {status.budget_label:>12}"
            )
            if status.reason:
                lines.append(f"      {status.reason}")
            for error in status.errors[:3]:
                lines.append(f"      ! {error}")
        if self.note:
            lines.append(f"  ({self.note})")
        return "\n".join(lines)


def run_providers(configs, registry, client, repo, *, only=None,
                  free_only=False, note="") -> ProviderRunReport:
    """Fetch from every enabled provider. Returns everything that worked.

    Never raises. A provider that explodes contributes a degraded status and
    zero jobs, and the next one is tried regardless.
    """
    report = ProviderRunReport(note=note)
    ledger = BudgetLedger(repo)
    wanted = {name.strip().lower() for name in (only or []) if name.strip()}

    for config in configs:
        status = ProviderStatus(name=config.name)
        report.statuses.append(status)

        budget = ledger.report(config)
        status.budget_used = budget["used"]
        status.budget_monthly = budget["monthly"]
        status.budget_remaining = budget["remaining"]

        if wanted and config.name.lower() not in wanted:
            status.reason = "not in --providers"
            continue
        if free_only and config.paid:
            status.reason = "skipped by --free-only"
            continue
        if not config.configured:
            status.reason = config.why_not()
            continue

        provider_class = registry.get(config.name)
        if provider_class is None:
            status.state = DEGRADED
            status.reason = f"no adapter named {config.name!r} is registered"
            continue

        allowance, reason = ledger.allowance(config)
        if allowance <= 0:
            status.state = EXHAUSTED
            status.reason = reason
            log.warning("Provider %s skipped — %s", config.name, reason)
            continue

        _fetch_one(provider_class, config, client, ledger, status, allowance, report)

    return report


def _fetch_one(provider_class, config, client, ledger, status, allowance, report):
    """One provider, wrapped so nothing it does can reach the caller."""
    failures = 0
    try:
        provider = provider_class(config, client)
    except Exception as exc:  # noqa: BLE001
        status.state = DEGRADED
        status.reason = f"could not be constructed: {type(exc).__name__}: {exc}"
        log.warning("Provider %s: %s", config.name, status.reason)
        return

    while failures < CIRCUIT_BREAKER_FAILURES:
        try:
            jobs = provider.fetch(allowance)
        except ProviderError as exc:
            failures += 1
            status.errors.append(str(exc)[:200])
            log.warning("Provider %s failed (%d/%d): %s",
                        config.name, failures, CIRCUIT_BREAKER_FAILURES, exc)
            # A request that reached the vendor and was refused may still have
            # cost a request; record it so the ledger is not optimistic.
            ledger.record(config.name, credits=0, requests=1)
            status.requests += 1
            continue
        except Exception as exc:  # noqa: BLE001 - the point of this module
            failures += 1
            detail = f"{type(exc).__name__}: {str(exc)[:160]}"
            status.errors.append(detail)
            log.warning("Provider %s raised (%d/%d): %s",
                        config.name, failures, CIRCUIT_BREAKER_FAILURES, detail)
            ledger.record(config.name, credits=0, requests=1)
            status.requests += 1
            continue

        # Success.
        credits = provider.credits_used(jobs)
        if credits > allowance:
            # Belt and braces: the provider was told the ceiling, but the
            # ledger is what the next run trusts.
            log.warning("Provider %s returned %d credits against an allowance "
                        "of %d.", config.name, credits, allowance)
        ledger.record(config.name, credits=credits, requests=1)
        status.requests += 1
        status.jobs = len(jobs)
        status.credits_used = credits
        status.state = DEGRADED if status.errors else OK
        if status.errors:
            status.reason = "recovered after a failure"
        report.jobs.extend(jobs)

        budget = ledger.report(config)
        status.budget_used = budget["used"]
        status.budget_remaining = budget["remaining"]
        if budget["monthly"] and budget["share"] >= 0.8:
            status.reason = (f"{budget['share'] * 100:.0f}% of the monthly "
                             f"budget is gone")
        return

    status.state = BROKEN
    status.reason = (f"circuit opened after {CIRCUIT_BREAKER_FAILURES} consecutive "
                     f"failures — skipped for the rest of this run")
    budget = ledger.report(config)
    status.budget_used = budget["used"]
    status.budget_remaining = budget["remaining"]
    log.warning("Provider %s: %s", config.name, status.reason)
