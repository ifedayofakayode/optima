import json
import logging
import sentry_sdk

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

from pydantic import ValidationError

from core import guard
from core.prompts import SYSTEM_MESSAGE, create_prompt, RESUME_PARSE_SYSTEM_MESSAGE, create_resume_parse_prompt, create_resume_generation_prompt, COVER_LETTER_SYSTEM_MESSAGE, create_cover_letter_prompt, create_job_check_prompt
from core.safety import clean_untrusted_text
from core.schemas import AnalysisResult, ConfirmableItem, JobCheck, ParsedResume, ResumeData, CoverLetter

MODEL = "gpt-6-luna"  # change the model here, and only here
MAX_ATTEMPTS = 2      # first try plus one retry
MAX_PROMPT_LENGTH = 60000  # maximum length of the prompt, in characters
FULL_CV_TOKENS = 12000  # room for a long CV, so the reply is never cut off half way


def call_llm(client, system_message, user_prompt, max_tokens=4000):
    """Sends a prompt to the AI and returns the raw reply text, or None on failure."""
    try:
        response = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": system_message},
                {"role": "user", "content": user_prompt},
            ],
            max_completion_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        return response.choices[0].message.content
    except Exception as e:
        logger.error(f"OpenAI request failed: {type(e).__name__}: {e}")
        sentry_sdk.capture_exception(e)
        return None


def _correction(problems):
    """Tells the AI exactly what to fix on its second try."""
    listed = "\n".join(f"- {p}" for p in problems[:15])
    return (
        f"\n\nYour previous reply contained things the person never told us:\n{listed}\n"
        "Write it again in the exact structure above. Use only the facts given, "
        "with no invented numbers, no blanks and no square brackets."
    )


def analyze_resume(client, resume_text, jd_text):
    """Returns a validated AnalysisResult, or None if it could not get a valid one."""
    prompt = create_prompt(resume_text, jd_text)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = call_llm(client, SYSTEM_MESSAGE, prompt)

        if raw is None:
            return None  # the request itself failed (billing, key, network), so retrying won't help

        try:
            data = json.loads(raw)                    # text -> Python dictionary

            # Handle confirmable_items from LLM response
            if "confirmable_items" in data:
                confirmable_items = []
                for item_data in data["confirmable_items"]:
                    confirmable_items.append(ConfirmableItem(
                        name=item_data.get("name", ""),
                        jd_source=item_data.get("jd_source", ""),
                        category=item_data.get("category", "domain"),
                        importance=item_data.get("importance", "medium"),
                        suggestion=item_data.get("suggestion", ""),
                    ))
                data["confirmable_items"] = confirmable_items

            return AnalysisResult.model_validate(data)  # dictionary -> checked object
        except (json.JSONDecodeError, ValidationError) as e:
            logger.error(f"Attempt {attempt} produced an invalid reply: {str(e)[:500]}")

            if len(prompt) > MAX_PROMPT_LENGTH:
                logger.error(f"Prompt too long for retry ({len(prompt)} characters), giving up.")
                return None

            prompt += (
                f"\n\nYour previous reply was invalid: {str(e)[:500]}\n"
                "Return corrected JSON only, following the exact structure above."
            )

    return None


MAX_REQUIREMENTS = 10
MAX_QUESTIONS = 5


def check_job(client, resume_text, job_text):
    """Reads a job advert against the CV. Returns a JobCheck, or None if it could not get a valid one."""
    prompt = create_job_check_prompt(resume_text, job_text)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = call_llm(client, SYSTEM_MESSAGE, prompt)
        if raw is None:
            return None  # the request itself failed, so retrying won't help
        try:
            check = JobCheck.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValidationError) as e:
            logger.error(f"Job check attempt {attempt} produced an invalid reply: {str(e)[:500]}")
            prompt += "\n\nYour previous reply was invalid. Return corrected JSON only, in the exact structure above."
            continue

        questions, seen = [], set()
        for question in check.questions:
            key = question.name.strip().casefold()
            if key and key not in seen:
                seen.add(key)
                if not question.question.strip() or len(question.question) > 200:
                    question.question = f"The job asks for {question.name.strip()}. Do you have this?"
                questions.append(question)

        # Only warn about a place if the advert really says it.
        advert = " ".join(clean_untrusted_text(job_text).split()).casefold()
        quote = " ".join(check.place.quote.split())
        if not (check.place.places.strip() and quote and quote.casefold() in advert):
            check.place.limited = False
        check.place.quote = quote[:300]

        return check.model_copy(update={
            "requirements": check.requirements[:MAX_REQUIREMENTS], "questions": questions[:MAX_QUESTIONS],
        })
    return None


