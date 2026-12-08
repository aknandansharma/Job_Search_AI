import pytest
from pydantic import ValidationError

from app.models.profile import ParsedResume, clean_list, experience_range, parse_years


def test_clean_list_dedupes_case_insensitively_and_trims():
    assert clean_list(["React", " react ", "Node.js", "", "  Node.js"]) == ["React", "Node.js"]


def test_clean_list_splits_comma_string_and_applies_limit():
    assert clean_list("Kolkata, Bengaluru ,  Remote,", 2) == ["Kolkata", "Bengaluru"]


def test_clean_list_handles_none():
    assert clean_list(None) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(3, 3.0), ("3.5", 3.5), ("3.3 years", 3.3), (None, 0.0), ("", 0.0), (2.25, 2.2)],
)
def test_parse_years_accepts_common_forms(raw, expected):
    assert parse_years(raw) == expected


@pytest.mark.parametrize("raw", ["-1", "61", "lots", True])
def test_parse_years_rejects_bad_values(raw):
    with pytest.raises(ValueError):
        parse_years(raw)


def test_experience_range_matches_guide_example():
    assert experience_range(3.3) == (2, 4)
    assert experience_range(0.4) == (0, 1)


def test_parsed_resume_cleans_ai_output():
    parsed = ParsedResume.model_validate(
        {
            "name": "  Asha   Verma ",
            "total_experience_years": "3.4 years",
            "primary_roles": ["Full Stack Developer", "full stack developer"],
            "skills": [f"Skill{i}" for i in range(30)],
            "keywords": "MERN, REST",
            "preferred_locations": None,
            "unexpected_key": "ignored",
        }
    )
    assert parsed.name == "Asha Verma"
    assert parsed.total_experience_years == 3.4
    assert parsed.primary_roles == ["Full Stack Developer"]
    assert len(parsed.skills) == 20  # section 10.2: trim to 20 skills
    assert parsed.keywords == ["MERN", "REST"]
    assert parsed.preferred_locations == []


def test_parsed_resume_rejects_impossible_experience():
    with pytest.raises(ValidationError):
        ParsedResume.model_validate({"total_experience_years": 99})
