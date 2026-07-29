#!/usr/bin/env python3
"""
jobhunt.py v2 — multi-track job aggregator.

Watches ~10 job sources and ranks results across four career tracks:
    1. Magento 2 / Adobe Commerce   (top priority)
    2. PHP / Laravel / Symfony
    3. AI Automation
    4. DevOps

Remembers what you've seen and shows only what's NEW, grouped by track.

Usage:
    pip3 install requests
    python3 jobhunt.py                    # all tracks, new only
    python3 jobhunt.py --track magento    # one track only
    python3 jobhunt.py --all              # include already-seen
    python3 jobhunt.py --min-score 15     # strong matches only
    python3 jobhunt.py --reset            # clear seen history
    python3 jobhunt.py --check-ats lever:acme   # test an ATS token

Outputs: jobs.html (open this), jobs.csv, seen_jobs.json
"""

import argparse
import csv
import hashlib
import html
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

try:
    import requests
except ImportError:
    sys.exit("Missing dependency. Run:  pip3 install requests")

# ═════════════════════════════════════════════════════════════════════════════
# 1. YOUR TRACKS — priority multiplies the score. Magento wins ties by design.
# ═════════════════════════════════════════════════════════════════════════════

TRACKS = {
    "Magento 2": {
        "priority": 3.0,
        # At least one CORE word must appear or the track doesn't apply at all.
        # Without this, "product catalog" or "shopify plus" alone leaked in.
        "core": ["magento", "magento 2", "magento2", "adobe commerce",
                 "mage-os", "openmage", "hyva", "hyvä"],
        "keywords": {
            "magento": 6, "magento 2": 8, "adobe commerce": 7, "magento2": 8,
            "mage-os": 6, "openmage": 5, "hyva": 5, "hyvä": 5,
            "luma": 3, "vehicle fitment": 4, "product catalog": 2,
            "bigcommerce": 2, "shopware": 3, "shopify plus": 2,
        },
    },
    "PHP / Laravel": {
        "priority": 2.0,
        "core": ["php", "laravel", "symfony"],
        "keywords": {
            "php": 5, "laravel": 6, "symfony": 6, "php 8": 4,
            "composer": 2, "phpunit": 2, "eloquent": 3, "livewire": 3,
            "doctrine": 2, "api platform": 2, "backend": 2,
            "ecommerce": 3, "e-commerce": 3, "woocommerce": 2,
        },
    },
    "AI Automation": {
        "priority": 1.7,
        "core": ["ai automation", "ai engineer", "llm", "rag", "langchain",
                 "n8n", "agentic", "workflow automation", "ai integration",
                 "prompt engineering", "vector database"],
        "keywords": {
            "ai automation": 7, "ai engineer": 5, "llm": 5, "rag": 4,
            "langchain": 5, "openai": 4, "anthropic": 4, "claude": 3,
            "prompt engineering": 4, "vector database": 4, "embeddings": 3,
            "n8n": 5, "zapier": 3, "make.com": 3, "workflow automation": 5,
            "agentic": 4, "ai integration": 4, "chatbot": 3, "mcp": 3,
        },
    },
    "DevOps": {
        "priority": 1.5,
        "core": ["devops", "kubernetes", "terraform", "sre", "site reliability",
                 "infrastructure as code", "ci/cd", "ansible"],
        "keywords": {
            "devops": 6, "kubernetes": 5, "docker": 4, "terraform": 5,
            "ansible": 4, "ci/cd": 4, "jenkins": 3, "gitlab ci": 3,
            "github actions": 3, "aws": 4, "gcp": 3, "azure": 3,
            "sre": 5, "site reliability": 5, "infrastructure as code": 4,
            "observability": 3, "prometheus": 3, "grafana": 3,
            "linux": 2, "nginx": 2, "redis": 2, "elasticsearch": 2,
        },
    },
}

# Bonuses applied to every track.
UNIVERSAL_BONUS = {
    "remote": 4, "worldwide": 3, "anywhere": 3, "fully remote": 4,
    "senior": 3, "lead": 2, "architect": 3, "staff": 2,
    "microservices": 3, "graphql": 2, "rest api": 2, "scalable": 2,
    # US targeting
    "united states": 5, "usa": 5, "us-based": 5, "u.s.": 4,
    "north america": 4, "americas": 3, "nationwide": 3,
    "est": 2, "pst": 2, "cst": 2, "mst": 2, "w2": 2, "c2c": 2,
    "401k": 3, "green card": 2, "authorized to work": 2,
}

