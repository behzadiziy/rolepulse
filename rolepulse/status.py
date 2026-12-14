"""The run summary that gets reported outward.

Sits between the pipeline and the notifiers so that Telegram never has to
import the pipeline (and so the message content is testable without running
a crawl).
"""

from dataclasses import dataclass, field

from .domain.scoring import effective_score
from .domain.tracks import TRACK_ORDER
from .exporters.google_sheets import SheetStatus
from .models import Job

HIGHLIGHT_LIMIT = 8


@dataclass
class RunStatus:
    raw_count: int = 0
    matched_count: int = 0
    new_count: int = 0
    duplicate_count: int = 0
    source_ok: int = 0
    source_failed: list[str] = field(default_factory=list)
    sheets: list[SheetStatus] = field(default_factory=list)
    highlights: list[Job] = field(default_factory=list)
    by_track: dict[str, int] = field(default_factory=dict)
    duration_seconds: float = 0.0

    @property
    def found_new(self) -> bool:
        return self.new_count > 0

    @property
    def healthy(self) -> bool:
        """Everything that was supposed to happen, happened."""
        sheets_ok = all(
            not s.enabled or s.ok for s in self.sheets
        ) if self.sheets else True
        return sheets_ok and not self.source_failed

    @classmethod
    def build(cls, new_jobs: list[Job], sheets: "list[SheetStatus] | None", **counts) -> "RunStatus":
        status = cls(sheets=sheets or [], **counts)
        status.by_track = {
            track: sum(1 for j in new_jobs if j.track == track)
            for track in TRACK_ORDER
            if any(j.track == track for j in new_jobs)
        }
        status.highlights = sorted(
            new_jobs, key=lambda j: -effective_score(j)
        )[:HIGHLIGHT_LIMIT]
        return status
