"""Checks AI-written CVs and cover letters against what the person really told us.

The AI is asked not to invent anything, but asking is not enough. This module
compares its writing with the original CV and the person's confirmed answers,
and repairs or removes anything that isn't supported.
"""
import re
import unicodedata
from difflib import SequenceMatcher

from core.schemas import CoverLetter, Job, ParsedResume, ResumeData

# ---------- Blanks such as [X%] or [number of customers] ----------

BRACKETS = re.compile(r"\[[^\[\]]*\]")
BLANK_WORDS = re.compile(
    r"\bx+\b|x\s*%|^\s*%?\s*$|\.\.\.|…|\b(number|amount|metric|insert|add|your|time|months?|years?|"
    r"name|figure|value|percent|percentage|date|company|manager|quantity|total|tool|size|duration)\b",
    re.IGNORECASE,
)


def find_blanks(text):
    """Every unfilled blank in the text, for example ['[X%]']. Ignores brackets like [Remote]."""
    return [b for b in BRACKETS.findall(text or "") if BLANK_WORDS.search(b[1:-1])]


def _strings(value):
    """Every piece of text inside a nested structure."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def blanks_in_resume(data):
    return [b for text in _strings(data.model_dump()) for b in find_blanks(text)]


# ---------- Numbers ----------

NUMBER = re.compile(
    r"(?<![A-Za-z0-9.,])(\d[\d,]*(?:\.\d+)?)"
    r"(?:\s?(%|percent\b|per\s?cent\b|k\b|m\b|bn\b|thousand\b|million\b|billion\b))?",
    re.IGNORECASE,
)
SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}
WORD_NUMBERS = {
    word: value for value, word in enumerate(
        "two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split(), start=2)
}
WORD_NUMBERS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
                     "ninety": 90, "dozen": 12, "hundred": 100, "hundreds": 100, "thousands": 1000,
                     "millions": 1000000})
WORD_NUMBER = re.compile(r"\b(" + "|".join(WORD_NUMBERS) + r")\b", re.IGNORECASE)
MULTIPLIER = re.compile(r"\b(doubl|tripl|quadrupl|halv)(?:ed|ing)\b", re.IGNORECASE)


def _numbers(text):
    """Maps each number's meaning to how it was written: '5,000' and '5k' mean the same; '60%' and '60' don't."""
    text = BRACKETS.sub(" ", text or "")
    found = {}
    for match in NUMBER.finditer(text):
        value = float(match.group(1).replace(",", ""))
        unit = re.sub(r"\s", "", (match.group(2) or "").lower())
        if unit in ("%", "percent"):
            key = ("percent", value)
        else:
            key = ("number", round(value * SCALE.get(unit, 1), 4))
        found[key] = match.group(0).strip()
    for match in WORD_NUMBER.finditer(text):
        found.setdefault(("number", float(WORD_NUMBERS[match.group(1).lower()])), match.group(0))
    for match in MULTIPLIER.finditer(text):
        found[("multiplier", match.group(1).lower())] = match.group(0)
    return found


def invented_numbers(text, source):
    """Numbers in the text that the source doesn't contain."""
    known = _numbers(source)
    invented = []
    for (kind, value), written in _numbers(text).items():
        if (kind, value) in known:
            continue
        if kind == "number" and ("percent", value) in known:
            continue
        invented.append(written)
    return invented


# ---------- Words ----------

SOFT_SKILLS = {"communication", "teamwork", "leadership", "collaboration", "organization", "organisation",
               "problem solving", "problem-solving", "time management", "attention to detail", "adaptability"}
STOP_WORDS = {"and", "the", "for", "with", "from", "that", "this", "into", "using", "through", "were", "was"}


def _plain(text):
    """Lower-case text with single spaces, so small formatting differences don't matter."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip().casefold()


def _squashed(text):
    """Only letters and digits, because PDFs often break words in odd places."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text or "").casefold() if ch.isalnum())


def _contains(text, phrase):
    phrase = _plain(phrase)
    return bool(phrase) and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", _plain(text)) is not None


def _words(text):
    return {w for w in re.findall(r"[\w+#]+", _plain(text)) if len(w) > 2 and w not in STOP_WORDS}


def _is_declined(item):
    return not item.is_confirmed


def _confirmed_text(items):
    return " ".join(f"{i.name} {i.evidence}" for i in items if i.is_confirmed)


