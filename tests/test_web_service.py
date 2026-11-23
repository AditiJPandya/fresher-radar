"""web/service.py: skills from a resume, the form -> profile rules, and the ranked job list."""
import pandas as pd
import pytest

from jsearch.profile import Profile, Resume
from web import service
from web.service import Preferences

SETTINGS = service.load_settings()
VOCAB = service.load_skill_vocab()
NOW = pd.Timestamp.now()


def profile(years: float = 0, roles: tuple[str, ...] = ("Data Analyst",), skills: dict | None = None) -> Profile:
    return Profile(name="T", experience_years=years, target_roles=list(roles), skills=skills or {"sql": 3, "excel": 2})


def jobs(**rows) -> pd.DataFrame:
    """Raw postings in the CLI's layout; each keyword is a column given as a list (one value per posting)."""
    n = len(next(iter(rows.values())))
    base = {"title": ["Data Analyst"] * n, "company": [f"Co{i}" for i in range(n)], "location": ["Pune, India"] * n,
            "job_url": [f"https://example.com/{i}" for i in range(n)], "date_posted": [NOW] * n, "site": ["indeed"] * n,
            "description": [""] * n, "is_remote": [False] * n, "experience_range": [None] * n}
    return pd.DataFrame({**base, **rows})


def build(raw: pd.DataFrame, prof: Profile | None = None, prefs: Preferences | None = None, cfg=None) -> pd.DataFrame:
    return service.build_jobs(raw, prof or profile(), prefs or Preferences(), cfg, SETTINGS, NOW)


# --- forms -> profile ---------------------------------------------------------------------------------------

def test_split_list_trims_drops_blanks_and_repeats_keeping_order():
    assert service.split_list("Pune, mumbai\n Pune ;, Remote,") == ["Pune", "mumbai", "Remote"]


def test_split_list_of_nothing_is_empty():
    assert service.split_list("  \n , ") == []


def test_parse_skills_reads_weights_and_defaults_the_missing_ones():
    assert service.parse_skills("SQL: 3\n excel \npower bi:1\n\n", 2) == {"sql": 3, "excel": 2, "power bi": 1}


@pytest.mark.parametrize("text", ["sql: 4", "sql: 0", "sql: high", ": 3"])
def test_parse_skills_rejects_a_bad_line_and_names_it(text):
    with pytest.raises(ValueError, match="skill"):
        service.parse_skills(text, 2)


def test_skills_text_round_trips():
    skills = {"sql": 3, "power bi": 1}
    assert service.parse_skills(service.skills_to_text(skills), 2) == skills


def test_extract_skills_weights_by_mentions_and_matches_aliases():
    text = "SQL, sql and more SQL. Built PowerBI dashboards. Used Python once. Python again."
    found = service.extract_skills(text, VOCAB, 30)
    assert found["sql"] == 3          # three mentions
    assert found["python"] == 2       # two
    assert found["power bi"] == 1     # via the alias 'powerbi'
    assert found["data visualization"] == 1   # via the alias 'dashboards'


def test_extract_skills_matches_whole_words_only():
    found = service.extract_skills("Worked on storage and javascript. Reactive systems.", VOCAB, 30)
    assert "rag" not in found and "react" not in found and "java" not in found
    assert "javascript" in found


def test_extract_skills_keeps_the_most_mentioned_when_capped():
    text = "sql " * 5 + "python " * 3 + "excel"
    assert list(service.extract_skills(text, VOCAB, 2)) == ["sql", "python"]


def test_extract_skills_from_nothing_is_empty():
    assert service.extract_skills("", VOCAB, 30) == {}


