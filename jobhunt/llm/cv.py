"""Loading the CV, once per run.

The CV is read from disk exactly once and its hash becomes part of every fit
cache key. That is not tidiness: edit the CV and every cached fit score is
about a document that no longer exists, so the hash is what makes them
recompute instead of silently answering about last month's CV.

Plain text and Markdown are read directly. Anything else is refused with a
message rather than fed to the model as mojibake.
"""

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

READABLE_SUFFIXES = {".md", ".markdown", ".txt", ".text", ""}
MAX_BYTES = 200_000


@dataclass
class Cv:
    text: str = ""
    digest: str = ""
    path: str = ""
    error: str = ""

    @property
    def loaded(self) -> bool:
        return bool(self.text)

    def describe(self) -> str:
        if self.loaded:
            return f"{self.path} ({len(self.text):,} chars, {self.digest})"
        return self.error or "not loaded"


def load_cv(path) -> Cv:
    """Read the CV. Never raises — a missing CV disables fit scoring, and a
    disabled feature is not a failed run."""
    if not path:
        return Cv(error="JOBHUNT_CV_PATH not set")

    candidate = Path(path).expanduser()
    if not candidate.exists():
        return Cv(path=str(candidate), error=f"no CV at {candidate}")
    if candidate.suffix.lower() not in READABLE_SUFFIXES:
        return Cv(path=str(candidate), error=(
            f"{candidate.suffix} is not readable as text — export the CV to "
            f".md or .txt and point JOBHUNT_CV_PATH at that"
        ))

    try:
        raw = candidate.read_bytes()[:MAX_BYTES]
        text = raw.decode("utf-8", errors="replace").strip()
    except OSError as exc:
        return Cv(path=str(candidate), error=f"could not read {candidate}: {exc}")

    if not text:
        return Cv(path=str(candidate), error=f"{candidate} is empty")

    return Cv(
        text=text,
        # Short is fine: this distinguishes versions of one file, it is not
        # guarding against anything adversarial.
        digest=hashlib.sha1(text.encode("utf-8")).hexdigest()[:12],
        path=str(candidate),
    )
