"""Tests for the SQLite layer — above all, that duplicates never come back."""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rolepulse.domain.scoring import enrich  # noqa: E402
from rolepulse.models import make_job  # noqa: E402
from rolepulse.storage.repository import JobRepository  # noqa: E402


def build(title, company="Acme"):
    return enrich(make_job("test", title, company, "https://example.com/x",
                           "Remote", "php laravel backend", "", ""))


def fresh_repo(tmp: Path) -> JobRepository:
    return JobRepository(tmp / "test.db")


def test_first_run_everything_is_new_second_run_nothing_is():
    with tempfile.TemporaryDirectory() as td:
        with fresh_repo(Path(td)) as repo:
            batch = [build("PHP Developer"), build("DevOps Engineer")]

            new, known = repo.partition(batch)
            assert len(new) == 2 and len(known) == 0
            repo.record(batch)

            # Same jobs scraped again on the next day's run.
            new, known = repo.partition([build("PHP Developer"), build("DevOps Engineer")])
            assert len(new) == 0
            assert len(known) == 2


def test_only_the_unseen_job_is_reported_on_a_later_run():
    with tempfile.TemporaryDirectory() as td:
        with fresh_repo(Path(td)) as repo:
            repo.record([build("PHP Developer")])
            new, known = repo.partition([build("PHP Developer"), build("Laravel Developer")])
            assert [j.title for j in new] == ["Laravel Developer"]
            assert len(known) == 1


def test_reseeing_a_job_bumps_times_seen_not_the_row_count():
    with tempfile.TemporaryDirectory() as td:
        with fresh_repo(Path(td)) as repo:
            job = build("PHP Developer")
            inserted, updated = repo.record([job])
            assert (inserted, updated) == (1, 0)

            inserted, updated = repo.record([build("PHP Developer")])
            assert (inserted, updated) == (0, 1)

            assert repo.summary()["total_jobs"] == 1
            row = repo.conn.execute("SELECT times_seen FROM jobs").fetchone()
            assert row["times_seen"] == 2


def test_legacy_seen_json_import_suppresses_those_jobs():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        job = build("PHP Developer")
        (tmp / "seen_jobs.json").write_text(json.dumps([job.fingerprint]))

        with fresh_repo(tmp) as repo:
            assert repo.import_legacy_seen(tmp / "seen_jobs.json") == 1
            new, known = repo.partition([build("PHP Developer")])
            assert len(new) == 0
            assert len(known) == 1


def test_legacy_placeholder_is_backfilled_when_the_job_is_seen_again():
    """Imported rows carry only a fingerprint; the real posting fills them in."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        job = build("PHP Developer")
        (tmp / "seen_jobs.json").write_text(json.dumps([job.fingerprint]))

        with fresh_repo(tmp) as repo:
            repo.import_legacy_seen(tmp / "seen_jobs.json")
            assert repo.summary()["by_source"] == {"legacy": 1}

            repo.record([job])  # scraped again for real

            row = repo.conn.execute("SELECT source, title, url FROM jobs").fetchone()
            assert row["source"] == "test"
            assert row["title"] == "PHP Developer"
            assert row["url"] == "https://example.com/x"
            assert repo.summary()["total_jobs"] == 1  # still deduplicated


def test_existing_attribution_survives_a_rescrape():
    """A non-placeholder row keeps the source it was first found on."""
    with tempfile.TemporaryDirectory() as td:
        with fresh_repo(Path(td)) as repo:
            first = build("PHP Developer")
            first.source = "RemoteOK"
            repo.record([first])

            again = build("PHP Developer")
            again.source = "Djinni"
            repo.record([again])

            row = repo.conn.execute("SELECT source FROM jobs").fetchone()
            assert row["source"] == "RemoteOK"


def test_run_bookkeeping_records_outcome():
    with tempfile.TemporaryDirectory() as td:
        with fresh_repo(Path(td)) as repo:
            run_id = repo.start_run()
            repo.record_source_stats(run_id, [
                {"source": "RemoteOK", "ok": True, "count": 12, "error": None},
                {"source": "Djinni", "ok": False, "count": 0, "error": "Timeout"},
            ])
            repo.finish_run(run_id, status="ok", raw=100, matched=10, new=4, duplicates=6)

            run = repo.summary()["recent_runs"][0]
            assert run["status"] == "ok"
            assert run["new_count"] == 4
            assert run["duplicate_count"] == 6


def test_reset_clears_jobs_but_keeps_run_history():
    with tempfile.TemporaryDirectory() as td:
        with fresh_repo(Path(td)) as repo:
            run_id = repo.start_run()
            repo.finish_run(run_id, status="ok")
            repo.record([build("PHP Developer")])

            repo.reset()
            summary = repo.summary()
            assert summary["total_jobs"] == 0
            assert len(summary["recent_runs"]) == 1