def test_make_profile_keeps_summary_and_resumes_and_adds_aliases():
    existing = Profile(name="Old", experience_years=1, summary="keep me", target_roles=["X"], skills={"sql": 1},
                       resumes=[Resume(label="Main", file="a.pdf", focus=["sql"])])
    p = service.make_profile(existing, " New ", 3, ["Data Analyst"], {"power bi": 3}, VOCAB)
    assert (p.name, p.experience_years, p.target_roles, p.skills) == ("New", 3, ["Data Analyst"], {"power bi": 3})
    assert p.summary == "keep me" and [r.label for r in p.resumes] == ["Main"]
    assert "powerbi" in p.aliases["power bi"]


def test_make_profile_without_an_existing_one():
    p = service.make_profile(None, "A", 0, ["Data Analyst"], {"tableau": 2, "my own skill": 1}, VOCAB)
    assert p.resumes == [] and p.aliases == {}        # neither has other spellings in the vocabulary


def test_make_profile_with_no_skills_is_invalid():
    with pytest.raises(ValueError):
        service.make_profile(None, "A", 0, ["Data Analyst"], {}, VOCAB)


# --- the experience limit ----------------------------------------------------------------------------------

def test_limit_is_whole_profile_years_plus_the_margin(cfg):
    cfg["filters"].update(years_above_profile=2, max_min_years=99)
    assert service.experience_limit(profile(5.9), cfg) == 7
    assert service.experience_limit(profile(0), cfg) == 2


def test_limit_without_a_margin_is_the_fixed_one(cfg):
    cfg["filters"].update(years_above_profile=None, max_min_years=4)
    assert service.experience_limit(profile(20), cfg) == 4


# --- small helpers -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("url, expected", [
    ("https://a.com/x", "https://a.com/x"), ("http://a.com", "http://a.com"), ("javascript:alert(1)", ""),
    ("data:text/html,x", ""), ("//a.com", ""), ("", ""), (None, ""), (float("nan"), ""),
])
def test_safe_url_only_lets_http_links_through(url, expected):
    assert service.safe_url(url) == expected


@pytest.mark.parametrize("title, matches", [
    ("Junior Data Analyst", True), ("Data Analyst - Pricing", True), ("Data Engineer", False), ("Analyst", False),
])
def test_role_match_needs_every_word_of_a_role(title, matches):
    assert service.role_match(title, ["Data Analyst", "Product Manager"]) is matches


def test_role_match_with_no_roles_matches_nothing():
    assert service.role_match("Data Analyst", []) is False


@pytest.mark.parametrize("value, expected", [("=SUM(A1)", "'=SUM(A1)"), ("+1", "'+1"), ("@x", "'@x"), ("-2", "'-2"),
                                             ("plain", "plain"), (5, 5), (None, None)])
def test_csv_safe_defuses_formulas_only(value, expected):
    assert service.csv_safe(value) == expected


# --- build_jobs --------------------------------------------------------------------------------------------

def test_empty_input_gives_an_empty_result(cfg):
    out = build(jobs(title=[]).iloc[0:0], cfg=cfg)
    assert out.empty and "fit" in out


def test_best_fit_comes_first_and_has_a_reason(cfg):
    raw = jobs(title=["Account Clerk", "Data Analyst"], description=["filing", "SQL and Excel reporting"])
    out = build(raw, cfg=cfg)
    assert list(out["title"]) == ["Data Analyst", "Account Clerk"]
    assert out["fit"].iloc[0] > out["fit"].iloc[1]
    assert "sql" in out["why"].iloc[0] and set(out["scored_by"]) == {"offline"}


def test_experience_boundary_exactly_at_the_limit_stays_one_above_goes(cfg):
    cfg["filters"].update(years_above_profile=2)
    raw = jobs(experience_range=["0-2 Yrs", "2-4 Yrs", "3-5 Yrs", None], company=["A", "B", "C", "D"])
    out = build(raw, profile(0), cfg=cfg)
    assert sorted(out["company"]) == ["A", "B", "D"]      # B asks for 2+ (at the limit of 2); C asks for 3+
    assert out.set_index("company").loc["B", "min_years"] == 2


