"""CSV output — the machine-readable result and the Telegram attachment."""

import csv
from pathlib import Path

from ..domain.quality import date_accuracy, posted_date
from ..domain.scoring import effective_score
from ..domain.tracks import TRACK_ORDER
from ..models import Job

COLUMNS = ["track", "rank", "raw_score", "age", "title", "company",
           "location", "source", "posted", "url"]

# Kept in step with the Google Sheet's COLUMNS so the CSV and the sheet
# describe a job the same way.
WORKLIST_COLUMNS = ["Posted date", "Date accuracy", "Priority", "Track", "Rank",
                    "Age at add", "Role", "Company", "Source",
                    "Link", "STATUS", "Date applied", "Applied via",
                    "Follow-up sent", "Notes"]

URGENT_THRESHOLD = 85


def write_csv(jobs: list[Job], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for job in jobs:
            writer.writerow({
                "track": job.track,
                "rank": round(effective_score(job)),
                "raw_score": job.score,
                "age": job.age_label,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "source": job.source,
                "posted": job.posted_at.date().isoformat() if job.posted_at else "",
                "url": job.url,
            })
    return path


def write_worklist(jobs: list[Job], path: Path) -> Path:
    """A ready-to-work application queue.

    utf-8-sig so Excel opens the non-ASCII job titles correctly; the blank
    columns are there to be filled in by whoever is doing the applying.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(WORKLIST_COLUMNS)
        counter = 0
        for track in TRACK_ORDER:
            for job in [j for j in jobs if j.track == track]:
                counter += 1
                rank = round(effective_score(job))
                urgent = "APPLY TODAY" if (track == "Magento 2" or rank >= URGENT_THRESHOLD) else ""
                writer.writerow([
                    posted_date(job), date_accuracy(job),
                    urgent or str(counter), track, rank, job.age_label,
                    job.title, job.company, job.source, job.url,
                    "Not started", "", "", "", "",
                ])
    return path
