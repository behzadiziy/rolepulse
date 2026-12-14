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
from .domain.scoring import dedupe, enrich, priority_score, sort_jobs
from .domain.tracks import TRACK_ORDER
from .exporters import export_all
from .exporters.google_sheets import GoogleSheetsSync, SheetStatus, describe_multi
from .llm import LlmEnricher, LlmRunStatus
from .llm.cv import load_cv_set
from .models import Job
from .notifiers.telegram import NotificationReport, TelegramNotifier
from .providers import REGISTRY as PROVIDER_REGISTRY, load_providers, run_providers
from .providers.runner import ProviderRunReport
from .sources import PROVIDERS, Source, build_client, build_sources, skipped_sources
from .sources.discovery import discover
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
    sheets: list[SheetStatus] = field(default_factory=list)
    notification: NotificationReport | None = None
    status: RunStatus | None = None
    duration_seconds: float = 0.0
    skipped: list = field(default_factory=list)
    discovery: dict = field(default_factory=dict)
    retired_boards: list = field(default_factory=list)
    llm: LlmRunStatus | None = None
    providers: ProviderRunReport | None = None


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


def match(jobs: list[Job], settings: Settings, track: str | None = None,
          recall: bool = False) -> list[Job]:
    """Filter to relevant postings, score them, keep the ones that qualify.

    This is stage one. `recall=True` widens it for the LLM stage that follows:
    more candidates get through, and the model — not a keyword-in-title rule —
    decides which of them are real. Without a model configured it stays
    exactly as strict as it has always been.
    """
    matched: list[Job] = []
    for job in jobs:
        if not filters.passes(
            job,
            settings.region,
            settings.required_locations,
            strict=settings.strict_filters,
        ):
            continue
        enrich(job, recall=recall)
        if job.track is None or job.score < max(settings.min_score, 1):
            continue
        if track and job.track != track:
            continue
        matched.append(job)

    if settings.max_age_days:
        matched = [j for j in matched if j.age_days <= settings.max_age_days]

    # remote_policy is only known after enrich() above ran, so this can't be
    # a cheap pre-filter like the rest of filters.py — it has to sit here.
    # Jobs the LLM never classified (skipped, off, or below confidence) have
    # remote_policy == "" and are kept rather than silently dropped.
    if settings.remote_only:
        matched = [
            j for j in matched
            if not j.remote_policy or j.remote_policy.lower() in settings.remote_only
        ]
    return matched


def cap_per_track(jobs: list[Job], limit: int) -> list[Job]:
    """Keep the top `limit` of each track, preserving track ordering."""
    if limit <= 0:
        return jobs
    capped: list[Job] = []
    for track in TRACK_ORDER:
        capped += [j for j in jobs if j.track == track][:limit]
    return capped


def _provider_slugs() -> dict:
    """Display name -> registry slug, e.g. {"Greenhouse": "greenhouse"}.

    Source names are built from the provider's display name; the database
    keys boards by the slug. This is the one place that bridges the two.
    """
    return {source_class.provider: slug for slug, source_class in PROVIDERS.items()}


def _ats_match_counts(matched: list[Job]) -> dict:
    """How many scored matches each ATS board produced this run."""
    slugs = _provider_slugs()
    counts: dict = {}
    for job in matched:
        provider, sep, token = job.source.partition("/")
        slug = slugs.get(provider)
        if not sep or slug is None:
            continue
        counts[(slug, token)] = counts.get((slug, token), 0) + 1
    return counts


def _record_discoveries(repo: JobRepository, report: dict) -> None:
    confirmed = report.get("confirmed") or []
    if not confirmed:
        return
    boards = [(provider, token) for provider, token, _ in confirmed]
    report["added"] = repo.add_ats_boards(boards, found_via="harvest")
    for provider, token, count in confirmed:
        log.info("  [new]  ATS board %-24s %4d jobs", f"{provider}/{token}", count)


