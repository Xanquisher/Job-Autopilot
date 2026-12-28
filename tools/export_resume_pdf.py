"""
Export a resume markdown file to a professionally formatted DOCX + PDF.

Uses python-docx for formatting and docx2pdf (via Microsoft Word) for PDF conversion.

Usage:
    # Base resume → Job Docs/resumes/
    python tools/export_resume_pdf.py --name "Applicant_Name_NetworkAdmin"

    # Tailored file → custom output folder
    python tools/export_resume_pdf.py \
        --input .tmp/resumes/NRAO_resume.md \
        --name "NRAO_ManagerNetworkServices" \
        --output-dir "C:/Users/<you>/OneDrive/Documents/Megasync2026/Job Applications"

Output:  <output-dir>/<name>.docx  and  <output-dir>/<name>.pdf
"""

import argparse
import os
import re
import sys

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = os.path.join(BASE_DIR, ".tmp")
BASE_RESUME_PATH = os.path.join(TMP_DIR, "base_resume.md")
DEFAULT_OUTPUT_DIR = os.path.join(BASE_DIR, "Job Docs", "resumes")

FONT_MAIN = "Calibri"

# ── Colour palette ─────────────────────────────────────────────────────────────
# Two-tone professional scheme: deep navy + slate teal
C_NAVY   = RGBColor(0x17, 0x20, 0x2A)   # name, job titles
C_TEAL   = RGBColor(0x1A, 0x53, 0x76)   # section headers, subtitle
C_SLATE  = RGBColor(0x2E, 0x4A, 0x62)   # company names, auth line
C_BODY   = RGBColor(0x1A, 0x1A, 0x1A)   # body text (near-black)
C_RULE   = "1A5376"                       # teal border (hex string, no #)
C_LIGHT  = "85929E"                       # light separator border


# ── Low-level XML helpers ──────────────────────────────────────────────────────

def _set_border_bottom(para, color=C_RULE, size="6", space="1"):
    pPr = para._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), size)
    bottom.set(qn("w:space"), space)
    bottom.set(qn("w:color"), color)
    pBdr.append(bottom)
    pPr.append(pBdr)


def _set_spacing(para, before=0, after=0, line=None):
    pPr = para._p.get_or_add_pPr()
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), str(before))
    spacing.set(qn("w:after"), str(after))
    if line is not None:
        spacing.set(qn("w:line"), str(line))
        spacing.set(qn("w:lineRule"), "exact")
    pPr.append(spacing)


def _set_line_spacing_single(para):
    """Force exact 1.0 line spacing inside the paragraph."""
    _set_spacing(para, line=240)   # 240 twips = 12pt line = 1× for 12pt font


# ── Document-level setup ───────────────────────────────────────────────────────

def setup_document():
    doc = Document()

    # Tight margins for 1-page aesthetic
    for sec in doc.sections:
        sec.top_margin    = Inches(0.42)
        sec.bottom_margin = Inches(0.42)
        sec.left_margin   = Inches(0.62)
        sec.right_margin  = Inches(0.62)

    # Zero out default Normal style spacing
    normal = doc.styles["Normal"]
    normal.font.name = FONT_MAIN
    normal.font.size = Pt(9)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after  = Pt(0)

    return doc


# ── Paragraph builders ─────────────────────────────────────────────────────────

def add_name(doc, text):
    """Full name — large, bold, navy, centred."""
    p = doc.add_paragraph()
    p.alignment = 1
    run = p.add_run(text)
    run.font.name  = FONT_MAIN
    run.font.size  = Pt(20)
    run.font.bold  = True
    run.font.color.rgb = C_NAVY
    _set_spacing(p, before=0, after=18)
    return p


def add_subtitle(doc, text):
    """Role headline — teal, centred, slightly smaller."""
    p = doc.add_paragraph()
    p.alignment = 1
    text = text.strip("*").strip()
    run = p.add_run(text)
    run.font.name  = FONT_MAIN
    run.font.size  = Pt(9.5)
    run.font.bold  = False
    run.font.color.rgb = C_TEAL
    _set_spacing(p, before=0, after=7)
    return p


