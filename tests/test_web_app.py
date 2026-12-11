"""The dashboard end to end, in process: forms, resume upload, statuses, CSV. No network, files only in tmp_path."""
import csv
import io
from pathlib import Path

import pandas as pd
import pytest
from docx import Document
from fastapi.testclient import TestClient

from jsearch.profile import load_profile
from web import service, storage
from web.app import create_app, safe_next

SAMPLE = Path(__file__).resolve().parent.parent / "web" / "sample" / "raw_jobs.csv"
FORM = {"name": "Asha", "experience_years": "0", "roles": "Data Analyst\nBusiness Analyst", "cities": "",
        "skills": "sql: 3\nexcel: 2", "include_internships": "on"}


@pytest.fixture
def client(cfg):
    return TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False)


def saved(client: TestClient) -> TestClient:
    """A client whose profile is already saved."""
    assert client.post("/profile", data=FORM).status_code == 303
    return client


def client_with(cfg, tmp_path, rows: list[dict]) -> TestClient:
    path = tmp_path / "raw.csv"
    base = {"company": "Acme", "location": "Pune", "job_url": "https://example.com/1", "days_ago": 1,
            "site": "indeed", "description": "SQL Excel", "title": "Data Analyst"}
    pd.DataFrame([{**base, **r} for r in rows]).to_csv(path, index=False)
    return saved(TestClient(create_app(cfg, cfg["env"]["data_dir"], path), follow_redirects=False))


# --- first visit and the profile form -----------------------------------------------------------------------

def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_without_a_profile_the_dashboard_sends_you_to_the_form(client):
    r = client.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/profile"


def test_the_profile_form_renders_empty_the_first_time(client):
    r = client.get("/profile")
    assert r.status_code == 200 and "Years of experience" in r.text and 'name="resume"' in r.text


def test_saving_a_valid_profile_stores_it_and_shows_jobs(client, cfg):
    r = client.post("/profile", data={**FORM, "cities": "Pune, Remote", "include_internships": ""})
    assert r.status_code == 303 and r.headers["location"] == "/"
    p = load_profile(cfg["paths"]["profile"])
    assert (p.name, p.experience_years, p.target_roles) == ("Asha", 0, ["Data Analyst", "Business Analyst"])
    assert p.skills == {"sql": 3, "excel": 2}
    prefs = storage.load_prefs(cfg["env"]["data_dir"] / "preferences.json")
    assert prefs.cities == ["Pune", "Remote"] and prefs.include_internships is False
    page = client.get("/")
    assert page.status_code == 200 and "Jobs for Asha" in page.text and "Data Analyst" in page.text


def test_the_saved_form_is_shown_again_on_the_profile_page(client):
    saved(client)
    text = client.get("/profile").text
    assert 'value="Asha"' in text and "sql: 3" in text and "Business Analyst" in text


@pytest.mark.parametrize("change, message", [
    ({"name": "  "}, "Enter your name"),
    ({"experience_years": "abc"}, "Years of experience must be a number"),
    ({"experience_years": "-1"}, "Years of experience must be a number"),
    ({"experience_years": "61"}, "Years of experience must be a number"),
    ({"roles": " , \n"}, "at least one role"),
    ({"roles": "\n".join(f"Role {i}" for i in range(21))}, "at most 20 roles"),
    ({"skills": "sql: 9"}, "skill weight must be 1, 2 or 3"),
    ({"skills": ""}, "at least one skill"),
])
def test_invalid_forms_are_refused_with_a_reason_and_save_nothing(client, cfg, change, message):
    r = client.post("/profile", data={**FORM, **change})
    assert r.status_code == 422 and message in r.text
    assert not cfg["paths"]["profile"].exists()
    assert 'value="Asha"' in r.text or "name" in change   # what was typed is kept in the form


def test_several_mistakes_are_all_listed(client):
    r = client.post("/profile", data={**FORM, "name": "", "roles": "", "experience_years": "x"})
    assert r.text.count("<li>") == 3


