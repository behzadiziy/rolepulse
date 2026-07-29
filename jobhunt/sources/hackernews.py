"""Hacker News "Who is hiring?" — the current month's thread, via Algolia.

Comments follow a loose "Company | Role | Location | ..." convention that
plenty of posters ignore, so the parse degrades in stages rather than
producing junk titles like "Java".
"""

import re

from ..common.text import clean
from ..models import Job, make_job
from .base import Source

THREAD_SEARCH = (
    "https://hn.algolia.com/api/v1/search_by_date"
    "?tags=story,author_whoishiring&query=who%20is%20hiring&hitsPerPage=1"
)
COMMENTS = "https://hn.algolia.com/api/v1/search?tags=comment,story_{story_id}&hitsPerPage=600"

_ROLE_RE = re.compile(r"(hiring|seeking|looking for)\s+(?:an?\s+)?([^.,;|]{6,70})", re.I)


class HackerNews(Source):
    name = "HN WhoIsHiring"

    def fetch(self) -> list[Job]:
        thread = self.client.get_json(THREAD_SEARCH)
        hits = thread.get("hits", [])
        if not hits:
            return []

        story_id = hits[0]["objectID"]
        payload = self.client.get_json(COMMENTS.format(story_id=story_id))

        jobs: list[Job] = []
        for hit in payload.get("hits", []):
            body = clean(hit.get("comment_text"))
            if not body:
                continue
            parts = [p.strip() for p in body.split("|") if p.strip()]
            company = parts[0][:60] if parts else body[:60]
            title = parts[1][:80] if len(parts) > 1 else company

            # A one-word "title" means the pipe-format guess failed.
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
