"""RemoteYeah — category crawler with JSON-LD extraction and Chrome TLS impersonation.

Scrapes remoteyeah.com/remote-<role>-jobs category listings, follows job cards
(ignoring the site-wide "What's new?" sidebar), stops pagination when reaching
a job URL already stored in SQLite (when known_urls is supplied), and parses
schema.org JobPosting JSON-LD with visible HTML fallbacks.
"""

import json
import logging
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..common.text import clean, clean_multiline
from ..models import Job, make_job
from .base import PartialFetchMixin, Source
from .http import HttpClient

log = logging.getLogger(__name__)

BASE_URL = "https://remoteyeah.com"
DEFAULT_ROLES = ("PHP", "Laravel", "DevOps Engineer", "Machine Learning")
IMPERSONATE = "chrome120"
REDIRECT_STATUSES = {301, 302, 303, 307, 308}

BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


def job_id_from_url(url: str) -> str:
    """Return the trailing URL slug used as RemoteYeah's job identifier."""
    return urlparse(url).path.rstrip("/").split("/")[-1]


def role_url(role: str) -> str:
    """Build the RemoteYeah category URL for a role name."""
    slug = role.strip().lower().replace(" ", "-").replace("+", "%2B")
    return f"{BASE_URL}/remote-{slug}-jobs"


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def parse_listing_html(html_text: str, page_url: str) -> tuple[list[str], str | None]:
    """Extract job detail URLs and the next pagination URL from a category page.

    Only links inside `article.job-card` are returned so the site-wide
    "What's new?" sidebar never pulls unrelated jobs or stops pagination early.
    """
    soup = BeautifulSoup(html_text, "html.parser")
    hrefs = [
        a["href"]
        for a in soup.select("article.job-card a[href*='/jobs/']")
        if a.get("href")
    ]
    job_urls = list(dict.fromkeys(urljoin(page_url, href) for href in hrefs))

    base_category = urlparse(page_url).path.split("/page/")[0]
    next_url: str | None = None
    if base_category not in ("", "/"):
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"]
            if "/page/" in href and "next" in anchor.get_text(" ", strip=True).lower():
                candidate = urljoin(page_url, href)
                if base_category in candidate:
                    next_url = candidate
                    break

    return job_urls, next_url


def find_job_posting(soup: BeautifulSoup) -> dict[str, Any] | None:
    """Return the first schema.org JobPosting JSON-LD object on the page."""
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(data, list):
            candidates = data
        elif isinstance(data, dict):
            candidates = data.get("@graph", [data])
        else:
            candidates = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            kind = candidate.get("@type")
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                return candidate
    return None


def extract_job_data(html_text: str, page_url: str) -> dict[str, Any]:
    """Extract structured job fields from a RemoteYeah detail page."""
    soup = BeautifulSoup(html_text, "html.parser")
    posting = find_job_posting(soup) or {}

    h1_el = soup.find("h1")
    h1 = clean(h1_el.get_text(" ", strip=True)) if h1_el else ""
    ld_title = clean(posting.get("title"))
    title = h1 or (f"Remote {ld_title}" if ld_title else "Unknown Title")

    org = posting.get("hiringOrganization") or {}
    company = clean(org.get("name") if isinstance(org, dict) else org)
    if not company:
        for anchor in soup.select('a[href*="/remote-companies/"]'):
            company = clean(anchor.get_text(" ", strip=True))
            if company:
                break
    if not company:
        for div in soup.find_all("div"):
            if any(clean(span.get_text()) == "at" for span in div.find_all("span", recursive=False)):
                link = div.find("a")
                if link:
                    company = clean(link.get_text(" ", strip=True))
                    if company:
                        break
    company = company or "Unknown Company"

    posted_text = ""
    for paragraph in soup.find_all("p"):
        text = clean(paragraph.get_text(" ", strip=True))
        if "Posted " in text:
            for chunk in paragraph.stripped_strings:
                if "Posted" in chunk:
                    posted_text = clean(chunk).replace("Posted", "").strip()
                    break
            if not posted_text:
                posted_text = text.replace("Posted", "", 1).strip()
            break

    locations: list[str] = []
    for requirement in _as_list(posting.get("applicantLocationRequirements")):
        name = requirement.get("name") if isinstance(requirement, dict) else requirement
        cleaned = clean(name)
        if cleaned:
            locations.append(cleaned)

    raw_emp = [_clean_emp for _clean_emp in (clean(e) for e in _as_list(posting.get("employmentType"))) if _clean_emp]
    employment_types = list(dict.fromkeys(raw_emp))

    description = clean_multiline(posting.get("description", ""))
    if not description:
        prose_html = " ".join(str(el) for el in soup.select(".prose"))
        description = clean_multiline(prose_html)

    skills = [clean(s) for s in str(posting.get("skills") or "").split(",") if clean(s)]
    if not skills:
        for div in soup.find_all("div"):
            if any("Skills" in h2.get_text() for h2 in div.find_all("h2", recursive=False)):
                skills = [clean(a.get_text(" ", strip=True)) for a in div.find_all("a") if clean(a.get_text(" ", strip=True))]
                if skills:
                    break

    badges = [
        clean(el.get_text(" ", strip=True))
        for el in soup.select(".badges a, .badges p")
        if clean(el.get_text(" ", strip=True))
    ]
    tags = list(dict.fromkeys(skills + [b for b in badges if b not in skills and b not in ("-", "🌍")]))

    return {
        "job_id": job_id_from_url(page_url),
        "job_url": page_url,
        "title": title,
        "company": company,
        "date_posted_iso": clean(posting.get("datePosted")),
        "posted_relative": posted_text,
        "locations": locations,
        "location_type": clean(posting.get("jobLocationType")),
        "employment_types": employment_types,
        "description": description,
        "skills": skills,
        "tags": tags or ["Remote"],
    }


