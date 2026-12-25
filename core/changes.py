"""A short, honest list of what is different in the new CV. Worked out in code, not by the AI."""
import re

from core.rules import PERSONAL_DETAILS, check_text


def _listed(names):
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def what_changed(raw_text, parsed, resume, items):
    changes = []
    original = {b.strip() for job in parsed.jobs for b in job.bullets}
    rewritten = sum(b.strip() not in original for job in resume.jobs for b in job.bullets)
    if rewritten:
        changes.append(f"Rewrote {rewritten} {'line' if rewritten == 1 else 'lines'} about your work to fit this job")

    added = [i.name for i in items if i.is_confirmed]
    if added:
        changes.append(f"Used your answers about {_listed(added)}")
    left_out = [i.name for i in items if not i.is_confirmed]
    if left_out:
        changes.append(f"Left out {_listed(left_out)}, because you said No")

    if resume.skills and resume.skills != parsed.skills:
        changes.append("Put the skills this job wants first")

    # Only claim something was removed if it really isn't in the new CV.
    new_text = resume.model_dump_json().lower()
    labels = {code: label.lower() for code, pattern, label, _ in PERSONAL_DETAILS if not re.search(pattern, new_text)}
    personal = [labels[f.code] for f in check_text(raw_text) if f.code in labels]
    if personal:
        changes.append(f"Removed your {_listed(personal)}, because employers abroad don't expect to see it")

    if parsed.jobs or parsed.education:
        changes.append("Kept your employers, job titles, dates and schools exactly as they were")
    return changes