def _declined_terms(items, source):
    """Tools, certificates and hard skills the job wants but the person did not confirm."""
    terms = []
    for item in items:
        name = _plain(item.name)
        if (_is_declined(item) and item.category in ("tool", "certification", "skill")
                and name not in SOFT_SKILLS and len(name.split()) <= 4 and not _contains(source, name)):
            terms.append(item.name)
    return terms


def _problems(text, source, declined=()):
    """Plain-English list of everything unsupported in one piece of text."""
    found = [f"unfilled blank {b}" for b in BRACKETS.findall(text or "") if b in find_blanks(text) or b not in source]
    found += [f"number '{n}' is not in the original CV or answers" for n in invented_numbers(text, source)]
    found += [f"'{t}' was not confirmed" for t in declined if _contains(text, t)]
    return found


def _drop_bad_sentences(text, source, declined=()):
    sentences = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return " ".join(s for s in sentences if s and not _problems(s, source, declined))


# ---------- The original CV, as read by the AI ----------

def verify_parsed(parsed: ParsedResume, raw_text: str):
    """Removes anything the CV reader added that isn't in the uploaded file. Returns (clean copy, problems)."""
    raw = _squashed(raw_text)
    problems = []

    def seen(value):
        value = _squashed(value)
        return bool(value) and value in raw

    jobs = []
    for job in parsed.jobs:
        if not seen(job.company) and not seen(job.title):
            problems.append(f"job '{job.title}, {job.company}' is not in the resume")
            continue
        bullets = []
        for bullet in job.bullets:
            extra = invented_numbers(bullet, raw_text)
            if extra and not seen(bullet):
                problems.append(f"bullet '{bullet[:80]}' has numbers not in the resume: {', '.join(extra)}")
            else:
                bullets.append(bullet)
        jobs.append(job.model_copy(update={"bullets": bullets}))

    education = []
    for school in parsed.education:
        if seen(school.institution) or seen(school.qualification):
            education.append(school)
        else:
            problems.append(f"education '{school.qualification}' is not in the resume")

    certifications = [c for c in parsed.certifications if seen(c)]
    problems += [f"certification '{c}' is not in the resume" for c in parsed.certifications if not seen(c)]

    return parsed.model_copy(update={
        "jobs": jobs, "education": education, "certifications": certifications,
    }), problems


# ---------- Tailored CV ----------

def _match_jobs(parsed, draft):
    """Pairs each real job with the AI's version of it (or None)."""
    remaining = list(draft.jobs)
    pairs = []
    for job in parsed.jobs:
        def score(candidate):
            company = SequenceMatcher(None, _plain(job.company), _plain(candidate.company)).ratio()
            title = SequenceMatcher(None, _plain(job.title), _plain(candidate.title)).ratio()
            return company * 2 + title + (0.5 if _plain(job.start) == _plain(candidate.start) else 0)
        best = max(remaining, key=score, default=None)
        if best is not None and SequenceMatcher(None, _plain(job.company), _plain(best.company)).ratio() >= 0.6:
            remaining.remove(best)
            pairs.append((job, best))
        else:
            pairs.append((job, None))
    return pairs, remaining


def _job_source(job, confirmed):
    return " ".join([job.title, job.company, job.location, job.start, job.end, *job.bullets, confirmed])


def _full_source(parsed, confirmed):
    return " ".join([*_strings(parsed.model_dump()), confirmed])


def resume_problems(parsed, draft, items):
    """Everything in the AI's CV that the original CV and answers don't support."""
    confirmed = _confirmed_text(items)
    source = _full_source(parsed, confirmed)
    declined = _declined_terms(items, source)
    problems = [f"Summary: {p}" for p in _problems(draft.summary, source, declined)]
    problems += [f"Headline: {p}" for p in _problems(draft.headline, source, declined)]

    pairs, extra_jobs = _match_jobs(parsed, draft)
    problems += [f"Job '{j.title}, {j.company}' is not in the original CV" for j in extra_jobs]
    for job, written in pairs:
        if written is None:
            problems.append(f"Job '{job.title}, {job.company}' is missing")
            continue
        for bullet in written.bullets:
            for p in _problems(bullet, _job_source(job, confirmed), declined):
                problems.append(f"{job.company}, bullet '{bullet[:80]}': {p}")
    return problems


def _repair_bullets(job, written, confirmed, declined):
    source = _job_source(job, confirmed)
    evidence_words = _words(confirmed)
    bullets = []
    for bullet in written.bullets:
        supported = job.bullets or len(_words(bullet) & evidence_words) >= 2
        if supported and not _problems(bullet, source, declined):
            choice = bullet
        else:  # go back to the person's own line that is closest to this one
            choice = max(job.bullets, key=lambda b: len(_words(b) & _words(bullet)), default=None)
        if choice and choice.strip() and choice not in bullets:
            bullets.append(choice)
    return bullets or list(job.bullets)


