import pytest

from app.services.resume import parse_bullets, years_from_text
from app.services.resume_file import ResumeFileError, file_to_text, normalize

PDF_STYLE = """Jane Doe | Raleigh, NC
EXPERIENCE
Backend Engineer | Acme | Sep 2024 – Present
\x7f Built Django REST APIs over 90K records, cutting response time from 1 s
to about 100 ms.
• Led 5 interns.
Software Engineer | Globex | Aug 2020 – Aug 2022
 Owned the SQL Server database.
EDUCATION
M.S. Computer Science | CU Boulder | Aug 2022 – May 2024
"""


def test_normalize_joins_wrapped_bullets_and_maps_glyphs():
    t = normalize(PDF_STYLE)
    bullets = parse_bullets(t)
    assert [b.text for b in bullets] == [
        "Built Django REST APIs over 90K records, cutting response time from 1 s to about 100 ms.",
        "Led 5 interns.",
        "Owned the SQL Server database.",
    ]
    assert bullets[0].section.startswith("Backend Engineer | Acme")
    assert bullets[2].section.startswith("Software Engineer | Globex")


def test_years_use_months_and_skip_education():
    # Sep 2024 - Dec 2026 = 28 months, Aug 2020 - Aug 2022 = 25 months -> 53 months
    assert years_from_text(normalize(PDF_STYLE)) == 4.4


def test_file_to_text_rejects_bad_input():
    with pytest.raises(ResumeFileError):
        file_to_text("resume.docx", b"PK\x03\x04")
    with pytest.raises(ResumeFileError):
        file_to_text("resume.pdf", b"%PDF-1.4 not really a pdf")
    assert file_to_text("r.md", "- Built APIs in Django\n".encode()) == "- Built APIs in Django"


def _tiny_pdf(lines: list[str]) -> bytes:
    """A minimal valid one-page PDF with the given text lines (Helvetica)."""
    ops = ["BT /F1 11 Tf 50 750 Td 14 TL"]
    for ln in lines:
        esc = ln.replace("\\\\", "\\\\\\\\").replace("(", "\\\\(").replace(")", "\\\\)")
        ops.append(f"({esc}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_upload_pdf_endpoint(client):
    pdf = _tiny_pdf([
        "EXPERIENCE",
        "Backend Engineer | Acme | Jan 2022 - Dec 2026",
        "- Built Django and PostgreSQL REST APIs for 10,000 users.",
        "- Ran Kubernetes deployments with GitHub Actions.",
    ])
    r = client.post("/api/resumes/upload", data={"name": "Backend"},
                    files={"file": ("resume.pdf", pdf, "application/pdf")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "backend"
    assert len(body["bullets"]) == 2
    assert "Django" in body["skills"] and "Kubernetes" in body["skills"]
    assert body["years_experience"] == 5.0

    bad = client.post("/api/resumes/upload", data={"name": "x"},
                      files={"file": ("resume.docx", b"PK\x03\x04", "application/octet-stream")})
    assert bad.status_code == 422
