"""Job market insights: what the postings ask for, how that differs by city, and what learning a skill would change.

Pure functions over the ranked job list from service.build_jobs. A "share" is the percentage of the jobs looked at
whose title, description or skill tags mention the skill under any spelling in web/skills.json.
"""
import pandas as pd

from jsearch import ranking
from jsearch.profile import Profile
from jsearch.ranking import term_rx
from web.service import job_text

LEARNED_WEIGHT = 2      # a newly learned skill counts as "solid" when estimating what it would change
UNLOCK_CANDIDATES = 15  # only the most requested missing skills are worth re-scoring


def skill_matrix(jobs: pd.DataFrame, vocab: dict[str, list[str]]) -> pd.DataFrame:
    """One row per job, one True/False column per skill: does the posting mention it?"""
    texts = [job_text(row) for row in jobs.to_dict("records")]
    columns = {}
    for skill, aliases in vocab.items():
        rx = term_rx([skill] + aliases)
        columns[skill] = [rx.search(t) is not None for t in texts]
    return pd.DataFrame(columns, index=jobs.index, dtype=bool)


def owns(profile: Profile, skill: str, vocab: dict[str, list[str]]) -> bool:
    """True when the profile has the skill under any of its spellings."""
    mine = {s.lower() for s in profile.skills} | {a.lower() for al in profile.aliases.values() for a in al}
    return bool(({skill.lower()} | {a.lower() for a in vocab.get(skill, [])}) & mine)


def demand(matrix: pd.DataFrame, profile: Profile, vocab: dict[str, list[str]], top: int) -> list[dict]:
    """The `top` most requested skills: {"skill", "jobs", "share", "have"}, most requested first."""
    if matrix.empty:
        return []
    counts = matrix.sum()
    ordered = sorted(((s, int(n)) for s, n in counts.items() if n), key=lambda x: (-x[1], x[0]))
    return [{"skill": s, "jobs": n, "share": round(100 * n / len(matrix)), "have": owns(profile, s, vocab)}
            for s, n in ordered[:top]]


def by_city(jobs: pd.DataFrame, matrix: pd.DataFrame, cities: dict[str, list[str]], skills: list[str]) -> dict:
    """Share of each city's jobs asking for each skill.

    cities: {name shown: spellings to look for in a job's location}. Cities with no job are left out.
    Returns {"cities": [{"name", "jobs"}], "rows": [{"skill", "shares": [one per city]}]}.
    """
    if jobs.empty:
        return {"cities": [], "rows": []}
    where = jobs["location"].fillna("").astype(str).str.lower()
    masks = []
    for name, spellings in cities.items():
        mask = where.map(lambda loc: any(s.lower() in loc for s in spellings)).astype(bool)
        if mask.any():
            masks.append((name, mask))
    return {"cities": [{"name": name, "jobs": int(mask.sum())} for name, mask in masks],
            "rows": [{"skill": s, "shares": [round(100 * matrix.loc[mask, s].mean()) for _, mask in masks]}
                     for s in skills] if masks else []}


def unlocks(jobs: pd.DataFrame, matrix: pd.DataFrame, profile: Profile, cfg: dict, vocab: dict[str, list[str]],
            threshold: int, top: int) -> list[dict]:
    """Missing skills by how many jobs learning them would lift to a strong match (fit >= threshold).

    Each skill is added to the profile on its own and the jobs that mention it are scored again with the same
    ranking the dashboard uses. Returns {"skill", "unlocks", "mentioned"}, biggest first; skills that would
    lift nothing are left out.
    """
    if jobs.empty:
        return []
    missing = [s for s in matrix.columns if matrix[s].any() and not owns(profile, s, vocab)]
    missing.sort(key=lambda s: (-int(matrix[s].sum()), s))
    out = []
    for skill in missing[:UNLOCK_CANDIDATES]:
        below = jobs[matrix[skill] & (jobs["fit"] < threshold)]
        if below.empty:
            continue
        grown = profile.model_copy(update={"skills": {**profile.skills, skill: LEARNED_WEIGHT},
                                           "aliases": {**profile.aliases, skill: vocab.get(skill, [])}})
        lifted = int((ranking.score(below, grown, cfg)["fit"] >= threshold).sum())
        if lifted:
            out.append({"skill": skill, "unlocks": lifted, "mentioned": int(matrix[skill].sum())})
    out.sort(key=lambda u: (-u["unlocks"], -u["mentioned"], u["skill"]))
    return out[:top]