def parse_resume(client, resume_text):
    """Parse resume text into structured ParsedResume, or None if it could not get a valid one."""
    prompt = create_resume_parse_prompt(resume_text)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = call_llm(client, RESUME_PARSE_SYSTEM_MESSAGE, prompt, FULL_CV_TOKENS)

        if raw is None:
            return None  # the request itself failed (billing, key, network), so retrying won't help

        try:
            data = json.loads(raw)                    # text -> Python dictionary
            parsed = ParsedResume.model_validate(data)  # dictionary -> checked object
            parsed, problems = guard.verify_parsed(parsed, resume_text)
            if problems and attempt < MAX_ATTEMPTS:
                logger.warning(f"Parse attempt {attempt} added {len(problems)} unsupported item(s)")
                prompt += _correction(problems)
                continue
            return parsed
        except (json.JSONDecodeError, ValidationError) as e:
            logger.error(f"Parse attempt {attempt} produced an invalid reply: {str(e)[:500]}")

            if len(prompt) > MAX_PROMPT_LENGTH:
                logger.error(f"Prompt too long for retry ({len(prompt)} characters), giving up.")
                return None

            prompt += (
                f"\n\nYour previous reply was invalid: {str(e)[:500]}\n"
                "Return corrected JSON only, following the exact structure above."
            )

    return None


def generate_resume(client, parsed_resume: ParsedResume, jd_text: str, confirmed_items: list):
    """Generate a tailored resume using the parsed resume, JD, and confirmed items."""
    prompt = create_resume_generation_prompt(
        parsed_resume.model_dump_json(),
        jd_text,
        confirmed_items
    )

    last_draft = None  # a first draft we can still repair if the second try fails

    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = call_llm(client, SYSTEM_MESSAGE, prompt, FULL_CV_TOKENS)

        if raw is None:
            break  # the request itself failed (billing, key, network), so retrying won't help

        try:
            data = json.loads(raw)                    # text -> Python dictionary
            draft = ResumeData.model_validate(data)  # dictionary -> checked object
            problems = guard.resume_problems(parsed_resume, draft, confirmed_items)
            if problems and attempt < MAX_ATTEMPTS:
                logger.warning(f"Generation attempt {attempt} had {len(problems)} unsupported item(s)")
                prompt += _correction(problems)
                last_draft = draft
                continue
            return guard.repair_resume(parsed_resume, draft, confirmed_items)
        except (json.JSONDecodeError, ValidationError) as e:
            logger.error(f"Generation attempt {attempt} produced an invalid reply: {str(e)[:500]}")

            if len(prompt) > MAX_PROMPT_LENGTH:
                logger.error(f"Prompt too long for retry ({len(prompt)} characters), giving up.")
                break

            prompt += (
                f"\n\nYour previous reply was invalid: {str(e)[:500]}\n"
                "Return corrected JSON only, following the exact structure above."
            )

    if last_draft is not None:
        return guard.repair_resume(parsed_resume, last_draft, confirmed_items)
    return None


def generate_cover_letter(
    client,
    parsed_resume: ParsedResume,
    jd_text: str,
    confirmed_items: list,
    tone: str = "professional",
    hiring_manager: str = "",
    why_company: str = ""
):
    """Generate a cover letter using the parsed resume, JD, and confirmed items."""
    prompt = create_cover_letter_prompt(
        parsed_resume.model_dump_json(),
        jd_text,
        confirmed_items,
        tone,
        hiring_manager,
        why_company
    )

    def finish(letter):
        letter = guard.repair_letter(parsed_resume, letter, confirmed_items, jd_text, why_company)
        if letter is None:
            logger.error("Cover letter had too little supported content")
        return letter

    last_draft = None  # a first draft we can still repair if the second try fails

    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = call_llm(client, COVER_LETTER_SYSTEM_MESSAGE, prompt)

        if raw is None:
            break  # the request itself failed (billing, key, network), so retrying won't help

        try:
            data = json.loads(raw)                    # text -> Python dictionary
            cover_letter = CoverLetter.model_validate(data)  # dictionary -> checked object
            problems = guard.letter_problems(parsed_resume, cover_letter, confirmed_items, jd_text, why_company)
            if problems and attempt < MAX_ATTEMPTS:
                logger.warning(f"Cover letter attempt {attempt} had {len(problems)} unsupported item(s)")
                prompt += _correction(problems)
                last_draft = cover_letter
                continue
            cover_letter = finish(cover_letter)
            if cover_letter is None:
                return None

            # Validate word count
            word_count = len(cover_letter.full_text.split())
            if word_count < 200 or word_count > 400:
                logger.warning(f"Cover letter word count {word_count} outside target range (250-350)")
                # Don't fail, just log it - the user can edit

            return cover_letter
        except (json.JSONDecodeError, ValidationError) as e:
            logger.error(f"Cover letter generation attempt {attempt} produced an invalid reply: {str(e)[:500]}")

            if len(prompt) > MAX_PROMPT_LENGTH:
                logger.error(f"Prompt too long for retry ({len(prompt)} characters), giving up.")
                break

            prompt += (
                f"\n\nYour previous reply was invalid: {str(e)[:500]}\n"
                "Return corrected JSON only, following the exact structure above."
            )

    return finish(last_draft) if last_draft is not None else None

