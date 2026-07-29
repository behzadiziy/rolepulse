"""Tests for the Telegram status report and the sheet-row mapping.

Message composition is a pure function, so the exact wording the admin sees
is pinned here without touching the network.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobhunt.config import TelegramSettings  # noqa: E402
from jobhunt.domain.scoring import enrich  # noqa: E402
from jobhunt.exporters.google_sheets import (  # noqa: E402
    COLUMNS, GoogleSheetsSync, SheetsSettings, SheetStatus, _match_tab,
)
from jobhunt.models import make_job  # noqa: E402
from jobhunt.notifiers.telegram import TelegramNotifier  # noqa: E402
from jobhunt.status import RunStatus  # noqa: E402


def build(title="Senior PHP Developer", company="Acme", body="php laravel remote senior"):
    return enrich(make_job("Djinni", title, company, "https://example.com/job",
                           "Remote", body, "", ""))


def notifier():
    return TelegramNotifier(TelegramSettings(bot_token="x", chat_ids=["1"]))


def status(new_jobs, sheet, **counts):
    counts.setdefault("raw_count", 1878)
    counts.setdefault("matched_count", 575)
    counts.setdefault("duplicate_count", 570)
    counts.setdefault("new_count", len(new_jobs))
    return RunStatus.build(new_jobs, sheet, **counts)


# ── status report wording ────────────────────────────────────────────────────

def test_report_says_updated_when_rows_were_appended():
    sheet = SheetStatus(enabled=True, ok=True, appended=3,
                        url="https://docs.google.com/spreadsheets/d/abc")
    text = notifier().compose(status([build(), build("DevOps Engineer")], sheet))

    assert "3 new jobs" not in text or "2 new jobs" in text
    assert "updated" in text
    assert "3 rows appended" in text
    assert "docs.google.com" in text


def test_report_says_unchanged_when_nothing_new():
    sheet = SheetStatus(enabled=True, ok=True, appended=0)
    text = notifier().compose(status([], sheet, new_count=0))

    assert "no new jobs today" in text
    assert "unchanged" in text


def test_report_surfaces_a_sheet_failure_loudly():
    sheet = SheetStatus(enabled=True, ok=False,
                        error="The caller does not have permission")
    text = notifier().compose(status([build()], sheet))

    assert "FAILED" in text
    assert "does not have permission" in text


def test_report_explains_an_unconfigured_sheet():
    sheet = SheetStatus(enabled=False, skipped_reason="GOOGLE_SPREADSHEET_ID not set in .env")
    text = notifier().compose(status([build()], sheet))

    assert "not configured" in text
    assert "GOOGLE_SPREADSHEET_ID" in text


def test_report_flags_dead_sources():
    sheet = SheetStatus(enabled=True, ok=True, appended=1)
    text = notifier().compose(
        status([build()], sheet, source_failed=["HN WhoIsHiring", "Jobicy"])
    )
    assert "Sources down" in text
    assert "HN WhoIsHiring" in text


def test_markup_is_stripped_at_ingestion():
    """First line of defence: clean() drops tags before they reach any output."""
    job = build(title="PHP Dev <script>alert(1)</script>", company="A & B")
    assert "<script>" not in job.title
    assert job.title == "PHP Dev alert(1)"

    text = notifier().compose(status([job], SheetStatus(enabled=True, ok=True, appended=1)))
    assert "<script>" not in text
    assert "A &amp; B" in text          # escaped on the way out


def test_report_escapes_markup_that_bypassed_cleaning():
    """Second line of defence: the composer escapes whatever it is handed,
    so a source adapter that skips make_job() still can't break the message."""
    job = build()
    job.title = "PHP Dev <b>bold</b>"
    job.company = "A & B"
    text = notifier().compose(status([job], SheetStatus(enabled=True, ok=True, appended=1)))

    assert "&lt;b&gt;bold&lt;/b&gt;" in text
    assert "A &amp; B" in text


