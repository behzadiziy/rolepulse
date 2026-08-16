"""Scoring, ranking and fingerprinting. Pure functions, no I/O.

A job is scored against every track and keeps its best result; that winning
track becomes the job's label. Ranking then decays the score by age, because
a perfect match posted five weeks ago is worth less than a good match posted
this morning.
"""

import hashlib
import re

from ..models import Job
from .tracks import NEGATIVE_TITLE, TRACK_ORDER, TRACKS, UNIVERSAL_BONUS

# (max age in days, multiplier) — first bucket that matches wins.
_DECAY = ((1, 1.0), (3, 0.92), (7, 0.80), (14, 0.65), (30, 0.45))
_DECAY_FLOOR = 0.30

_PARENTHETICAL_RE = re.compile(r"[\(\[\{].*?[\)\]\}]")
_TRAILING_CLAUSE_RE = re.compile(r"[-–—,|].*$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def has_negative_title(job: Job) -> bool:
    title = job.title.lower()
    return any(term in title for term in NEGATIVE_TITLE)


def _universal_bonus(job: Job) -> tuple[int, list[str]]:
    title, haystack = job.title.lower(), job.haystack
    bonus, hits = 0, []
    for keyword, weight in UNIVERSAL_BONUS.items():
        if keyword in haystack:
            bonus += weight * 2 if keyword in title else weight
            hits.append(keyword)
    return bonus, hits


def score(job: Job, recall: bool = False) -> tuple[str | None, int, list[str]]:
    """Return (track, score, matched keywords). Track is None when nothing fits.

    `recall=True` drops the core-in-title requirement. That gate is a blunt
    instrument — it was the only cheap way to stop "Senior HR Lifecycle
    Specialist" landing on the AI track, and it cost genuine roles whose title
    happens not to name the technology. It is only safe to drop when something
    downstream can judge the posting properly, so recall mode is for stage one
    of the LLM pipeline and nothing else. With no model configured the strict
    gate stays exactly where it was.
    """
    if has_negative_title(job):
        return None, 0, []

    haystack, title = job.haystack, job.title.lower()
    bonus, bonus_hits = _universal_bonus(job)

    best_track, best_score, best_hits = None, -999, []
    for name, config in TRACKS.items():
        # Per-track negative title check: reject roles that are clearly
        # wrong for this track (e.g. "React Native" for DevOps).
        neg_title = config.get("negative_title", [])
        if neg_title and any(term in title for term in neg_title):
            continue

        core = config.get("core", [])
        if core:
            # Tracks flagged core_in_title require the core term in the title.
            # Matching those against the body admitted anything whose
            # description mentioned AI or Kubernetes in passing, which is
            # nearly every tech posting.
            strict = config.get("core_in_title") and not recall
            target = title if strict else haystack
            if not any(term in target for term in core):
                continue  # peripheral words alone cannot put a job in this track

        raw, hits = 0, []
        for keyword, weight in config["keywords"].items():
            if keyword in haystack:
                raw += weight * 2 if keyword in title else weight
                hits.append(keyword)
        if raw == 0:
            continue

        # Title-relevance penalty: if core_in_title is set but core matched
        # only via a broad term like "automation" and no strong keyword
        # appears in the title, heavily penalise the score.
        if config.get("core_in_title") and not recall:
            strong = list(config["keywords"].keys())[:6]  # top-weighted keywords
            if not any(kw in title for kw in core + strong):
                raw = raw // 3

        # Require at least 2 keyword hits for body-only matches to avoid
        # single-keyword false positives on broad terms. A single keyword
        # in the title is a strong enough signal on its own.
        has_title_hit = any(kw in title for kw in hits)
        if len(hits) < 2 and raw < 15 and not has_title_hit:
            continue

        total = min((raw + bonus) * config["priority"], 100)
        if total > best_score:
            best_track, best_score, best_hits = name, total, hits

    if best_track is None:
        return None, 0, []
    return best_track, round(best_score), best_hits + bonus_hits[:4]


def decay(age_days: int) -> float:
    for threshold, multiplier in _DECAY:
        if age_days <= threshold:
            return multiplier
    return _DECAY_FLOOR


def effective_score(job: Job) -> float:
    """Keyword match quality decayed by age. Feeds the Rank column."""
    return min(job.score * decay(job.age_days), 100.0)


def priority_score(job: Job) -> float:
    """What results are ordered on: CV fit when it exists, keywords when not.

    A fit score is a judgement about this candidate and this posting, which
    is strictly better information than a keyword count — so it leads. Jobs
    that were never fit-scored fall back to their decayed keyword score,
    capped at 100 so the two land on one comparable 0-100 scale. Without the
    LLM every job takes the fallback and the ordering is what it always was.
    """
    if job.fit_score is not None:
        return float(job.fit_score)
    return min(effective_score(job), 100.0)


def fingerprint(job: Job) -> str:
    """Stable identity for a posting: company + normalised title.

    Parentheticals and trailing clauses are stripped so that
    "Senior PHP Developer (m/w/d)" and "Senior PHP Developer — Remote"
    collapse to the same job when the same company posts to several boards.
    """
    title = _PARENTHETICAL_RE.sub(" ", job.title.lower())
    title = _TRAILING_CLAUSE_RE.sub("", title)
    basis = _NON_ALNUM_RE.sub("", f"{job.company.lower()}{title}")
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


def enrich(job: Job, recall: bool = False) -> Job:
    """Attach track, score, hits and fingerprint in place."""
    job.track, job.score, job.hits = score(job, recall=recall)
    job.keyword_track, job.keyword_score = job.track, job.score
    job.fingerprint = fingerprint(job)
    return job


def sort_jobs(jobs: list[Job], mode: str = "smart") -> list[Job]:
    """Always grouped by track priority first, then by the chosen mode."""
    def track_rank(job: Job) -> int:
        return TRACK_ORDER.index(job.track) if job.track in TRACK_ORDER else len(TRACK_ORDER)

    if mode == "date":
        key = lambda j: (track_rank(j), j.age_days, -j.score)
    elif mode == "score":
        key = lambda j: (track_rank(j), -j.score)
    else:  # smart
        key = lambda j: (track_rank(j), -priority_score(j))
    return sorted(jobs, key=key)


def dedupe(jobs: list[Job]) -> tuple[list[Job], int]:
    """Collapse jobs sharing a fingerprint within a single batch.

    Cross-run deduplication is the database's job; this only handles the same
    posting arriving from two boards in the same run.
    """
    seen, out = set(), []
    for job in jobs:
        if job.fingerprint in seen:
            continue
        seen.add(job.fingerprint)
        out.append(job)
    return out, len(jobs) - len(out)
