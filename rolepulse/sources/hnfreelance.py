"""Hacker News "Freelancer? Seeking Freelancer?" — the contract-work thread.

Same monthly poster and the same Algolia index as the Who Is Hiring scraper,
a different thread. Half of it is freelancers advertising themselves
(SEEKING WORK) and half is companies looking to hire one (SEEKING
FREELANCER); only the latter is a job.

Two things this has to be careful about:

* The thread is found by title among the poster's recent stories rather than
  by an Algolia keyword query. Querying "freelancer" returns the Who Is
  Hiring thread as its top hit, and scraping that would double-count every
  posting the other scraper already has.
* whoishiring stopped posting this thread after October 2025. An old thread
  still sits at the top of the list, so a stale one is refused outright —
  importing year-old contract posts every morning is worse than importing
  nothing. If the thread ever comes back, this starts working on its own.

The comment parse is a near-copy of the Who Is Hiring one on purpose:
hackernews.py is the untouched baseline, so this reaches for none of its
internals beyond the two constants that are genuinely shared.
"""

import logging
import re

from ..common.dates import age_days, parse_date
from ..common.text import clean
from ..models import Job, make_job
from .base import Source
from .hackernews import COMMENTS, _ROLE_RE

log = logging.getLogger(__name__)

STORIES = (
    "https://hn.algolia.com/api/v1/search_by_date"
    "?tags=story,author_whoishiring&hitsPerPage=20"
)

# The thread is monthly; anything older than this means it wasn't posted.
MAX_THREAD_AGE_DAYS = 45

_FREELANCER_RE = re.compile(r"freelancer", re.I)
_SEEKING_FREELANCER_RE = re.compile(r"seeking\s+freelancer", re.I)


class HackerNewsFreelance(Source):
    name = "HN Freelance"

    def fetch(self) -> list[Job]:
        story = self._current_thread()
        if story is None:
            return []

        payload = self.client.get_json(COMMENTS.format(story_id=story["objectID"]))

        jobs: list[Job] = []
        for hit in payload.get("hits", []):
            body = clean(hit.get("comment_text"))
            # The side of the market is declared in the opening line. Requiring
            # the positive tag rather than excluding the negative one drops
            # replies and chatter, which carry neither.
            if not body or not _SEEKING_FREELANCER_RE.search(body[:120]):
                continue

            parts = [p.strip() for p in body.split("|") if p.strip()]
            company = parts[0][:60] if parts else body[:60]
            title = parts[1][:80] if len(parts) > 1 else company

            if len(title.split()) < 2:
                match = _ROLE_RE.search(body)
                title = match.group(2).strip() if match else body[:70]

            jobs.append(
                make_job(
                    self.name,
                    title,
                    company,
                    f"https://news.ycombinator.com/item?id={hit['objectID']}",
                    " ".join(parts[2:4])[:80] if len(parts) > 2 else "",
                    body,
                    hit.get("created_at"),
                )
            )
        return jobs

    def _current_thread(self):
        """The newest freelancer thread, or None when there isn't a current one."""
        payload = self.client.get_json(STORIES)
        for hit in payload.get("hits", []):
            if not _FREELANCER_RE.search(hit.get("title") or ""):
                continue
            age = age_days(parse_date(hit.get("created_at")))
            if age > MAX_THREAD_AGE_DAYS:
                log.info(
                    "  HN freelance thread is %d days old (%s) — not posted this "
                    "month, skipping.", age, hit.get("title"),
                )
                return None
            return hit
        log.info("  HN freelance thread not found in the last %d whoishiring "
                 "posts — discontinued after October 2025.", len(payload.get("hits", [])))
        return None
