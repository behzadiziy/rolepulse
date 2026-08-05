"""Reddit — r/forhire and r/remotejs, via the public Atom feed.

Not the .json endpoints: as of this writing Reddit answers those with 403 for
every unauthenticated client regardless of User-Agent, browser-shaped or
honest. The /.rss feed on www.reddit.com carries the same posts and is still
open, so that is what this reads.

Both subreddits are half people advertising themselves and half people
hiring, separated only by a tag in the title. Only [HIRING] posts are jobs;
everything else is a freelancer touting for work, which is the wrong side of
the market for us.
"""

import re

from ..common.text import clean
from ..models import Job, make_job
from .base import PartialFetchMixin, Source

FEED = "https://www.reddit.com/r/{sub}/new/.rss?limit=100"
SUBREDDITS = ("forhire", "remotejs")

ATOM = "{http://www.w3.org/2005/Atom}"
UNKNOWN_COMPANY = "(see posting)"

_HIRING_RE = re.compile(r"\[\s*hiring\s*\]", re.I)
_TAG_RE = re.compile(r"\[[^\]]{0,30}\]")
# "Company - Role" / "Company | Role", the convention most posters follow.
# The separator must be spaced (or a colon): an unspaced hyphen belongs to a
# word, and matching it turns "Junior Full-Stack Developer" into a company
# called "Junior Full".
_COMPANY_RE = re.compile(r"^([\w&.\- ]{2,40}?)(?:\s+[|\-–—]\s+|:\s+)\S")


class Reddit(Source, PartialFetchMixin):
    name = "Reddit"

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        for sub in SUBREDDITS:
            try:
                feed = self.client.get_xml(FEED.format(sub=sub))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                continue
            for entry in feed.iter(f"{ATOM}entry"):
                raw_title = clean(entry.findtext(f"{ATOM}title"))
                if not raw_title or not _HIRING_RE.search(raw_title):
                    continue
                title, company = self._split(raw_title)
                link = entry.find(f"{ATOM}link")
                jobs.append(
                    make_job(
                        f"{self.name}/{sub}",
                        title,
                        company,
                        link.get("href") if link is not None else "",
                        "Remote",
                        entry.findtext(f"{ATOM}content"),
                        entry.findtext(f"{ATOM}updated"),
                    )
                )
        return self.resolve(jobs, errors)

    @staticmethod
    def _split(raw_title: str) -> tuple[str, str]:
        """Strip the [HIRING] tag, then take the leading name as the company."""
        title = _TAG_RE.sub(" ", raw_title).strip(" -–—|:")
        match = _COMPANY_RE.match(title)
        if not match:
            return title, UNKNOWN_COMPANY
        company = match.group(1).strip()
        remainder = title[match.end(1):].strip(" -–—|:")
        # Only believe it when what's left still reads like a role.
        if len(remainder.split()) < 2:
            return title, UNKNOWN_COMPANY
        return remainder, company