class RemoteYeah(Source, PartialFetchMixin):
    """Category-based crawler for remoteyeah.com."""

    name = "RemoteYeah"

    def __init__(
        self,
        client,
        *,
        roles: tuple[str, ...] | list[str] = DEFAULT_ROLES,
        max_pages: int = 3,
        delay: float = 1.0,
        known_urls: set[str] | list[str] | tuple[str, ...] | None = None,
        use_impersonate: bool = True,
    ):
        super().__init__(client)
        self.roles = tuple(r.strip() for r in roles if r and r.strip()) or DEFAULT_ROLES
        self.max_pages = max_pages
        self.delay = delay
        self.known_ids = {job_id_from_url(u) for u in (known_urls or ()) if job_id_from_url(u)}
        self.use_impersonate = use_impersonate
        self._cffi_session = None

    @classmethod
    def build(cls, client, settings) -> "RemoteYeah":
        return cls(
            client,
            roles=settings.remoteyeah_roles or DEFAULT_ROLES,
            max_pages=settings.remoteyeah_max_pages,
            delay=settings.remoteyeah_delay,
        )

    def _open_cffi_session(self):
        if not self.use_impersonate or not isinstance(self.client, HttpClient):
            return None
        try:
            from curl_cffi import requests as cffi_requests
        except ImportError:
            log.warning("curl_cffi not installed; falling back to requests for RemoteYeah")
            return None
        return cffi_requests.Session(
            impersonate=IMPERSONATE,
            headers=BROWSER_HEADERS,
            timeout=self.client.timeout,
        )

    def _get_page(self, url: str, allow_redirects: bool = True) -> tuple[int, str, str]:
        if self._cffi_session is not None:
            resp = self._cffi_session.get(url, allow_redirects=allow_redirects)
            return resp.status_code, resp.text, str(resp.headers.get("Location", "") or "")
        if isinstance(self.client, HttpClient):
            resp = self.client.session.get(
                url,
                timeout=self.client.timeout,
                allow_redirects=allow_redirects,
                headers=BROWSER_HEADERS,
            )
            return resp.status_code, resp.text, str(resp.headers.get("Location", "") or "")
        resp = self.client.get(url, allow_redirects=allow_redirects)
        headers = getattr(resp, "headers", {}) or {}
        return getattr(resp, "status_code", 200), getattr(resp, "text", ""), str(headers.get("Location", "") or "")

    def fetch(self) -> list[Job]:
        jobs: list[Job] = []
        errors: list[Exception] = []
        seen_ids: set[str] = set()
        first_request = True

        self._cffi_session = self._open_cffi_session()
        try:
            for role in self.roles:
                try:
                    page_jobs = self._fetch_role(role, seen_ids, first_request=first_request)
                    first_request = False
                    jobs.extend(page_jobs)
                except Exception as exc:  # noqa: BLE001
                    first_request = False
                    errors.append(exc)
        finally:
            if self._cffi_session is not None:
                self._cffi_session.close()
                self._cffi_session = None

        return self.resolve(jobs, errors)

    def _pause(self, first_request: bool) -> None:
        if not first_request and self.delay > 0:
            time.sleep(self.delay)

    def _fetch_role(self, role: str, seen_ids: set[str], *, first_request: bool) -> list[Job]:
        role_jobs: list[Job] = []
        next_url: str | None = role_url(role)
        page = 0

        while next_url and (self.max_pages <= 0 or page < self.max_pages):
            self._pause(first_request and page == 0)
            page += 1
            status, html_text, location = self._get_page(next_url, allow_redirects=False)

            if status in REDIRECT_STATUSES or status == 404:
                log.error(
                    "Role '%s' has no RemoteYeah category page (%s -> HTTP %d %s). "
                    "Fix ROLEPULSE_REMOTEYEAH_ROLES; e.g. 'DevOps Engineer', 'PHP', 'Laravel', 'Machine Learning'.",
                    role,
                    next_url,
                    status,
                    location,
                )
                break
            if status != 200:
                raise RuntimeError(f"HTTP {status} fetching {next_url}")

            job_urls, candidate_next = parse_listing_html(html_text, next_url)
            if not job_urls:
                log.warning("No job cards found on %s; page layout may have changed.", next_url)

            reached_existing = False
            for detail_url in job_urls:
                jid = job_id_from_url(detail_url)
                if jid in self.known_ids:
                    if not reached_existing:
                        log.info("Reached previously saved RemoteYeah job '%s'; stopping pagination for '%s'.", jid, role)
                    reached_existing = True
                    continue
                if jid in seen_ids:
                    continue
                seen_ids.add(jid)

                self._pause(False)
                try:
                    d_status, detail_html, _ = self._get_page(detail_url, allow_redirects=True)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Skipping RemoteYeah job %s: %s", detail_url, exc)
                    continue
                if d_status != 200:
                    log.warning("Skipping RemoteYeah job %s (HTTP %d)", detail_url, d_status)
                    continue

                data = extract_job_data(detail_html, detail_url)
                loc_str = ", ".join(data["locations"]) or (
                    f"({data['location_type']})" if data["location_type"] else ""
                )
                role_jobs.append(
                    make_job(
                        self.name,
                        data["title"],
                        data["company"],
                        data["job_url"],
                        location=loc_str,
                        description=data["description"],
                        posted=data["date_posted_iso"] or data["posted_relative"],
                        tags=data["tags"],
                        raw_locations=data["locations"],
                        location_type=data["location_type"],
                        employment_types=data["employment_types"],
                    )
                )

            next_url = None if reached_existing else candidate_next

        return role_jobs