def test_more_experience_in_the_profile_lets_more_jobs_through(cfg):
    cfg["filters"].update(years_above_profile=2)
    raw = jobs(experience_range=["5-8 Yrs"])
    assert build(raw, profile(0), cfg=cfg).empty
    assert len(build(raw, profile(4), cfg=cfg)) == 1       # limit 6, the job asks for 5


def test_senior_titles_are_hidden_from_juniors_but_not_from_the_experienced(cfg):
    raw = jobs(title=["Senior Data Analyst", "Head of Analytics", "Data Analyst"], company=["A", "B", "C"])
    assert list(build(raw, profile(1), cfg=cfg)["company"]) == ["C"]
    assert sorted(build(raw, profile(SETTINGS.senior_from_years), cfg=cfg)["company"]) == ["A", "B", "C"]


def test_city_filter_matches_any_chosen_city_and_remote(cfg):
    raw = jobs(location=["Pune, India", "Mumbai, India", "Chennai, India", "India", "Delhi"],
               company=list("ABCDE"), is_remote=[False, False, False, True, False])
    out = build(raw, prefs=Preferences(cities=["pune", "Remote"]), cfg=cfg)
    assert sorted(out["company"]) == ["A", "D"]
    assert len(build(raw, cfg=cfg)) == 5                   # no city chosen: anywhere


def test_internships_follow_the_preference(cfg):
    raw = jobs(title=["Data Analyst Intern", "Data Analyst"], company=["A", "B"])
    assert sorted(build(raw, prefs=Preferences(include_internships=True), cfg=cfg)["company"]) == ["A", "B"]
    out = build(raw, prefs=Preferences(include_internships=False), cfg=cfg)
    assert list(out["company"]) == ["B"]


def test_a_repost_with_another_link_is_one_job(cfg):
    raw = jobs(title=["Data Analyst", "data  analyst"], company=["Acme", "ACME"],
               job_url=["https://example.com/1", "https://example.com/2"])
    assert len(build(raw, cfg=cfg)) == 1


def test_old_postings_are_dropped_by_age_but_undated_ones_stay(cfg):
    old = NOW - pd.Timedelta(days=SETTINGS.max_age_days + 1)
    edge = NOW - pd.Timedelta(days=SETTINGS.max_age_days - 1)
    raw = jobs(date_posted=[old, edge, pd.NaT], company=["Old", "Edge", "Undated"])
    assert sorted(build(raw, cfg=cfg)["company"]) == ["Edge", "Undated"]


def test_a_source_with_its_own_age_window_uses_it(cfg):
    cfg["sources"]["indeed"]["max_age_days"] = 100
    old = NOW - pd.Timedelta(days=60)
    assert len(build(jobs(date_posted=[old]), cfg=cfg)) == 1


def test_an_unsafe_link_is_blanked(cfg):
    out = build(jobs(job_url=["javascript:alert(1)"]), cfg=cfg)
    assert out["job_url"].iloc[0] == ""


def test_build_does_not_modify_its_input(cfg):
    raw = jobs(title=["Senior Data Analyst", "Data Analyst"])
    before = raw.copy()
    build(raw, cfg=cfg)
    pd.testing.assert_frame_equal(raw, before)


# --- filter_view -------------------------------------------------------------------------------------------

@pytest.fixture
def ranked(cfg) -> pd.DataFrame:
    raw = jobs(title=["Data Analyst", "Data Engineer", "Junior Data Analyst", "Account Clerk"],
               company=["Acme", "Bolt", "Cora", "Dune"], site=["indeed", "naukri", "indeed", "lever"],
               description=["SQL Excel", "SQL", "SQL Excel", "filing"], location=["Pune", "Mumbai", "Pune", "Delhi"])
    return build(raw, cfg=cfg)


def keys(df: pd.DataFrame) -> list[str]:
    return sorted(df["company"])


