"""Render resume text (with tailored bullets swapped in) or a cover letter to a clean one-page PDF.

Deterministic, no model call. Uses the PDF core fonts, so text is mapped to Latin-1.
"""

import re

from fpdf import FPDF
from sqlalchemy.orm import Session

from app.models import Generation, Job, Resume

from app.services.resume import _BULLET, _HEADING
from app.services.resume_file import normalize, split_name_line

_ROLE = re.compile(r" \| ")
_ASCII = str.maketrans({
    "–": "-", "—": "-", "−": "-", "‘": "'", "’": "'", "“": '"', "”": '"',
    "•": "-", "…": "...", " ": " ", "→": "->", "≥": ">=", "≤": "<=", "×": "x",
})


def _latin1(s: str) -> str:
    return s.translate(_ASCII).encode("latin-1", "replace").decode("latin-1")


def swap_bullets(resume_text: str, replacements: dict[str, str]) -> tuple[str, int]:
    """Replace each bullet whose text equals a key with its tailored version. Returns (text, n_swapped)."""
    out, n = [], 0
    for line in resume_text.splitlines():
        m = _BULLET.match(line)
        if m and m.group(1).strip() in replacements:
            out.append(f"- {replacements[m.group(1).strip()]}")
            n += 1
        else:
            out.append(line)
    return "\n".join(out), n


class _Doc(FPDF):
    def __init__(self, size: float):
        super().__init__(format="Letter", unit="pt")
        self.size = size
        self.set_margins(40, 36, 40)
        self.set_auto_page_break(True, margin=36)
        self.add_page()

    def para(self, text: str, style: str = "", size: float | None = None, indent: float = 0, gap: float = 1.5):
        self.set_font("Helvetica", style, size or self.size)
        self.set_x(self.l_margin + indent)
        self.multi_cell(self.epw - indent, (size or self.size) * 1.22, _latin1(text), align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(gap)


def _render_resume(text: str, size: float) -> _Doc:
    doc = _Doc(size)
    lines = [ln.strip() for ln in text.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    if lines:
        head = split_name_line(lines.pop(0))
        doc.para(head[0], "B", size + 7, gap=2)
        if len(head) == 2:
            lines.insert(0, head[1])
    if lines and _ROLE.search(lines[0]) and not _BULLET.match(lines[0]):
        doc.para(lines.pop(0), "", size - 0.5, gap=4)
    for ln in lines:
        if not ln:
            continue
        b = _BULLET.match(ln)
        if b:
            doc.set_font("Helvetica", "", size)
            y = doc.get_y()
            doc.set_xy(doc.l_margin + 4, y)
            doc.cell(8, size * 1.22, "-")
            doc.set_xy(doc.l_margin + 12, y)
            doc.multi_cell(doc.epw - 12, size * 1.22, _latin1(b.group(1)), align="L", new_x="LMARGIN", new_y="NEXT")
            doc.ln(1)
        elif _HEADING.match(ln) and ln.lstrip("#").strip().upper() == ln.lstrip("#").strip():
            doc.ln(3)
            doc.para(ln.lstrip("#").strip().upper(), "B", size + 1, gap=0)
            y = doc.get_y() + 1
            doc.set_line_width(0.6)
            doc.line(doc.l_margin, y, doc.l_margin + doc.epw, y)
            doc.ln(4)
        elif ln.startswith("#") or (_ROLE.search(ln) and len(ln) < 160):
            doc.ln(1)
            doc.para(ln.lstrip("#").strip(), "B", gap=1)
        else:
            doc.para(ln.lstrip("#").strip())
    return doc


def resume_pdf(text: str) -> bytes:
    """Shrink the font a little at a time until the resume fits one page (floor 8.5 pt)."""
    size = 10.0
    while True:
        doc = _render_resume(text, size)
        if doc.page_no() == 1 or size <= 8.5:
            return bytes(doc.output())
        size -= 0.25


def letter_pdf(name: str, contact: str, letter: str) -> bytes:
    doc = _Doc(10.5)
    if name:
        doc.para(name, "B", 17, gap=2)
    if contact:
        doc.para(contact, "", 10, gap=14)
    for block in re.split(r"\n\s*\n", letter.strip()):
        doc.para(" ".join(block.split()), gap=8)
    return bytes(doc.output())


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")[:40]


def generation_pdf(db: Session, gen: Generation) -> tuple[bytes, str, int | None]:
    """(pdf bytes, file name, bullets swapped or None for a letter) for a stored tailoring result."""
    resume = db.get(Resume, gen.resume_id)
    job = db.get(Job, gen.job_id)
    text = normalize(resume.text)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    owner = lines[0].strip().lstrip("#").strip() if lines else ""
    if gen.kind == "bullets":
        swaps = {b["original"].strip(): b["text"].strip()
                 for b in gen.output.get("bullets", []) if b.get("original") and b.get("text")}
        tailored, n = swap_bullets(text, swaps)
        pdf, label, swapped = resume_pdf(tailored), "Resume", n
    else:
        contact = lines[1].strip() if len(lines) > 1 and " | " in lines[1] else ""
        pdf, label, swapped = letter_pdf(owner, contact, gen.output.get("letter", "")), "Cover_Letter", None
    fname = "_".join(p for p in (_slug(owner), label, _slug(job.company if job else "")) if p) + ".pdf"
    return pdf, fname, swapped
