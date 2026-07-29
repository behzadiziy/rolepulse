"""Orchestration: fetch → filter → score → dedupe → persist → sheet → notify.

This module is the only place that knows the order of operations. Every stage
it calls is independently testable; this just wires them together and keeps
bookkeeping honest even when a stage fails.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .domain import filters
from .domain.scoring import dedupe, effective_score, enrich, sort_jobs
from .domain.tracks import TRACK_ORDER
from .exporters import export_all
from .exporters.google_sheets import GoogleSheetsSync, SheetStatus
from .models import Job
from .notifiers.telegram import NotificationReport, TelegramNotifier
from .sources import Source, build_client, build_sources
from .status import RunStatus
from .storage.repository import JobRepository

log = logging.getLogger(__name__)


@dataclass
class SourceStat:
    source: str
    ok: bool
    count: int = 0
    error: str = ""

    def as_row(self) -> dict:
        return {"source": self.source, "ok": self.ok,
                "count": self.count, "error": self.error or None}


@dataclass
class RunResult:
    run_id: int
    raw_count: int = 0
    matched_count: int = 0
    new_count: int = 0
    duplicate_count: int = 0
    reported: list[Job] = field(default_factory=list)
    source_stats: list[SourceStat] = field(default_factory=list)
    artifacts: dict[str, Path] = field(default_factory=dict)
    sheet: SheetStatus | None = None
    notification: NotificationReport | None = None
    status: RunStatus | None = None
    duration_seconds: float = 0.0


def fetch_all(sources: list[Source], max_workers: int) -> tuple[list[Job], list[SourceStat]]:
    """Pull every source concurrently. One dead board never fails the run."""
    jobs: list[Job] = []
    stats: list[SourceStat] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(source.fetch): source for source in sources}
        for future in as_completed(futures):
            source = futures[future]
            try:
                fetched = future.result()
                jobs.extend(fetched)
                stats.append(SourceStat(source.name, True, len(fetched)))
                log.info("  [ok]   %-30s %4d jobs", source.name, len(fetched))
            except Exception as exc:  # noqa: BLE001 - per-source isolation is the point
                detail = f"{type(exc).__name__}: {str(exc)[:60]}"
                stats.append(SourceStat(source.name, False, 0, detail))
                log.warning("  [fail] %-30s %s", source.name, detail)

    stats.sort(key=lambda s: (not s.ok, -s.count))
    return jobs, stats


def match(jobs: list[Job], settings: Settings, track: str | None = None) -> list[Job]:
    """Filter to relevant postings, score them, keep the ones that qualify."""
    matched: list[Job] = []
    for job in jobs:
        if not filters.passes(job, settings.region, settings.required_locations):
            continue
        enrich(job)
        if job.track is None or job.score < max(settings.min_score, 1):
            continue
        if track and job.track != track:
            continue
        matched.append(job)

    if settings.max_age_days:
        matched = [j for j in matched if j.age_days <= settings.max_age_days]
    return matched


def cap_per_track(jobs: list[Job], limit: int) -> list[Job]:
    """Keep the top `limit` of each track, preserving track ordering."""
    if limit <= 0:
        return jobs
    capped: list[Job] = []
    for track in TRACK_ORDER:
        capped += [j for j in jobs if j.track == track][:limit]
    return capped


def run(
    settings: Settings,
    *,
    track: str | None = None,
    include_seen: bool = False,
    notify: bool = False,
    export: bool = True,
    sync_sheet: bool = True,
) -> RunResult:
    """Execute one full crawl."""
    settings.ensure_dirs()
    started = time.monotonic()

    with JobRepository(settings.db_path) as repo:
        run_id = repo.start_run()
        result = RunResult(run_id=run_id)

        try:
            client = build_client(settings)
            sources = build_sources(settings, client)
            log.info("Fetching %d sources...", len(sources))

            try:
                raw, result.source_stats = fetch_all(sources, settings.max_workers)
            finally:
                client.close()

            result.raw_count = len(raw)
            repo.record_source_stats(run_id, [s.as_row() for s in result.source_stats])
            log.info("Pulled %d postings total.", result.raw_count)

            matched = match(raw, settings, track)
            matched, collapsed = dedupe(matched)
            if collapsed:
                log.info("Collapsed %d duplicate postings within this run.", collapsed)
            result.matched_count = len(matched)

            # The durable duplicate gate: anything already in the database is
            # known, and only genuinely new postings get reported or sent.
            fresh, known = repo.partition(matched)
            result.new_count = len(fresh)
            result.duplicate_count = len(known) + collapsed

            repo.record(matched, run_id)

            reportable = matched if include_seen else fresh
            reportable = sort_jobs(reportable, settings.sort_mode)
            result.reported = cap_per_track(reportable, settings.per_track)

            if export:
                result.artifacts = export_all(result.reported, settings.output_dir)

            # The sheet is the deliverable now, so it is written before the
            # notification — the message reports what actually happened to it.
            if sync_sheet:
                result.sheet = GoogleSheetsSync(settings.sheets).sync(result.reported)
                log.info("Sheet: %s", result.sheet.describe())

            result.duration_seconds = time.monotonic() - started
            result.status = RunStatus.build(
                result.reported,
                result.sheet,
                raw_count=result.raw_count,
                matched_count=result.matched_count,
                new_count=len(result.reported),
                duplicate_count=result.duplicate_count,
                source_ok=sum(1 for s in result.source_stats if s.ok),
                source_failed=[s.source for s in result.source_stats if not s.ok],
                duration_seconds=result.duration_seconds,
            )

            if notify:
                result.notification = TelegramNotifier(settings.telegram).send_status(
                    result.status
                )
                if result.notification.sent:
                    repo.mark_notified([j.fingerprint for j in result.reported])

            repo.finish_run(
                run_id,
                status="ok",
                raw=result.raw_count,
                matched=result.matched_count,
                new=result.new_count,
                duplicates=result.duplicate_count,
                notified=result.notification.sent if result.notification else 0,
            )
            return result

        except Exception as exc:
            repo.finish_run(run_id, status="error", error=f"{type(exc).__name__}: {exc}"[:500])
            raise


def format_console(result: RunResult, settings: Settings, per_track_preview: int = 12) -> str:
    """The terminal report. Kept separate from run() so the pipeline stays
    output-agnostic and testable."""
    lines = [
        "",
        f"{result.matched_count} match your tracks — {result.new_count} NEW "
        f"({result.duplicate_count} already known). "
        f"Region={settings.region}, sort={settings.sort_mode}, top {settings.per_track}/track.",
        "",
    ]

    for track in TRACK_ORDER:
        group = [j for j in result.reported if j.track == track]
        if not group:
            continue
        lines.append(f"── {track}  ({len(group)}) " + "─" * max(4, 46 - len(track)))
        for job in group[:per_track_preview]:
            lines.append(
                f"  [{round(effective_score(job)):>3}] {job.age_label:>5}  "
                f"{job.title[:46]:<46} | {job.company[:18]}"
            )
            lines.append(f"                {job.url}")
        lines.append("")

    if result.artifacts:
        paths = ", ".join(str(p) for p in result.artifacts.values())
        lines.append(f"Wrote {paths}")
    if not result.reported:
        lines.append("Nothing new. Freshness is the whole game — run again tomorrow.")

    if result.sheet:
        lines.append(f"Sheet: {result.sheet.describe()}")
        if result.sheet.url and result.sheet.enabled:
            lines.append(f"       {result.sheet.url}")

    if result.notification:
        note = result.notification
        if note.skipped_reason:
            lines.append(f"Telegram: skipped — {note.skipped_reason}")
        else:
            lines.append(f"Telegram: {note.sent} sent, {note.failed} failed")
            for delivery in note.results:
                mark = "ok" if delivery.ok else "FAIL"
                lines.append(f"  [{mark}] chat {delivery.chat_id}: {delivery.detail}")

    return "\n".join(lines)
