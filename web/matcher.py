"""Check a pasted job description against a person: match score, missing keywords and what to change on the resume.

Offline: skills are the ones in web/skills.json (under any spelling) plus the person's own profile skills.
"""
import re

from jsearch.filters import years_in_text
from jsearch.profile import Profile
from jsearch.ranking import term_rx
from web import insights

STRONG = 75         # a score at or above this is called a strong match
FEW_NUMBERS = 3     # a resume with fewer figures than this is told to quantify its work
TIP_SKILLS = 4      # most skills named in one tip
# a figure that measures something: "40%", "9.6K", "30+", "120 records"; not phone numbers or years like 2024
FIGURE = re.compile(r"(?<![\w.])(?!(?:19|20)\d\d(?!\d))\d{1,6}(?:\.\d+)?\s*(?:%|\+|[kKmM]\b|(?=\s+[a-z]))")


def job_skills(description: str, profile: Profile, vocab: dict[str, list[str]]) -> dict[str, int]:
    """{skill: times mentioned} for the vocabulary's and the profile's skills found in the job description."""
    known = {s: vocab[s] for s in vocab}
    for skill in profile.skills:
        if not any(skill.lower() in {v.lower(), *(a.lower() for a in al)} for v, al in vocab.items()):
            known[skill] = profile.aliases.get(skill, [])
    found = {s: len(term_rx([s] + al).findall(description)) for s, al in known.items()}
    return {s: n for s, n in found.items() if n}


def check(description: str, profile: Profile, vocab: dict[str, list[str]], window: int,
          resume: str | None = None) -> dict:
    """How well the person fits the job.

    A skill counts as theirs when the profile has it or the resume mentions it. The score is the share of the
    job's skill mentions that are covered (a skill asked for three times weighs three times), or None when the
    description names no skill we recognise.

    Returns {"score", "matched", "missing": [{"skill", "count"}], "not_on_resume", "years_asked", "tips"}.
    """
    asked = job_skills(description, profile, vocab)
    on_resume = {s for s in asked if resume is not None and term_rx([s] + vocab.get(s, profile.aliases.get(s, []))).search(resume)}
    mine = {s for s in asked if insights.owns(profile, s, vocab)} | on_resume
    ordered = sorted(asked, key=lambda s: (-asked[s], s))
    matched = [s for s in ordered if s in mine]
    missing = [{"skill": s, "count": asked[s]} for s in ordered if s not in mine]
    not_on_resume = [s for s in matched if resume is not None and s not in on_resume]
    score = round(100 * sum(asked[s] for s in matched) / sum(asked.values())) if asked else None
    years = years_in_text(description, window)

    tips = []
    if not_on_resume:
        tips.append(f"Add {_names(not_on_resume)} to your resume. Your profile has them and this job asks for them, "
                    f"but your resume doesn't mention them.")
    if missing:
        tips.append(f"The job asks for {_names([m['skill'] for m in missing])}. If you have used any of these, name "
                    f"them on your resume in those words. If you haven't, don't add them: learn them first.")
    if matched:
        tips.append(f"Put {_names(matched)} near the top of your resume, in your summary or skills section, "
                    f"with a project that shows each one.")
    if years is not None and years > profile.experience_years:
        tips.append(f"The job asks for {years}+ years and your profile says {profile.experience_years:g}. Lead with "
                    f"the internships and projects closest to this work.")
    if resume is not None and len(FIGURE.findall(resume)) < FEW_NUMBERS:
        tips.append("Add numbers to your bullet points: how many records, users or reports, and what improved by "
                    "how much.")
    return {"score": score, "matched": matched, "missing": missing, "not_on_resume": not_on_resume,
            "years_asked": years, "tips": tips}


def _names(skills: list[str]) -> str:
    """'sql', 'sql and excel', 'sql, excel and python'; at most TIP_SKILLS of them."""
    shown = skills[:TIP_SKILLS]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]
