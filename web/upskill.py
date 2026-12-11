"""The upskilling plan: which missing skills to learn first, and how (the steps come from web/learning.json)."""
import json
from pathlib import Path

import pandas as pd

from jsearch.profile import Profile
from web import insights
from web.service import WEB_DIR

# For a skill with no entry in learning.json: honest general advice rather than nothing.
GENERIC = {
    "time": "2-4 weeks",
    "steps": ["Take one free beginner course on the topic", "Practise on a small, real example",
              "Write up what you built and what you learned"],
    "project": "Build one small piece of work that uses the skill and put it on GitHub or in a portfolio.",
    "resume": "Applied <skill> in a project that <what it achieved>.",
    "links": [],
}


def load_guides(path: Path = WEB_DIR / "learning.json") -> dict[str, dict]:
    """{skill: {"time", "steps", "project", "resume", "links": [[label, url]]}}."""
    return json.loads(path.read_text(encoding="utf-8"))


def guide_for(skill: str, guides: dict[str, dict]) -> dict:
    if skill in guides:
        return guides[skill]
    return {**GENERIC, "resume": GENERIC["resume"].replace("<skill>", skill)}


def plan(jobs: pd.DataFrame, matrix: pd.DataFrame, profile: Profile, cfg: dict, vocab: dict[str, list[str]],
         guides: dict[str, dict], threshold: int, top: int, focus: str = "") -> list[dict]:
    """The `top` skills to learn next, most useful first: those that lift the most jobs to a strong match,
    then the most requested. `focus` (a missing skill some job asks for) is always included, and comes first.

    Each item: {"skill", "jobs", "share", "unlocks", "guide"}.
    """
    if jobs.empty:
        return []
    lifted = {u["skill"]: u["unlocks"]
              for u in insights.unlocks(jobs, matrix, profile, cfg, vocab, threshold, len(matrix.columns))}
    items = [{"skill": s, "jobs": int(matrix[s].sum()), "share": round(100 * matrix[s].mean()),
              "unlocks": lifted.get(s, 0)}
             for s in matrix.columns if matrix[s].any() and not insights.owns(profile, s, vocab)]
    items.sort(key=lambda i: (i["skill"] != focus, -i["unlocks"], -i["jobs"], i["skill"]))
    return [{**i, "guide": guide_for(i["skill"], guides)} for i in items[:top]]