def _safe_skills(parsed, draft, source):
    """The AI chooses the order. It can't add skills, and it can't lose any."""
    source_words = _words(source)
    skills, seen = [], set()
    for skill in [*draft.skills, *parsed.skills]:
        key = _plain(skill)
        words = _words(skill)
        if key and key not in seen and (_contains(source, skill) or (words and words <= source_words)):
            seen.add(key)
            skills.append(skill)
    return skills


def repair_resume(parsed, draft, items):
    """Returns a CV whose facts all come from the original CV or the person's answers."""
    confirmed = _confirmed_text(items)
    source = _full_source(parsed, confirmed)
    declined = _declined_terms(items, source)

    pairs, _ = _match_jobs(parsed, draft)
    jobs = []
    for job, written in pairs:
        bullets = _repair_bullets(job, written, confirmed, declined) if written else list(job.bullets)
        jobs.append(Job(**{**job.model_dump(), "bullets": bullets}))

    certifications = list(parsed.certifications)
    for item in items:
        if item.is_confirmed and item.response == "yes" and item.category == "certification":
            if not re.search(r"degree|bachelor|master|ph\.?d|diploma|b\.?sc|hnd", item.name, re.IGNORECASE):
                if not any(_contains(c, item.name) for c in certifications):
                    certifications.append(item.name)

    headline = "" if _problems(draft.headline, source, declined) else draft.headline
    return ResumeData(
        full_name=parsed.full_name or draft.full_name,
        headline=headline,
        email=parsed.email,
        phone=parsed.phone,
        location=parsed.location,
        linkedin=parsed.linkedin,
        summary=_drop_bad_sentences(draft.summary, source, declined) or parsed.summary,
        jobs=jobs,
        education=list(parsed.education),
        skills=_safe_skills(parsed, draft, source),
        certifications=certifications,
        projects=list(parsed.projects),
    )


# ---------- Cover letter ----------

LETTER_PARTS = ("hook", "body_paragraph_1", "body_paragraph_2", "closing")
MIN_LETTER_WORDS = 60


def compose_letter(letter: CoverLetter, name=""):
    """The whole letter as one text, exactly as it will be downloaded."""
    sign_off = "\n".join(part for part in (letter.sign_off.strip() or "Sincerely,", name.strip()) if part)
    parts = [letter.greeting, *(getattr(letter, p) for p in LETTER_PARTS), sign_off]
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _letter_source(parsed, letter, items, jd_text, why_company):
    source = _full_source(parsed, _confirmed_text(items)) + " " + why_company
    # Names such as "3M" come from the job advert and are fine to repeat.
    for name in (letter.company_name, letter.job_title):
        if _contains(jd_text, name):
            source += " " + name
    return source


def letter_problems(parsed, letter, items, jd_text="", why_company=""):
    source = _letter_source(parsed, letter, items, jd_text, why_company)
    declined = _declined_terms(items, source)
    return [f"{part}: {p}" for part in LETTER_PARTS for p in _problems(getattr(letter, part), source, declined)]


def repair_letter(parsed, letter, items, jd_text="", why_company=""):
    """Returns a safe letter signed with the person's name, or None if too little of it was supported."""
    source = _letter_source(parsed, letter, items, jd_text, why_company)
    declined = _declined_terms(items, source)
    updates = {part: _drop_bad_sentences(getattr(letter, part), source, declined) for part in LETTER_PARTS}
    if len(" ".join(updates.values()).split()) < MIN_LETTER_WORDS:
        return None

    greeting = letter.greeting.strip()
    updates["greeting"] = greeting if greeting and not BRACKETS.search(greeting) else "Dear Hiring Manager,"
    sign_off = (letter.sign_off.strip().splitlines() or [""])[0].strip()
    if not sign_off or BRACKETS.search(sign_off) or _plain(sign_off) == _plain(parsed.full_name):
        sign_off = "Sincerely,"
    updates["sign_off"] = sign_off
    updates["recipient_name"] = "" if BRACKETS.search(letter.recipient_name) else letter.recipient_name
    updates["company_name"] = "" if BRACKETS.search(letter.company_name) else letter.company_name

    fixed = letter.model_copy(update=updates)
    return fixed.model_copy(update={"full_text": compose_letter(fixed, parsed.full_name)})