# ── REGION ── set with --region us | eu | any   (default: us)
# Jobs explicitly locked to another region get dropped.
REGION_LOCKS = {
    "us": ["ukraine only", "poland only", "eu only", "eea only",
           "must reside in ukraine", "must be located in europe",
           "india only", "philippines only", "latam only", "brazil only",
           "uk only", "germany only", "canada only", "australia only",
           "must be based in the eu", "eu residents only"],
    "eu": ["us only", "usa only", "united states only", "us citizens only",
           "must be located in the us", "us residents only"],
    "any": [],
}
REGION = "us"

# Instant disqualifiers.
EXCLUDE = [
    "unpaid", "internship", "intern ", "commission only",
    "wordpress only", "must be us citizen", "security clearance",
    "on-site only", "onsite only", "hybrid only", "no remote",
    "praktikum", "pflichtpraktikum", "werkstudent", "ausbildung",
    "minijob", "duales studium", "trainee-programm", "schülerpraktikum",
]

# Non-engineering titles — heavy penalty so company boilerplate can't rescue them.
NEGATIVE_TITLE = [
    "assistant", "coordinator", "recruiter", "sales", "account manager",
    "customer support", "customer success", "marketing", "content writer",
    "copywriter", "video editor", "graphic designer", "seo specialist",
    "virtual assistant", "bookkeeper", "accountant", "data entry",
    "scrum master", "project manager", "business analyst",
]

LOCATION_MUST_MATCH_ANY = []  # e.g. ["remote", "worldwide", "europe"]

# ═════════════════════════════════════════════════════════════════════════════
# 2. COMPANY ATS BOARDS — highest signal, lowest competition. Add Magento shops.
#    Token = the slug in the careers URL:
#      boards.greenhouse.io/TOKEN   |   jobs.lever.co/TOKEN
#      jobs.ashbyhq.com/TOKEN       |   apply.workable.com/TOKEN
#    Test one before adding:  python3 jobhunt.py --check-ats lever:acme
# ═════════════════════════════════════════════════════════════════════════════

GREENHOUSE_COMPANIES = ["gitlab"]
LEVER_COMPANIES = ["smart-working-solutions"]
ASHBY_COMPANIES = []
WORKABLE_COMPANIES = []

# ═════════════════════════════════════════════════════════════════════════════
# 3. PLUMBING
# ═════════════════════════════════════════════════════════════════════════════

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36",
    "Accept": "application/json, text/xml, */*",
}
TIMEOUT = 25
STATE_FILE = Path("seen_jobs.json")

ALL_KEYWORDS = set()
for _t in TRACKS.values():
    ALL_KEYWORDS.update(_t["keywords"])


def get(url, **kw):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def clean(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(text))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_date(v):
    """Every source formats dates differently. Return a UTC datetime or None."""
    if not v:
        return None
    try:                                     # unix timestamp
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            n = float(v)
            if n > 1e11:
                n /= 1000
            return datetime.fromtimestamp(n, timezone.utc)
    except Exception:
        pass
    s = str(v).strip()
    try:                                     # ISO 8601
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        pass
    try:                                     # RFC 2822 (RSS feeds)
        from email.utils import parsedate_to_datetime
        d = parsedate_to_datetime(s)
        return d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def age_days(j):
    d = j.get("posted_dt")
    if not d:
        return 999
    return max(0, (datetime.now(timezone.utc) - d).days)


def age_label(j):
    a = age_days(j)
    if a >= 999:
        return "?"
    return "today" if a == 0 else f"{a}d"


def job(source, title, company, url, location="", description="", posted="", tags=None):
    return {
        "posted_dt": parse_date(posted),
        "source": source,
        "title": clean(title),
        "company": clean(company),
        "url": url,
        "location": clean(location),
        "description": clean(description)[:3000],
        "posted": posted,
        "tags": ", ".join(tags) if isinstance(tags, (list, tuple)) else clean(tags or ""),
    }


# ═════════════════════════════════════════════════════════════════════════════
# 4. SOURCES
# ═════════════════════════════════════════════════════════════════════════════

