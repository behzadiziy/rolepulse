"""Job filtering rules. Every check returns a human-readable reason, or None when the job passes.

All rules are deliberately conservative about *what counts as a requirement*: a phrase must be
stated as a requirement (not "a plus", not "employee well-being") before a job is excluded.
Excluded jobs land in the "Excluded" sheet tab with their reasons, so false positives are visible.
"""
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

MAX_AGE_DAYS = 30

# --------------------------------------------------------------------------------------------
# Job record shared by the filters and the sheet sync
# --------------------------------------------------------------------------------------------


@dataclass
class Job:
    job_id: str
    title: str
    company: str
    job_url: str = ""
    posted_date: Optional[date] = None
    date_source: str = "unknown"
    locations: List[str] = field(default_factory=list)
    location_type: str = ""
    employment_types: List[str] = field(default_factory=list)
    description: str = ""
    skills: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    scraped_date: str = ""


# --------------------------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def split_sentences(text: str) -> List[str]:
    """Split description text into sentences / bullet lines."""
    parts = re.split(r"(?<=[.!?;])\s+|\n+|\s+[•·]\s+", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def _any(patterns: Iterable[str], text: str) -> Optional[re.Match]:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match
    return None


def _snippet(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------------------------
# Duplicate key
# --------------------------------------------------------------------------------------------


def dedup_key(company: str, title: str) -> str:
    """Same company + same title = same job. Ignores case, punctuation and RemoteYeah's "Remote " prefix."""

    def clean(value: str) -> str:
        value = _norm(value)
        value = re.sub(r"[^\w]+", " ", value)
        return " ".join(value.split())

    title_clean = clean(title)
    if title_clean.startswith("remote "):
        title_clean = title_clean[len("remote "):]
    return f"{clean(company)}|{title_clean}"


# --------------------------------------------------------------------------------------------
# 1. Location
# --------------------------------------------------------------------------------------------

ALLOWED_LOCATIONS = {
    "worldwide",
    "anywhere",
    "global",
    "united states",
    "united states of america",
    "usa",
    "us",
    "u.s.",
    "north america",
}

US_STATES = [
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
    "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky",
    "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi",
    "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico",
    "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania",
    "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont",
    "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming", "District of Columbia",
]
_STATE_RE = re.compile(r"\b(" + "|".join(re.escape(s) for s in sorted(US_STATES, key=len, reverse=True)) + r")\b")

# Non-US regions that, when named in the *title*, restrict who can apply ("- Remote, Latin America").
# Ambiguous words (Georgia, Jordan, Java, Turkey-as-word...) are intentionally left out.
_TITLE_REGIONS = [
    "latam", "latin america", "south america", "central america", "europe", "european union", "eu",
    "emea", "apac", "asia", "africa", "middle east", "uk", "united kingdom", "canada", "mexico",
    "brazil", "argentina", "colombia", "chile", "peru", "india", "pakistan", "philippines",
    "vietnam", "viet nam", "indonesia", "malaysia", "singapore", "australia", "new zealand",
    "germany", "france", "spain", "portugal", "italy", "netherlands", "poland", "romania",
    "ukraine", "czech republic", "slovakia", "bulgaria", "serbia", "croatia", "ireland",
    "sweden", "norway", "denmark", "finland", "switzerland", "austria", "belgium", "israel",
    "nigeria", "kenya", "egypt", "south africa", "japan", "korea", "china", "taiwan", "dach",
    "nordics", "benelux", "cet", "cest",
]
_TITLE_REGION_RE = re.compile(r"\b(" + "|".join(re.escape(r) for r in sorted(_TITLE_REGIONS, key=len, reverse=True)) + r")\b", re.IGNORECASE)
_TITLE_US_RE = re.compile(r"\b(us|usa|u\.s\.|united states|the americas|north america|worldwide|anywhere|global)\b", re.IGNORECASE)

# "...or fully remote" style escape hatches that make hybrid/on-site wording optional.
_REMOTE_ALTERNATIVE = (
    r"\bor\s+(?:fully\s+|100%\s+|completely\s+)?remote(?:ly)?\b|\bremote\s+option\b"
    r"|\bfully\s+remote\s+(?:is\s+)?(?:also\s+)?(?:possible|available|an option)\b"
    r"|\bremote\s*(?:/|or)\s*hybrid\b|\bhybrid\s*/\s*remote\b"
)

_HYBRID_PATTERNS = [
    r"\bhybrid[\s-]+(?:work(?:ing)?|role|position|model|schedule|arrangement|setup|set-up|basis|policy|office|opportunity|job|mode|workplace|remote)\b",
    r"\bhybrid\s*\(",
    r"\b(?:is|be|are)\s+(?:an?\s+)?hybrid\b",
    r"\bhybrid\s+(?:in|from|near|at)\s+(?!the\s+cloud)\w+",
]
_ONSITE_PATTERNS = [
    r"\b(?:is|be|are)\s+(?:an?\s+|fully\s+|100%\s+)?(?:on[- ]?site|in[- ]office|in[- ]person)\b",
    r"\b(?:on[- ]?site|in[- ]office|in[- ]person)\s+(?:role|position|job|work|only|requirement|presence|attendance)\b",
    r"\b\d+\s*(?:-\s*\d+\s*)?days?\s*(?:a|per|/|each)\s*week\s*(?:in|at|from)\s*(?:the|our)?\s*office\b",
    r"\bmust\s+(?:work|be|report)\s+(?:on[- ]?site|in[- ]office|in\s+(?:the|our)\s+office|in\s+person)\b",
    r"\brelocation\s+(?:is\s+)?(?:required|mandatory)\b|\bmust\s+(?:be\s+willing\s+to\s+)?relocate\b",
]
_NEGATIVE_HIRING = r"\b(?:cannot|can't|can\s+not|unable\s+to|not\s+able\s+to|do\s+not|don't|are\s+not|aren't|not\s+currently|will\s+not|won't|excluding|except|with\s+the\s+exception\s+of|other\s+than|outside\s+of)\b"
# Illinois is named as a place the company will NOT hire.
_ILLINOIS_EXCLUDED = [
    r"\b(?:cannot|can't|can\s+not|unable\s+to|not\s+able\s+to|do\s+not|don't|are\s+not|aren't|not\s+currently|will\s+not|won't)\s+(?:[\w-]+\s+){0,4}?(?:hire|hiring|employ|accept|consider|support)\w*\b[^.]*\b(?:Illinois|IL)\b",
    r"\b(?:except|excluding|with\s+the\s+exception\s+of|other\s+than|outside\s+of)\b[^.]{0,120}\b(?:Illinois|IL)\b",
]
# A sentence that limits hiring to the states it names (pay-transparency lines do not match).
_STATE_RESTRICTION = [
    r"\bresid(?:e|ing|ents?)\s+(?:in|of|within)\b",
    r"\bmust\s+(?:be\s+)?(?:located|based|living|live)\s+in\b",
    r"\b(?:located|based|living)\s+in\s+(?:one\s+of\s+)?the\s+following\b",
    r"\bfollowing\s+(?:us\s+|u\.s\.\s+)?states\b",
    r"\bcurrently\s+(?:only\s+)?(?:hiring|accepting|considering)\s+(?:[\w-]+\s+){0,3}?(?:in|from)\b",
    r"\bopen\s+(?:only\s+)?to\s+(?:candidates|applicants)\s+(?:[\w-]+\s+){0,2}?(?:in|from)\b",
    r"\bonly\b[^.]*\b(?:hire|hiring|candidates|applicants|located|based)\b|\b(?:hire|hiring|candidates|applicants|located|based)\b[^.]*\bonly\b",
]


def check_location(job: Job) -> Optional[str]:
    """Keep only fully remote jobs open to the United States or worldwide (and not excluding Illinois)."""
    location_type = (job.location_type or "").strip().upper()
    if location_type and location_type != "TELECOMMUTE":
        return f"Not remote (jobLocationType={job.location_type})"

    locations = [loc.strip() for loc in job.locations if loc and loc.strip()]
    if not locations:
        return "Location requirement not stated"
    if not any(_norm(loc) in ALLOWED_LOCATIONS for loc in locations):
        return f"Location restricted to: {', '.join(locations)}"

    title = job.title or ""
    title_region = _TITLE_REGION_RE.search(title)
    if title_region and not _TITLE_US_RE.search(title):
        return f"Title restricts region: {title_region.group(0)}"
    if re.search(r"\b(on[- ]?site|hybrid|in[- ]office)\b", title, re.IGNORECASE) and not re.search(r"\bor\s+remote\b", title, re.IGNORECASE):
        return f"Title says on-site/hybrid: {_snippet(title)}"

    for sentence in split_sentences(job.description):
        if re.search(_REMOTE_ALTERNATIVE, sentence, re.IGNORECASE):
            continue
        if _any(_HYBRID_PATTERNS, sentence):
            return f"Hybrid: \"{_snippet(sentence)}\""
        if _any(_ONSITE_PATTERNS, sentence):
            return f"On-site: \"{_snippet(sentence)}\""

    for sentence in split_sentences(job.description):
        states = set(_STATE_RE.findall(sentence))
        if not states:
            continue
        mentions_illinois = "Illinois" in states or re.search(r"\bIL\b", sentence) is not None
        if re.search(_NEGATIVE_HIRING, sentence, re.IGNORECASE):
            if mentions_illinois and _any(_ILLINOIS_EXCLUDED, sentence):
                return f"Cannot hire in Illinois: \"{_snippet(sentence)}\""
            continue
        if _any(_STATE_RESTRICTION, sentence) and not mentions_illinois:
            return f"Limited to US states without Illinois: {', '.join(sorted(states))}"
    return None


# --------------------------------------------------------------------------------------------
# 2. Language
# --------------------------------------------------------------------------------------------

LANGUAGES = [
    "German", "French", "Spanish", "Portuguese", "Mandarin", "Chinese", "Cantonese", "Russian",
    "Japanese", "Korean", "Italian", "Dutch", "Polish", "Arabic", "Hebrew", "Turkish", "Hindi",
    "Vietnamese", "Thai", "Indonesian", "Bahasa", "Ukrainian", "Czech", "Slovak", "Swedish",
    "Norwegian", "Danish", "Finnish", "Greek", "Hungarian", "Romanian", "Bulgarian", "Serbian",
    "Croatian", "Tagalog", "Filipino", "Malay", "Persian", "Farsi", "Urdu", "Bengali", "Tamil",
    "Lithuanian", "Latvian", "Estonian", "Slovenian", "Catalan", "Kazakh", "Uzbek", "Armenian",
    "Azerbaijani", "Deutsch", "Français", "Español",
]
# Capitalised (or ALL-CAPS) only, so the verb "polish" or "thai food" style noise is not matched.
_LANGUAGE_RE = re.compile(r"\b(" + "|".join(f"{lang}|{lang.upper()}" for lang in LANGUAGES) + r")\b")
_LANGUAGE_REQUIRED = r"\b(?:fluent|fluency|fluently|native|proficien\w*|bilingual|business[- ](?:level|fluent)|working\s+(?:level|proficiency)|professional\s+(?:level|working)|c1|c2|b2|speak(?:s|ing|er|ers)?|spoken|written|verbal|command\s+of|mother\s+tongue|required|mandatory|must|essential)\b"
_LANGUAGE_OPTIONAL = r"\b(?:plus|nice[\s-]to[\s-]have|bonus|preferred|preferably|advantage\w*|desir\w+|beneficial|asset|ideally|would\s+be\s+great|optional|not\s+required)\b"
_LANGUAGE_MARKET = r"-?speaking\s+(?:markets?|countries|regions?|clients?|customers?|users?|audiences?|teams?\s+across)"

# Description written in another language => that language is needed for the job.
_STOPWORDS = {
    "English": {"the", "and", "to", "of", "with", "for", "you", "we", "our", "is", "in", "are", "will", "your", "on"},
    "French": {"le", "la", "les", "des", "et", "vous", "nous", "pour", "avec", "une", "du", "est", "dans", "sur", "au"},
    "Spanish": {"el", "los", "las", "y", "para", "con", "una", "del", "que", "por", "es", "en", "su", "como", "al"},
    "German": {"der", "die", "das", "und", "mit", "für", "wir", "sie", "ein", "eine", "ist", "zu", "von", "auf", "bei"},
    "Portuguese": {"os", "as", "e", "para", "com", "uma", "do", "da", "que", "não", "você", "em", "no", "na", "dos"},
}


def detect_description_language(text: str) -> Optional[str]:
    words = re.findall(r"[a-zà-ÿ]+", (text or "").lower())
    if len(words) < 40:
        return None
    scores = {lang: sum(1 for w in words if w in stops) for lang, stops in _STOPWORDS.items()}
    best = max(scores, key=scores.get)
    if best != "English" and scores[best] >= 15 and scores[best] > 1.5 * scores["English"]:
        return best
    return None


def check_language(job: Job) -> Optional[str]:
    """Exclude jobs that require fluency in a language other than English."""
    title = job.title or ""
    title_lang = _LANGUAGE_RE.search(title)
    if title_lang and re.search(r"\b(speaking|speaker|fluent|native|bilingual)\b", title, re.IGNORECASE):
        return f"Requires {title_lang.group(0).title()} (title)"

    for sentence in split_sentences(job.description):
        for match in _LANGUAGE_RE.finditer(sentence):
            if re.search(re.escape(match.group(0)) + _LANGUAGE_MARKET, sentence, re.IGNORECASE):
                continue
            # Sentence-initial verb, e.g. "Polish the UI and ..."
            if match.start() == 0 and re.match(r"\s+(?:the|a|an|our|your|their|up|off|existing)\b", sentence[match.end():], re.IGNORECASE):
                continue
            if re.search(_LANGUAGE_OPTIONAL, sentence, re.IGNORECASE):
                break
            if re.search(_LANGUAGE_REQUIRED, sentence, re.IGNORECASE):
                return f"Requires {match.group(0).title()}: \"{_snippet(sentence)}\""

    written_in = detect_description_language(job.description)
    if written_in:
        return f"Description written in {written_in}"
    return None


# --------------------------------------------------------------------------------------------
# 3. Employment type
# --------------------------------------------------------------------------------------------

_W2_RE = r"\bW[-\s]?2\b"
_W2_ALTERNATIVE = r"\b(?:1099|c2c|corp[-\s]to[-\s]corp|c[-\s]to[-\s]c|independent\s+contractor)\b"
_W2_ONLY = r"\bw[-\s]?2\s+only\b|\bonly\s+w[-\s]?2\b|\bno\s+(?:\w+\s+)?(?:c2c|1099|corp[-\s]to[-\s]corp)\b|\bmust\s+be\s+(?:on\s+)?w[-\s]?2\b"
_DIRECT_HIRE = [
    r"\bdirect[-\s]hire\b",
    r"\bperm(?:anent)?[-\s]hire\b",
    r"\bpermanent\s+(?:full[-\s]time\s+)?(?:position|role|employment|employee|job|placement|opportunity|contract)\b",
]
_DIRECT_HIRE_OPTIONAL = r"\b(?:potential|possible|possibility|option\s+to|opportunity\s+(?:for|to)|could|may|might|convert\w*|conversion|contract[-\s]to[-\s](?:hire|perm\w*)|temp[-\s]to[-\s](?:hire|perm\w*)|eventual\w*|future)\b"
# "employee benefits", "employee well-being", "employee stock options" etc. describe perks, not the hire type.
_NOT_HIRE_TYPE = r"(?![\s-]+(?:benefits?|well[\s-]?being|wellness|stock|assistance|perks?|discounts?|referrals?|resource|engagement|experience|ownership|handbook|programs?|recognition|development|satisfaction|retention|count))"
_EMPLOYEE = [
    r"\b(?:full[-\s]time|part[-\s]time|salaried|permanent|w[-\s]?2|regular|direct)\s+employee" + _NOT_HIRE_TYPE + r"\b",
    r"\bas\s+an?\s+(?:[\w-]+\s+){0,2}employee" + _NOT_HIRE_TYPE + r"\b",
    r"\bemployee\s+(?:position|role|status|classification)\b",
    r"\bemployment\s+type\s*:?\s*employee\b",
]
_EMPLOYMENT_TYPE_EXCLUDED = ("PERMANENT", "EMPLOYEE", "W2", "W-2", "DIRECT")


def check_employment(job: Job) -> Optional[str]:
    """Exclude explicit W2 / employee / direct-hire / permanent-hire jobs. "Full-time" alone is fine."""
    for value in job.employment_types:
        upper = str(value).upper()
        if any(token in upper for token in _EMPLOYMENT_TYPE_EXCLUDED):
            return f"Employment type: {value}"

    for sentence in split_sentences(job.description) + [job.title or ""]:
        if re.search(_W2_RE, sentence, re.IGNORECASE):
            if re.search(_W2_ONLY, sentence, re.IGNORECASE) or not re.search(_W2_ALTERNATIVE, sentence, re.IGNORECASE):
                return f"W2: \"{_snippet(sentence)}\""
        if _any(_DIRECT_HIRE, sentence) and not re.search(_DIRECT_HIRE_OPTIONAL, sentence, re.IGNORECASE):
            return f"Direct/permanent hire: \"{_snippet(sentence)}\""
        if _any(_EMPLOYEE, sentence):
            return f"Employee: \"{_snippet(sentence)}\""
    return None


# --------------------------------------------------------------------------------------------
# 4. Age
# --------------------------------------------------------------------------------------------


def age_in_days(posted: Optional[date], today: date) -> Optional[int]:
    return None if posted is None else (today - posted).days


def check_age(job: Job, today: date, max_age_days: int = MAX_AGE_DAYS) -> Optional[str]:
    age = age_in_days(job.posted_date, today)
    if age is None:
        return "Posted date unknown"
    if age > max_age_days:
        return f"Posted {age} days ago (more than {max_age_days})"
    return None


# --------------------------------------------------------------------------------------------
# Category routing (fixes the "ai" substring bug: "paid", "blockchain", "domain", "Taiwan")
# --------------------------------------------------------------------------------------------

CATEGORY_KEYWORDS: Dict[str, List[str]] = {
    "Magento": ["magento"],
    "PHP/Laravel": ["php", "laravel"],
    "DevOps": ["devops"],
    "AI": ["ai", "ai automation", "artificial intelligence", "machine learning"],
}


def _keyword_re(keyword: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])" + re.escape(keyword.lower()) + r"(?![a-z0-9])")


_CATEGORY_RES = {tab: [_keyword_re(k) for k in kws] for tab, kws in CATEGORY_KEYWORDS.items()}


def route_categories(title: str, skills: Sequence[str]) -> List[str]:
    """Return the tabs whose keywords appear as whole words in the title or skill list."""
    haystacks = [_norm(title)] + [_norm(s) for s in skills]
    return [
        tab
        for tab, patterns in _CATEGORY_RES.items()
        if any(p.search(h) for p in patterns for h in haystacks)
    ]


# --------------------------------------------------------------------------------------------
# All filters together
# --------------------------------------------------------------------------------------------


def evaluate(job: Job, today: date) -> List[str]:
    """Return every reason the job should be excluded (empty list = keep)."""
    reasons = []
    for check in (check_location, check_language, check_employment):
        reason = check(job)
        if reason:
            reasons.append(reason)
    age_reason = check_age(job, today)
    if age_reason:
        reasons.append(age_reason)
    return reasons


def pick_newest(jobs: Sequence[Job]) -> Tuple[Job, List[Job]]:
    """Return (newest, older_copies). Unknown dates sort oldest; ties keep the highest URL suffix."""

    def sort_key(job: Job):
        suffix = re.search(r"-(\d+)$", job.job_id or "")
        return (job.posted_date or date.min, int(suffix.group(1)) if suffix else 0, job.job_id)

    ordered = sorted(jobs, key=sort_key, reverse=True)
    return ordered[0], ordered[1:]
