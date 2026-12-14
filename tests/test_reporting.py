"""Tests for the Telegram status report and the sheet-row mapping.

Message composition is a pure function, so the exact wording the admin sees
is pinned here without touching the network.
"""

import csv
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rolepulse.common.dates import now_utc  # noqa: E402
from rolepulse.config import TelegramSettings  # noqa: E402
from rolepulse.domain.scoring import enrich  # noqa: E402
from rolepulse.exporters.google_sheets import (  # noqa: E402
    COLUMNS, EXTRACTED_COLUMNS, FIT_COLUMNS, MANUAL_COLUMNS, PENDING_COLUMNS,
    TAB_NAMES, TAB_COLORS, GoogleSheetsSync, SheetsError, SheetsSettings, SheetStatus,
    _match_tab, describe_multi, build_styling_requests,
)
from rolepulse.models import make_job  # noqa: E402
from rolepulse.notifiers.telegram import TelegramNotifier  # noqa: E402
from rolepulse.status import RunStatus  # noqa: E402


def build(title="Senior PHP Developer", company="Acme", body="php laravel remote senior"):
    return enrich(make_job("Djinni", title, company, "https://example.com/job",
                           "Remote", body, "", ""))


def notifier():
    return TelegramNotifier(TelegramSettings(bot_token="x", chat_ids=["1"]))


def status(new_jobs, sheets, **counts):
    counts.setdefault("raw_count", 1878)
    counts.setdefault("matched_count", 575)
    counts.setdefault("duplicate_count", 570)
    counts.setdefault("new_count", len(new_jobs))
    if isinstance(sheets, SheetStatus):
        sheets = [sheets]
    return RunStatus.build(new_jobs, sheets, **counts)


# ── status report wording ────────────────────────────────────────────────────

def test_report_says_updated_when_rows_were_appended():
    sheet = SheetStatus(enabled=True, ok=True, appended=3,
                        url="https://docs.google.com/spreadsheets/d/abc")
    text = notifier().compose(status([build(), build("DevOps Engineer")], sheet))

    assert "3 new jobs" not in text or "2 new jobs" in text
    assert "updated" in text
    assert "3" in text  # the appended count appears somewhere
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


def test_high_rank_rows_are_flagged_apply_today():
    urgent_php = enrich(make_job(
        "Djinni",
        "Senior Lead PHP / Laravel Architect (Remote US)",
        "Acme",
        "https://example.com",
        "Remote",
        "php 8 laravel symfony composer phpunit eloquent livewire microservices graphql united states",
        now_utc().isoformat(),
        "",
    ))
    normal_php = enrich(make_job("Djinni", "PHP Developer", "Acme",
                                 "https://example.com", "Remote", "php", "", ""))
    assert GoogleSheetsSync._row(urgent_php)[COLUMNS.index("Priority")] == "APPLY TODAY"
    assert GoogleSheetsSync._row(normal_php)[COLUMNS.index("Priority")] == ""


def test_manual_columns_start_empty_so_edits_are_never_clobbered():
    row = GoogleSheetsSync._row(build())
    assert row[COLUMNS.index("STATUS")] == "Not started"
    for column in MANUAL_COLUMNS:
        assert row[COLUMNS.index(column)] == ""


def test_fit_columns_are_blank_without_a_cv():
    row = GoogleSheetsSync._row(build())
    for column in FIT_COLUMNS:
        assert row[COLUMNS.index(column)] == "", column


def test_fit_columns_carry_the_score_when_there_is_one():
    job = build()
    job.fit_score = 0
    job.fit_verdict = "PHP CV against a Rust role"
    job.cv_gaps = ["Rust", "systems programming"]
    row = GoogleSheetsSync._row(job)

    # 0 is a verdict, not a blank. Writing "" here would lose it.
    assert row[COLUMNS.index("Fit score")] == 0
    assert row[COLUMNS.index("Fit verdict")] == "PHP CV against a Rust role"
    assert row[COLUMNS.index("CV gaps")] == "Rust; systems programming"


def test_extracted_columns_are_blank_without_the_llm():
    """No key means no extraction, and a blank cell is the honest answer —
    the boards do not carry these facts in a structured field."""
    row = GoogleSheetsSync._row(build())
    for column in EXTRACTED_COLUMNS:
        assert row[COLUMNS.index(column)] == "", column


