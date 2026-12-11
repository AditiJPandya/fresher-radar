"""The upskilling plan: what to learn first, the guides it shows, and the page."""
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from jsearch import ranking
from jsearch.profile import Profile, load_profile
from web import insights, service, upskill
from web.app import create_app

VOCAB = {"sql": [], "excel": [], "tableau": [], "python": []}
GUIDES = upskill.load_guides()
SAMPLE = Path(__file__).resolve().parent.parent / "web" / "sample" / "raw_jobs.csv"
FORM = {"name": "Asha", "experience_years": "0", "roles": "Data Analyst", "cities": "",
        "skills": "sql: 3", "include_internships": "on"}


def profile(skills: dict | None = None) -> Profile:
    return Profile(name="T", experience_years=0, target_roles=["Data Analyst"], skills=skills or {"sql": 3})


def make_plan(cfg, descriptions: list[str], prof: Profile | None = None, top: int = 8, focus: str = "",
              threshold: int = 101) -> list[dict]:
    prof = prof or profile()
    n = len(descriptions)
    jobs = ranking.score(pd.DataFrame({"title": ["Analyst"] * n, "description": descriptions}), prof, cfg)
    return upskill.plan(jobs, insights.skill_matrix(jobs, VOCAB), prof, cfg, VOCAB, GUIDES, threshold, top, focus)


# --- the guides file -----------------------------------------------------------------------------------------

def test_every_guide_is_complete_and_for_a_known_skill():
    vocab = service.load_skill_vocab()
    for skill, g in GUIDES.items():
        assert skill in vocab, f"{skill} is not in skills.json, so it would never be shown"
        assert set(g) == {"time", "steps", "project", "resume", "links"}, skill
        assert len(g["steps"]) == 3 and all(g["steps"]) and g["time"] and g["project"] and g["resume"], skill
        assert all(label and url.startswith("https://") for label, url in g["links"]), skill


def test_a_skill_without_a_guide_gets_general_advice_naming_it():
    g = upskill.guide_for("underwater basket weaving", GUIDES)
    assert len(g["steps"]) == 3 and "underwater basket weaving" in g["resume"] and g["links"] == []


def test_general_advice_is_not_changed_by_being_used():
    upskill.guide_for("a", GUIDES)
    assert "<skill>" in upskill.GENERIC["resume"]


# --- plan ----------------------------------------------------------------------------------------------------

def test_the_plan_lists_only_missing_skills_most_requested_first(cfg):
    out = make_plan(cfg, ["sql tableau python", "sql tableau", "excel tableau", "python"])
    names = [p["skill"] for p in out]
    assert "sql" not in names and names[0] == "tableau"
    first = out[0]
    assert (first["jobs"], first["share"]) == (3, 75) and first["guide"] == GUIDES["tableau"]


def test_skills_that_unlock_more_jobs_come_before_merely_common_ones(cfg):
    prof = profile()
    # tableau is asked for with sql (so learning it can push a job over the line); excel appears alone, more often
    descriptions = ["sql tableau", "sql tableau", "excel", "excel", "excel"]
    n = len(descriptions)
    jobs = ranking.score(pd.DataFrame({"title": ["Analyst"] * n, "description": descriptions}), prof, cfg)
    threshold = int(jobs["fit"].max()) + 1
    out = make_plan(cfg, descriptions, prof, threshold=threshold)
    assert [p["skill"] for p in out][:2] == ["tableau", "excel"]
    assert out[0]["unlocks"] == 2 and out[1]["unlocks"] == 0


def test_the_plan_is_capped_and_a_focused_skill_comes_first_anyway(cfg):
    descriptions = ["tableau excel", "tableau excel", "python"]
    assert len(make_plan(cfg, descriptions, top=1)) == 1
    assert [p["skill"] for p in make_plan(cfg, descriptions, top=1, focus="python")] == ["python"]


@pytest.mark.parametrize("focus", ["sql", "nonsense", ""])
def test_focusing_on_an_owned_or_unknown_skill_changes_nothing(cfg, focus):
    descriptions = ["sql tableau", "excel"]
    assert make_plan(cfg, descriptions, focus=focus) == make_plan(cfg, descriptions)


def test_nothing_missing_means_an_empty_plan(cfg):
    assert make_plan(cfg, ["sql"]) == []
    assert upskill.plan(pd.DataFrame(), pd.DataFrame(), profile(), cfg, VOCAB, GUIDES, 60, 8) == []


# --- the page ------------------------------------------------------------------------------------------------

@pytest.fixture
def client(cfg):
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)
    assert c.post("/profile", data=FORM).status_code == 303
    return c


def test_without_a_profile_the_page_sends_you_to_the_form(cfg):
    r = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False).get("/upskill")
    assert r.status_code == 303 and r.headers["location"] == "/profile"


def test_the_page_shows_steps_project_and_resume_change(client):
    text = client.get("/upskill").text
    for part in ("What to learn next", "1. Learn", "2. Prove it with a project", "3. Update your resume"):
        assert part in text
    assert "only after you have done the work" in text
    assert 'href="/upskill"' in client.get("/").text


def first_skill(text: str) -> str:
    return text.split('class="plan-name">')[1].split("<")[0]


def test_asking_for_a_skill_puts_it_first(client):
    assert first_skill(client.get("/upskill", params={"skill": "tableau"}).text) == "tableau"


def test_learning_a_skill_removes_it_from_the_plan(client, cfg):
    skill = first_skill(client.get("/upskill").text)
    r = client.post("/profile/skills", data={"skill": skill, "next": "/upskill"})
    assert r.status_code == 303 and r.headers["location"] == "/upskill"
    assert skill in load_profile(cfg["paths"]["profile"]).skills
    assert f'class="plan-name">{skill}<' not in client.get("/upskill").text


def test_a_search_with_no_jobs_says_so_and_input_is_escaped(client):
    assert "No missing skills found" in client.get("/upskill", params={"q": "zzzz"}).text
    assert "<script>alert(1)</script>" not in client.get("/upskill", params={"q": '"><script>alert(1)</script>'}).text


def test_the_job_page_links_missing_skills_to_the_plan(client):
    dashboard = client.get("/", params={"q": "engineer"}).text
    url = dashboard.split('href="/job/')[1].split('"')[0].replace("&amp;", "&")
    assert 'href="/upskill?skill=' in client.get("/job/" + url).text
