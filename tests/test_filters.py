from datetime import date, datetime, timezone

import pytest

from remoteyeah.dates import parse_relative, parse_sheet_date, resolve_posted_date
from remoteyeah.filters import (
    Job,
    check_age,
    check_employment,
    check_language,
    check_location,
    dedup_key,
    evaluate,
    pick_newest,
    route_categories,
)

TODAY = date(2026, 11, 19)
NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


def job(**kwargs) -> Job:
    defaults = dict(
        job_id="remote-devops-engineer-acme",
        title="Remote DevOps Engineer",
        company="Acme",
        posted_date=date(2026, 11, 10),
        locations=["United States"],
        location_type="TELECOMMUTE",
        employment_types=["FULL_TIME"],
        description="We build things. You will automate infrastructure.",
        skills=["AWS", "Terraform"],
    )
    defaults.update(kwargs)
    return Job(**defaults)


# --------------------------------------------------------------------------- dates


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Posted 1 month ago", date(2026, 10, 20)),
        ("3 weeks ago", date(2026, 10, 29)),
        ("Posted 7 hours ago", date(2026, 11, 19)),
        ("Posted 2 days ago", date(2026, 11, 17)),
        ("Posted a year ago", date(2025, 11, 19)),
        ("Posted an hour ago", date(2026, 11, 19)),
        ("Posted yesterday", date(2026, 11, 18)),
        ("Posted just now", date(2026, 11, 19)),
        ("Recent", None),
        ("", None),
    ],
)
def test_parse_relative(text, expected):
    assert parse_relative(text, NOW) == expected


def test_resolve_prefers_exact_date_over_relative_text():
    assert resolve_posted_date("2026-07-06T14:31:19+00:00", "4 months ago", NOW) == (date(2026, 7, 6), "datePosted")
    assert resolve_posted_date("", "3 weeks ago", NOW) == (date(2026, 10, 29), "relative")
    assert resolve_posted_date(None, "Recent", NOW) == (None, "unknown")


def test_parse_sheet_date_formats():
    assert parse_sheet_date("2026-06-15") == date(2026, 6, 15)
    assert parse_sheet_date("6/15/2026") == date(2026, 6, 15)
    assert parse_sheet_date(46188) == date(2026, 6, 15)  # Sheets serial number
    assert parse_sheet_date("") is None
    assert parse_sheet_date("not a date") is None


# --------------------------------------------------------------------------- 1. location


@pytest.mark.parametrize(
    "locations",
    [["United States"], ["Worldwide"], ["Anywhere"], ["Canada", "United States"], ["North America", "Canada", "United States"]],
)
def test_location_allowed(locations):
    assert check_location(job(locations=locations)) is None


@pytest.mark.parametrize(
    "locations",
    [["Latin America", "Mexico"], ["Canada"], ["Europe"], ["United Kingdom"], ["Brazil", "Colombia"], ["Philippines"]],
)
def test_location_other_regions_excluded(locations):
    assert check_location(job(locations=locations)).startswith("Location restricted to")


def test_location_missing_or_not_remote():
    assert check_location(job(locations=[])) == "Location requirement not stated"
    assert "Not remote" in check_location(job(location_type="ONSITE"))


@pytest.mark.parametrize(
    "title",
    [
        "Remote DevOps Engineer - Remote, Latin America",
        "Remote Senior DevOps Engineer - LATAM",
        "Remote Devops Engineer (UK)",
        "Remote Staff DevOps Engineer - Europe",
        "Remote Senior Backend PHP Developer - Onsite or remote within the EU",
        "Remote Staff Python Engineer (Full remote France)",
    ],
)
def test_location_title_region_excluded_even_if_marked_worldwide(title):
    assert check_location(job(title=title, locations=["Worldwide"])) is not None


def test_location_title_us_or_canada_kept():
    assert check_location(job(title="Remote DevOps Engineer (US or Canada)")) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Flexible hybrid work model and outstanding work-life balance.",
        "20 days of annual leave and hybrid working mode.",
        "Enhance platform reliability in a hybrid work environment.",
        "This is a hybrid role based in Austin.",
        "Flexible hybrid work arrangements and generous PTO.",
        "You must work on-site at our Chicago office.",
        "This is an in-office position.",
        "Expect 3 days per week in the office.",
        "Relocation is required.",
    ],
)
def test_location_hybrid_and_onsite_excluded(sentence):
    assert check_location(job(description=sentence)) is not None


@pytest.mark.parametrize(
    "sentence",
    [
        "Flexible work options: hybrid (2 days/week in office) or fully remote.",
        "Flexible work options: hybrid in Denver or fully remote.",
        "The position allows for a remote/hybrid work environment.",
        "Remote/hybrid work environment and flexible PTO.",
        "Experience with hybrid cloud environments (AWS + on-prem).",
        "Build hybrid mobile apps with Ionic.",
        "Occasional on-site visits to customers may be needed.",
        "Must be authorized to work in the United States.",
        "The salary range for candidates in California, New York and Washington is $150k-$180k.",
        "Employees in Colorado are eligible for our 401k plan.",
        "We are unable to hire in Alaska or Hawaii.",
        "Candidates must reside in Illinois, Indiana or Wisconsin.",
    ],
)
def test_location_text_kept(sentence):
    assert check_location(job(description=sentence)) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Candidates must reside in Texas, Florida or Georgia.",
        "We are currently hiring in the following states: California, Oregon, Washington.",
        "We cannot hire employees located in Illinois or New York.",
        "Open to candidates in all US states except Illinois and California.",
    ],
)
def test_location_state_restrictions_without_illinois_excluded(sentence):
    assert check_location(job(description=sentence)) is not None


