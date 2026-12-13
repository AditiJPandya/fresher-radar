"""The dashboard: FastAPI with server-rendered pages. Run it with `python -m web` (see web/__main__.py).

Pages: / (ranked jobs), /profile (resume, roles, experience, cities), /export.csv, /status (mark a job).
The resume file is read in a temporary folder and never kept: only the skills the user confirms are saved.

Single-user (default): one data folder is one person. Multi-user: every browser gets a random cookie and its own
folder <data dir>/visitors/<id>/ for its profile, preferences and statuses; the scraped jobs are shared read-only.
"""
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode

import pandas as pd
from docx.opc.exceptions import PackageNotFoundError
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from pypdf.errors import PyPdfError

from jsearch.profile import RESUME_TYPES, Profile, ProfileError, load_profile, resume_text
from web import insights, matcher, service, storage, upskill

logger = logging.getLogger("jsearch.web")
WEB_DIR = service.WEB_DIR
MAX_ROLES = 20
MAX_NAME = 80
MAX_YEARS = 60
MAX_DESCRIPTION = 20000
COOKIE = "visitor"
VISITOR_ID = re.compile(r"^[A-Za-z0-9_-]{22}$")  # what secrets.token_urlsafe(16) makes; also keeps ids out of path tricks
NO_VISITOR_PATHS = ("/static", "/healthz")


@dataclass(frozen=True)
class Paths:
    """Where one person's profile, preferences and statuses live."""
    profile: Path
    prefs: Path
    db: Path


def load_raw(path: Path, today: pd.Timestamp) -> pd.DataFrame | None:
    """Scraped postings: the CLI's jobs_raw.pkl, or the sample CSV (its days_ago column becomes dates)."""
    if not path.exists():
        return None
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path)
        if "days_ago" in df:
            df["date_posted"] = today.normalize() - pd.to_timedelta(df.pop("days_ago"), unit="D")
        return df
    return pd.read_pickle(path)


def safe_next(target: str) -> str:
    """Where to go after a form: only a path on this site (no '//host' or 'http:' open redirect)."""
    return target if target.startswith("/") and not target.startswith("//") and "\\" not in target else "/"


def visitor_paths(root: Path, visitor_id: str) -> Paths:
    folder = root / visitor_id
    return Paths(folder / "profile.yaml", folder / "preferences.json", folder / "web.db")


def prune_visitors(root: Path, ttl_days: int, max_visitors: int, now: float | None = None) -> int:
    """Delete visitor folders idle longer than ttl_days, then the least recently used beyond max_visitors.
    Returns how many were removed. Only folders whose name is a valid visitor id are ever touched."""
    if not root.is_dir():
        return 0
    now = time.time() if now is None else now
    folders = sorted((p for p in root.iterdir() if p.is_dir() and VISITOR_ID.match(p.name)),
                     key=lambda p: p.stat().st_mtime)
    doomed = [p for p in folders if now - p.stat().st_mtime > ttl_days * 86400]
    keep = [p for p in folders if p not in doomed]
    doomed += keep[:max(0, len(keep) - max_visitors)]
    for p in doomed:
        shutil.rmtree(p, ignore_errors=True)
    return len(doomed)