def src_remoteok():
    data = get("https://remoteok.com/api").json()
    return [
        job("RemoteOK", j.get("position"), j.get("company"),
            j.get("url") or f"https://remoteok.com/l/{j.get('id')}",
            j.get("location"), j.get("description"), j.get("date"), j.get("tags"))
        for j in data if isinstance(j, dict) and "position" in j
    ]


def src_remotive():
    out = []
    for cat in ("software-dev", "devops", "data"):
        try:
            data = get(f"https://remotive.com/api/remote-jobs?category={cat}&limit=200").json()
        except Exception:
            if cat == "software-dev":
                raise
            continue
        out += [
            job("Remotive", j.get("title"), j.get("company_name"), j.get("url"),
                j.get("candidate_required_location"), j.get("description"),
                j.get("publication_date"), j.get("tags"))
            for j in data.get("jobs", [])
        ]
    return out


def src_arbeitnow():
    out = []
    for page in (1, 2, 3):
        try:
            data = get(f"https://www.arbeitnow.com/api/job-board-api?page={page}").json()
        except Exception:
            if page == 1:
                raise
            break
        out += [
            job("Arbeitnow", j.get("title"), j.get("company_name"), j.get("url"),
                j.get("location"), j.get("description"), j.get("created_at"), j.get("tags"))
            for j in data.get("data", [])
        ]
    return out


def src_jobicy():
    out = []
    for ind in ("dev", "devops", "data-science"):
        try:
            data = get(f"https://jobicy.com/api/v2/remote-jobs?count=100&industry={ind}").json()
        except Exception:
            if ind == "dev":
                raise
            continue
        out += [
            job("Jobicy", j.get("jobTitle"), j.get("companyName"), j.get("url"),
                j.get("jobGeo"), j.get("jobExcerpt"), j.get("pubDate"), j.get("jobIndustry"))
            for j in data.get("jobs", [])
        ]
    return out


def src_himalayas():
    data = get("https://himalayas.app/jobs/api?limit=100").json()
    return [
        job("Himalayas", j.get("title"), j.get("companyName"),
            j.get("applicationLink") or j.get("guid") or "",
            ", ".join(j.get("locationRestrictions") or []) or "Remote",
            j.get("excerpt") or j.get("description"), j.get("pubDate"), j.get("categories"))
        for j in data.get("jobs", [])
    ]


