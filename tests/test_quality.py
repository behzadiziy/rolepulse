"""Tests for date provenance, title-gated tracks and hard title rejection."""

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobhunt.common.dates import now_utc, parse_date  # noqa: E402
from jobhunt.domain.quality import (  # noqa: E402
    APPROX, MISSING, OK, UNKNOWN_DATE, date_accuracy, posted_date,
)
from jobhunt.domain.scoring import score  # noqa: E402
from jobhunt.domain.tracks import TRACKS, UNRELIABLE_DATE_SOURCES  # noqa: E402
from jobhunt.exporters.csv_export import WORKLIST_COLUMNS  # noqa: E402
from jobhunt.exporters.google_sheets import (  # noqa: E402
    COLUMNS, EXTRACTED_COLUMNS, FIT_COLUMNS, MANUAL_COLUMNS, PENDING_COLUMNS,
    GoogleSheetsSync, _remap_rows,
)
from jobhunt.models import make_job  # noqa: E402


def build(title="PHP Developer", source="Djinni", posted="", body="php laravel"):
    return make_job(source, title, "Acme", "https://example.com", "Remote", body, posted, "")


def days_ago(n):
    return (now_utc() - timedelta(days=n)).isoformat()


# ── 1. absolute dates ────────────────────────────────────────────────────────

def test_posted_date_is_absolute_not_relative():
    job = build(posted="2026-07-22T10:00:00Z")
    assert posted_date(job) == "2026-07-22"


def test_posted_date_is_unknown_when_unparseable():
    assert posted_date(build(posted="sometime last week")) == UNKNOWN_DATE
    assert posted_date(build(posted="")) == UNKNOWN_DATE


def test_parser_handles_unix_seconds_and_milliseconds():
    seconds = parse_date(1753142400)
    millis = parse_date(1753142400000)
    assert seconds is not None and millis is not None
    assert seconds.date() == millis.date()


def test_parser_handles_iso_with_and_without_z():
    with_z = parse_date("2026-07-22T10:00:00Z")
    without_z = parse_date("2026-07-22T10:00:00+00:00")
    assert with_z == without_z


def test_parser_handles_rfc_2822_from_rss():
    assert parse_date("Tue, 22 Jul 2026 10:00:00 +0000") is not None


def test_age_column_is_named_for_when_it_was_measured():
    assert "Age at add" in COLUMNS
    assert "Age" not in COLUMNS          # the rotting name is gone
    assert "Posted date" in COLUMNS


# ── 2. date accuracy ─────────────────────────────────────────────────────────

def test_fresh_job_from_an_unreliable_source_is_approx():
    for source in UNRELIABLE_DATE_SOURCES:
        assert date_accuracy(build(source=source, posted=days_ago(0))) == APPROX
        assert date_accuracy(build(source=source, posted=days_ago(1))) == APPROX


def test_older_job_from_an_unreliable_source_is_ok():
    """An aged timestamp from these boards was a real date once."""
    assert date_accuracy(build(source="Arbeitnow", posted=days_ago(5))) == OK


def test_fresh_job_from_a_reliable_source_is_ok():
    assert date_accuracy(build(source="Djinni", posted=days_ago(0))) == OK


def test_unparseable_date_is_missing():
    assert date_accuracy(build(source="Djinni", posted="")) == MISSING
    # missing beats approx when the source is also unreliable
    assert date_accuracy(build(source="Arbeitnow", posted="")) == MISSING


def test_unreliable_sources_are_a_named_constant():
    assert UNRELIABLE_DATE_SOURCES == frozenset(
        {"Arbeitnow", "Himalayas", "HN WhoIsHiring"}
    )


# ── 3. core keywords required in the title ───────────────────────────────────

def test_ai_and_devops_require_the_core_term_in_the_title():
    assert TRACKS["AI Automation"]["core_in_title"] is True
    assert TRACKS["DevOps"]["core_in_title"] is True


