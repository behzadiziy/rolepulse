"""Environment checks that run before anything else.

Enterprise Linux ships old interpreters and old SQLite. Failing here with a
sentence you can act on beats failing 30 seconds later inside a SQL statement
with "near RETURNING: syntax error".
"""

import sqlite3
import sys

# slots=True dataclasses and `X | None` annotations.
MIN_PYTHON = (3, 10)

# ON CONFLICT ... DO UPDATE (upsert). Added in SQLite 3.24.0, Jun 2018.
# Deliberately NOT requiring 3.35 (RETURNING) — RHEL 9 ships 3.34.1.
MIN_SQLITE = (3, 24)


def _tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split(".")[:3] if part.isdigit())


def check(strict: bool = True) -> list[str]:
    """Return a list of problems. Exits on the fatal ones when strict."""
    problems = []

    if sys.version_info < MIN_PYTHON:
        problems.append(
            f"Python {'.'.join(map(str, MIN_PYTHON))}+ required, "
            f"found {sys.version.split()[0]}.\n"
            "  On RHEL/Rocky/Alma 9:  sudo dnf install -y python3.12\n"
            "  Then rebuild the venv:  python3.12 -m venv .venv"
        )

    if _tuple(sqlite3.sqlite_version) < MIN_SQLITE:
        problems.append(
            f"SQLite {'.'.join(map(str, MIN_SQLITE))}+ required (upsert support), "
            f"found {sqlite3.sqlite_version}.\n"
            "  This usually means a very old distro (CentOS 7 ships 3.7).\n"
            "  Use RHEL/Rocky/Alma 9+ or a Python built against a newer SQLite."
        )

    if problems and strict:
        print("rolepulse cannot start:\n", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}\n", file=sys.stderr)
        sys.exit(78)  # EX_CONFIG

    return problems


def report() -> str:
    """Human-readable environment summary, for `rolepulse doctor`."""
    return (
        f"Python : {sys.version.split()[0]}  (need >= {'.'.join(map(str, MIN_PYTHON))})\n"
        f"SQLite : {sqlite3.sqlite_version}  (need >= {'.'.join(map(str, MIN_SQLITE))})\n"
        f"Binary : {sys.executable}"
    )