def test_extracted_columns_carry_the_llm_answer_when_there_is_one():
    job = build()
    job.real_location = "US only"
    job.remote_policy = "Remote"
    job.salary = "$120,000-$150,000/yr"
    job.seniority = "Senior"
    job.visa = "No sponsorship"
    row = GoogleSheetsSync._row(job)

    assert row[COLUMNS.index("Real location")] == "US only"
    assert row[COLUMNS.index("Remote policy")] == "Remote"
    assert row[COLUMNS.index("Salary")] == "$120,000-$150,000/yr"
    assert row[COLUMNS.index("Seniority")] == "Senior"
    assert row[COLUMNS.index("Visa / sponsorship")] == "No sponsorship"


def test_every_other_column_is_actually_populated():
    """The row is built from a name→value map, so a mistyped key would show up
    as a silently empty column rather than a crash. This is what catches it."""
    php_job = enrich(make_job(
        "Djinni",
        "Senior Lead PHP / Laravel Architect (Remote US)",
        "Acme",
        "https://example.com/job",
        "Remote",
        "php 8 laravel symfony composer phpunit eloquent livewire microservices graphql united states",
        now_utc().isoformat(),
        "",
    ))
    row = GoogleSheetsSync._row(php_job)

    for index, column in enumerate(COLUMNS):
        if column in PENDING_COLUMNS or column in MANUAL_COLUMNS:
            continue
        if column in EXTRACTED_COLUMNS or column in FIT_COLUMNS:
            continue        # blank unless the optional LLM stage ran
        assert str(row[index]).strip() != "", f"{column} came out empty"


# ── the pre-migration backup ─────────────────────────────────────────────────

class FakeSheet(GoogleSheetsSync):
    """A sync wired to an in-memory tab instead of the Sheets API."""

    def __init__(self, settings, rows):
        super().__init__(settings)
        self._tab = settings.sheet_name
        self.rows = rows
        self.writes = []

    def _read_all(self):
        return self.rows

    def _write_values(self, values):
        self.writes.append(values)


V2_HEADER = ["Date added", "Posted date", "Date accuracy", "Priority", "Track",
             "Rank", "Age at add", "Role", "Company", "Source", "Link", "STATUS",
             "Date applied", "Applied via", "Follow-up sent", "Notes", "Fingerprint"]

V2_ROW = ["2026-07-29", "2026-07-22", "ok", "", "PHP / Laravel", "72", "7d",
          "PHP Laravel Backend Developer", "TDot", "Djinni", "https://x",
          "Applied", "2026-07-28", "email", "yes", "spoke to CTO", "abc123"]


def test_migration_writes_a_backup_of_the_sheet_as_it_was():
    with tempfile.TemporaryDirectory() as td:
        settings = SheetsSettings(sheet_name="Jobs", backup_dir=Path(td))
        sheet = FakeSheet(settings, [V2_HEADER, V2_ROW])
        status = SheetStatus()

        sheet._ensure_schema(status)

        assert status.migrated_rows == 1
        assert status.backup_path is not None and status.backup_path.exists()

        with status.backup_path.open(encoding="utf-8") as handle:
            saved = list(csv.reader(handle))
        # Verbatim — the old header and the old values, not the migrated ones.
        assert saved == [V2_HEADER, V2_ROW]


def test_nothing_is_rewritten_when_the_backup_cannot_be_written():
    """Losing a hand-typed Notes column is the one unrecoverable failure here,
    so no backup means no migration."""
    settings = SheetsSettings(sheet_name="Jobs", backup_dir=None)
    sheet = FakeSheet(settings, [V2_HEADER, V2_ROW])

    try:
        sheet._ensure_schema(SheetStatus())
    except SheetsError as exc:
        assert "backup" in str(exc)
    else:
        raise AssertionError("migrated without a backup")

    assert sheet.writes == []


def test_an_up_to_date_sheet_is_not_rewritten_or_backed_up():
    with tempfile.TemporaryDirectory() as td:
        settings = SheetsSettings(sheet_name="Jobs", backup_dir=Path(td))
        sheet = FakeSheet(settings, [COLUMNS, GoogleSheetsSync._row(build())])
        status = SheetStatus()

        sheet._ensure_schema(status)

        assert sheet.writes == []
        assert status.backup_path is None
        assert list(Path(td).iterdir()) == []


def test_the_report_names_the_backup_file():
    status = SheetStatus(enabled=True, ok=True, appended=2, migrated_rows=491,
                         backup_path=Path("/out/sheet_backup_premigration_x.csv"))
    text = status.describe()
    assert "sheet_backup_premigration_x.csv" in text
    assert "migrated 491 rows" in text
    assert "2 rows appended" in text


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


def test_range_quotes_tab_names_with_slashes():
    sync = GoogleSheetsSync(SheetsSettings(sheet_name="PHP / Laravel"))
    assert "%2F" in sync._range("A1")


