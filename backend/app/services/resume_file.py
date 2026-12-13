"""Turn an uploaded resume file (PDF, .txt or .md) into clean text, without any model call."""

import io
import re

from pypdf import PdfReader
from pypdf.errors import PdfReadError

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 10

# Bullet glyphs PDF generators emit: Symbol-font private-use bullets, dots, squares, arrows.
_GLYPH = re.compile(r"^\s*[\x7f•●▪◦‣∙■➢⁃]\s*")
_DASH_BULLET = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
_HEADING = re.compile(r"^[A-Z][A-Z &/]{2,40}:?$")
_ROLE_LINE = re.compile(r" \| ")


class ResumeFileError(ValueError):
    pass


def pdf_to_text(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ResumeFileError("the PDF is password protected")
        pages = reader.pages[:MAX_PAGES]
        text = "\n".join(p.extract_text() or "" for p in pages)
    except (PdfReadError, ValueError, KeyError) as e:
        if isinstance(e, ResumeFileError):
            raise
        raise ResumeFileError("could not read this PDF") from e
    if len(text.strip()) < 20:
        raise ResumeFileError("no text found in the PDF (is it a scanned image?)")
    return text


def normalize(text: str) -> str:
    """One bullet per line as '- text', wrapped bullet lines joined, headings kept."""
    out: list[str] = []
    in_bullet = False
    for raw in text.replace("\r", "").splitlines():
        line = raw.strip()
        if not line:
            in_bullet = False
            out.append("")
            continue
        if _GLYPH.match(line) or _DASH_BULLET.match(line):
            body = _DASH_BULLET.sub("", _GLYPH.sub("", line), count=1).strip()
            out.append(f"- {body}")
            in_bullet = True
        elif in_bullet and not _HEADING.match(line) and not _ROLE_LINE.search(line):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
            in_bullet = False
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def file_to_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ResumeFileError("file is larger than 5 MB")
    name = (filename or "").lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return normalize(pdf_to_text(data))
    if name.endswith((".txt", ".md", ".markdown")) or not name.rpartition(".")[1]:
        try:
            return normalize(data.decode("utf-8-sig"))
        except UnicodeDecodeError as e:
            raise ResumeFileError("text file is not UTF-8") from e
    raise ResumeFileError("upload a PDF, .txt or .md file")
