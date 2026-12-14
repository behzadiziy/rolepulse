"""The monthly credit ledger.

A daily run against a 200-credit-a-month free tier will spend the month on
the first of the month unless something stops it. Two limits do:

    monthly_budget       the vendor's allowance, tracked per calendar month
    max_credits_per_run  what one crawl may take out of it

Both are checked BEFORE the call. Calling and letting the vendor refuse is
the failure mode this exists to prevent — it burns the request quota, it
shows up as an outage, and on some plans it still bills.
"""

import logging

log = logging.getLogger(__name__)

WARN_AT = 0.80


class BudgetLedger:
    """Per-provider, per-calendar-month credit accounting, in SQLite."""

    def __init__(self, repo):
        self.repo = repo

    def allowance(self, config) -> tuple:
        """How many credits this run may spend, and why it is that number.

        Returns (allowance, reason). An allowance of 0 means do not call.
        """
        used = self.repo.provider_credits_used(config.name)
        monthly = int(config.monthly_budget or 0)
        per_run = int(config.max_credits_per_run or 0)

        remaining = monthly - used if monthly else None
        if remaining is not None and remaining <= 0:
            return 0, f"monthly budget exhausted ({used}/{monthly} credits used)"

        allowance = per_run if per_run > 0 else (remaining if remaining is not None else 0)
        if remaining is not None:
            allowance = min(allowance, remaining)
        if allowance <= 0:
            return 0, "no max_credits_per_run and no monthly_budget — nothing to spend"

        if monthly and used >= monthly * WARN_AT:
            log.warning("Provider %s has used %d of %d monthly credits (%.0f%%).",
                        config.name, used, monthly, 100 * used / monthly)
        return allowance, ""

    def record(self, name: str, credits: int, requests: int = 1) -> None:
        self.repo.record_provider_usage(name, credits=credits, requests=requests)

    def report(self, config) -> dict:
        used = self.repo.provider_credits_used(config.name)
        monthly = int(config.monthly_budget or 0)
        return {
            "used": used,
            "monthly": monthly,
            "remaining": max(0, monthly - used) if monthly else None,
            "share": (used / monthly) if monthly else 0.0,
        }