def add_contact(doc, text):
    """Contact info line — centred, small."""
    p = doc.add_paragraph()
    p.alignment = 1
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    run = p.add_run(text)
    run.font.name  = FONT_MAIN
    run.font.size  = Pt(9)
    run.font.color.rgb = C_BODY
    _set_spacing(p, before=0, after=7)
    return p


def add_auth(doc, text):
    """Work-auth statement — italic, centred, with a teal separator line below."""
    p = doc.add_paragraph()
    p.alignment = 1
    text = text.strip("* ").strip()
    run = p.add_run(text)
    run.font.name   = FONT_MAIN
    run.font.size   = Pt(8.5)
    run.font.italic = True
    run.font.color.rgb = C_SLATE
    _set_spacing(p, before=6, after=10)
    # Teal separator line under entire header block
    _set_border_bottom(p, color=C_RULE, size="12", space="2")
    return p


def add_section_header(doc, text):
    """Section heading — teal, bold, uppercase, with teal underline."""
    p = doc.add_paragraph()
    run = p.add_run(text.upper())
    run.font.name  = FONT_MAIN
    run.font.size  = Pt(9)
    run.font.bold  = True
    run.font.color.rgb = C_TEAL
    _set_spacing(p, before=72, after=18)
    _set_border_bottom(p, color=C_RULE, size="6", space="1")
    return p


def add_job_title(doc, text):
    """Job or project title — bold, dark navy."""
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.font.name  = FONT_MAIN
    run.font.size  = Pt(9.5)
    run.font.bold  = True
    run.font.color.rgb = C_NAVY
    _set_spacing(p, before=50, after=6)
    return p


def add_company_line(doc, text):
    """**Company** | Location | Date — company in slate bold, rest body colour."""
    p = doc.add_paragraph()
    parts = re.split(r"(\*\*[^*]+\*\*)", text)
    for part in parts:
        if part.startswith("**") and part.endswith("**"):
            run = p.add_run(part[2:-2])
            run.font.bold = True
            run.font.color.rgb = C_SLATE
        else:
            run = p.add_run(part)
            run.font.bold = False
            run.font.color.rgb = C_BODY
        run.font.name = FONT_MAIN
        run.font.size = Pt(9)
    _set_spacing(p, before=0, after=8)
    return p


def add_skills_line(doc, text):
    """**Category:** items — bold teal category label, body-coloured items."""
    p = doc.add_paragraph()
    parts = re.split(r"(\*\*[^*]+\*\*)", text)
    for part in parts:
        if part.startswith("**") and part.endswith("**"):
            run = p.add_run(part[2:-2])
            run.font.bold = True
            run.font.color.rgb = C_TEAL
        else:
            run = p.add_run(part)
            run.font.bold = False
            run.font.color.rgb = C_BODY
        run.font.name = FONT_MAIN
        run.font.size = Pt(8.5)
    _set_spacing(p, before=0, after=7)
    return p


def add_bullet(doc, text):
    """Bullet item with inline bold/italic support."""
    p = doc.add_paragraph(style="List Bullet")
    p.clear()

    _add_inline_runs(p, text)

    _set_spacing(p, before=0, after=5)
    for run in p.runs:
        run.font.name = FONT_MAIN
        run.font.size = Pt(8.5)
    return p


def add_body_text(doc, text):
    """Generic body paragraph."""
    p = doc.add_paragraph()
    _add_inline_runs(p, text)
    for run in p.runs:
        run.font.name = FONT_MAIN
        run.font.size = Pt(8.5)
    _set_spacing(p, before=0, after=7)
    return p


def add_core_competencies(doc, text):
    """Pipe-separated keywords — centred, small, teal pipes for decoration."""
    p = doc.add_paragraph()
    # Render as alternating: keyword (body) | separator (teal) | keyword …
    keywords = [k.strip() for k in text.strip("| ").split("|") if k.strip()]
    for idx, kw in enumerate(keywords):
        run = p.add_run(kw)
        run.font.name  = FONT_MAIN
        run.font.size  = Pt(8)
        run.font.color.rgb = C_BODY
        if idx < len(keywords) - 1:
            sep = p.add_run("  |  ")
            sep.font.name  = FONT_MAIN
            sep.font.size  = Pt(8)
            sep.font.color.rgb = C_TEAL
    p.alignment = 1
    _set_spacing(p, before=8, after=8)
    return p