def test_saving_again_keeps_the_existing_summary_and_resumes(client, cfg):
    path = cfg["paths"]["profile"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("name: Old\nexperience_years: 1\nsummary: keep me\ntarget_roles: [X]\nskills: {sql: 1}\n"
                    "resumes:\n  - {label: Main, file: a.pdf, focus: [sql]}\n", encoding="utf-8")
    saved(client)
    p = load_profile(path)
    assert p.summary == "keep me" and [r.label for r in p.resumes] == ["Main"] and p.name == "Asha"


def test_a_broken_profile_file_is_reported_not_a_crash(client, cfg):
    cfg["paths"]["profile"].parent.mkdir(parents=True, exist_ok=True)
    cfg["paths"]["profile"].write_text("skills: [", encoding="utf-8")
    r = client.get("/")
    assert r.status_code == 422 and "not valid YAML" in r.text


# --- resume upload -------------------------------------------------------------------------------------------

def docx_bytes(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def upload(client: TestClient, filename: str, content: bytes, **fields):
    return client.post("/profile/resume", data={**FORM, **fields}, files={"resume": (filename, content)})


def test_a_resume_fills_in_skills_for_review_and_saves_nothing(client, cfg):
    r = upload(client, "me.docx", docx_bytes("SQL SQL SQL and Tableau. Phone 9999999999, 12 Main Road."),
               skills="")
    assert r.status_code == 200 and "sql: 3" in r.text and "tableau: 1" in r.text and "Found 2 skills" in r.text
    assert "9999999999" not in r.text and "Main Road" not in r.text
    assert not cfg["paths"]["profile"].exists()
    assert not list(cfg["env"]["data_dir"].rglob("*.docx"))           # the file itself is not kept


def test_typed_skills_win_over_found_ones_and_are_kept(client):
    r = upload(client, "me.docx", docx_bytes("SQL SQL SQL"), skills="sql: 1\nmy own skill: 2")
    assert ">sql: 1\nmy own skill: 2</textarea>" in r.text      # the skills box: typed weight kept, extra skill kept


def test_a_resume_with_no_known_skills_says_so(client):
    r = upload(client, "me.docx", docx_bytes("Gardening and cooking."), skills="")
    assert r.status_code == 200 and "No known skills" in r.text


@pytest.mark.parametrize("filename, content, message", [
    ("me.txt", b"hello", "must be a .pdf or .docx"),
    ("me.pdf", b"this is not a pdf", "could not be read"),
    ("me.docx", b"this is not a docx", "could not be read"),
    ("me.pdf", b"x" * (5 * 1024 * 1024 + 1), "larger than 5 MB"),
])
def test_bad_uploads_are_refused_with_a_reason(client, filename, content, message):
    r = upload(client, filename, content)
    assert r.status_code == 422 and message in r.text


def test_posting_without_a_file_asks_for_one(client):
    r = client.post("/profile/resume", data=FORM)
    assert r.status_code == 422 and "Choose a resume file" in r.text


def test_an_empty_docx_reports_no_text(client):
    r = upload(client, "me.docx", docx_bytes("   "))
    assert r.status_code == 422 and "No text found" in r.text


# --- the dashboard -------------------------------------------------------------------------------------------

def test_the_dashboard_hides_jobs_needing_more_experience_than_the_profile_has(client, cfg):
    saved(client)
    text = client.get("/").text
    assert "Senior Data Analyst" not in text and "Lead Business Analyst" not in text
    assert "asking for more than 2 years" in text or "more than 2 years" in text


def test_more_years_show_more_jobs(client):
    saved(client)
    fresher = client.get("/").text
    client.post("/profile", data={**FORM, "experience_years": "8"})
    assert "Senior Data Analyst" in client.get("/").text and "Senior Data Analyst" not in fresher


def test_filters_narrow_the_list_and_are_remembered_in_the_form(client):
    saved(client)
    text = client.get("/", params={"q": "intern", "status": "open", "only_roles": "on"}).text
    assert 'value="intern"' in text and "checked" in text


def test_the_page_says_when_nothing_is_scraped_yet(cfg):
    c = saved(TestClient(create_app(cfg, cfg["env"]["data_dir"], cfg["env"]["data_dir"] / "absent.pkl"),
                         follow_redirects=False))
    assert "No scraped jobs yet" in c.get("/").text


def test_no_matches_says_so(client):
    saved(client)
    assert "No jobs match" in client.get("/", params={"q": "zzzz-nothing"}).text


def test_job_text_is_escaped_in_the_page(cfg, tmp_path):
    c = client_with(cfg, tmp_path, [{"title": "<script>alert(1)</script> Data Analyst"}])
    text = c.get("/").text
    assert "<script>alert(1)</script>" not in text and "&lt;script&gt;" in text


def test_a_javascript_link_is_not_rendered_as_a_link(cfg, tmp_path):
    c = client_with(cfg, tmp_path, [{"job_url": "javascript:alert(1)"}])
    assert "javascript:" not in c.get("/").text


# --- statuses ------------------------------------------------------------------------------------------------

def first_key(client: TestClient) -> str:
    text = client.get("/").text
    return text.split('name="key" value="')[1].split('"')[0]


def test_marking_a_job_applied_hides_it_from_open_and_survives_a_reload(client):
    saved(client)
    key = first_key(client)
    r = client.post("/status", data={"key": key, "status": "applied", "next": "/?status=open"})
    assert r.status_code == 303 and r.headers["location"] == "/?status=open"
    assert f'value="{key}"' not in client.get("/", params={"status": "open"}).text
    assert f'value="{key}"' in client.get("/", params={"status": "applied"}).text


def test_reset_puts_a_job_back_to_new(client, cfg):
    saved(client)
    key = first_key(client)
    client.post("/status", data={"key": key, "status": "interested"})
    client.post("/status", data={"key": key, "status": "new"})
    with storage.connect(cfg["env"]["data_dir"] / "web.db") as con:
        assert storage.statuses(con) == {}


@pytest.mark.parametrize("data", [{"key": "k", "status": "hacked"}, {"key": "k" * 301, "status": "applied"}])
def test_bad_status_requests_are_refused(client, data):
    assert client.post("/status", data=data).status_code == 400


@pytest.mark.parametrize("data", [{"key": "", "status": "applied"}, {"status": "applied"}, {"key": "k"}])
def test_incomplete_status_requests_are_refused(client, data):
    assert client.post("/status", data=data).status_code == 422


@pytest.mark.parametrize("target, expected", [("/?q=a", "/?q=a"), ("//evil.com", "/"), ("https://evil.com", "/"),
                                              ("/\\evil.com", "/"), ("", "/")])
def test_redirects_stay_on_this_site(target, expected):
    assert safe_next(target) == expected


# --- CSV -----------------------------------------------------------------------------------------------------

def parse(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


def test_csv_download_has_the_columns_the_status_and_the_filters(client, cfg):
    saved(client)
    r = client.get("/export.csv", params={"q": "analyst"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = parse(r.text)
    assert rows and all("analyst" in row[cfg["output"]["columns"]["title"]].lower() for row in rows)
    assert {"fit", "title", "company", "URL", "status"} <= set(rows[0])
    fits = [int(row["fit"]) for row in rows]
    assert fits == sorted(fits, reverse=True)


def test_csv_cells_that_look_like_formulas_are_defused(cfg, tmp_path):
    c = client_with(cfg, tmp_path, [{"title": '=HYPERLINK("http://evil.example","x") Data Analyst'}])
    rows = parse(c.get("/export.csv").text)
    assert rows[0][cfg["output"]["columns"]["title"]].startswith("'=")


def test_csv_needs_a_profile_and_jobs(client):
    assert client.get("/export.csv").status_code == 404


def test_the_csv_respects_the_page_size(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "load_settings", lambda: service.Settings(
        max_age_days=30, senior_from_years=8, skill_cap=30, max_resume_mb=5, page_size=3, default_skill_weight=2,
        description_chars=1500, visitor_ttl_days=7, max_visitors=500))
    c = saved(TestClient(create_app(cfg, cfg["env"]["data_dir"], SAMPLE), follow_redirects=False))
    assert len(parse(c.get("/export.csv").text)) == 3


# --- multi-user: one private profile per browser -----------------------------------------------------------

import os
import time

from web.app import COOKIE, VISITOR_ID, prune_visitors

SEED = Path(__file__).resolve().parent.parent / "web" / "sample" / "profile.yaml"


def multi_app(cfg, **kw):
    return create_app(cfg, cfg["env"]["data_dir"], SAMPLE, multi_user=True, **kw)


def browser(app) -> TestClient:
    """A new browser: its own cookie jar."""
    return TestClient(app, follow_redirects=False)


def visitor_folders(cfg) -> list[Path]:
    root = cfg["env"]["data_dir"] / "visitors"
    return sorted(root.iterdir()) if root.exists() else []


def test_two_browsers_keep_separate_profiles(cfg):
    app = multi_app(cfg)
    a, b = browser(app), browser(app)
    assert a.post("/profile", data={**FORM, "name": "Alice", "roles": "Data Analyst"}).status_code == 303
    assert b.post("/profile", data={**FORM, "name": "Bob", "roles": "Product Analyst"}).status_code == 303
    assert "Jobs for Alice" in a.get("/").text and "Jobs for Bob" in b.get("/").text
    assert 'value="Alice"' in a.get("/profile").text and 'value="Alice"' not in b.get("/profile").text
    assert len(visitor_folders(cfg)) == 2


def test_the_same_browser_stays_the_same_visitor(cfg):
    a = browser(multi_app(cfg))
    a.post("/profile", data=FORM)
    a.post("/profile", data={**FORM, "name": "Renamed"})
    assert "Jobs for Renamed" in a.get("/").text and len(visitor_folders(cfg)) == 1


def test_statuses_are_private_to_each_visitor(cfg):
    app = multi_app(cfg)
    a, b = saved(browser(app)), saved(browser(app))
    key = first_key(a)
    a.post("/status", data={"key": key, "status": "applied"})
    assert f'value="{key}"' not in a.get("/", params={"status": "open"}).text
    assert f'value="{key}"' in b.get("/", params={"status": "open"}).text


def test_the_cookie_is_random_httponly_samesite_and_set_once(cfg):
    a = browser(multi_app(cfg))
    first = a.get("/profile")
    header = first.headers["set-cookie"]
    assert header.startswith(f"{COOKIE}=") and "HttpOnly" in header and "SameSite=lax" in header.replace("Lax", "lax")
    assert "Secure" not in header
    assert VISITOR_ID.match(a.cookies[COOKIE])
    assert "set-cookie" not in a.get("/profile").headers          # already identified


def test_two_new_visitors_get_different_ids(cfg):
    app = multi_app(cfg)
    assert browser(app).get("/profile").cookies[COOKIE] != browser(app).get("/profile").cookies[COOKIE]


def test_secure_cookies_when_asked(cfg):
    r = browser(multi_app(cfg, secure_cookies=True)).get("/profile")
    assert "Secure" in r.headers["set-cookie"]


@pytest.mark.parametrize("forged", ["../../etc", "..%2F..%2Fsecrets", "x" * 22 + "/..", "short", "a" * 23, "bad id with spaces!!!"])
def test_a_forged_cookie_is_replaced_and_never_used_as_a_path(cfg, forged):
    app = multi_app(cfg)
    c = browser(app)
    c.cookies.set(COOKIE, forged)
    r = c.post("/profile", data=FORM)
    assert r.status_code == 303 and "set-cookie" in r.headers       # a fresh id was issued
    assert all(VISITOR_ID.match(p.name) for p in visitor_folders(cfg))
    assert not (cfg["env"]["data_dir"] / "etc").exists()


def test_health_and_static_do_not_create_visitors(cfg):
    c = browser(multi_app(cfg))
    r1, r2 = c.get("/healthz"), c.get("/static/style.css")
    assert "set-cookie" not in r1.headers and "set-cookie" not in r2.headers and r2.status_code == 200


def test_single_user_mode_sets_no_cookie_and_makes_no_visitor_folders(client, cfg):
    r = saved(client).get("/")
    assert "set-cookie" not in r.headers and not visitor_folders(cfg)


def test_a_new_visitor_starts_from_the_seed_profile_without_creating_a_folder(cfg):
    c = browser(multi_app(cfg, seed_profile=SEED))
    page = c.get("/")
    assert page.status_code == 200 and "Jobs for Demo Student" in page.text
    assert 'value="Demo Student"' in c.get("/profile").text
    assert not visitor_folders(cfg)                                  # reading made nothing on disk


def test_saving_makes_the_visitors_own_copy_and_leaves_the_seed_alone(cfg):
    before = SEED.read_text(encoding="utf-8")
    c = browser(multi_app(cfg, seed_profile=SEED))
    c.post("/profile", data={**FORM, "name": "Mine"})
    assert "Jobs for Mine" in c.get("/").text and len(visitor_folders(cfg)) == 1
    assert SEED.read_text(encoding="utf-8") == before
    assert "Jobs for Demo Student" in browser(multi_app(cfg, seed_profile=SEED)).get("/").text


def test_the_oldest_visitors_are_pruned_when_the_cap_is_reached(cfg, monkeypatch):
    real = service.load_settings()
    monkeypatch.setattr(service, "load_settings", lambda: real.model_copy(update={"max_visitors": 2}))
    app = multi_app(cfg)
    clients = [browser(app) for _ in range(3)]
    for i, c in enumerate(clients):
        c.post("/profile", data={**FORM, "name": f"V{i}"})
        time.sleep(0.05)
    assert len(visitor_folders(cfg)) == 2
    assert "Jobs for V2" in clients[2].get("/").text                 # the newest survived


# --- prune_visitors on its own --------------------------------------------------------------------------------

def make_visitor(root: Path, name: str, age_days: float) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "profile.yaml").write_text("x", encoding="utf-8")
    t = time.time() - age_days * 86400
    os.utime(folder, (t, t))
    return folder


def test_prune_removes_idle_folders_and_keeps_active_ones(tmp_path):
    old, new = make_visitor(tmp_path, "o" * 22, 10), make_visitor(tmp_path, "n" * 22, 1)
    assert prune_visitors(tmp_path, ttl_days=7, max_visitors=10) == 1
    assert not old.exists() and new.exists()


def test_prune_exactly_at_the_ttl_is_kept(tmp_path):
    folder = make_visitor(tmp_path, "e" * 22, 0)
    now = folder.stat().st_mtime + 7 * 86400
    assert prune_visitors(tmp_path, ttl_days=7, max_visitors=10, now=now) == 0 and folder.exists()


def test_prune_keeps_the_most_recent_up_to_the_cap(tmp_path):
    folders = [make_visitor(tmp_path, f"{c}" * 22, age) for c, age in (("a", 3), ("b", 2), ("c", 1))]
    assert prune_visitors(tmp_path, ttl_days=7, max_visitors=2) == 1
    assert [f.exists() for f in folders] == [False, True, True]


def test_prune_never_touches_folders_that_are_not_visitor_ids(tmp_path):
    other = make_visitor(tmp_path, "not-a-visitor-id", 100)
    (tmp_path / "loose.txt").write_text("x", encoding="utf-8")
    assert prune_visitors(tmp_path, ttl_days=7, max_visitors=1) == 0 and other.exists()


def test_prune_without_a_folder_does_nothing(tmp_path):
    assert prune_visitors(tmp_path / "absent", ttl_days=7, max_visitors=1) == 0


# --- light / dark theme --------------------------------------------------------------------------------------

import re

CSS = (Path(__file__).resolve().parent.parent / "web" / "static" / "style.css").read_text(encoding="utf-8")


def declarations(block: str) -> dict[str, str]:
    """{'--bg': '#0f131b', ...}: the custom properties and color-scheme set in a CSS block."""
    return dict(re.findall(r"(--[\w-]+|color-scheme)\s*:\s*([^;]+);", block))


def block_of(selector: str) -> str:
    """The text between the braces of the first rule whose selector is exactly `selector`."""
    m = re.search(re.escape(selector) + r"\s*\{(.*?)\n\s*\}", CSS, re.S)
    assert m, f"no rule for {selector}"
    return m.group(1)


def test_the_page_loads_the_theme_script_and_has_a_toggle(client):
    page = saved(client).get("/").text
    assert '<script src="/static/theme.js"></script>' in page and 'id="theme-toggle"' in page
    assert "hidden" in page.split('id="theme-toggle"')[1].split(">")[0]      # shown by the script, so none without JS


def test_the_theme_script_is_served_and_guards_storage(client):
    r = client.get("/static/theme.js")
    assert r.status_code == 200 and "localStorage" in r.text
    assert r.text.count("try {") >= 2                                        # reads and writes can both be blocked
    assert 'getAttribute("data-theme")' in r.text and '"light"' in r.text and '"dark"' in r.text


def test_the_stylesheet_is_served(client):
    assert client.get("/static/style.css").status_code == 200


def test_the_two_dark_blocks_are_identical():
    by_system = declarations(block_of(':root:not([data-theme="light"])'))
    by_choice = declarations(block_of(':root[data-theme="dark"]'))
    assert by_system == by_choice and by_system["color-scheme"] == "dark"


def test_dark_overrides_every_colour_the_light_theme_defines():
    light = declarations(block_of(":root"))
    dark = declarations(block_of(':root[data-theme="dark"]'))
    colours = {k for k in light if k not in ("--radius", "color-scheme")}
    assert colours <= set(dark), f"dark mode forgets: {sorted(colours - set(dark))}"   # else half the page stays light
    assert light["color-scheme"] == "light"


def test_dark_changes_the_main_colours():
    light = declarations(block_of(":root"))
    dark = declarations(block_of(':root[data-theme="dark"]'))
    assert all(light[k] != dark[k] for k in ("--bg", "--surface", "--text", "--line", "--accent"))


def test_every_colour_the_styles_use_is_defined(client):
    used = set(re.findall(r"var\((--[\w-]+)\)", CSS))
    local = {"--p", "--c", "--heat"}     # set on the fit ring or a table cell, not theme colours
    defined = set(declarations(block_of(":root")))
    assert used - local <= defined, sorted(used - local - defined)