def test_report_stays_within_telegram_message_limit():
    jobs = [build(title=f"Senior PHP Developer number {i}") for i in range(400)]
    text = notifier().compose(status(jobs, SheetStatus(enabled=True, ok=True, appended=400)))
    assert len(text) <= 4096


def test_report_counts_new_jobs_per_track():
    jobs = [build(), build("DevOps Engineer", body="kubernetes terraform devops")]
    text = notifier().compose(status(jobs, SheetStatus(enabled=True, ok=True, appended=2)))
    assert "PHP / Laravel" in text
    assert "DevOps" in text


# ── sheet rows ───────────────────────────────────────────────────────────────

def test_sheet_row_lines_up_with_the_header():
    row = GoogleSheetsSync._row(build())
    assert len(row) == len(COLUMNS)


def test_sheet_row_carries_the_fingerprint_last():
    job = build()
    assert GoogleSheetsSync._row(job)[-1] == job.fingerprint
    assert COLUMNS[-1] == "Fingerprint"


def test_magento_rows_are_flagged_apply_today():
    magento = enrich(make_job("Djinni", "Magento 2 Developer", "Acme",
                              "https://example.com", "Remote",
                              "magento 2 adobe commerce", "", ""))
    assert GoogleSheetsSync._row(magento)[COLUMNS.index("Priority")] == "APPLY TODAY"


def test_manual_columns_start_empty_so_edits_are_never_clobbered():
    row = GoogleSheetsSync._row(build())
    assert row[COLUMNS.index("STATUS")] == "Not started"
    for column in ("Date applied", "Applied via", "Follow-up sent", "Notes"):
        assert row[COLUMNS.index(column)] == ""


# ── tab resolution ───────────────────────────────────────────────────────────

def test_existing_tab_matches_regardless_of_case():
    """Sheets won't allow both 'Jobs' and 'jobs', so a case-only difference is
    the same tab — matching case-sensitively tries to create a duplicate."""
    assert _match_tab("Jobs", {"jobs"}) == "jobs"
    assert _match_tab("jobs", {"Jobs"}) == "Jobs"
    assert _match_tab("JOBS", {"Jobs", "Archive"}) == "Jobs"


def test_exact_match_wins_over_case_insensitive():
    assert _match_tab("Jobs", {"Jobs", "jobs"}) == "Jobs"


def test_unknown_tab_returns_none_so_it_gets_created():
    assert _match_tab("Jobs", {"Sheet1", "Archive"}) is None
    assert _match_tab("Jobs", set()) is None


def test_range_uses_the_resolved_tab_name():
    sync = GoogleSheetsSync(SheetsSettings(sheet_name="Jobs"))
    sync._tab = "jobs"
    assert sync._range("A1") == "jobs%21A1"


def test_range_quotes_tab_names_with_spaces():
    sync = GoogleSheetsSync(SheetsSettings(sheet_name="Job Board 2026"))
    assert sync._range("A1").startswith("%27Job%20Board%202026%27")


# ── configuration guards ─────────────────────────────────────────────────────

def test_sync_is_skipped_with_a_clear_reason_when_unconfigured():
    result = GoogleSheetsSync(SheetsSettings()).sync([build()])
    assert not result.enabled
    assert not result.ok
    assert "GOOGLE_SPREADSHEET_ID" in result.skipped_reason


def test_missing_credentials_file_is_reported_not_raised():
    settings = SheetsSettings(spreadsheet_id="abc",
                              credentials_file=Path("/nope/missing.json"))
    result = GoogleSheetsSync(settings).sync([build()])
    assert not result.enabled
    assert "not found" in result.skipped_reason


def test_run_status_is_unhealthy_when_the_sheet_failed():
    ok = status([build()], SheetStatus(enabled=True, ok=True, appended=1))
    bad = status([build()], SheetStatus(enabled=True, ok=False, error="boom"))
    assert ok.healthy
    assert not bad.healthy
