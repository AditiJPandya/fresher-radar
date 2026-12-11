"""Pure logic for the web dashboard (no web framework, no I/O beyond the two JSON files next to it).

Skills from resume text, the profile a form makes, and the ranked, filtered job list. The ranking itself is the
CLI's own (jsearch.ranking.score) and the experience limit is the CLI's rule, so both tools agree.
"""
import json
import re
from math import floor
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from jsearch import filters, ranking, store
from jsearch.profile import Profile
from jsearch.ranking import term_rx, words

WEB_DIR = Path(__file__).resolve().parent
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
MAX_SKILL_NAME = 40


class Settings(BaseModel):
    """web/settings.json: the dashboard's own knobs (what to search for stays in config.json)."""
    model_config = ConfigDict(extra="forbid")
    max_age_days: int = Field(gt=0)             # postings older than this are hidden (a source's own max_age_days wins)
    senior_from_years: float = Field(ge=0)      # below this experience, senior-sounding titles are hidden
    skill_cap: int = Field(gt=0)                # most skills taken from one resume
    max_resume_mb: int = Field(gt=0)
    page_size: int = Field(gt=0)                # most jobs shown (and exported) at once
    default_skill_weight: int = Field(ge=1, le=3)
    description_chars: int = Field(gt=0)        # how much of a posting's text the job page shows
    visitor_ttl_days: int = Field(gt=0)         # multi-user: a visitor's folder (and cookie) lives this long unused
    max_visitors: int = Field(gt=0)             # multi-user: the least recently used folders beyond this are deleted
    strong_fit: int = Field(default=60, ge=1, le=100)      # insights: a job at or above this fit is a strong match
    insight_skills: int = Field(default=12, gt=0)          # insights: how many skills the demand chart lists
    insight_cities: dict[str, list[str]] = {}              # insights: city shown -> spellings in a job's location
    upskill_skills: int = Field(default=8, gt=0)           # upskill: how many skills the learning plan lists


class Preferences(BaseModel):
    """What the profile doesn't hold: where to look, and whether internships are wanted."""
    model_config = ConfigDict(extra="forbid")
    cities: list[str] = []
    include_internships: bool = True


def load_settings(path: Path = WEB_DIR / "settings.json") -> Settings:
    return Settings.model_validate_json(path.read_text(encoding="utf-8"))


def load_skill_vocab(path: Path = WEB_DIR / "skills.json") -> dict[str, list[str]]:
    """{skill: other spellings} that can be recognised in a resume."""
    return json.loads(path.read_text(encoding="utf-8"))


# --- forms -> profile -------------------------------------------------------------------------------------

def split_list(text: str) -> list[str]:
    """'a, b\\nc' -> ['a', 'b', 'c']; blanks dropped, repeats (any case) dropped, order kept."""
    seen: dict[str, str] = {}
    for part in re.split(r"[,\n;]+", text):
        part = part.strip()
        if part:
            seen.setdefault(part.lower(), part)
    return list(seen.values())


def parse_skills(text: str, default_weight: int) -> dict[str, int]:
    """Lines like 'sql: 3' or just 'sql' (default weight). Raises ValueError naming a bad line."""
    skills: dict[str, int] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        name, sep, weight = line.rpartition(":")
        if not sep:
            name, weight = line, ""
        name = name.strip().lower()
        if not name:
            raise ValueError(f"skill line has no name: {line!r}")
        try:
            w = int(weight) if weight.strip() else default_weight
        except ValueError:
            raise ValueError(f"skill weight must be 1, 2 or 3: {line!r}") from None
        if w not in (1, 2, 3):
            raise ValueError(f"skill weight must be 1, 2 or 3: {line!r}")
        skills[name] = w
    return skills


def skills_to_text(skills: dict[str, int]) -> str:
    return "\n".join(f"{s}: {w}" for s, w in skills.items())


def extract_skills(text: str, vocab: dict[str, list[str]], cap: int) -> dict[str, int]:
    """Vocabulary skills found in a resume: 3 when mentioned three or more times, 2 for two, 1 for one.
    The most mentioned `cap` skills, most first."""
    found: list[tuple[int, str]] = []
    for skill, aliases in vocab.items():
        n = len(term_rx([skill] + aliases).findall(text))
        if n:
            found.append((n, skill))
    found.sort(key=lambda f: (-f[0], f[1]))
    return {skill: min(3, n) for n, skill in found[:cap]}


