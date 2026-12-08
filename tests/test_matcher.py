import pytest

from app.services.matcher import (
    experience_fits,
    matched_skills,
    required_experience,
    score_job,
    title_match,
)
from tests.fakes import make_job, make_profile


def test_skill_spelling_variants_match():
    text = "Stack: NodeJS, react, node.js and Express.js. We write C++ too."
    assert matched_skills(["Node.js", "React.js", "Express.js", "C++"], text) == ["Node.js", "React.js", "Express.js", "C++"]


def test_skills_do_not_match_inside_other_words_or_plain_english():
    text = "Next steps: express your interest. We use MySQL and Golang."
    assert matched_skills(["Next.js", "Express.js", "SQL", "Go"], text) == []


def test_react_skill_matches_reactjs_text():
    assert matched_skills(["React"], "Strong ReactJS skills") == ["React"]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Senior Full Stack Developer (MERN)", 1.0),
        ("Node.js Developer - Remote", 1.0),
        ("Full Stack Engineer", 2 / 3),
        ("Data Analyst", 0.0),
    ],
)
def test_title_match(title, expected):
    assert title_match(["Full Stack Developer", "Node.js Developer"], title) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Looking for 2-4 years of experience", (2, 4)),
        ("Experience: 6 to 10 Years", (6, 10)),
        ("3+ yrs in backend", (3, None)),
        ("minimum 5 years of experience required", (5, None)),
        ("You have 4 years of hands on experience", (4, None)),
        ("No experience requirement stated", None),
        ("3+ years overall, 1-2 years with AWS", (3, None)),  # the first requirement wins
    ],
)
def test_required_experience(text, expected):
    assert required_experience(text) == expected


@pytest.mark.parametrize(
    ("job_range", "fits"),
    [((5, None), False), ((3, None), True), ((0, 1), False), ((1, 3), True), ((4, 8), True), (None, True)],
)
def test_experience_fits_profile_window_2_to_4(job_range, fits):
    assert experience_fits(job_range, 2, 4) is fits


def test_perfect_job_scores_100():
    match = score_job(make_job(), make_profile())
    assert match.score == 100
    assert match.matched_skills == ["Node.js", "React.js", "MongoDB", "TypeScript", "AWS"]


def test_unrelated_senior_job_scores_zero():
    job = make_job(title="Chartered Accountant", description="Audit and tax work. 8+ years required.")
    assert score_job(job, make_profile()).score == 0


def test_partial_match_follows_the_formula():
    # 2 of 5 skills (60 x 2/5 = 24) + 2 of 3 role words (25 x 2/3 = 16.7) + experience not mentioned (15)
    job = make_job(title="Full Stack Engineer", description="We use React and AWS daily.")
    assert score_job(job, make_profile()).score == 56


def test_skill_ratio_caps_at_ten_skills():
    skills = [f"Skill{i}" for i in range(20)]
    description = " ".join(skills[:10])
    match = score_job(make_job(description=description), make_profile(skills=skills))
    assert match.score == 100  # 10 matches out of min(20, 10) is full marks


def test_profile_without_skills_still_scores_title_and_experience():
    assert score_job(make_job(), make_profile(skills=[])).score == 40
