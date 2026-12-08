from datetime import date

import pytest

from app.models.profile import ParsedResume
from app.services.resume_parser import (
    MAX_PDF_BYTES,
    FileTooLargeError,
    NotPdfError,
    ScannedPdfError,
    UnreadablePdfError,
    extract_text,
    parse_resume,
    validate_upload,
)
from tests.conftest import SAMPLE_RESUME_LINES, make_pdf


@pytest.mark.parametrize(
    ("name", "mime"),
    [
        ("resume.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("photo.jpg", "image/jpeg"),
        (None, None),
    ],
)
def test_validate_upload_rejects_non_pdf(name, mime):
    with pytest.raises(NotPdfError):
        validate_upload(name, mime, 1000)


def test_validate_upload_rejects_large_pdf():
    with pytest.raises(FileTooLargeError):
        validate_upload("resume.pdf", "application/pdf", MAX_PDF_BYTES + 1)


def test_validate_upload_accepts_pdf():
    validate_upload("resume.pdf", "application/pdf", 50_000)
    validate_upload("RESUME.PDF", None, None)


def test_extract_text_reads_text_pdf():
    text = extract_text(make_pdf(SAMPLE_RESUME_LINES))
    assert "Full Stack Developer" in text
    assert "MongoDB" in text


def test_extract_text_flags_scanned_pdf():
    with pytest.raises(ScannedPdfError) as info:
        extract_text(make_pdf([]))
    assert info.value.user_message == "Looks like a scanned PDF. Please send a text-based PDF."


def test_extract_text_rejects_renamed_file():
    with pytest.raises(NotPdfError):
        extract_text(b"PK\x03\x04 this is really a docx")


def test_extract_text_rejects_broken_pdf():
    with pytest.raises(UnreadablePdfError):
        extract_text(b"%PDF-1.4\nthis is not a real pdf body")


class FakeAI:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def complete_json(self, system, user, schema):
        self.calls.append((system, user))
        return schema.model_validate(
            {
                "name": "Asha Verma",
                "total_experience_years": 3.5,
                "primary_roles": ["Full Stack Developer"],
                "skills": ["Node.js", "React"],
                "keywords": ["MERN"],
                "preferred_locations": ["Kolkata"],
            }
        )


async def test_parse_resume_sends_text_and_date_to_ai():
    ai = FakeAI()
    parsed = await parse_resume(make_pdf(SAMPLE_RESUME_LINES), ai, today=date(2026, 12, 8))
    assert isinstance(parsed, ParsedResume)
    assert parsed.primary_roles == ["Full Stack Developer"]
    system, user = ai.calls[0]
    assert "strict JSON" in system
    assert "Today's date: 2026-12-08" in user
    assert "Acme Tech" in user


async def test_parse_resume_does_not_call_ai_for_scanned_pdf():
    ai = FakeAI()
    with pytest.raises(ScannedPdfError):
        await parse_resume(make_pdf([]), ai)
    assert ai.calls == []
