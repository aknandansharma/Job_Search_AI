"""Test settings and helpers. Env vars are set before app.config is imported."""

from __future__ import annotations

import os

OWNER_CHAT_ID = 111111111
STRANGER_CHAT_ID = 222222222

os.environ.update(
    {
        "TELEGRAM_BOT_TOKEN": "123456789:TEST_TOKEN_abcdefghijklmnopqrstuvwxyz",
        "ALLOWED_CHAT_ID": str(OWNER_CHAT_ID),
        "AI_API_KEY": "test-ai-key-123456",
        "AI_MODEL": "test-model",
        "MONGO_URI": "mongodb+srv://tester:s3cretpass@cluster0.example.mongodb.net",
        "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop",
        "TIMEZONE": "Asia/Kolkata",
    }
)


def make_pdf(lines: list[str]) -> bytes:
    """Build a small, valid one-page PDF with the given lines of text (Helvetica)."""
    ops = ["BT", "/F1 11 Tf", "14 TL", "50 800 Td"]
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({escaped}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n".encode()
    out += b"%%EOF\n"
    return bytes(out)


SAMPLE_RESUME_LINES = [
    "Asha Verma - Full Stack Developer",
    "Kolkata, India | asha@example.com",
    "Experience",
    "Software Engineer, Acme Tech (Jan 2023 - Present)",
    "Built REST APIs in Node.js and Express with MongoDB; React and Next.js front ends.",
    "Junior Developer, Beta Labs (Jun 2021 - Dec 2022)",
    "Worked on a MERN stack product, Redux state management and AWS deployments.",
    "Skills: Node.js, React, Next.js, MongoDB, TypeScript, AWS, Docker, Git",
    "Education: B.Tech in Computer Science, 2021",
]
