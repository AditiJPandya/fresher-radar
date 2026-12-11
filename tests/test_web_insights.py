"""The insights page: skill demand, demand by city, and what learning a skill would change."""
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from jsearch import ranking
from jsearch.profile import Profile, load_profile
from web import insights, service
from web.app import create_app

VOCAB = {"sql": ["postgresql"], "excel": [], "tableau": [], "python": [], "power bi": ["powerbi"]}
SAMPLE = Path(__file__).resolve().parent.parent / "web" / "sample" / "raw_jobs.csv"
FORM = {"name": "Asha", "experience_years": "0", "roles": "Data Analyst", "cities": "",
        "skills": "sql: 3", "include_internships": "on"}


def profile(skills: dict | None = None, aliases: dict | None = None) -> Profile:
    return Profile(name="T", experience_years=0, target_roles=["Data Analyst"], skills=skills or {"sql": 3},
                   aliases=aliases or {})


def jobs(descriptions: list[str], locations: list[str] | None = None) -> pd.DataFrame:
    n = len(descriptions)
    return pd.DataFrame({"title": ["Analyst"] * n, "description": descriptions,
                         "location": locations or ["Pune"] * n, "company": [f"Co{i}" for i in range(n)]})


# --- skill_matrix and demand -------------------------------------------------------------------------------

def test_matrix_marks_each_mention_under_any_spelling():
    m = insights.skill_matrix(jobs(["PostgreSQL and Excel", "powerbi", "nothing"]), VOCAB)
    assert m["sql"].tolist() == [True, False, False]
    assert m["excel"].tolist() == [True, False, False]
    assert m["power bi"].tolist() == [False, True, False]


def test_demand_is_ordered_with_shares_and_ownership():
    m = insights.skill_matrix(jobs(["sql tableau", "sql tableau", "sql", "excel"]), VOCAB)
    d = insights.demand(m, profile(), VOCAB, 10)
    assert [(x["skill"], x["jobs"], x["share"], x["have"]) for x in d] == [
        ("sql", 3, 75, True), ("tableau", 2, 50, False), ("excel", 1, 25, False)]


def test_demand_keeps_only_the_top_and_skips_skills_nobody_asks_for():
    m = insights.skill_matrix(jobs(["sql tableau excel"]), VOCAB)
    assert len(insights.demand(m, profile(), VOCAB, 2)) == 2
    assert "python" not in [x["skill"] for x in insights.demand(m, profile(), VOCAB, 10)]


def test_demand_of_no_jobs_is_empty():
    assert insights.demand(pd.DataFrame(), profile(), VOCAB, 5) == []


@pytest.mark.parametrize("skills, aliases, skill, expected", [
    ({"sql": 3}, {}, "sql", True),
    ({"postgresql": 1}, {}, "sql", True),                    # the vocabulary's other spelling
    ({"databases": 1}, {"databases": ["SQL"]}, "sql", True),  # the person's own alias
    ({"sql": 3}, {}, "tableau", False),
])
def test_owns(skills, aliases, skill, expected):
    assert insights.owns(profile(skills, aliases), skill, VOCAB) is expected


# --- by_city -------------------------------------------------------------------------------------------------

CITIES = {"Pune": ["pune"], "Bengaluru": ["bengaluru", "bangalore"], "Chennai": ["chennai"]}


def test_by_city_gives_each_citys_share_and_drops_empty_cities():
    j = jobs(["sql", "tableau", "sql", "sql"], ["Pune, India", "Pune", "Bangalore", "Bengaluru, KA"])
    out = insights.by_city(j, insights.skill_matrix(j, VOCAB), CITIES, ["sql", "tableau"])
    assert out["cities"] == [{"name": "Pune", "jobs": 2}, {"name": "Bengaluru", "jobs": 2}]
    assert out["rows"] == [{"skill": "sql", "shares": [50, 100]}, {"skill": "tableau", "shares": [50, 0]}]


def test_by_city_with_no_known_city_or_no_jobs_is_empty():
    j = jobs(["sql"], ["Atlantis"])
    assert insights.by_city(j, insights.skill_matrix(j, VOCAB), CITIES, ["sql"]) == {"cities": [], "rows": []}
    assert insights.by_city(j.iloc[0:0], pd.DataFrame(), CITIES, ["sql"]) == {"cities": [], "rows": []}


# --- unlocks -------------------------------------------------------------------------------------------------

def ranked(cfg, descriptions: list[str], prof: Profile) -> pd.DataFrame:
    return ranking.score(jobs(descriptions), prof, cfg)


