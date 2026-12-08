"""Resume PDF -> text (pdfplumber) -> structured profile (AI), per section 10.2."""

from __future__ import annotations

import asyncio
import io
import logging
import re
from datetime import date

import pdfplumber

from app.models.profile import ParsedResume
from app.services.ai_client import AIClient, load_prompt

logger = logging.getLogger(__name__)

MAX_PDF_BYTES = 5 * 1024 * 1024
MIN_TEXT_CHARS = 200
MAX_PAGES = 10
MAX_TEXT_CHARS = 20_000


class ResumeError(Exception):
    """A problem with the uploaded file; `user_message` is shown in Telegram."""

    user_message = "I couldn't read that file."


class NotPdfError(ResumeError):
    user_message = "Please send your resume as a PDF file. Word files and images aren't supported."


class FileTooLargeError(ResumeError):
    user_message = "That file is over 5 MB. Please send a smaller PDF."


class UnreadablePdfError(ResumeError):
    user_message = "I couldn't open that PDF. It may be damaged or password-protected."


class ScannedPdfError(ResumeError):
    user_message = "Looks like a scanned PDF. Please send a text-based PDF."


def validate_upload(file_name: str | None, mime_type: str | None, file_size: int | None) -> None:
    """Cheap checks before downloading: type and size."""
    is_pdf = (mime_type or "").lower() == "application/pdf" or (file_name or "").lower().endswith(".pdf")
    if not is_pdf:
        raise NotPdfError(f"not a PDF: {mime_type!r}")
    if file_size is not None and file_size > MAX_PDF_BYTES:
        raise FileTooLargeError(f"{file_size} bytes")


def extract_text(pdf_bytes: bytes) -> str:
    """Pull plain text out of a PDF. Raises ResumeError for bad or image-only files."""
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise FileTooLargeError(f"{len(pdf_bytes)} bytes")
    if b"%PDF-" not in pdf_bytes[:1024]:  # the PDF header must sit in the first 1 KB
        raise NotPdfError("missing %PDF- header")
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages[:MAX_PAGES]]
    except Exception as exc:
        logger.info("PDF could not be opened: %s", type(exc).__name__)
        raise UnreadablePdfError(type(exc).__name__) from exc

    text = "\n".join(pages)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) < MIN_TEXT_CHARS:
        raise ScannedPdfError(f"only {len(text)} characters of text")
    return text[:MAX_TEXT_CHARS]


async def parse_resume(pdf_bytes: bytes, ai: AIClient, today: date | None = None) -> ParsedResume:
    text = await asyncio.to_thread(extract_text, pdf_bytes)
    today = today or date.today()
    user = f"Today's date: {today.isoformat()}\n\nResume text:\n\"\"\"\n{text}\n\"\"\""
    parsed = await ai.complete_json(load_prompt("resume_parse"), user, ParsedResume)
    logger.info(
        "Resume parsed: %d roles, %d skills, %.1f years",
        len(parsed.primary_roles),
        len(parsed.skills),
        parsed.total_experience_years,
    )
    return parsed