def _run_providers(settings: Settings, client, repo) -> ProviderRunReport:
    """Never raises: providers are optional and this is the last line of it."""
    try:
        configs, note = load_providers(settings.providers_file)
        return run_providers(
            configs, PROVIDER_REGISTRY, client, repo,
            only=settings.only_providers, free_only=settings.free_only, note=note,
        )
    except Exception as exc:  # noqa: BLE001 - a broken provider layer is not a broken run
        log.warning("Provider layer skipped entirely: %s: %s",
                    type(exc).__name__, exc)
        return ProviderRunReport(note=f"{type(exc).__name__}: {str(exc)[:120]}")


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
            # Retire before building, so a board that has earned nothing in a
            # month is not polled one last time on its way out.
            result.retired_boards = repo.retire_stale_ats_boards(
                settings.ats_retire_after_days
            )
            for provider, token in result.retired_boards:
                log.info("Retired ATS board %s/%s — no scored matches.", provider, token)

            result.skipped = skipped_sources(settings)
            for slug, reason in result.skipped:
                log.info("  [skip] %-30s %s", slug, reason)

            client = build_client(settings)
            known_urls = None if include_seen else repo.known_urls("RemoteYeah")
            sources = build_sources(
                settings,
                client,
                repo.active_ats_boards(),
                known_urls=known_urls,
            )
            log.info("Fetching %d sources...", len(sources))

            try:
                raw, result.source_stats = fetch_all(sources, settings.max_workers)

                # Third-party providers run after the free scrapers and are
                # wrapped so completely that the worst they can do is add
                # nothing. A run in which all of them fail is still this run.
                result.providers = _run_providers(settings, client, repo)
                if result.providers.jobs:
                    log.info("Providers contributed %d postings.",
                             len(result.providers.jobs))
                    raw.extend(result.providers.jobs)
                # Runs while the client is still open, and cannot fail the
                # crawl: `discover` catches its own errors and reports them.
                if settings.ats_discovery:
                    result.discovery = discover(
                        client, PROVIDERS, raw, repo.known_ats_boards()
                    )
                    _record_discoveries(repo, result.discovery)
            finally:
                client.close()

            result.raw_count = len(raw)
            repo.record_source_stats(run_id, [s.as_row() for s in result.source_stats])
            log.info("Pulled %d postings total.", result.raw_count)

            matched = match(raw, settings, track, recall=settings.llm.configured)
            # Credited before the duplicate gate: a board whose postings we
            # already know still did its job by surfacing them.
            repo.record_ats_matches(_ats_match_counts(matched))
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

            # Stage two, on stage-one survivors only, and only on the ones
            # that will actually be reported — sorting and the per-track cap
            # come after so they act on the model's verdict rather than the
            # keyword guess it just corrected.
            # Read once per run, not once per batch: the CV does not change
            # mid-crawl and its hash keys every fit cache row.
            cv = load_cv_set(settings.llm.cv_dir, settings.llm.cv_path)
            if settings.llm.configured:
                log.info("CV: %s", cv.describe())

            llm_client = build_client(settings)
            try:
                result.llm = LlmEnricher(settings.llm, repo, llm_client).enrich(
                    reportable, cv=cv)
            finally:
                llm_client.close()
            log.info("LLM: %s", result.llm.describe())

            reportable = sort_jobs(reportable, settings.sort_mode)
            result.reported = cap_per_track(reportable, settings.per_track)

            if export:
                result.artifacts = export_all(result.reported, settings.output_dir)

            # The sheet is the deliverable now, so it is written before the
            # notification — the message reports what actually happened to it.
            if sync_sheet:
                result.sheets = GoogleSheetsSync(settings.sheets).sync(result.reported)
                log.info("Sheet: %s", describe_multi(result.sheets))

            result.duration_seconds = time.monotonic() - started
            result.status = RunStatus.build(
                result.reported,
                result.sheets,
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
            # Show the number the list is actually ORDERED by. Printing the
            # keyword rank beside a fit-ordered list made the output look
            # unsorted, which is worse than either number on its own.
            fit = job.fit_score is not None
            lines.append(
                f"  [{round(priority_score(job)):>3}{'*' if fit else ' '}] "
                f"{job.age_label:>5}  "
                f"{job.title[:46]:<46} | {job.company[:18]}"
            )
            lines.append(f"                {job.url}")
        lines.append("")

    if any(j.fit_score is not None for j in result.reported):
        lines.append("  * = CV fit score. Unmarked rows are keyword rank — no CV")
        lines.append("    for that track, so they were never fit-scored.")
        lines.append("")

    lines.append("── Sources " + "─" * 50)
    for stat in result.source_stats:
        mark = "ok" if stat.ok else "FAIL"
        detail = f"{stat.count:>5} jobs" if stat.ok else stat.error
        lines.append(f"  [{mark:>4}] {stat.source:<30} {detail}")
    for slug, reason in result.skipped:
        lines.append(f"  [skip] {slug:<30} {reason}")
    lines.append("")

    if result.discovery:
        found = result.discovery
        confirmed = found.get("confirmed") or []
        lines.append(
            f"ATS discovery: {found.get('seen', 0)} board links seen, "
            f"{found.get('candidates', 0)} new to us, "
            f"{len(confirmed)} confirmed, {found.get('rejected', 0)} rejected"
            + (f", {found['deferred']} deferred to the next run"
               if found.get("deferred") else "")
        )
        for provider, token, count in confirmed:
            lines.append(f"  + {provider}/{token} ({count} jobs)")
    if result.retired_boards:
        lines.append(
            f"Retired {len(result.retired_boards)} ATS board(s) with no scored matches: "
            + ", ".join(f"{p}/{t}" for p, t in result.retired_boards)
        )

    if result.providers is not None:
        lines.append(result.providers.format())
        lines.append("")

    if result.llm:
        lines.append(f"LLM: {result.llm.describe()}")
        disagreements = [
            job for job in result.reported
            if job.llm_track and job.llm_track != (job.keyword_track or "None")
        ]
        if disagreements:
            lines.append(f"     {len(disagreements)} of {len(result.reported)} "
                         f"reported jobs classified differently to the keywords "
                         f"(rolepulse llm --compare)")

    if result.artifacts:
        paths = ", ".join(str(p) for p in result.artifacts.values())
        lines.append(f"Wrote {paths}")
    if not result.reported:
        lines.append("Nothing new. Freshness is the whole game — run again tomorrow.")

    if result.sheets:
        lines.append(f"Sheet: {describe_multi(result.sheets)}")
        enabled = [s for s in result.sheets if s.enabled]
        if enabled and enabled[0].url:
            lines.append(f"       {enabled[0].url}")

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