def test_unlocks_counts_exactly_the_jobs_a_skill_lifts_over_the_line(cfg):
    prof = profile()
    j = ranked(cfg, ["sql tableau", "sql tableau", "sql python", "sql"], prof)
    base = int(j["fit"].max())
    threshold = base + 1                       # nothing is a strong match yet
    out = insights.unlocks(j, insights.skill_matrix(j, VOCAB), prof, cfg, VOCAB, threshold, 5)
    assert [(u["skill"], u["unlocks"], u["mentioned"]) for u in out] == [("tableau", 2, 2), ("python", 1, 1)]


def test_unlocks_ignores_skills_you_have_and_jobs_already_strong(cfg):
    prof = profile()
    j = ranked(cfg, ["sql tableau"], prof)
    m = insights.skill_matrix(j, VOCAB)
    assert insights.unlocks(j, m, prof, cfg, VOCAB, 1, 5) == []             # already above the line
    have_both = profile({"sql": 3, "tableau": 2})
    assert insights.unlocks(j, m, have_both, cfg, VOCAB, 101, 5) == []      # nothing left to learn


def test_unlocks_leaves_out_skills_that_would_lift_nothing(cfg):
    prof = profile()
    j = ranked(cfg, ["tableau"], prof)
    assert insights.unlocks(j, insights.skill_matrix(j, VOCAB), prof, cfg, VOCAB, 100, 5) == []


def test_unlocks_does_not_change_the_profile(cfg):
    prof = profile()
    j = ranked(cfg, ["sql tableau"], prof)
    insights.unlocks(j, insights.skill_matrix(j, VOCAB), prof, cfg, VOCAB, int(j["fit"].max()) + 1, 5)
    assert prof.skills == {"sql": 3} and prof.aliases == {}


def test_unlocks_of_no_jobs_is_empty(cfg):
    assert insights.unlocks(pd.DataFrame(), pd.DataFrame(), profile(), cfg, VOCAB, 60, 5) == []


# --- saving keeps the person's own spellings ------------------------------------------------------------------

def test_saving_the_profile_keeps_aliases_the_person_wrote():
    existing = profile({"sql": 3, "my tool": 2}, {"sql": ["tsql"], "my tool": ["mt"]})
    p = service.make_profile(existing, "T", 0, ["Data Analyst"], {"sql": 3, "my tool": 2, "tableau": 1},
                             service.load_skill_vocab())
    assert p.aliases["sql"] == ["tsql"] and p.aliases["my tool"] == ["mt"]


def test_removing_a_skill_removes_its_alias():
    existing = profile({"sql": 3, "my tool": 2}, {"my tool": ["mt"]})
    p = service.make_profile(existing, "T", 0, ["Data Analyst"], {"sql": 3}, service.load_skill_vocab())
    assert "my tool" not in p.aliases


# --- the page ------------------------------------------------------------------------------------------------

@pytest.fixture
def client(cfg):
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)
    assert c.post("/profile", data=FORM).status_code == 303
    return c


def test_without_a_profile_insights_sends_you_to_the_form(cfg):
    r = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False).get("/insights")
    assert r.status_code == 303 and r.headers["location"] == "/profile"


def test_the_page_shows_demand_learning_and_cities(client):
    text = client.get("/insights").text
    for heading in ("Most requested skills", "Learn next", "Demand by city"):
        assert heading in text
    assert 'class="bar-fill have"' in text and 'class="bar-fill miss"' in text


def test_the_dashboard_links_to_insights(client):
    assert 'href="/insights"' in client.get("/").text


def test_city_and_role_filters_narrow_the_jobs(client):
    def analysed(**params) -> int:
        text = client.get("/insights", params=params).text
        return int(text.split('<span class="stat-num">')[1].split("<")[0])
    everything = analysed()
    assert 0 < analysed(city="Pune") < everything
    assert 0 < analysed(q="engineer") < everything


def test_a_filter_with_no_jobs_says_so(client):
    r = client.get("/insights", params={"q": "zzzz-nothing"})
    assert r.status_code == 200 and "No skills to chart" in r.text


def test_an_unknown_city_is_ignored(client):
    assert client.get("/insights", params={"city": "Atlantis"}).status_code == 200


def test_the_search_text_is_escaped(client):
    text = client.get("/insights", params={"q": '"><script>alert(1)</script>'}).text
    assert "<script>alert(1)</script>" not in text


def test_adding_a_skill_from_insights_returns_there_and_saves_it(client, cfg):
    r = client.post("/profile/skills", data={"skill": "tableau", "next": "/insights?city=Pune"})
    assert r.status_code == 303 and r.headers["location"] == "/insights?city=Pune"
    assert "tableau" in load_profile(cfg["paths"]["profile"]).skills


def test_the_page_says_so_when_nothing_is_scraped(cfg):
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], cfg["env"]["data_dir"] / "absent.pkl"),
                   follow_redirects=False)
    c.post("/profile", data=FORM)
    r = c.get("/insights")
    assert r.status_code == 200 and "No skills to chart" in r.text
