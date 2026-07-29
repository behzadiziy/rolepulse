"""Output adapters. Each takes a list of Jobs and writes one artifact."""

from pathlib import Path

from ..models import Job
from .csv_export import write_csv, write_worklist
from .html_export import write_html


def export_all(jobs: list[Job], output_dir: Path, stamp: str = "") -> dict[str, Path]:
    """Write every artifact. `stamp` suffixes filenames for archived runs."""
    suffix = f"_{stamp}" if stamp else ""
    return {
        "html": write_html(jobs, output_dir / f"jobs{suffix}.html"),
        "csv": write_csv(jobs, output_dir / f"jobs{suffix}.csv"),
        "worklist": write_worklist(jobs, output_dir / f"worklist{suffix}.csv"),
    }


__all__ = ["write_csv", "write_worklist", "write_html", "export_all"]