def src_weworkremotely():
    feeds = [
        "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    ]
    out, errors = [], []
    for feed in feeds:
        try:
            root = ElementTree.fromstring(get(feed).content)
        except Exception as e:
            errors.append(e)
            continue
        for item in root.iter("item"):
            raw = item.findtext("title") or ""
            company, _, title = raw.partition(":")
            out.append(job("WeWorkRemotely", title or raw, company,
                           item.findtext("link") or "", item.findtext("region") or "Remote",
                           item.findtext("description"), item.findtext("pubDate")))
    if errors and not out:
        raise errors[0]
    return out


def src_djinni():
    """Djinni — where the TDot Magento job came from. RSS feeds by keyword."""
    out, errors = [], []
    for kw in ("PHP", "DevOps", "Python"):
        try:
            root = ElementTree.fromstring(
                get(f"https://djinni.co/jobs/rss/?primary_keyword={kw}").content)
        except Exception as e:
            errors.append(e)
            continue
        for item in root.iter("item"):
            title = item.findtext("title") or ""
            company = "(see posting)"
            if " at " in title:
                title, company = title.rsplit(" at ", 1)
            else:
                desc = clean(item.findtext("description"))
                m = re.match(r"^([A-Z][\w&.\- ]{2,40}?)\s*(?:—|–|-|\||,)", desc)
                if m:
                    company = m.group(1).strip()
            out.append(job("Djinni", title, company, item.findtext("link") or "",
                           "Remote / Europe", item.findtext("description"),
                           item.findtext("pubDate")))
    if errors and not out:
        raise errors[0]
    return out


def src_hn_whoishiring():
    s = get("https://hn.algolia.com/api/v1/search_by_date"
            "?tags=story,author_whoishiring&query=who%20is%20hiring&hitsPerPage=1").json()
    hits = s.get("hits", [])
    if not hits:
        return []
    sid = hits[0]["objectID"]
    c = get(f"https://hn.algolia.com/api/v1/search?tags=comment,story_{sid}&hitsPerPage=600").json()
    out = []
    for h in c.get("hits", []):
        body = clean(h.get("comment_text"))
        if not body:
            continue
        parts = [p.strip() for p in body.split("|") if p.strip()]
        company = parts[0][:60] if parts else body[:60]
        title = parts[1][:80] if len(parts) > 1 else company
        # A one-word "title" like "Java" means the pipe-format guess failed.
        # Fall back to the first clause of the comment instead.
        if len(title.split()) < 2:
            m = re.search(r"(hiring|seeking|looking for)\s+(?:an?\s+)?([^.,;|]{6,70})",
                          body, re.I)
            title = m.group(2).strip() if m else body[:70]
        out.append(job("HN WhoIsHiring", title, company,
                       f"https://news.ycombinator.com/item?id={h['objectID']}",
                       " ".join(parts[2:4])[:80] if len(parts) > 2 else "",
                       body, h.get("created_at")))
    return out


def _greenhouse(c):
    d = get(f"https://boards-api.greenhouse.io/v1/boards/{c}/jobs?content=true").json()
    return [job(f"Greenhouse/{c}", j.get("title"), c, j.get("absolute_url"),
                (j.get("location") or {}).get("name", ""), j.get("content"),
                j.get("updated_at")) for j in d.get("jobs", [])]


def _lever(c):
    d = get(f"https://api.lever.co/v0/postings/{c}?mode=json").json()
    return [job(f"Lever/{c}", j.get("text"), c, j.get("hostedUrl"),
                (j.get("categories") or {}).get("location", ""),
                j.get("descriptionPlain") or j.get("description"),
                datetime.fromtimestamp(j.get("createdAt", 0) / 1000, timezone.utc).isoformat()
                if j.get("createdAt") else "") for j in d]


def _ashby(c):
    d = get(f"https://api.ashbyhq.com/posting-api/job-board/{c}").json()
    return [job(f"Ashby/{c}", j.get("title"), c, j.get("jobUrl"), j.get("location", ""),
                j.get("descriptionPlain", ""), j.get("publishedAt")) for j in d.get("jobs", [])]


def _workable(c):
    d = get(f"https://apply.workable.com/api/v1/widget/accounts/{c}?details=true").json()
    return [job(f"Workable/{c}", j.get("title"), c, j.get("url" ) or j.get("shortlink", ""),
                j.get("location", {}).get("city", "") if isinstance(j.get("location"), dict) else "",
                j.get("description", ""), j.get("published_on", ""))
            for j in d.get("jobs", [])]


def build_source_list():
    srcs = [
        ("RemoteOK", src_remoteok), ("Remotive", src_remotive),
        ("Arbeitnow", src_arbeitnow), ("Jobicy", src_jobicy),
        ("Himalayas", src_himalayas), ("WeWorkRemotely", src_weworkremotely),
        ("Djinni", src_djinni), ("HN WhoIsHiring", src_hn_whoishiring),
    ]
    for c in GREENHOUSE_COMPANIES:
        srcs.append((f"Greenhouse/{c}", lambda c=c: _greenhouse(c)))
    for c in LEVER_COMPANIES:
        srcs.append((f"Lever/{c}", lambda c=c: _lever(c)))
    for c in ASHBY_COMPANIES:
        srcs.append((f"Ashby/{c}", lambda c=c: _ashby(c)))
    for c in WORKABLE_COMPANIES:
        srcs.append((f"Workable/{c}", lambda c=c: _workable(c)))
    return srcs


# ═════════════════════════════════════════════════════════════════════════════
# 5. FILTER / SCORE / DEDUPE
# ═════════════════════════════════════════════════════════════════════════════

def haystack(j):
    return f"{j['title']} {j['tags']} {j['location']} {j['description']}".lower()


def region_ok(j):
    """Drop jobs explicitly locked to a region we're not targeting."""
    locks = REGION_LOCKS.get(REGION, [])
    h = f"{j['location']} {j['title']} {j['description'][:800]}".lower()
    return not any(x in h for x in locks)


def passes_filters(j):
    h = haystack(j)
    if not any(k in h for k in ALL_KEYWORDS):
        return False
    if any(x in h for x in EXCLUDE):
        return False
    if not region_ok(j):
        return False
    if LOCATION_MUST_MATCH_ANY:
        loc = f"{j['location']} {j['title']} {j['tags']}".lower()
        if not any(k in loc for k in LOCATION_MUST_MATCH_ANY):
            return False
    return True


def score(j):
    """Score against every track; the winning track becomes the job's label."""
    h, t = haystack(j), j["title"].lower()

    # A non-engineering title is disqualifying, full stop. Penalising after the
    # track multiplier was too weak: an "Office Assistant" at an e-commerce
    # agency still scored 39 on the x3.0 Magento track.
    if any(n in t for n in NEGATIVE_TITLE):
        return None, 0, []

    bonus, bhits = 0, []
    for kw, w in UNIVERSAL_BONUS.items():
        if kw in h:
            bonus += w * 2 if kw in t else w
            bhits.append(kw)

    best_track, best_score, best_hits = None, -999, []
    for name, cfg in TRACKS.items():
        core = cfg.get("core", [])
        if core and not any(c in h for c in core):
            continue  # peripheral words alone can't put a job in this track
        raw, hits = 0, []
        for kw, w in cfg["keywords"].items():
            if kw in h:
                raw += w * 2 if kw in t else w
                hits.append(kw)
        if raw == 0:
            continue
        total = (raw + bonus) * cfg["priority"]
        if total > best_score:
            best_track, best_score, best_hits = name, total, hits

    if best_track is None:
        return None, 0, []

    return best_track, round(best_score), best_hits + bhits[:4]


def effective_score(j):
    """Combine match quality with recency. A perfect match posted 5 weeks ago
    is worth less than a good match posted this morning."""
    a = age_days(j)
    decay = 1.0 if a <= 1 else 0.92 if a <= 3 else 0.80 if a <= 7 else \
            0.65 if a <= 14 else 0.45 if a <= 30 else 0.30
    return j["score"] * decay


def sort_jobs(jobs, mode):
    if mode == "date":
        key = lambda x: (list(TRACKS).index(x["track"]), age_days(x), -x["score"])
    elif mode == "score":
        key = lambda x: (list(TRACKS).index(x["track"]), -x["score"])
    else:  # smart — default
        key = lambda x: (list(TRACKS).index(x["track"]), -effective_score(x))
    return sorted(jobs, key=key)


def fingerprint(j):
    t = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", j["title"].lower())
    t = re.sub(r"[-–—,|].*$", "", t)
    return hashlib.sha1(
        re.sub(r"[^a-z0-9]", "", f"{j['company'].lower()}{t}").encode()).hexdigest()[:16]


def dedupe(jobs):
    seen, out, collapsed = set(), [], 0
    for j in jobs:
        if j["fingerprint"] in seen:
            collapsed += 1
            continue
        seen.add(j["fingerprint"])
        out.append(j)
    if collapsed:
        print(f"  (collapsed {collapsed} duplicate/near-duplicate postings)")
    return out


# ═════════════════════════════════════════════════════════════════════════════
# 6. OUTPUT
# ═════════════════════════════════════════════════════════════════════════════

TRACK_COLOR = {
    "Magento 2": "#b8460e", "PHP / Laravel": "#4a5cb8",
    "AI Automation": "#6b3fa0", "DevOps": "#1a7f4f",
}

HTML_TEMPLATE = """<!doctype html><meta charset="utf-8">
<title>Job matches — {date}</title>
<style>
 body{{font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
      max-width:1080px;margin:2rem auto;padding:0 1rem;color:#1a1a1a}}
 h1{{font-size:1.6rem;margin-bottom:.2rem}}
 h2{{font-size:1.1rem;margin:2rem 0 .7rem;padding-bottom:.3rem;border-bottom:2px solid #ddd}}
 .sub{{color:#666;margin-bottom:1rem;font-size:.9rem}}
 .job{{border:1px solid #e3e3e3;border-left:4px solid #ccc;border-radius:6px;
       padding:.85rem 1rem;margin-bottom:.6rem}}
 .job.hot{{background:#fffdf5;border-color:#e8c66a;border-left-color:#d99b0e}}
 .t{{font-weight:600;font-size:1.02rem}}
 .t a{{color:#0a58ca;text-decoration:none}} .t a:hover{{text-decoration:underline}}
 .meta{{color:#555;font-size:.85rem;margin:.25rem 0}}
 .badge{{display:inline-block;border-radius:4px;padding:1px 8px;font-size:.75rem;
         margin-right:.35rem;color:#fff}}
 .src{{background:#eef;color:#445}}
 .sc{{float:right;font-weight:700;font-size:1.05rem}}
 .kw{{color:#777;font-size:.78rem;margin-top:.3rem}}
</style>
<h1>{n} matches</h1>
<div class="sub">Generated {date} &middot; big number = rank score (match quality decayed by age) &middot; compare only <i>within</i> a track</div>
{body}
"""


def write_html(jobs, path="jobs.html"):
    blocks = []
    for track in TRACKS:
        group = [j for j in jobs if j["track"] == track]
        if not group:
            continue
        col = TRACK_COLOR.get(track, "#555")
        rows = [f'<h2 style="color:{col}">{html.escape(track)} &mdash; {len(group)}</h2>']
        for j in group:
            hot = "hot" if j["score"] >= 40 else ""
            rows.append(f"""<div class="job {hot}" style="border-left-color:{col}">
  <span class="sc" style="color:{col}">{round(effective_score(j))}<span style="font-size:.62rem;color:#999;font-weight:400"> / raw {j['score']}</span></span>
  <div class="t"><a href="{html.escape(j['url'])}" target="_blank">{html.escape(j['title'])}</a></div>
  <div class="meta"><b>{html.escape(j['company'])}</b> &middot; {html.escape(j['location'] or 'n/a')} &middot; <b style="color:{'#c0392b' if age_days(j) <= 2 else '#666'}">{'today' if age_days(j)==0 else age_label(j)+' ago'}</b></div>
  <span class="badge src">{html.escape(j['source'])}</span>
  <div class="kw">{html.escape(', '.join(j['hits'][:10]))}</div>
</div>""")
        blocks.append("\n".join(rows))
    Path(path).write_text(HTML_TEMPLATE.format(
        n=len(jobs), date=datetime.now().strftime("%Y-%m-%d %H:%M"),
        body="\n".join(blocks) or "<p>Nothing new.</p>"), encoding="utf-8")
    return path


def write_csv(jobs, path="jobs.csv"):
    cols = ["track", "score", "age", "title", "company", "location", "source", "posted", "url"]
    for j in jobs:
        j["age"] = age_label(j)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(jobs)
    return path


def write_worklist(jobs, path="worklist.csv"):
    """A ready-to-work queue for whoever is doing the applying.
    Opens directly in Google Sheets or Excel; the blank columns get filled in."""
    cols = ["Priority", "Track", "Rank", "Age", "Role", "Company", "Source",
            "Link", "STATUS", "Date applied", "Applied via", "Follow-up sent", "Notes"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        n = 0
        for track in TRACKS:
            for j in [x for x in jobs if x["track"] == track]:
                n += 1
                urgent = "APPLY TODAY" if (track == "Magento 2" or
                                           round(effective_score(j)) >= 85) else ""
                w.writerow([urgent or f"{n}", track, round(effective_score(j)),
                            age_label(j), j["title"], j["company"], j["source"],
                            j["url"], "Not started", "", "", "", ""])
    return path


def load_seen():
    if STATE_FILE.exists():
        try:
            return set(json.loads(STATE_FILE.read_text()))
        except Exception:
            return set()
    return set()


def save_seen(fps):
    STATE_FILE.write_text(json.dumps(sorted(fps)))


# ═════════════════════════════════════════════════════════════════════════════
# 7. MAIN
# ═════════════════════════════════════════════════════════════════════════════

def preflight():
    import ssl
    try:
        requests.get("https://www.arbeitnow.com/api/job-board-api",
                     headers=HEADERS, timeout=15)
        return
    except Exception as e:
        lib = ssl.OPENSSL_VERSION
        print("\n" + "=" * 68)
        print("  HTTPS is failing on this machine — not the job boards.")
        print("=" * 68)
        print(f"  Error   : {type(e).__name__}\n  Your SSL: {lib}")
        if "LibreSSL" in lib:
            print("\n  Fix:  pip3 install 'urllib3<2'")
        else:
            print("\n  VPN off? Firewall? Test:  curl -sI https://remotive.com")
        print("=" * 68 + "\n")
        sys.exit(1)


def check_ats(spec):
    kind, _, token = spec.partition(":")
    fn = {"greenhouse": _greenhouse, "lever": _lever,
          "ashby": _ashby, "workable": _workable}.get(kind.lower())
    if not fn:
        sys.exit("Use: --check-ats greenhouse:TOKEN | lever:TOKEN | ashby:TOKEN | workable:TOKEN")
    try:
        n = len(fn(token))
        print(f"OK — '{token}' is a valid {kind} board with {n} open jobs.")
        print(f"Add it to {kind.upper()}_COMPANIES at the top of this file.")
    except Exception as e:
        print(f"No — '{token}' is not a {kind} board ({type(e).__name__}).")


def main():
    ap = argparse.ArgumentParser(description="Multi-track job aggregator")
    ap.add_argument("--all", action="store_true", help="include already-seen jobs")
    ap.add_argument("--track", help="magento | php | ai | devops")
    ap.add_argument("--min-score", type=int, default=0)
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--check-ats", help="e.g. lever:acme")
    ap.add_argument("--sort", default="smart", choices=["smart", "date", "score"],
                    help="smart = match quality decayed by age (default)")
    ap.add_argument("--region", default="us", choices=["us", "eu", "any"],
                    help="drop jobs locked to other regions (default: us)")
    ap.add_argument("--per-track", type=int, default=25,
                    help="max results per track (default 25)")
    ap.add_argument("--max-age", type=int, default=0,
                    help="only jobs posted within N days (0 = no limit)")
    args = ap.parse_args()

    if args.reset:
        STATE_FILE.unlink(missing_ok=True)
        print("Seen-job history cleared.")
        return
    if args.check_ats:
        return check_ats(args.check_ats)

    global REGION
    REGION = args.region

    preflight()
    sources = build_source_list()
    print(f"Fetching {len(sources)} sources...\n")

    raw = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(fn): name for name, fn in sources}
        for fut in as_completed(futures):
            name = futures[fut]
            try:
                got = fut.result()
                raw.extend(got)
                print(f"  [ok]   {name:<30} {len(got):>4} jobs")
            except Exception as e:
                print(f"  [fail] {name:<30} {type(e).__name__}: {str(e)[:45]}")

    print(f"\nPulled {len(raw)} postings total.")

    wanted = None
    if args.track:
        k = args.track.lower()
        wanted = next((t for t in TRACKS if k in t.lower()
                       or (k == "ai" and "AI" in t) or (k == "php" and "PHP" in t)), None)
        if not wanted:
            sys.exit(f"Unknown track. Choose from: {', '.join(TRACKS)}")

    matched = []
    for j in raw:
        if not passes_filters(j):
            continue
        track, s, hits = score(j)
        if track is None or s < max(args.min_score, 1):
            continue
        if wanted and track != wanted:
            continue
        j.update(track=track, score=s, hits=hits, fingerprint=fingerprint(j))
        matched.append(j)

    if args.max_age:
        matched = [j for j in matched if age_days(j) <= args.max_age]

    matched = dedupe(matched)
    matched = sort_jobs(matched, args.sort)

    seen = load_seen()
    fresh = [j for j in matched if j["fingerprint"] not in seen]
    show = matched if args.all else fresh
    save_seen(seen | {j["fingerprint"] for j in matched})

    capped = []
    for track in TRACKS:
        capped += [j for j in show if j["track"] == track][:args.per_track]
    show = capped

    print(f"{len(matched)} match your tracks — {len(fresh)} NEW. "
          f"Region={REGION}, sort={args.sort}, top {args.per_track}/track.\n")
    for track in TRACKS:
        group = [j for j in show if j["track"] == track]
        if not group:
            continue
        print(f"── {track}  ({len(group)}) " + "─" * max(4, 46 - len(track)))
        for j in group[:12]:
            print(f"  [{round(effective_score(j)):>3}] {age_label(j):>5}  "
                  f"{j['title'][:46]:<46} | {j['company'][:18]}")
            print(f"                {j['url']}")
        print()

    if show:
        print(f"Wrote {write_html(show)}, {write_csv(show)} and "
              f"{write_worklist(show)}  <- hand this one over")
    else:
        print("Nothing new. Freshness is the whole game — run again tomorrow.")


if __name__ == "__main__":
    main()