# ── configuration guards ─────────────────────────────────────────────────────

def test_sync_is_skipped_with_a_clear_reason_when_unconfigured():
    result = GoogleSheetsSync(SheetsSettings()).sync([build()])
    assert len(result) >= 1
    assert not result[0].enabled
    assert not result[0].ok
    assert "GOOGLE_SPREADSHEET_ID" in result[0].skipped_reason


def test_missing_credentials_file_is_reported_not_raised():
    settings = SheetsSettings(spreadsheet_id="abc",
                              credentials_file=Path("/nope/missing.json"))
    result = GoogleSheetsSync(settings).sync([build()])
    assert len(result) >= 1
    assert not result[0].enabled
    assert "not found" in result[0].skipped_reason


def test_run_status_is_unhealthy_when_the_sheet_failed():
    ok = status([build()], [SheetStatus(enabled=True, ok=True, appended=1)])
    bad = status([build()], [SheetStatus(enabled=True, ok=False, error="boom")])
    assert ok.healthy
    assert not bad.healthy


# ── describe_multi ───────────────────────────────────────────────────────────

def test_describe_multi_shows_per_tab_counts():
    statuses = [
        SheetStatus(enabled=True, ok=True, appended=3, sheet_name="PHP / Laravel"),
        SheetStatus(enabled=True, ok=True, appended=5, sheet_name="AI Automation"),
        SheetStatus(enabled=True, ok=True, appended=0, sheet_name="DevOps"),
    ]
    text = describe_multi(statuses)
    assert "updated" in text
    assert "3 → PHP / Laravel" in text
    assert "5 → AI Automation" in text
    assert "DevOps" not in text  # 0 appended, not shown


def test_describe_multi_reports_unchanged_when_nothing_appended():
    statuses = [
        SheetStatus(enabled=True, ok=True, appended=0, sheet_name="PHP / Laravel"),
        SheetStatus(enabled=True, ok=True, appended=0, sheet_name="DevOps"),
    ]
    assert "unchanged" in describe_multi(statuses)


def test_describe_multi_reports_failure():
    statuses = [
        SheetStatus(enabled=True, ok=True, appended=2, sheet_name="PHP / Laravel"),
        SheetStatus(enabled=True, ok=False, error="permission denied", sheet_name="DevOps"),
    ]
    text = describe_multi(statuses)
    assert "FAILED" in text
    assert "permission denied" in text


def test_describe_multi_reports_unconfigured():
    statuses = [SheetStatus(enabled=False, skipped_reason="no key")]
    assert "not configured" in describe_multi(statuses)


# ── multi-tab routing ────────────────────────────────────────────────────────

def test_tab_names_cover_all_tracks():
    """Every track defined in TRACK_ORDER must have a tab name."""
    from rolepulse.domain.tracks import TRACK_ORDER
    for track in TRACK_ORDER:
        assert track in TAB_NAMES, f"Missing tab name for track: {track}"


# ── styling & theming ────────────────────────────────────────────────────────

def test_build_styling_requests_includes_header_and_tab_colors():
    requests = build_styling_requests(sheet_id=123, tab_name="PHP / Laravel")
    assert len(requests) > 0

    # Verify tab color was set
    prop_updates = [r for r in requests if "updateSheetProperties" in r]
    assert len(prop_updates) == 1
    props = prop_updates[0]["updateSheetProperties"]["properties"]
    assert props["sheetId"] == 123
    assert props["tabColorStyle"]["rgbColor"] == TAB_COLORS["PHP / Laravel"]
    assert props["gridProperties"]["frozenRowCount"] == 1

    # Verify header formatting
    repeat_cells = [r for r in requests if "repeatCell" in r]
    assert len(repeat_cells) >= 2  # header + data rows + centered columns
    header_format = repeat_cells[0]["repeatCell"]["cell"]["userEnteredFormat"]
    assert header_format["textFormat"]["bold"] is True
    assert header_format["backgroundColor"]["red"] == 0.12

    # Verify zebra banding added when has_banding=False
    bandings = [r for r in requests if "addBanding" in r]
    assert len(bandings) == 1

    # Verify auto resize columns
    resizes = [r for r in requests if "autoResizeDimensions" in r]
    assert len(resizes) == 1


def test_build_styling_requests_skips_banding_if_already_present():
    requests = build_styling_requests(sheet_id=456, tab_name="DevOps", has_banding=True, has_rules=True)
    assert not any("addBanding" in r for r in requests)
    assert not any("addConditionalFormatRule" in r for r in requests)