def create_app(cfg: dict, data_dir: Path, raw_path: Path, demo: bool = False, multi_user: bool = False,
               seed_profile: Path | None = None, secure_cookies: bool = False) -> FastAPI:
    """multi_user: one private profile per browser cookie. seed_profile: what a visitor with no profile of their
    own starts from (read-only; their own copy is made only when they save)."""
    settings = service.load_settings()
    vocab = service.load_skill_vocab()
    guides = upskill.load_guides()
    status_choices: list[str] = cfg["output"]["status_choices"]
    single = Paths(cfg["paths"]["profile"], data_dir / "preferences.json", data_dir / "web.db")
    visitors_root = data_dir / "visitors"
    app = FastAPI(title="fresher-radar", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=WEB_DIR / "templates")

    @app.middleware("http")
    async def identify_visitor(request: Request, call_next) -> Response:
        """Single-user: everyone is the one person. Multi-user: a valid cookie names the visitor's folder; no or
        a bad cookie means a new random id, set on the response."""
        new_id = None
        if not multi_user or request.url.path.startswith(NO_VISITOR_PATHS):
            request.state.paths = single
        else:
            vid = request.cookies.get(COOKIE, "")
            if not VISITOR_ID.match(vid):
                vid = new_id = secrets.token_urlsafe(16)
            request.state.paths = visitor_paths(visitors_root, vid)
            folder = request.state.paths.profile.parent
            if folder.is_dir():
                os.utime(folder)  # activity, so an in-use visitor is not pruned
            elif request.method == "POST":  # about to create a folder: make room first
                prune_visitors(visitors_root, settings.visitor_ttl_days, settings.max_visitors - 1)
        response = await call_next(request)
        if new_id:
            response.set_cookie(COOKIE, new_id, max_age=settings.visitor_ttl_days * 86400, httponly=True,
                                samesite="lax", secure=secure_cookies)
        return response

    def render(request: Request, name: str, status_code: int = 200, **ctx) -> Response:
        return templates.TemplateResponse(request, name, {"demo": demo, "multi_user": multi_user, **ctx},
                                          status_code=status_code)

    def profile_of(paths: Paths) -> Profile | None:
        """The visitor's own profile, else the seed one (multi-user demo), else None. Raises ProfileError."""
        own = load_profile(paths.profile)
        if own is None and multi_user and seed_profile is not None:
            return load_profile(seed_profile)
        return own

    def current_jobs(paths: Paths) -> tuple[Profile | None, pd.DataFrame | None, str | None]:
        """(profile, ranked jobs or None when nothing is scraped yet, profile problem)."""
        try:
            profile = profile_of(paths)
        except ProfileError as e:
            return None, None, str(e)
        if profile is None:
            return None, None, None
        raw = load_raw(raw_path, pd.Timestamp.now())
        if raw is None:
            return profile, None, None
        prefs = storage.load_prefs(paths.prefs)
        return profile, service.build_jobs(raw, profile, prefs, cfg, settings, pd.Timestamp.now()), None

    def statuses_of(paths: Paths) -> dict[str, str]:
        if not paths.db.exists():  # a visitor who never marked a job has no folder yet
            return {}
        with closing(storage.connect(paths.db)) as con:
            return storage.statuses(con)

    # --- dashboard ------------------------------------------------------------------------------------

    @app.get("/")
    def dashboard(request: Request, q: str = "", min_fit: int = 0, source: str = "", status: str = "",
                  only_roles: bool = False) -> Response:
        profile, jobs, problem = current_jobs(request.state.paths)
        if problem:
            return render(request, "profile.html", status_code=422, errors=[problem], form=blank_form(), notice="")
        if profile is None:
            return RedirectResponse("/profile", status_code=303)
        st = statuses_of(request.state.paths)
        if jobs is None:
            return render(request, "dashboard.html", profile=profile, rows=[], total=0, matching=0, sources=[],
                          stats=service.summary(pd.DataFrame(), {}),
                          limit=service.experience_limit(profile, cfg), statuses=status_choices, query="",
                          q=q, min_fit=min_fit, source=source, status=status, only_roles=only_roles,
                          empty="No scraped jobs yet. Run fetch_jobs.py, or start the dashboard with --demo.")
        view = service.filter_view(jobs, profile, st, q, min_fit, source, status, only_roles)
        rows = [to_row(r, st, profile) for r in view.head(settings.page_size).to_dict("records")]
        query = urlencode({k: v for k, v in {"q": q, "min_fit": min_fit or "", "source": source, "status": status,
                                              "only_roles": "on" if only_roles else ""}.items() if v})
        return render(request, "dashboard.html", profile=profile, rows=rows, total=len(jobs), matching=len(view),
                      stats=service.summary(jobs, st), sources=sorted(jobs["site"].dropna().unique()) if len(jobs) else [],
                      limit=service.experience_limit(profile, cfg), statuses=status_choices, query=query,
                      q=q, min_fit=min_fit, source=source, status=status, only_roles=only_roles,
                      empty="No jobs match your profile and filters yet." if not rows else "")

    def to_row(r: dict, st: dict[str, str], profile: Profile) -> dict:
        years, posted = r.get("min_years"), r.get("date_posted")
        skills, role = service.why_parts(r["why"])
        return {"key": r["key"], "title": r["title"], "company": r["company"], "location": r.get("location") or "",
                "url": r.get("job_url") or "", "fit": int(r["fit"]), "why": r["why"], "site": r["site"],
                "skills": skills, "role": role, "gap": len(service.skill_gap(r, profile, vocab)["missing"]),
                "years": "" if pd.isna(years) else f"{years:g}+",
                "posted": "" if pd.isna(posted) else str(pd.Timestamp(posted).date()),
                "status": st.get(r["key"], "new"), "internship": bool(r.get("internship"))}

    @app.get("/insights")
    def insights_page(request: Request, city: str = "", q: str = "") -> Response:
        """What the jobs for this experience level ask for. The profile's own city choice is ignored here so
        cities can be compared; `city` and `q` (words in the title) narrow the jobs looked at."""
        try:
            profile = profile_of(request.state.paths)
        except ProfileError:
            profile = None
        if profile is None:
            return RedirectResponse("/profile", status_code=303)
        raw = load_raw(raw_path, pd.Timestamp.now())
        prefs = storage.load_prefs(request.state.paths.prefs).model_copy(update={"cities": []})
        jobs = (service.build_jobs(raw, profile, prefs, cfg, settings, pd.Timestamp.now())
                if raw is not None else pd.DataFrame())
        if q.strip() and len(jobs):
            jobs = jobs[jobs["title"].fillna("").str.lower().str.contains(q.strip().lower(), regex=False)]
        everywhere = jobs  # the city table compares cities, so it is not narrowed to the chosen one
        if city in settings.insight_cities and len(jobs):
            spellings = settings.insight_cities[city]
            jobs = jobs[jobs["location"].fillna("").str.lower()
                        .map(lambda loc: any(s in loc for s in spellings)).astype(bool)]
        matrix = insights.skill_matrix(jobs, vocab) if len(jobs) else pd.DataFrame()
        top = insights.demand(matrix, profile, vocab, settings.insight_skills)
        cities = {"cities": [], "rows": []}
        if len(everywhere) and top:
            cities = insights.by_city(everywhere, insights.skill_matrix(everywhere, vocab), settings.insight_cities,
                                      [d["skill"] for d in top[:8]])
        learn = insights.unlocks(jobs, matrix, profile, cfg, vocab, settings.strong_fit, 5) if len(jobs) else []
        here = "/insights" + ("?" + urlencode({k: v for k, v in {"city": city, "q": q}.items() if v})
                              if city or q else "")
        return render(request, "insights.html", profile=profile, total=len(jobs),
                      strong=int((jobs["fit"] >= settings.strong_fit).sum()) if len(jobs) else 0,
                      demand=top, owned=sum(d["have"] for d in top), cities=cities, learn=learn,
                      city_choices=list(settings.insight_cities), city=city, q=q, here=here,
                      strong_fit=settings.strong_fit)

    @app.get("/upskill")
    def upskill_page(request: Request, q: str = "", skill: str = "") -> Response:
        """A learning plan from the skills the jobs ask for and the profile lacks. `skill` puts one first."""
        try:
            profile = profile_of(request.state.paths)
        except ProfileError:
            profile = None
        if profile is None:
            return RedirectResponse("/profile", status_code=303)
        raw = load_raw(raw_path, pd.Timestamp.now())
        prefs = storage.load_prefs(request.state.paths.prefs)
        jobs = (service.build_jobs(raw, profile, prefs, cfg, settings, pd.Timestamp.now())
                if raw is not None else pd.DataFrame())
        if q.strip() and len(jobs):
            jobs = jobs[jobs["title"].fillna("").str.lower().str.contains(q.strip().lower(), regex=False)]
        steps = (upskill.plan(jobs, insights.skill_matrix(jobs, vocab), profile, cfg, vocab, guides,
                              settings.strong_fit, settings.upskill_skills, focus=skill)
                 if len(jobs) else [])
        here = "/upskill" + ("?" + urlencode({"q": q}) if q else "")
        return render(request, "upskill.html", plan=steps, q=q, here=here)

    @app.get("/job/{key}")
    def job_page(request: Request, key: str, back: str = "/") -> Response:
        """One job: what it asks for against your profile, and a way to add a missing skill."""
        profile, jobs, problem = current_jobs(request.state.paths)
        if problem or profile is None:
            return RedirectResponse("/profile", status_code=303)
        match = jobs[jobs["key"] == key] if jobs is not None and len(jobs) else None
        if match is None or match.empty:
            raise HTTPException(404, "That job is not on your list (it may have expired or no longer match your profile).")
        row = match.iloc[0].to_dict()
        st = statuses_of(request.state.paths)
        desc = " ".join(str(row.get("description") or "").split())
        row_view = to_row(row, st, profile)
        return render(request, "job.html", job=row_view, gap=service.skill_gap(row, profile, vocab),
                      description=desc[:settings.description_chars] + ("…" if len(desc) > settings.description_chars else ""),
                      back=safe_next(back), here=f"/job/{quote(key, safe='')}", statuses=status_choices,
                      limit=service.experience_limit(profile, cfg), profile=profile)

    @app.post("/profile/skills")
    def add_skill(request: Request, skill: str = Form(""), next: str = Form("/")) -> Response:
        """Adds one skill (as 'familiar', weight 1) to the profile; the person can raise it on the profile page."""
        name = service.clean_skill(skill)
        if not name:
            raise HTTPException(400, "That is not a usable skill name.")
        try:
            profile = profile_of(request.state.paths)
        except ProfileError as e:
            raise HTTPException(422, str(e)) from None
        if profile is None:
            return RedirectResponse("/profile", status_code=303)
        if name not in profile.skills:  # never lower the weight of a skill already there
            skills = {**profile.skills, name: 1}
            storage.save_profile(service.make_profile(profile, profile.name, profile.experience_years,
                                                      profile.target_roles, skills, vocab), request.state.paths.profile)
        return RedirectResponse(safe_next(next), status_code=303)

    @app.post("/status")
    def set_status(request: Request, key: str = Form(...), status: str = Form(...), next: str = Form("/")) -> Response:
        if status not in status_choices:
            raise HTTPException(400, f"status must be one of {status_choices}")
        if not key or len(key) > 300:
            raise HTTPException(400, "bad job key")
        with closing(storage.connect(request.state.paths.db)) as con:
            storage.set_status(con, key, status)
        return RedirectResponse(safe_next(next), status_code=303)

    @app.get("/export.csv")
    def export_csv(request: Request, q: str = "", min_fit: int = 0, source: str = "", status: str = "",
                   only_roles: bool = False) -> Response:
        profile, jobs, problem = current_jobs(request.state.paths)
        if problem or profile is None or jobs is None:
            raise HTTPException(404, problem or "no profile or no scraped jobs yet")
        st = statuses_of(request.state.paths)
        view = service.filter_view(jobs, profile, st, q, min_fit, source, status, only_roles).head(settings.page_size)
        cols = cfg["output"]["columns"]
        out = view.assign(status=view["key"].map(lambda k: st.get(k, "new"))) if len(view) else view.assign(status="")
        out = out.reindex(columns=[c for c in cols if c in out] + ["status"]).rename(columns=cols)
        body = out.map(service.csv_safe).to_csv(index=False)
        return Response(body, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="jobs.csv"'})

    # --- profile --------------------------------------------------------------------------------------

    def blank_form() -> dict:
        return {"name": "", "experience_years": "", "roles": "", "cities": "", "skills": "",
                "include_internships": True}

    def saved_form(paths: Paths) -> dict:
        try:
            profile = profile_of(paths)
        except ProfileError:
            profile = None
        if profile is None:
            return blank_form()
        prefs = storage.load_prefs(paths.prefs)
        return {"name": profile.name, "experience_years": f"{profile.experience_years:g}",
                "roles": "\n".join(profile.target_roles), "cities": ", ".join(prefs.cities),
                "skills": service.skills_to_text(profile.skills), "include_internships": prefs.include_internships}

    @app.get("/profile")
    def profile_page(request: Request) -> Response:
        return render(request, "profile.html", errors=[], form=saved_form(request.state.paths), notice="")

    def read_form(name: str, experience_years: str, roles: str, cities: str, skills: str,
                  include_internships: bool) -> dict:
        return {"name": name, "experience_years": experience_years, "roles": roles, "cities": cities,
                "skills": skills, "include_internships": include_internships}

    @app.post("/profile/resume")
    def read_resume(request: Request, resume: UploadFile | None = None, name: str = Form(""),
                    experience_years: str = Form(""), roles: str = Form(""), cities: str = Form(""),
                    skills: str = Form(""), include_internships: bool = Form(False)) -> Response:
        """Reads the uploaded resume and puts the skills it finds in the form for the user to review: nothing is saved."""
        form = read_form(name, experience_years, roles, cities, skills, include_internships)
        text, problem = read_upload(resume)
        if problem:
            return render(request, "profile.html", status_code=422, errors=[problem], form=form, notice="")
        found = service.extract_skills(text, vocab, settings.skill_cap)
        try:
            typed = service.parse_skills(skills, settings.default_skill_weight)
        except ValueError:
            typed = {}
        merged = {**found, **typed}  # what the user typed wins over what was found
        form["skills"] = service.skills_to_text(merged)
        notice = (f"Found {len(found)} skills in your resume. Review them: delete wrong ones, set weights "
                  f"(3 core, 2 solid, 1 familiar), then save." if found else
                  "No known skills were found in the resume. Type yours in below.")
        return render(request, "profile.html", errors=[], form=form, notice=notice)

    def read_upload(resume: UploadFile | None) -> tuple[str, str]:
        """(the resume's text, '') or ('', why it can't be used). The file is only ever in a temporary folder."""
        problem = ""
        text = ""
        suffix = Path(resume.filename or "").suffix.lower() if resume else ""
        if resume is None or not resume.filename:
            problem = "Choose a resume file first."
        elif suffix not in RESUME_TYPES:
            problem = "The resume must be a .pdf or .docx file."
        else:
            data = resume.file.read(settings.max_resume_mb * 1024 * 1024 + 1)
            if len(data) > settings.max_resume_mb * 1024 * 1024:
                problem = f"The resume is larger than {settings.max_resume_mb} MB."
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / f"resume{suffix}"  # never the uploaded name
                    path.write_bytes(data)
                    try:
                        text = resume_text(path)
                    except (PyPdfError, PackageNotFoundError, zipfile.BadZipFile, OSError, ValueError) as e:
                        logger.warning(f"could not read an uploaded resume ({type(e).__name__}: {e})")
                        problem = "That file could not be read. Is it a real, unprotected PDF or Word document?"
        if not problem and not text:
            problem = "No text found in the resume (a scanned image?). Type your skills in instead."
        return ("", problem) if problem else (text, "")

    # --- check a pasted job ---------------------------------------------------------------------------

    def check_view(request: Request, description: str = "", result: dict | None = None, error: str = "",
                   used_resume: bool = False, status_code: int = 200) -> Response:
        return render(request, "check.html", status_code=status_code, description=description, result=result,
                      error=error, used_resume=used_resume, max_chars=MAX_DESCRIPTION)

    @app.get("/check")
    def check_page(request: Request) -> Response:
        return check_view(request)

    @app.post("/check")
    def check_job(request: Request, description: str = Form(""), resume: UploadFile | None = None) -> Response:
        """Compares a pasted job description with the profile (and a resume, if one is attached). Saves nothing."""
        try:
            profile = profile_of(request.state.paths)
        except ProfileError:
            profile = None
        if profile is None:
            return RedirectResponse("/profile", status_code=303)
        if not description.strip():
            return check_view(request, error="Paste a job description first.", status_code=422)
        if len(description) > MAX_DESCRIPTION:
            return check_view(request, error=f"That is longer than {MAX_DESCRIPTION:,} characters. Paste just the "
                                             f"job description.", status_code=422)
        text = None
        if resume is not None and resume.filename:
            text, problem = read_upload(resume)
            if problem:
                return check_view(request, description, error=problem, status_code=422)
        result = matcher.check(description, profile, vocab, cfg["filters"]["experience_context_chars"], text)
        return check_view(request, description, result=result, used_resume=text is not None)

    @app.post("/profile")
    def save_profile(request: Request, name: str = Form(""), experience_years: str = Form(""),
                     roles: str = Form(""), cities: str = Form(""), skills: str = Form(""),
                     include_internships: bool = Form(False)) -> Response:
        form = read_form(name, experience_years, roles, cities, skills, include_internships)
        errors: list[str] = []
        name = name.strip()
        if not name or len(name) > MAX_NAME:
            errors.append(f"Enter your name (up to {MAX_NAME} characters).")
        years = 0.0
        try:
            years = float(experience_years)
            if not 0 <= years <= MAX_YEARS:
                raise ValueError
        except ValueError:
            errors.append(f"Years of experience must be a number from 0 to {MAX_YEARS} (0 for a fresher).")
        role_list = service.split_list(roles)
        if not role_list:
            errors.append("Enter at least one role you want, one per line (for example: Data Analyst).")
        elif len(role_list) > MAX_ROLES:
            errors.append(f"Choose at most {MAX_ROLES} roles.")
        skill_map: dict[str, int] = {}
        try:
            skill_map = service.parse_skills(skills, settings.default_skill_weight)
        except ValueError as e:
            errors.append(str(e))
        if not skill_map and not any("skill" in e for e in errors):
            errors.append("Add at least one skill (upload a resume to find them, or type them in).")
        profile = None
        if not errors:
            try:
                profile = service.make_profile(profile_of(request.state.paths), name, years, role_list, skill_map, vocab)
            except (ValidationError, ProfileError) as e:
                errors.append(f"The profile is not valid: {e}")
        if errors:
            return render(request, "profile.html", status_code=422, errors=errors, form=form, notice="")
        paths = request.state.paths
        storage.save_profile(profile, paths.profile)
        storage.save_prefs(service.Preferences(cities=service.split_list(cities),
                                               include_internships=include_internships), paths.prefs)
        return RedirectResponse("/", status_code=303)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    return app
