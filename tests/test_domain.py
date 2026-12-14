"""Tests for the pure domain rules: filtering, scoring, fingerprinting."""

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rolepulse.common.dates import now_utc, parse_date  # noqa: E402
from rolepulse.domain import filters  # noqa: E402
from rolepulse.domain.scoring import (  # noqa: E402
    dedupe, effective_score, enrich, fingerprint, score, sort_jobs,
)
from rolepulse.domain.tracks import TRACKS  # noqa: E402
from rolepulse.models import make_job  # noqa: E402


def build(title, description="", company="Acme", location="Remote", tags="", posted=""):
    return make_job("test", title, company, "https://example.com/1",
                    location, description, posted, tags)


# ── filtering ────────────────────────────────────────────────────────────────

def test_irrelevant_job_is_filtered_out():
    assert not filters.passes(build("Pastry Chef", "We bake bread."))


def test_excluded_terms_drop_the_job():
    job = build("PHP Developer Internship", "Unpaid internship for PHP students")
    assert filters.is_relevant(job)
    assert filters.is_excluded(job)
    assert not filters.passes(job)


def test_region_lock_drops_mismatched_region():
    job = build("Senior PHP Developer", "This role is Ukraine only.")
    assert not filters.region_ok(job, "us")
    assert filters.region_ok(job, "any")


# ── scoring ──────────────────────────────────────────────────────────────────

def test_magento_track_is_removed():
    assert "Magento 2" not in TRACKS


def test_php_wins_over_devops_on_priority():
    track, points, _ = score(build("PHP / Laravel Developer", "php, laravel, docker"))
    assert track == "PHP / Laravel"
    assert points > 0


def test_core_gate_blocks_peripheral_only_match():
    """Peripheral keywords alone ('ecommerce', 'backend') must not land on PHP / Laravel."""
    track, _, _ = score(build("Backend Ecommerce Manager", "Manage our ecommerce backend platform"))
    assert track != "PHP / Laravel"


def test_negative_title_is_disqualifying():
    job = build("Office Assistant", "PHP Laravel Symfony e-commerce agency, remote, senior")
    track, points, _ = score(job)
    assert track is None
    assert points == 0


def test_title_hits_count_double():
    in_title = build("Kubernetes Engineer", "We use containers.")
    in_body = build("Platform Engineer", "We use kubernetes heavily.")
    assert score(in_title)[1] > score(in_body)[1]


# ── ranking ──────────────────────────────────────────────────────────────────

def test_recent_job_outranks_identical_older_job():
    fresh = enrich(build("DevOps Engineer", "kubernetes terraform",
                         posted=now_utc().isoformat()))
    stale = enrich(build("DevOps Engineer", "kubernetes terraform",
                         posted=(now_utc() - timedelta(days=45)).isoformat()))
    assert fresh.score == stale.score
    assert effective_score(fresh) > effective_score(stale)


def test_sort_groups_by_track_priority():
    jobs = [
        enrich(build("DevOps Engineer", "kubernetes terraform")),
        enrich(build("AI Automation Engineer", "ai automation llm")),
        enrich(build("Laravel Developer", "php laravel")),
    ]
    ordered = sort_jobs(jobs)
    assert [j.track for j in ordered] == ["PHP / Laravel", "AI Automation", "DevOps"]


# ── fingerprinting ───────────────────────────────────────────────────────────

def test_fingerprint_ignores_parentheticals_and_trailing_clauses():
    a = build("Senior PHP Developer (m/w/d)", company="Acme")
    b = build("Senior PHP Developer — Remote", company="Acme")
    assert fingerprint(a) == fingerprint(b)


def test_fingerprint_distinguishes_companies():
    assert fingerprint(build("PHP Developer", company="Acme")) != \
           fingerprint(build("PHP Developer", company="Globex"))


def test_in_batch_dedupe_collapses_repeats():
    jobs = [enrich(build("PHP Developer", "php laravel")) for _ in range(3)]
    unique, collapsed = dedupe(jobs)
    assert len(unique) == 1
    assert collapsed == 2


# ── date parsing ─────────────────────────────────────────────────────────────

def test_project_root_tracks_the_package_not_the_cwd():
    """PROJECT_ROOT anchors every path (db, output, logs, credentials).

    It must be derived from where the package actually lives, so that running
    from another directory can't silently point the install at the wrong tree.
    """
    import rolepulse
    from rolepulse.config import PROJECT_ROOT

    assert PROJECT_ROOT == Path(rolepulse.__file__).resolve().parent.parent
    assert (PROJECT_ROOT / "rolepulse").is_dir()


def test_relative_credentials_path_resolves_against_the_project():
    """A relative GOOGLE_CREDENTIALS_FILE must mean the same file whether the
    caller is systemd, a cron shell, or an interactive login."""
    import os

    from rolepulse.config import PROJECT_ROOT, _sheets_settings

    previous = os.environ.get("GOOGLE_CREDENTIALS_FILE")
    os.environ["GOOGLE_CREDENTIALS_FILE"] = "credentials/service-account.json"
    try:
        settings = _sheets_settings()
        assert settings.credentials_file == PROJECT_ROOT / "credentials/service-account.json"
        assert settings.credentials_file.is_absolute()
    finally:
        if previous is None:
            os.environ.pop("GOOGLE_CREDENTIALS_FILE", None)
        else:
            os.environ["GOOGLE_CREDENTIALS_FILE"] = previous


def test_parse_date_handles_every_source_format():
    assert parse_date("2026-07-01T10:00:00Z") is not None
    assert parse_date("Tue, 01 Jul 2026 10:00:00 +0000") is not None
    assert parse_date(1751364000) is not None
    assert parse_date(1751364000000) is not None     # milliseconds
    assert parse_date("2026-07-01") is not None
    assert parse_date("not a date") is None
    assert parse_date("") is None
