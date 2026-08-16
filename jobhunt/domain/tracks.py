"""Career tracks, keyword weights and hard filters.

This is the tuning surface of the crawler — edit this file to change what
counts as a match. It is pure data with no I/O, which is what makes the
scoring logic testable in isolation.

Each track defines:
  priority  multiplies the raw keyword score; higher = ranked above other tracks
  core      at least one of these must appear or the track does not apply at all
  keywords  keyword -> weight; a hit in the *title* counts double
"""

TRACKS: dict[str, dict] = {
    "Magento 2": {
        "priority": 3.0,
        # Body matching stays on: Magento roles are rare enough that recall
        # matters more than precision, and a Magento mention in a description
        # is a genuine signal rather than boilerplate.
        "core_in_title": False,
        # Without the core gate, "product catalog" or "shopify plus" alone
        # leaked unrelated e-commerce roles into the top-priority track.
        "core": [
            "magento", "magento 2", "magento2", "adobe commerce",
            "mage-os", "openmage", "hyva", "hyvä",
        ],
        "keywords": {
            "magento": 6, "magento 2": 8, "adobe commerce": 7, "magento2": 8,
            "mage-os": 6, "openmage": 5, "hyva": 5, "hyvä": 5,
            "luma": 3, "vehicle fitment": 4, "product catalog": 2,
            "bigcommerce": 2, "shopware": 3, "shopify plus": 2,
        },
    },
    "PHP / Laravel": {
        "priority": 2.0,
        # Body matching stays on for the same reason as Magento — these roles
        # are scarce and a missed match costs more than a loose one.
        "core_in_title": False,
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
        # Body text is useless here: every tech company name-drops AI in its
        # boilerplate, which put 72% noise in this track. The core terms must
        # appear in the TITLE. Trailing/leading spaces in "ai " and " ml " are
        # load-bearing — without them they match inside "said" and "html".
        "core_in_title": True,
        "core": [
            "ai ", "ai/", "ai,", "ai-", "(ai", "a.i.",
            "llm", "rag", "langchain", "n8n", "agentic", "automation",
            "machine learning", " ml ", "ml/", "artificial intelligence",
            "genai", "nlp", "prompt engineer", "vector database",
        ],
        # Roles that match a core keyword (often "automation") but are
        # clearly not AI/ML engineering positions.
        "negative_title": [
            "financial analyst", "account executive", "partnerships manager",
            "revenue enablement", "sales engineer", "qa engineer",
            "quality assurance", "product manager", "product designer",
            "solutions consultant", "forward deployed",
        ],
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
        # Same problem as AI Automation — 58% of this track was noise picked up
        # from stack lists in job descriptions.
        "core_in_title": True,
        "core": [
            "devops", "dev ops", "kubernetes", "k8s", "terraform", "sre",
            "site reliability", "platform engineer", "infrastructure",
            "cloud engineer", "cloud architect", "ci/cd", "ansible",
            "systems engineer", "it operations",
        ],
        # Roles that matched via description keywords (docker, aws, etc.)
        # but are clearly not DevOps/SRE positions.
        "negative_title": [
            "react native", "mobile engineer", "mobile developer",
            "frontend engineer", "front-end engineer", "front end engineer",
            "vue", "angular", "ios engineer", "android engineer",
            "ios developer", "android developer",
            "java developer", "ruby", "fullstack", "full-stack", "full stack",
            "data analyst", "data entry", "financial",
        ],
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

TRACK_ORDER: list[str] = list(TRACKS)

TRACK_COLOR = {
    "Magento 2": "#b8460e",
    "PHP / Laravel": "#4a5cb8",
    "AI Automation": "#6b3fa0",
    "DevOps": "#1a7f4f",
}

# Applied on top of every track's raw score.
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

# Jobs explicitly locked to a region we are not targeting get dropped.
REGION_LOCKS = {
    "us": [
        "ukraine only", "poland only", "eu only", "eea only",
        "must reside in ukraine", "must be located in europe",
        "india only", "philippines only", "latam only", "brazil only",
        "uk only", "germany only", "canada only", "australia only",
        "must be based in the eu", "eu residents only",
    ],
    "eu": [
        "us only", "usa only", "united states only", "us citizens only",
        "must be located in the us", "us residents only",
    ],
    "any": [],
}

# Instant disqualifiers, matched anywhere in the job text.
EXCLUDE = [
    "unpaid", "internship", "intern ", "commission only",
    "wordpress only", "must be us citizen", "security clearance",
    "on-site only", "onsite only", "hybrid only", "no remote",
    "praktikum", "pflichtpraktikum", "werkstudent", "ausbildung",
    "minijob", "duales studium", "trainee-programm", "schülerpraktikum",
]

# Common German job-title gender markers that indicate DACH-region roles.
# Used by the region filter to catch German-language postings when targeting US.
DACH_TITLE_MARKERS = [
    "(m/w/d)", "(w/m/d)", "(m/f/d)", "(f/m/d)", "(m/w/x)", "(w/m/x)",
    "(d/f/m)", "(all genders)", "(m/f/x)", "(gn)",
]

# Non-engineering titles. Disqualifying outright rather than penalised:
# a penalty applied after the track priority multiplier is too weak to matter.
# An "Office Assistant" at an e-commerce agency still scored 39 on the x3.0
# Magento track before this was made a hard reject.
NEGATIVE_TITLE = [
    "assistant", "coordinator", "recruiter", "sales", "account manager",
    "customer support", "customer success", "marketing", "content writer",
    "copywriter", "video editor", "graphic designer", "seo specialist",
    "virtual assistant", "bookkeeper", "accountant", "data entry",
    "scrum master", "project manager", "business analyst",
    # People / comms / legal roles that kept surfacing on the AI track because
    # their descriptions mention AI tooling.
    "social media", "content manager", "community manager",
    "hr ", "human resources", "people ops", "talent", "employee relations",
    "office manager", "executive assistant", "coach", "recruiting",
    "paralegal", "legal counsel", "specialist, employee", "director, analyst",
    "market expert", "vendor market",
]

# Boards that stamp postings with their own crawl time rather than the
# employer's publication date. Arbeitnow reports ~99% of jobs as posted today,
# Himalayas 100%, HN 93% — so a "0 days old" job from these is unverifiable,
# not fresh. Used to mark date accuracy rather than to drop anything.
UNRELIABLE_DATE_SOURCES = frozenset({"Arbeitnow", "Himalayas", "HN WhoIsHiring"})

# Every keyword across every track — used as the cheap first-pass relevance gate.
ALL_KEYWORDS: set[str] = set()
for _track in TRACKS.values():
    ALL_KEYWORDS.update(_track["keywords"])


def resolve_track(name: str) -> str | None:
    """Map a CLI shorthand ('magento', 'php', 'ai', 'devops') to a track key."""
    key = (name or "").strip().lower()
    if not key:
        return None
    for track in TRACKS:
        if key in track.lower():
            return track
    aliases = {"ai": "AI Automation", "php": "PHP / Laravel", "laravel": "PHP / Laravel"}
    return aliases.get(key)