# --------------------------------------------------------------------------- 2. language


@pytest.mark.parametrize(
    "description, title",
    [
        ("Fluent or native Russian and confident working level English.", "Remote AI-first Full Stack Developer"),
        ("Fluency in Mandarin is required.", "Remote Backend Engineer"),
        ("Spanish and English fluency required.", "Remote Engineer"),
        ("You speak Portuguese at C1 level.", "Remote Engineer"),
        ("Business-level Japanese.", "Remote Engineer"),
        ("We build things.", "Remote Senior PhP Developer - German speaking (REF5020N)"),
    ],
)
def test_language_required_excluded(description, title):
    assert check_language(job(description=description, title=title)).startswith("Requires")


@pytest.mark.parametrize(
    "description",
    [
        "Fluent English is required.",
        "Spanish is a plus.",
        "Bilingual (English/Spanish) is nice to have.",
        "Knowledge of German would be an advantage.",
        "Polish the UI and make sure the experience feels fluent.",
        "Experience supporting Spanish-speaking markets.",
        "Strong written and verbal communication skills.",
    ],
)
def test_language_kept(description):
    assert check_language(job(description=description)) is None


def test_language_description_written_in_french():
    french = (
        "Nous recherchons un développeur pour rejoindre notre équipe. Vous serez responsable de la "
        "maintenance des sites et de la mise en place des nouvelles fonctionnalités avec les équipes. "
        "Vous travaillerez avec le chef de projet et les designers pour livrer des sites de qualité. "
        "Nous offrons un environnement de travail flexible et une équipe dynamique pour vous accompagner "
        "dans votre carrière et dans le développement de vos compétences au sein de la société."
    )
    assert check_language(job(description=french)) == "Description written in French"


# --------------------------------------------------------------------------- 3. employment type


@pytest.mark.parametrize(
    "sentence",
    [
        "Compensation of $80 - $120 per hour with W-2 employment.",
        "This is a W2 position.",
        "W2 only, no C2C.",
        "This is a direct hire opportunity.",
        "Permanent hire after onboarding.",
        "This is a permanent position.",
        "You will join as a full-time employee.",
        "Employment type: Employee",
    ],
)
def test_employment_excluded(sentence):
    assert check_employment(job(description=sentence)) is not None


@pytest.mark.parametrize(
    "sentence",
    [
        "Full-time, 40 hours per week.",
        "Work in a flexible and inclusive culture with a focus on employee well-being.",
        "Generous employee benefits and stock options.",
        "Potential for permanent role as technology organization expands.",
        "Contract-to-hire; permanent position possible after 6 months.",
        "Open to W2 or 1099 / C2C.",
        "Our employees love working here.",
        "",
    ],
)
def test_employment_kept(sentence):
    assert check_employment(job(description=sentence)) is None


def test_employment_type_from_structured_data():
    assert check_employment(job(employment_types=["FULL_TIME"])) is None
    assert check_employment(job(employment_types=["CONTRACTOR"])) is None
    assert check_employment(job(employment_types=[])) is None
    assert check_employment(job(employment_types=["PERMANENT"])) is not None


# --------------------------------------------------------------------------- 4. age


def test_age():
    assert check_age(job(posted_date=date(2026, 10, 20)), TODAY) is None  # exactly 30 days
    assert check_age(job(posted_date=date(2026, 10, 19)), TODAY) == "Posted 31 days ago (more than 30)"
    assert check_age(job(posted_date=None), TODAY) == "Posted date unknown"


def test_evaluate_collects_every_reason():
    bad = job(locations=["Brazil"], description="This is a W2 position.", posted_date=date(2026, 1, 1))
    reasons = evaluate(bad, TODAY)
    assert len(reasons) == 3
    assert evaluate(job(), TODAY) == []


# --------------------------------------------------------------------------- 5. duplicates & routing


def test_dedup_key_ignores_case_punctuation_and_remote_prefix():
    a = dedup_key("Bluelight Consulting", "Remote DevOps Engineer - Remote, Latin America")
    b = dedup_key("bluelight consulting ", "DevOps Engineer – Remote, Latin America")
    assert a == b
    assert dedup_key("Acme", "Remote DevOps Engineer") != dedup_key("Acme", "Remote Senior DevOps Engineer")


def test_pick_newest_by_date_then_suffix():
    old = job(job_id="x-60", posted_date=date(2026, 6, 21))
    new = job(job_id="x-62", posted_date=date(2026, 7, 6))
    newest, older = pick_newest([old, new])
    assert newest.job_id == "x-62" and older == [old]
    same_a, same_b = job(job_id="y-7", posted_date=TODAY), job(job_id="y-14", posted_date=TODAY)
    assert pick_newest([same_a, same_b])[0].job_id == "y-14"


@pytest.mark.parametrize(
    "title, skills, expected",
    [
        ("Remote DevOps Engineer", ["Blockchain", "Paid parental leave"], ["DevOps"]),
        ("Remote Staff Python Engineer", ["Domain-driven design"], []),
        ("Remote Senior Software Engineer - (PHP+Vue)", ["Vue.js"], ["PHP/Laravel"]),
        ("Remote Fullstack PHP developer (Magento 2 + WordPress)", [], ["Magento", "PHP/Laravel"]),
        ("Remote AI Engineer", [], ["AI"]),
        ("Remote AI-first Full Stack Developer", [], ["AI"]),
        ("Remote Backend Engineer", ["Machine Learning"], ["AI"]),
    ],
)
def test_route_categories_whole_words_only(title, skills, expected):
    assert route_categories(title, skills) == expected