def test_magento_and_php_still_match_on_body_text():
    assert TRACKS["Magento 2"]["core_in_title"] is False
    assert TRACKS["PHP / Laravel"]["core_in_title"] is False

    body_only = build(title="Backend Developer", body="we run magento 2 and adobe commerce")
    assert score(body_only)[0] == "Magento 2"


def test_ai_boilerplate_in_the_body_no_longer_creates_an_ai_job():
    job = build(title="Senior HR Lifecycle Specialist",
                body="we use llm and rag tooling across the company")
    assert score(job)[0] != "AI Automation"


def test_kubernetes_in_a_stack_list_no_longer_creates_a_devops_job():
    job = build(title="Senior Frontend Engineer",
                body="our platform runs on kubernetes with terraform and ci/cd")
    assert score(job)[0] != "DevOps"


def test_genuine_ai_and_devops_titles_still_match():
    assert score(build(title="Senior AI Engineer (Python)", body="python llm"))[0] == "AI Automation"
    assert score(build(title="AI Automation Engineer", body="n8n"))[0] == "AI Automation"
    assert score(build(title="DevOps/SRE Lead", body="kubernetes aws"))[0] == "DevOps"


def test_spaced_keywords_do_not_match_inside_words():
    """'ai ' and ' ml ' carry deliberate spaces; without them they match
    inside 'said', 'maintain' and 'html'."""
    assert "ai " in TRACKS["AI Automation"]["core"]
    assert " ml " in TRACKS["AI Automation"]["core"]

    for title in ("Said Maintainer of HTML Templates", "Retail Buyer"):
        assert score(build(title=title, body="ai llm rag"))[0] != "AI Automation"


# ── 4. hard rejection of non-engineering titles ──────────────────────────────

def test_rejected_titles_return_no_track_not_a_penalty():
    for title in ("Social Media and Video Content Manager",
                  "Senior HR Lifecycle Specialist, Employee Relations",
                  "Talent Acquisition Partner",
                  "Executive Assistant to the CTO",
                  "Legal Counsel, Commercial"):
        track, points, hits = score(build(title=title, body="magento 2 adobe commerce ai llm"))
        assert track is None, f"{title!r} should be rejected"
        assert points == 0 and hits == []


def test_engineering_titles_survive_the_new_exclusions():
    # Each body is the one that role would actually carry — a shared body
    # mentioning magento would (correctly) pull everything onto the x3.0
    # Magento track and prove nothing.
    for title, body, expected in (
        ("PHP Magento Backend Developer", "magento 2 adobe commerce php", "Magento 2"),
        ("Senior AI Engineer (Python)", "python llm rag openai", "AI Automation"),
        ("DevOps/SRE Lead", "kubernetes terraform aws", "DevOps"),
        ("Lead PHP/Symfony Engineer", "php symfony doctrine", "PHP / Laravel"),
    ):
        assert score(build(title=title, body=body))[0] == expected, title


# ── sheet schema migration ───────────────────────────────────────────────────

# v1: no date provenance, and "Age" before it was renamed.
V1_HEADER = ["Date added", "Priority", "Track", "Rank", "Age", "Role", "Company",
             "Source", "Link", "STATUS", "Date applied", "Applied via",
             "Follow-up sent", "Notes", "Fingerprint"]

# v2: what the live sheet carried before the 26-column enrichment schema.
V2_HEADER = ["Date added", "Posted date", "Date accuracy", "Priority", "Track",
             "Rank", "Age at add", "Role", "Company", "Source", "Link", "STATUS",
             "Date applied", "Applied via", "Follow-up sent", "Notes", "Fingerprint"]

V2_ROW = ["2026-07-29", "2026-07-22", "ok", "APPLY TODAY", "Magento 2", "72",
          "7d", "PHP Magento Backend Developer", "TDot", "Djinni", "https://x",
          "Applied", "2026-07-28", "email", "yes", "spoke to CTO", "abc123"]


