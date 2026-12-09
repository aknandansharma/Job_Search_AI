"""Profile schemas: the AI's resume output and the stored owner profile."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

LIST_LIMITS: dict[str, int] = {
    "primary_roles": 8,
    "skills": 20,
    "keywords": 15,
    "preferred_locations": 10,
}
MAX_EXPERIENCE_YEARS = 60.0

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def clean_list(items: Any, limit: int | None = None) -> list[str]:
    """Accept a list or a comma-separated string; trim, drop blanks and case-insensitive duplicates."""
    if items is None:
        return []
    if isinstance(items, str):
        items = items.split(",")
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = " ".join(str(item).split())
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result[:limit] if limit else result


def parse_years(value: Any) -> float:
    """Read a number of years from 3, "3.5", "3 years" or None."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        raise ValueError("experience must be a number")
    if isinstance(value, (int, float)):
        years = float(value)
    else:
        match = _NUMBER_RE.search(str(value))
        if not match:
            raise ValueError(f"could not read a number of years from {value!r}")
        years = float(match.group())
    if not 0 <= years <= MAX_EXPERIENCE_YEARS:
        raise ValueError(f"experience must be between 0 and {MAX_EXPERIENCE_YEARS:g} years")
    return round(years, 1)


def experience_range(total_years: float) -> tuple[int, int]:
    """Search window around the candidate's experience, e.g. 3.3 years -> 2 to 4."""
    rounded = round(total_years)
    return max(0, rounded - 1), rounded + 1


class ParsedResume(BaseModel):
    """What the AI must return for a resume (section 10.2)."""

    model_config = ConfigDict(extra="ignore")

    name: str = ""
    total_experience_years: float = 0.0
    primary_roles: list[str] = []
    skills: list[str] = []
    keywords: list[str] = []
    preferred_locations: list[str] = []

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, value: Any) -> str:
        return " ".join(str(value).split()) if value else ""

    @field_validator("total_experience_years", mode="before")
    @classmethod
    def _clean_years(cls, value: Any) -> float:
        return parse_years(value)

    @field_validator("primary_roles", "skills", "keywords", "preferred_locations", mode="before")
    @classmethod
    def _clean_lists(cls, value: Any, info: Any) -> list[str]:
        return clean_list(value, LIST_LIMITS[info.field_name])


class Profile(ParsedResume):
    """The single owner profile stored in the `profiles` collection (section 8.1)."""

    chat_id: int
    min_exp: int | None = None
    max_exp: int | None = None
    resume_file_id: str | None = None
    resume_sha256: str | None = None
    alerts_enabled: bool = True
    mail_enabled: bool = True
    updated_at: datetime | None = None
