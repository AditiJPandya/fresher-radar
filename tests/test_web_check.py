"""Check a pasted job description against the profile and an optional resume."""
import io
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from jsearch.profile import Profile
from web import matcher
from web.app import MAX_DESCRIPTION, create_app

VOCAB = {"sql": ["postgresql"], "excel": [], "tableau": [], "python": [], "power bi": ["powerbi"]}
SAMPLE = Path(__file__).resolve().parent.parent / "web" / "sample" / "raw_jobs.csv"
FORM = {"name": "Asha", "experience_years": "0", "roles": "Data Analyst", "cities": "",
        "skills": "sql: 3\nexcel: 2", "include_internships": "on"}


def profile(skills: dict | None = None, years: float = 0, aliases: dict | None = None) -> Profile:
    return Profile(name="T", experience_years=years, target_roles=["Data Analyst"],
                   skills=skills or {"sql": 3, "excel": 2}, aliases=aliases or {})


def check(description: str, prof: Profile | None = None, resume: str | None = None) -> dict:
    return matcher.check(description, prof or profile(), VOCAB, 60, resume)


# --- the score -----------------------------------------------------------------------------------------------

def test_score_is_the_share_of_skill_mentions_you_cover():
    r = check("SQL SQL SQL and Tableau")                    # 3 of 4 mentions are covered
    assert r["score"] == 75 and r["matched"] == ["sql"]
    assert r["missing"] == [{"skill": "tableau", "count": 1}]


@pytest.mark.parametrize("description, score", [("sql excel", 100), ("tableau python", 0)])
def test_score_at_the_extremes(description, score):
    assert check(description)["score"] == score


def test_no_recognised_skill_gives_no_score_not_zero():
    r = check("We are a friendly team with free lunch.")
    assert r["score"] is None and r["matched"] == [] and r["missing"] == []


def test_other_spellings_count():
    assert check("PostgreSQL required")["matched"] == ["sql"]


def test_a_profile_skill_outside_the_vocabulary_is_still_matched():
    r = check("Experience with Looker Studio", profile({"looker studio": 2}))
    assert r["matched"] == ["looker studio"] and r["score"] == 100


def test_missing_skills_are_most_mentioned_first():
    r = check("python tableau tableau tableau python power bi")
    assert [m["skill"] for m in r["missing"]] == ["tableau", "python", "power bi"]


# --- the resume ----------------------------------------------------------------------------------------------

def test_a_skill_on_the_resume_counts_even_if_the_profile_lacks_it():
    r = check("sql tableau", resume="Built Tableau dashboards and SQL reports")
    assert r["score"] == 100 and r["not_on_resume"] == []


def test_a_profile_skill_the_resume_forgets_is_called_out():
    r = check("sql excel", resume="I know SQL well")
    assert r["not_on_resume"] == ["excel"]
    assert any(t.startswith("Add excel to your resume") for t in r["tips"])


def test_without_a_resume_there_is_no_resume_advice():
    r = check("sql excel")
    assert r["not_on_resume"] == [] and not any("Add numbers" in t for t in r["tips"])


def test_a_resume_without_figures_is_told_to_add_them():
    assert any("Add numbers" in t for t in check("sql", resume="SQL. Phone 9999999999. Joined in 2024.")["tips"])
    measured = "SQL. Analysed 120 records, cut time by 40% and built 30+ reports."
    assert not any("Add numbers" in t for t in check("sql", resume=measured)["tips"])


def test_missing_skills_tip_says_not_to_invent_them():
    assert any("don't add them" in t for t in check("tableau")["tips"])


# --- experience ----------------------------------------------------------------------------------------------

def test_asking_for_more_years_than_you_have_is_mentioned():
    r = check("sql. 3+ years of experience required", profile(years=1))
    assert r["years_asked"] == 3 and any("3+ years" in t for t in r["tips"])


def test_enough_experience_is_not_mentioned():
    r = check("sql. 3 years of experience", profile(years=3))
    assert not any("3+ years" in t for t in r["tips"])


@pytest.mark.parametrize("skills, expected", [
    (["sql"], "sql"), (["sql", "excel"], "sql and excel"), (["a", "b", "c"], "a, b and c"),
    (["a", "b", "c", "d", "e"], "a, b, c and d"),
])
def test_skill_names_read_naturally(skills, expected):
    assert matcher._names(skills) == expected


# --- the page ------------------------------------------------------------------------------------------------

@pytest.fixture
def client(cfg):
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)
    assert c.post("/profile", data=FORM).status_code == 303
    return c


def docx_bytes(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_the_page_renders_and_is_linked(client):
    assert "How well do you match this job?" in client.get("/check").text
    assert 'href="/check"' in client.get("/").text


def test_checking_a_job_shows_score_missing_skills_and_tips(client):
    r = client.post("/check", data={"description": "SQL, Excel and Tableau needed"})
    assert r.status_code == 200 and "67%" in r.text
    assert "✓ sql" in r.text and 'href="/upskill?skill=tableau"' in r.text
    assert "What to change on your resume" in r.text


def test_checking_with_a_resume_uses_it_and_keeps_nothing(client, cfg):
    r = client.post("/check", data={"description": "SQL and Tableau"},
                    files={"resume": ("me.docx", docx_bytes("Tableau and SQL. Phone 9999999999"))})
    assert "100%" in r.text and "resume and profile" in r.text and "9999999999" not in r.text
    assert not list(cfg["env"]["data_dir"].rglob("*.docx"))


def test_a_bad_resume_file_is_refused_and_the_description_kept(client):
    r = client.post("/check", data={"description": "SQL"}, files={"resume": ("me.txt", b"hi")})
    assert r.status_code == 422 and "must be a .pdf or .docx" in r.text and ">SQL</textarea>" in r.text


@pytest.mark.parametrize("description, message", [
    ("", "Paste a job description"), ("   ", "Paste a job description"),
    ("x" * (MAX_DESCRIPTION + 1), "longer than"),
])
def test_empty_or_oversized_descriptions_are_refused(client, description, message):
    r = client.post("/check", data={"description": description})
    assert r.status_code == 422 and message in r.text


def test_pasted_text_is_escaped(client):
    r = client.post("/check", data={"description": "</textarea><script>alert(1)</script> sql"})
    assert "<script>alert(1)</script>" not in r.text


def test_without_a_profile_checking_sends_you_to_the_form(cfg):
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)
    r = c.post("/check", data={"description": "sql"})
    assert r.status_code == 303 and r.headers["location"] == "/profile"
