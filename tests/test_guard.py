"""The AI must not be able to add anything the person never told us."""
import json
from types import SimpleNamespace

import pytest

from core import guard, llm
from core.prompts import create_cover_letter_prompt, create_resume_generation_prompt
from core.schemas import ConfirmableItem, CoverLetter, Job, ParsedResume, ResumeData, School

PARSED = ParsedResume(
    full_name="Ada Obi", email="ada@example.com", summary="Support officer in banking.",
    jobs=[
        Job(title="Support Officer", company="First Example Bank", start="Jan 2021", end="Present",
            bullets=["Handled 60 calls daily", "Trained four new staff on the ticket system"]),
        Job(title="Sales Clerk", company="Corner Shop Ltd", start="2018", end="2020",
            bullets=["Grew sales by 15%"]),
    ],
    education=[School(qualification="B.Sc Economics", institution="Example University", year="2019")],
    skills=["Excel", "SQL"], certifications=["PMP"], projects=["Sales dashboard"],
)


def item(name, response, category="tool", evidence=""):
    return ConfirmableItem(name=name, jd_source=name, category=category, importance="high", suggestion="",
                           response=response, evidence=evidence, is_confirmed=response in ("yes", "partially"))


ITEMS = [item("Zendesk", "yes", evidence="Used it for 2 years at the bank"), item("Salesforce", "no")]


def draft(**changes):
    data = ResumeData(
        full_name="Ada Obi", email="ada@example.com", headline="Customer Support Specialist",
        summary="Support officer who handled 60 calls daily.",
        jobs=[
            Job(title="Support Officer", company="First Example Bank", start="Jan 2021", end="Present",
                bullets=["Resolved 60 customer calls daily", "Coached 4 new staff on the ticket system"]),
            Job(title="Sales Clerk", company="Corner Shop Ltd", start="2018", end="2020",
                bullets=["Increased sales by 15%"]),
        ],
        education=PARSED.education, skills=["Zendesk", "SQL", "Excel"],
    )
    return data.model_copy(update=changes)


def with_bullet(bullet, job=0):
    jobs = [j.model_copy(deep=True) for j in draft().jobs]
    jobs[job].bullets[0] = bullet
    return draft(jobs=jobs)


def test_honest_rewrite_is_left_alone():
    assert guard.resume_problems(PARSED, draft(), ITEMS) == []
    fixed = guard.repair_resume(PARSED, draft(), ITEMS)
    assert fixed.jobs == draft().jobs and fixed.summary == draft().summary


@pytest.mark.parametrize("bullet", [
    "Resolved 85 customer calls daily",         # changed number
    "Handled 60 calls daily, up 60%",           # number turned into a percentage
    "Handled calls and doubled satisfaction",   # result with no source
    "Handled calls for twelve branches",        # number written as a word
    "Handled calls and grew sales by 15%",      # result borrowed from another job
    "Handled calls, cutting wait time by [X%]", # blank
    "Handled 60 calls daily in Salesforce",     # tool the person said No to
])
def test_invented_bullet_goes_back_to_the_original(bullet):
    bad = with_bullet(bullet)
    assert guard.resume_problems(PARSED, bad, ITEMS)
    assert guard.repair_resume(PARSED, bad, ITEMS).jobs[0].bullets[0] == "Handled 60 calls daily"


def test_same_number_written_differently_is_fine():
    assert guard.invented_numbers("Saved 5k and trained 4 people", "Saved 5,000 and trained four people") == []
    assert guard.invented_numbers("B2B and Web3 sales in Q4", "sales") == []


def test_employers_titles_dates_and_schools_are_locked():
    jobs = [
        Job(title="Head of Support", company="First Example Bank", start="Jan 2019", end="Present", bullets=[]),
        Job(title="Engineer", company="Google", start="2015", end="2018", bullets=["Built search"]),
    ]
    bad = draft(jobs=jobs, education=[School(qualification="MBA", institution="Harvard")], full_name="Ada O.")
    fixed = guard.repair_resume(PARSED, bad, ITEMS)
    assert [(j.title, j.company, j.start) for j in fixed.jobs] == [
        ("Support Officer", "First Example Bank", "Jan 2021"), ("Sales Clerk", "Corner Shop Ltd", "2018")]
    assert fixed.jobs[1].bullets == ["Grew sales by 15%"]
    assert fixed.education == PARSED.education and fixed.full_name == "Ada Obi"


def test_two_roles_at_one_company_stay_separate():
    parsed = PARSED.model_copy(update={"jobs": [
        Job(title="Manager", company="Acme", start="2022", end="2024", bullets=["Led 9 people"]),
        Job(title="Officer", company="Acme", start="2020", end="2022", bullets=["Filed 30 reports"]),
    ]})
    swapped = draft(jobs=[
        Job(title="Officer", company="Acme", start="2020", end="2022", bullets=["Prepared 30 reports"]),
        Job(title="Manager", company="Acme", start="2022", end="2024", bullets=["Guided 9 people"]),
    ])
    fixed = guard.repair_resume(parsed, swapped, [])
    assert [j.bullets for j in fixed.jobs] == [["Guided 9 people"], ["Prepared 30 reports"]]


