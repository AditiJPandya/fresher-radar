"""The job page's skill gap: the logic (service.skill_gap, clean_skill) and the pages that use it."""
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from jsearch.profile import Profile, load_profile
from web import service
from web.app import create_app

VOCAB = service.load_skill_vocab()
SEED = Path(__file__).resolve().parent.parent / "web" / "sample" / "profile.yaml"
SAMPLE = Path(__file__).resolve().parent.parent / "web" / "sample" / "raw_jobs.csv"
FORM = {"name": "Asha", "experience_years": "0", "roles": "Data Analyst", "cities": "",
        "skills": "sql: 3\nexcel: 2", "include_internships": "on"}
GAP_JOB = {"title": "Data Analyst", "company": "Acme", "location": "Pune", "job_url": "https://example.com/1",
           "days_ago": 1, "site": "indeed",
           "description": "SQL and Excel. Tableau, Tableau dashboards and Python."}


def profile(skills: dict | None = None, aliases: dict | None = None) -> Profile:
    return Profile(name="T", experience_years=0, target_roles=["Data Analyst"],
                   skills=skills or {"sql": 3, "excel": 2}, aliases=aliases or {})


def gap_for(row: dict, prof: Profile | None = None, cap: int = 12) -> dict:
    return service.skill_gap({"title": "Analyst", "description": "", "skills": None, **row}, prof or profile(), VOCAB, cap)


# --- skill_gap -----------------------------------------------------------------------------------------------

def test_gap_splits_what_you_have_from_what_is_missing_most_mentioned_first():
    g = gap_for({"description": "SQL, Excel, Tableau, Tableau dashboards, Python", "why": "sql, excel | role: Data Analyst"})
    assert g["have"] == ["sql", "excel"]
    assert [(m["skill"], m["count"]) for m in g["missing"]] == [("tableau", 2), ("data visualization", 1), ("python", 1)]


def test_a_skill_you_own_under_another_spelling_is_not_missing():
    # the profile says 'powerbi' and the posting says 'Power BI'; 'postgres' covers the vocabulary's sql
    prof = profile(skills={"powerbi": 2, "postgres": 1})
    assert gap_for({"description": "Power BI and PostgreSQL experience"}, prof)["missing"] == []


def test_a_skill_listed_as_an_alias_in_the_profile_counts_as_owned():
    prof = profile(skills={"data viz": 2}, aliases={"data viz": ["tableau"]})
    assert gap_for({"description": "Tableau"}, prof)["missing"] == []


def test_a_skill_in_the_title_comes_first_even_if_mentioned_less():
    g = gap_for({"title": "Tableau Developer", "description": "python python python tableau"})
    assert [m["skill"] for m in g["missing"]][:2] == ["tableau", "python"]
    assert g["missing"][0]["in_title"] is True and g["missing"][1]["in_title"] is False


def test_naukri_skill_tags_count_as_posting_text():
    g = gap_for({"description": None, "skills": "powerbi, tableau"})
    assert sorted(m["skill"] for m in g["missing"]) == ["power bi", "tableau"]


def test_the_gap_list_is_capped():
    text = " ".join(list(VOCAB)[:20])
    assert len(gap_for({"description": text}, cap=5)["missing"]) == 5


def test_a_posting_with_no_known_skills_has_no_gap_and_no_matches():
    g = gap_for({"description": "Friendly team, free lunch.", "why": "no profile skills mentioned"})
    assert g == {"have": [], "missing": []}


def test_missing_text_fields_do_not_crash():
    g = gap_for({"title": None, "description": float("nan"), "skills": float("nan"), "why": None})
    assert g == {"have": [], "missing": []}


def test_skills_are_matched_as_whole_words_in_the_gap_too():
    assert gap_for({"description": "Storage and reactive systems, no frameworks"})["missing"] == []


@pytest.mark.parametrize("text, expected", [
    ("  SQL  ", "sql"), ("power   bi", "power bi"), ("line\nbreak", "line break"), ("x" * 40, "x" * 40),
    ("", ""), ("   ", ""), ("a:b", ""), ("a|b", ""), ("x" * 41, ""),
])
def test_clean_skill(text, expected):
    assert service.clean_skill(text) == expected


# --- pages ---------------------------------------------------------------------------------------------------

def make_client(cfg, tmp_path, **over) -> TestClient:
    """A client with a saved profile (sql, excel) over one posting."""
    path = tmp_path / "raw.csv"
    pd.DataFrame([{**GAP_JOB, **over}]).to_csv(path, index=False)
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], path), follow_redirects=False)
    assert c.post("/profile", data=FORM).status_code == 303
    return c


def key_of(c: TestClient) -> str:
    return c.get("/").text.split('name="key" value="')[1].split('"')[0]


def url_of(c: TestClient) -> str:
    return "/job/" + quote(key_of(c), safe="")