def test_migration_preserves_hand_edited_values():
    old_row = ["2026-07-29", "APPLY TODAY", "Magento 2", "72", "7d",
               "PHP Magento Backend Developer", "TDot", "Djinni", "https://x",
               "Applied", "2026-07-28", "email", "yes", "spoke to CTO", "abc123"]

    [new_row] = _remap_rows(V1_HEADER, [old_row])

    assert len(new_row) == len(COLUMNS)
    for column, value in (("STATUS", "Applied"), ("Notes", "spoke to CTO"),
                          ("Date applied", "2026-07-28"), ("Fingerprint", "abc123")):
        assert new_row[COLUMNS.index(column)] == value


def test_migration_moves_age_into_the_renamed_column():
    old_row = ["2026-07-29", "", "DevOps", "44", "3d", "SRE", "Acme",
               "Djinni", "https://x", "Not started", "", "", "", "", "fp"]
    [new_row] = _remap_rows(V1_HEADER, [old_row])
    assert new_row[COLUMNS.index("Age at add")] == "3d"


def test_migration_leaves_brand_new_columns_empty():
    old_row = ["2026-07-29", "", "DevOps", "44", "3d", "SRE", "Acme",
               "Djinni", "https://x", "Not started", "", "", "", "", "fp"]
    [new_row] = _remap_rows(V1_HEADER, [old_row])
    assert new_row[COLUMNS.index("Posted date")] == ""
    assert new_row[COLUMNS.index("Date accuracy")] == ""


def test_migration_tolerates_short_rows():
    [new_row] = _remap_rows(V1_HEADER, [["2026-07-29", "", "DevOps"]])
    assert len(new_row) == len(COLUMNS)
    assert new_row[COLUMNS.index("Track")] == "DevOps"


# ── the 26-column enrichment schema ──────────────────────────────────────────

def test_columns_are_the_agreed_twenty_six_in_order():
    assert COLUMNS == [
        "Date added", "Posted date", "Date accuracy", "Age at add", "Priority",
        "Track", "Rank", "Fit score", "Fit verdict", "CV gaps", "Role",
        "Company", "Real location", "Remote policy", "Salary", "Seniority",
        "Visa / sponsorship", "Source", "Provider", "Link", "STATUS",
        "Date applied", "Applied via", "Follow-up sent", "Notes", "Fingerprint",
    ]
    assert len(COLUMNS) == 26


def test_pending_and_manual_columns_are_real_columns():
    for column in PENDING_COLUMNS + MANUAL_COLUMNS + EXTRACTED_COLUMNS + FIT_COLUMNS:
        assert column in COLUMNS


def test_migration_from_the_previous_schema_keeps_every_value():
    """Nothing the old sheet knew is lost on the way to 26 columns."""
    [new_row] = _remap_rows(V2_HEADER, [V2_ROW])

    assert len(new_row) == len(COLUMNS)
    for column, value in zip(V2_HEADER, V2_ROW):
        assert new_row[COLUMNS.index(column)] == value


def test_migration_leaves_the_enrichment_columns_blank():
    """They are populated by later stages, not backfilled from what we have."""
    [new_row] = _remap_rows(V2_HEADER, [V2_ROW])
    for column in PENDING_COLUMNS + EXTRACTED_COLUMNS + FIT_COLUMNS:
        assert new_row[COLUMNS.index(column)] == "", column


def test_migration_does_not_infer_real_location_from_the_old_sheet():
    """The old sheet never had a location column, so there is nothing to move
    — and guessing one would be worse than leaving it empty."""
    assert "Real location" not in V2_HEADER
    [new_row] = _remap_rows(V2_HEADER, [V2_ROW])
    assert new_row[COLUMNS.index("Real location")] == ""


# ── appended rows carry the new columns ──────────────────────────────────────

def test_appended_row_includes_posted_date_and_accuracy():
    job = build(source="Arbeitnow", posted=days_ago(0))
    row = GoogleSheetsSync._row(job)

    assert len(row) == len(COLUMNS)
    assert row[COLUMNS.index("Posted date")] == posted_date(job)
    assert row[COLUMNS.index("Date accuracy")] == APPROX


def test_worklist_csv_matches_the_sheet_schema():
    for column in ("Posted date", "Date accuracy", "Age at add"):
        assert column in WORKLIST_COLUMNS
    assert "Age" not in WORKLIST_COLUMNS
