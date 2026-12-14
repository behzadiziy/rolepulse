"""Extract a job from a RemoteYeah job page.

Job pages embed a schema.org JobPosting JSON-LD block with the exact datePosted, employmentType,
applicantLocationRequirements, jobLocationType, hiringOrganization and description. That is used
first; the visible HTML is only a fallback.
"""
import html
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def job_id_from_url(url: str) -> str:
    return urlparse(url).path.rstrip("/").split("/")[-1]


def find_job_posting(response: Any) -> Optional[Dict[str, Any]]:
    for raw in response.xpath('//script[@type="application/ld+json"]/text()').getall():
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        candidates = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("@type") == "JobPosting":
                return candidate
    return None


def html_to_text(markup: str) -> str:
    """Turn description HTML into text, keeping list items/paragraphs as separate lines."""
    text = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div|/ul|/ol)\s*/?>", "\n", markup or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [_clean(line) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def extract_job(response: Any) -> Dict[str, Any]:
    posting = find_job_posting(response) or {}

    h1 = _clean(" ".join(response.xpath("//h1//text()").getall()))
    ld_title = _clean(posting.get("title"))
    title = h1 or (f"Remote {ld_title}" if ld_title else "Unknown Title")

    org = posting.get("hiringOrganization") or {}
    company = _clean(org.get("name") if isinstance(org, dict) else org)
    if not company:
        for xpath in (
            '//a[contains(@href, "/remote-companies/")]//text()',
            '//div[span[normalize-space(text())="at"]]//a[1]//text()',
        ):
            company = _clean(" ".join(response.xpath(xpath).getall()))
            if company:
                break
    company = company or "Unknown Company"

    posted_text = ""
    for text in response.xpath('//p[contains(normalize-space(.), "Posted ")]//text()').getall():
        if "Posted" in text:
            posted_text = _clean(text).replace("Posted", "").strip()
            break

    locations = []
    for requirement in _as_list(posting.get("applicantLocationRequirements")):
        name = requirement.get("name") if isinstance(requirement, dict) else requirement
        if _clean(name):
            locations.append(_clean(name))

    employment_types = [_clean(e) for e in _as_list(posting.get("employmentType")) if _clean(e)]
    employment_types = list(dict.fromkeys(employment_types))

    description = html_to_text(posting.get("description", ""))
    if not description:
        description = html_to_text(" ".join(response.css(".prose").getall()))

    skills = [_clean(s) for s in str(posting.get("skills") or "").split(",") if _clean(s)]
    if not skills:
        skills = [_clean(s) for s in response.xpath('//div[h2[contains(text(), "Skills")]]//a/text()').getall() if _clean(s)]
    badges = [_clean(b) for b in response.css(".badges a::text, .badges p::text").getall() if _clean(b)]
    tags = list(dict.fromkeys(skills + [b for b in badges if b not in skills and b not in ("-", "🌍")]))

    return {
        "job_id": job_id_from_url(response.url),
        "job_url": response.url,
        "title": title,
        "company": company,
        "date_posted_iso": _clean(posting.get("datePosted")),
        "posted_relative": posted_text,
        "locations": locations,
        "location_type": _clean(posting.get("jobLocationType")),
        "employment_types": employment_types,
        "description": description,
        "skills": skills,
        "tags": tags or ["Remote"],
    }