def test_the_job_page_shows_what_you_have_and_what_is_missing(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    page = c.get(url_of(c))
    assert page.status_code == 200 and "Data Analyst" in page.text and "Acme" in page.text
    have, missing = page.text.split("Asked for, not in your profile")
    assert "✓ sql" in have and "✓ excel" in have
    assert ">tableau<" in missing and "mentioned 2 times" in missing and ">python<" in missing
    assert ">sql<" not in missing


def test_the_dashboard_links_to_the_job_page_and_says_how_many_skills_are_missing(cfg, tmp_path):
    text = make_client(cfg, tmp_path).get("/").text
    assert "/job/" in text and "skills to learn" in text           # tableau, data visualization, python


def test_a_job_with_nothing_missing_says_so(cfg, tmp_path):
    c = make_client(cfg, tmp_path, description="SQL and Excel only")
    assert "Nothing this posting asks for is missing" in c.get(url_of(c)).text
    assert "Skill match" in c.get("/").text


def test_the_job_page_has_the_status_buttons_and_returns_to_itself(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    url = url_of(c)
    assert f'name="next" value="{url}"' in c.get(url).text
    c.post("/status", data={"key": key_of(c), "status": "interested", "next": url})
    assert 'aria-pressed="true"' in c.get(url).text


def test_no_profile_goes_to_the_form_and_an_unknown_job_is_a_404(cfg, tmp_path):
    bare = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)
    r = bare.get("/job/anything")
    assert r.status_code == 303 and r.headers["location"] == "/profile"
    assert make_client(cfg, tmp_path).get("/job/not-a-real-key").status_code == 404


def test_the_back_link_only_goes_to_this_site(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    url = url_of(c)
    assert 'href="/?q=a"' in c.get(url, params={"back": "/?q=a"}).text
    bad = c.get(url, params={"back": "//evil.example"}).text
    assert "evil.example" not in bad and 'href="/"' in bad


def test_posting_text_is_escaped_and_long_text_is_cut(cfg, tmp_path):
    c = make_client(cfg, tmp_path, description="<script>alert(1)</script> SQL " + "word " * 600)
    text = c.get(url_of(c)).text
    assert "<script>alert(1)</script>" not in text and "&lt;script&gt;" in text
    assert "…" in text and text.count("word") < 400


# --- adding a skill ------------------------------------------------------------------------------------------

def test_adding_a_missing_skill_saves_it_as_familiar_and_it_then_counts_as_matched(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    url = url_of(c)
    r = c.post("/profile/skills", data={"skill": "Tableau", "next": url})
    assert r.status_code == 303 and r.headers["location"] == url
    assert load_profile(cfg["paths"]["profile"]).skills == {"sql": 3, "excel": 2, "tableau": 1}
    have, missing = c.get(url).text.split("Asked for, not in your profile")
    assert "✓ tableau" in have and ">tableau<" not in missing


def test_adding_a_skill_already_there_keeps_its_weight(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    c.post("/profile/skills", data={"skill": "sql", "next": "/"})
    assert load_profile(cfg["paths"]["profile"]).skills["sql"] == 3


@pytest.mark.parametrize("skill", ["", "   ", "a:b", "a|b", "x" * 41])
def test_unusable_skill_names_are_refused_and_save_nothing(cfg, tmp_path, skill):
    c = make_client(cfg, tmp_path)
    before = cfg["paths"]["profile"].read_text(encoding="utf-8")
    assert c.post("/profile/skills", data={"skill": skill, "next": "/"}).status_code == 400
    assert cfg["paths"]["profile"].read_text(encoding="utf-8") == before


def test_adding_a_skill_without_a_profile_goes_to_the_form(cfg):
    c = TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)
    r = c.post("/profile/skills", data={"skill": "sql"})
    assert r.status_code == 303 and r.headers["location"] == "/profile" and not cfg["paths"]["profile"].exists()


def test_adding_a_skill_cannot_redirect_off_site(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    assert c.post("/profile/skills", data={"skill": "tableau", "next": "//evil.example"}).headers["location"] == "/"


def test_adding_a_skill_to_a_broken_profile_is_reported(cfg, tmp_path):
    c = make_client(cfg, tmp_path)
    cfg["paths"]["profile"].write_text("skills: [", encoding="utf-8")
    assert c.post("/profile/skills", data={"skill": "tableau"}).status_code == 422


def test_a_demo_visitor_adding_a_skill_gets_their_own_copy_and_the_seed_is_untouched(cfg):
    before = SEED.read_text(encoding="utf-8")
    app = create_app(cfg, cfg["env"]["data_dir"], SAMPLE, multi_user=True, seed_profile=SEED)
    c = TestClient(app, follow_redirects=False)
    assert c.post("/profile/skills", data={"skill": "tableau", "next": "/"}).status_code == 303
    folders = list((cfg["env"]["data_dir"] / "visitors").iterdir())
    assert len(folders) == 1 and SEED.read_text(encoding="utf-8") == before
    assert "tableau: 1" in c.get("/profile").text