def test_no_filters_changes_nothing(ranked):
    assert keys(service.filter_view(ranked, profile(), {})) == ["Acme", "Bolt", "Cora", "Dune"]


def test_text_search_covers_title_company_and_city(ranked):
    assert keys(service.filter_view(ranked, profile(), {}, q="bolt")) == ["Bolt"]
    assert keys(service.filter_view(ranked, profile(), {}, q="  PUNE ")) == ["Acme", "Cora"]
    assert keys(service.filter_view(ranked, profile(), {}, q="engineer")) == ["Bolt"]


def test_min_fit_is_inclusive(ranked):
    top = int(ranked["fit"].max())
    assert keys(service.filter_view(ranked, profile(), {}, min_fit=top))
    assert service.filter_view(ranked, profile(), {}, min_fit=top + 1).empty


def test_source_filter(ranked):
    assert keys(service.filter_view(ranked, profile(), {}, source="indeed")) == ["Acme", "Cora"]


def test_only_my_roles_filter(ranked):
    assert keys(service.filter_view(ranked, profile(), {}, only_roles=True)) == ["Acme", "Cora"]


def test_status_filters_open_and_exact(ranked):
    st = dict(zip(ranked["key"], ["applied"] * len(ranked)))
    one = ranked["key"].iloc[0]
    st = {one: "applied", ranked["key"].iloc[1]: "rejected", ranked["key"].iloc[2]: "interested"}
    assert len(service.filter_view(ranked, profile(), st, status="open")) == 2       # interested + untouched
    assert list(service.filter_view(ranked, profile(), st, status="applied")["key"]) == [one]
    assert len(service.filter_view(ranked, profile(), st, status="new")) == 1


def test_filters_on_an_empty_list_are_empty(cfg):
    empty = build(jobs(title=[]).iloc[0:0], cfg=cfg)
    assert service.filter_view(empty, profile(), {}, q="x", status="open", only_roles=True).empty


# --- why_parts and summary (the card chips and stat cards) -----------------------------------------------------

@pytest.mark.parametrize("why, skills, role", [
    ("sql, excel | role: Data Analyst", ["sql", "excel"], "Data Analyst"),
    ("sql", ["sql"], ""),
    ("role: Data Analyst", [], "Data Analyst"),
    ("no profile skills mentioned", [], ""),
    ("no profile skills mentioned | role: Data Analyst", [], "Data Analyst"),
    ("power bi,  data visualization ,", ["power bi", "data visualization"], ""),
    ("", [], ""), (None, [], ""), (float("nan"), [], ""),
])
def test_why_parts_splits_skills_and_role(why, skills, role):
    assert service.why_parts(why) == (skills, role)


def test_why_parts_of_the_real_ranking_output(cfg):
    out = build(jobs(title=["Data Analyst"], description=["SQL and Excel"]), cfg=cfg)
    skills, role = service.why_parts(out["why"].iloc[0])
    assert set(skills) == {"sql", "excel"} and role == "Data Analyst"


def test_summary_counts_the_matching_jobs_and_what_was_marked(cfg):
    ranked = build(jobs(title=["Data Analyst"] * 4, company=list("ABCD"), description=["SQL", "SQL Excel", "", ""]), cfg=cfg)
    k = list(ranked["key"])
    st = {k[0]: "applied", k[1]: "interested", k[2]: "interested", k[3]: "rejected", "stale-key": "applied"}
    s = service.summary(ranked, st)
    assert s == {"jobs": 4, "best": int(ranked["fit"].max()), "interested": 2, "applied": 1}


def test_summary_of_nothing_is_zeros(cfg):
    empty = build(jobs(title=[]).iloc[0:0], cfg=cfg)
    assert service.summary(empty, {}) == {"jobs": 0, "best": 0, "interested": 0, "applied": 0}
    assert service.summary(pd.DataFrame(), {"x": "applied"}) == {"jobs": 0, "best": 0, "interested": 0, "applied": 0}