def test_skills_cannot_be_added_or_lost():
    fixed = guard.repair_resume(PARSED, draft(skills=["Zendesk", "Salesforce", "Kubernetes"]), ITEMS)
    assert fixed.skills == ["Zendesk", "Excel", "SQL"]


def test_certifications_and_projects_are_kept():
    items = [item("AWS Certified", "yes", "certification"), item("CISSP", "partially", "certification")]
    fixed = guard.repair_resume(PARSED, draft(), items)
    assert fixed.certifications == ["PMP", "AWS Certified"] and fixed.projects == ["Sales dashboard"]


def test_invented_sentence_is_removed_from_summary():
    bad = draft(summary="Support officer in banking. Brings 10 years of experience.")
    assert guard.repair_resume(PARSED, bad, ITEMS).summary == "Support officer in banking."


def test_cv_reader_cannot_add_things_to_the_uploaded_cv():
    raw = "Ada Obi\nSupport Officer, First Example Ba nk 2021\nHandled 60 calls daily\nPMP\nB.Sc Economics Example University"
    read = PARSED.model_copy(update={
        "jobs": [PARSED.jobs[0].model_copy(update={"bullets": ["Handled 60 calls daily", "Saved 90 hours"]}),
                 Job(title="Engineer", company="Google", start="", end="", bullets=[])],
        "certifications": ["PMP", "CFA"],
    })
    clean, problems = guard.verify_parsed(read, raw)
    assert [j.company for j in clean.jobs] == ["First Example Bank"]
    assert clean.jobs[0].bullets == ["Handled 60 calls daily"]
    assert clean.certifications == ["PMP"] and len(problems) == 3


def letter(**changes):
    text = "I would bring the same calm and careful approach to your customers every single day of the week. "
    data = dict(greeting="Dear [Name],", hook="Your support role matches the work I do now. " + text,
                body_paragraph_1="At First Example Bank I handle 60 calls daily. " + text,
                body_paragraph_2="I used Zendesk for 2 years. " + text, closing="Thank you for reading.",
                sign_off="Sincerely,\n[Your Name]", company_name="Acme", full_text="x")
    return CoverLetter(**{**data, **changes})


def test_letter_is_signed_and_has_no_inventions():
    bad = letter(body_paragraph_1="I handle 60 calls daily. I raised satisfaction by 40%. I know Salesforce.")
    fixed = guard.repair_letter(PARSED, bad, ITEMS)
    assert fixed.full_text.startswith("Dear Hiring Manager,")
    assert fixed.full_text.endswith("Sincerely,\nAda Obi")
    assert "60 calls" in fixed.full_text
    for invented in ("40%", "Salesforce", "["):
        assert invented not in fixed.full_text


def test_letter_with_nothing_true_is_refused():
    assert guard.repair_letter(PARSED, letter(hook="I grew sales 300%.", body_paragraph_1="", body_paragraph_2=""), ITEMS) is None


def fake_ai(monkeypatch, *replies):
    prompts, replies = [], list(replies)

    def call(client, system, prompt, max_tokens=4000):
        prompts.append(prompt)
        reply = replies.pop(0)
        return reply if reply is None or isinstance(reply, str) else reply.model_dump_json()

    monkeypatch.setattr(llm, "call_llm", call)
    return prompts


def test_ai_gets_one_chance_to_correct_itself(monkeypatch):
    prompts = fake_ai(monkeypatch, with_bullet("Resolved 85 calls daily"), draft())
    assert llm.generate_resume(None, PARSED, "job", ITEMS).jobs[0].bullets[0] == "Resolved 60 customer calls daily"
    assert "'85' is not in the original CV" in prompts[1]


@pytest.mark.parametrize("second", [with_bullet("Resolved 85 calls daily"), None, "not json"])
def test_result_is_safe_even_if_the_second_try_fails(monkeypatch, second):
    fake_ai(monkeypatch, with_bullet("Resolved 85 calls daily"), second)
    assert llm.generate_resume(None, PARSED, "job", ITEMS).jobs[0].bullets[0] == "Handled 60 calls daily"


@pytest.mark.parametrize("second", [letter(), None, "not json"])
def test_letter_is_safe_even_if_the_second_try_fails(monkeypatch, second):
    fake_ai(monkeypatch, letter(closing="I cut costs by 70%."), second)
    result = llm.generate_cover_letter(None, PARSED, "job", ITEMS)
    assert "70%" not in result.full_text and result.full_text.endswith("Ada Obi")


def test_a_little_experience_is_passed_to_the_writer():
    items = [item("Zendesk", "partially", evidence="Tried it once")]
    for prompt in (create_resume_generation_prompt("{}", "job", items), create_cover_letter_prompt("{}", "job", items)):
        assert "Zendesk (ONLY A LITTLE experience" in prompt and "Tried it once" in prompt