def make_profile(existing: Profile | None, name: str, experience_years: float, roles: list[str],
                 skills: dict[str, int], vocab: dict[str, list[str]]) -> Profile:
    """The profile for a saved form. Keeps an existing profile's summary and resume variants, and fills in
    each recognised skill's other spellings so jobs that write 'PowerBI' still match 'power bi'."""
    aliases = {s: vocab[s] for s in skills if vocab.get(s)}
    if existing:  # spellings the person wrote themselves win over the vocabulary's
        aliases.update({s: a for s, a in existing.aliases.items() if s in skills})
    base = existing.model_dump() if existing else {}
    return Profile(**{**base, "name": name.strip(), "experience_years": experience_years,
                      "target_roles": roles, "skills": skills, "aliases": aliases})


# --- the job list ----------------------------------------------------------------------------------------

def experience_limit(profile: Profile, cfg: dict) -> int:
    """The most years of experience a job may ask for: the profile's own plus filters.years_above_profile
    (the CLI's rule), else the fixed filters.max_min_years."""
    margin = cfg["filters"].get("years_above_profile")
    if margin is None:
        return cfg["filters"]["max_min_years"]
    return floor(profile.experience_years) + margin


def safe_url(url: object) -> str:
    """The URL when it is http(s), else '': a scraped 'javascript:' link must never reach a page."""
    text = str(url or "").strip()
    return text if urlparse(text).scheme in ("http", "https") else ""


def role_match(title: str, roles: list[str]) -> bool:
    """True when every word of some wanted role appears in the title ('Data Analyst' in 'Junior Data Analyst')."""
    tw = words(title)
    return any(rw and rw <= tw for rw in (words(r) for r in roles))


def _location_ok(row: pd.Series, cities: list[str]) -> bool:
    where = str(row.get("location") or "").lower()
    return any(c.lower() in where for c in cities if c.lower() != "remote") or (
        "remote" in (c.lower() for c in cities) and (bool(row.get("is_remote")) or "remote" in where))


def build_jobs(raw: pd.DataFrame, profile: Profile, prefs: Preferences, cfg: dict, settings: Settings,
               today: pd.Timestamp) -> pd.DataFrame:
    """Raw postings -> the jobs this person can apply to, ranked by fit (best first).

    Keeps a posting that is recent enough, asks for no more experience than the profile's limit, is not a
    senior title for a junior profile, is in a wanted city (any city when none chosen), is an internship only
    when wanted, and is not a repeat of another posting (same title and company).
    """
    if raw.empty:
        return raw.assign(key=pd.Series(dtype=str), min_years=pd.Series(dtype=float), fit=pd.Series(dtype=int))
    df = raw.copy()
    df["date_posted"] = pd.to_datetime(df["date_posted"], errors="coerce")
    max_age = df["site"].map(lambda s: cfg["sources"].get(s, {}).get("max_age_days") or settings.max_age_days)
    df = df[df["date_posted"].isna() | (df["date_posted"] >= today.normalize() - pd.to_timedelta(max_age, unit="D"))]
    if df.empty:
        return df.assign(key=pd.Series(dtype=str), min_years=pd.Series(dtype=float), fit=pd.Series(dtype=int))

    window = cfg["filters"]["experience_context_chars"]
    df = df.assign(min_years=pd.to_numeric(df.apply(filters.min_years, axis=1, window=window), errors="coerce"))
    limit = experience_limit(profile, cfg)
    df = df[df["min_years"].isna() | (df["min_years"] <= limit)]
    if profile.experience_years < settings.senior_from_years:
        senior = df["title"].astype(str).map(lambda t: cfg["rx"]["drop"].search(t) is not None).astype(bool)
        df = df[~senior]
    if prefs.cities:
        df = df[df.apply(_location_ok, axis=1, cities=prefs.cities)] if len(df) else df
    df = df.assign(internship=df["title"].fillna("").astype(str)
                   .str.contains(cfg["titles"]["internship"], case=False, regex=True))
    if not prefs.include_internships:
        df = df[~df["internship"]]
    df = df.assign(key=store.job_key(df["title"], df["company"])).drop_duplicates("key")
    if df.empty:
        return df.assign(fit=pd.Series(dtype=int))
    df = ranking.score(df, profile, cfg)
    df["job_url"] = df["job_url"].map(safe_url)
    return df.sort_values(["fit", "date_posted"], ascending=[False, False], na_position="last",
                          kind="stable").reset_index(drop=True)


