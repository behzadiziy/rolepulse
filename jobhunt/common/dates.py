"""Date parsing and age helpers.

Every source formats its timestamps differently — unix epochs, ISO 8601,
RFC 2822 in RSS feeds, and a few bare `YYYY-MM-DD` strings. Everything is
normalised to timezone-aware UTC datetimes here so the rest of the codebase
never has to care.
"""

import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

UNKNOWN_AGE = 999

_FALLBACK_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d")

# A month/year in "N months ago" is approximate; 30/365 days keeps the math predictable.
_UNIT_SECONDS = {
    "second": 1,
    "sec": 1,
    "minute": 60,
    "min": 60,
    "hour": 3600,
    "hr": 3600,
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "year": 365 * 86400,
}
_RELATIVE_RE = re.compile(
    r"\b(\d+|an?|one)\s*(second|sec|minute|min|hour|hr|day|week|month|year)s?\s+ago\b",
    re.IGNORECASE,
)


def parse_relative(text: str | None, now: datetime | None = None) -> datetime | None:
    """Convert 'Posted 1 month ago' / '3 weeks ago' / 'yesterday' to a UTC datetime."""
    if not text:
        return None
    if now is None:
        ref = now_utc()
    else:
        ref = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    lowered = " ".join(str(text).lower().split())
    if re.search(r"\b(just now|today|moments? ago)\b", lowered):
        return ref
    if re.search(r"\byesterday\b", lowered):
        return ref - timedelta(days=1)
    match = _RELATIVE_RE.search(lowered)
    if not match:
        return None
    amount_text, unit = match.group(1), match.group(2).lower()
    amount = int(amount_text) if amount_text.isdigit() else 1
    return ref - timedelta(seconds=amount * _UNIT_SECONDS[unit])


def parse_date(value) -> datetime | None:
    """Best-effort parse of any source's timestamp. None when unparseable."""
    if not value:
        return None

    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)

    # Unix timestamp, in seconds or milliseconds.
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            n = float(value)
            if n > 1e11:
                n /= 1000
            return datetime.fromtimestamp(n, timezone.utc)
    except (ValueError, OSError, OverflowError):
        pass

    text = str(value).strip()

    try:  # ISO 8601
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        pass

    try:  # RFC 2822, as used by RSS
        parsed = parsedate_to_datetime(text)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        pass

    for fmt in _FALLBACK_FORMATS:
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    return parse_relative(text)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def age_days(posted_at: datetime | None) -> int:
    """Whole days since posting. UNKNOWN_AGE when the source gave us nothing."""
    if not posted_at:
        return UNKNOWN_AGE
    return max(0, (now_utc() - posted_at).days)


def age_label(posted_at: datetime | None) -> str:
    age = age_days(posted_at)
    if age >= UNKNOWN_AGE:
        return "?"
    return "today" if age == 0 else f"{age}d"