# ── Inline markdown parser ─────────────────────────────────────────────────────

def _add_inline_runs(p, text):
    """Parse **bold** and *italic* inline markdown into docx runs."""
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    pattern = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*)")
    for part in pattern.split(text):
        if part.startswith("**") and part.endswith("**"):
            p.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*"):
            p.add_run(part[1:-1]).italic = True
        else:
            p.add_run(part)
    return p


# ── Main parser ────────────────────────────────────────────────────────────────

def build_document(md_content):
    doc = setup_document()

    # Strip tailoring-notes section if present
    if "## Tailoring Notes" in md_content:
        md_content = md_content[:md_content.index("## Tailoring Notes")].rstrip("-").rstrip()

    lines = md_content.split("\n")
    in_header_area   = True
    header_line_count = 0
    current_section  = None

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()

        # Skip comments, rules, blank lines
        if not stripped or stripped.startswith("<!--") or stripped == "---":
            i += 1
            continue

        # H1 — Name
        if stripped.startswith("# ") and not stripped.startswith("## "):
            add_name(doc, stripped[2:].strip())
            header_line_count = 1
            i += 1
            continue

        # H2 — Section header
        if stripped.startswith("## "):
            in_header_area = False
            current_section = stripped[3:].strip().upper()
            add_section_header(doc, stripped[3:].strip())
            i += 1
            continue

        # H3 — Job/project title
        if stripped.startswith("### "):
            add_job_title(doc, stripped[4:].strip())
            i += 1
            continue

        # Bullet
        if stripped.startswith("- "):
            add_bullet(doc, stripped[2:].strip())
            i += 1
            continue

        # Header block (subtitle → contact → auth)
        if in_header_area:
            if header_line_count == 1:
                add_subtitle(doc, stripped)
                header_line_count = 2
            elif header_line_count == 2:
                add_contact(doc, stripped)
                header_line_count = 3
            elif header_line_count == 3:
                add_auth(doc, stripped)
                header_line_count = 4
            i += 1
            continue

        # Section-specific renderers
        if current_section == "CORE COMPETENCIES":
            add_core_competencies(doc, stripped)
        elif current_section in ("TECHNICAL SKILLS", "CERTIFICATIONS", "EDUCATION"):
            add_skills_line(doc, stripped)
        elif current_section in ("PROFESSIONAL EXPERIENCE", "PROJECTS"):
            if stripped.startswith("**") and "|" in stripped:
                add_company_line(doc, stripped)
            else:
                add_body_text(doc, stripped)
        else:
            add_body_text(doc, stripped)

        i += 1

    return doc


# ── Entry point ────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Export resume markdown to DOCX + PDF")
    parser.add_argument(
        "--input",
        default=BASE_RESUME_PATH,
        help="Path to markdown resume (default: .tmp/base_resume.md)",
    )
    parser.add_argument(
        "--name",
        required=True,
        help='Output filename without extension (e.g. "NRAO_ManagerNetworkServices")',
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        help=f'Folder to save DOCX + PDF (default: {DEFAULT_OUTPUT_DIR})',
    )
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: Input file not found: {args.input}")
        sys.exit(1)

    with open(args.input, "r", encoding="utf-8") as f:
        md_content = f.read()

    print(f"Building: {args.input}")
    doc = build_document(md_content)

    output_dir = args.output_dir
    os.makedirs(output_dir, exist_ok=True)

    docx_path = os.path.join(output_dir, f"{args.name}.docx")
    doc.save(docx_path)
    print(f"  DOCX: {docx_path}")

    try:
        from docx2pdf import convert
        pdf_path = os.path.join(output_dir, f"{args.name}.pdf")
        convert(docx_path, pdf_path)
        print(f"  PDF:  {pdf_path}")
    except Exception as e:
        print(f"  PDF conversion failed: {e}")
        print("  Check that Microsoft Word is installed and not open in another process.")

    print("\nDone.")


if __name__ == "__main__":
    main()