def filter_view(df: pd.DataFrame, profile: Profile, statuses: dict[str, str], q: str = "", min_fit: int = 0,
                source: str = "", status: str = "", only_roles: bool = False) -> pd.DataFrame:
    """The dashboard's own filters on top of the ranked list. status 'open' hides applied and rejected jobs."""
    if df.empty:
        return df
    out = df
    if q.strip():
        needle = q.strip().lower()
        hay = (out["title"].fillna("") + " " + out["company"].fillna("") + " " + out["location"].fillna("")).str.lower()
        out = out[hay.str.contains(needle, regex=False)]
    if min_fit:
        out = out[out["fit"] >= min_fit]
    if source:
        out = out[out["site"] == source]
    if only_roles and len(out):
        out = out[out["title"].map(lambda t: role_match(str(t), profile.target_roles))]
    if status and len(out):
        current = out["key"].map(lambda k: statuses.get(k, "new"))
        out = out[~current.isin(["applied", "rejected"])] if status == "open" else out[current == status]
    return out


NO_SKILLS = "no profile skills mentioned"


def why_parts(why: object) -> tuple[list[str], str]:
    """The ranking's 'why' text ('sql, excel | role: Data Analyst') as (matched skills, matched role)."""
    skills: list[str] = []
    role = ""
    text = "" if why is None or pd.isna(why) else str(why)
    for part in text.split(" | "):
        part = part.strip()
        if part.startswith("role:"):
            role = part[len("role:"):].strip()
        elif part and part != NO_SKILLS:
            skills = [s.strip() for s in part.split(",") if s.strip()]
    return skills, role


def job_text(row: Mapping) -> str:
    """Everything a posting says that a skill could be found in: title, description and Naukri's skill tags."""
    return "\n".join("" if pd.isna(row.get(f)) else str(row.get(f)) for f in ("title", "description", "skills"))


def skill_gap(row: Mapping, profile: Profile, vocab: dict[str, list[str]], cap: int = 12) -> dict:
    """What this job asks for, against the profile.

    have:    the profile's skills the posting mentions (the same match the fit score is built from).
    missing: known skills the posting mentions that the profile has under no spelling, most mentioned first
             ({"skill", "count", "in_title"}), at most `cap`.
    """
    have, _ = why_parts(row.get("why"))
    owned = {s.lower() for s in profile.skills} | {a.lower() for al in profile.aliases.values() for a in al}
    text = job_text(row)
    title = "" if pd.isna(row.get("title")) else str(row.get("title"))
    missing = []
    for skill, aliases in vocab.items():
        rx = term_rx([skill] + aliases)
        n = len(rx.findall(text))
        if n and not ({skill.lower()} | {a.lower() for a in aliases}) & owned:
            missing.append({"skill": skill, "count": n, "in_title": bool(rx.search(title))})
    missing.sort(key=lambda m: (-m["in_title"], -m["count"], m["skill"]))
    return {"have": have, "missing": missing[:cap]}


def clean_skill(text: str) -> str:
    """A skill name from a form, or '' when it is not usable: one short line, no ':' (that is the weight separator)."""
    name = " ".join(text.split()).lower()
    return name if 0 < len(name) <= MAX_SKILL_NAME and ":" not in name and "|" not in name else ""


def summary(jobs: pd.DataFrame, statuses: dict[str, str]) -> dict[str, int]:
    """Numbers for the dashboard's stat cards: how many jobs fit, the best fit, and how many are marked."""
    if jobs.empty:
        return {"jobs": 0, "best": 0, "interested": 0, "applied": 0}
    marked = jobs["key"].map(lambda k: statuses.get(k, "new"))
    return {"jobs": len(jobs), "best": int(jobs["fit"].max()),
            "interested": int((marked == "interested").sum()), "applied": int((marked == "applied").sum())}


def csv_safe(value: object) -> object:
    """Stops a spreadsheet running a scraped cell as a formula ('=HYPERLINK(...)')."""
    return "'" + value if isinstance(value, str) and value.startswith(FORMULA_START) else value
