#!/usr/bin/env python3
"""Extract evidence, render an agent's cited CV rewrite, or verify it before upload.

Run from the campaign folder with .venv/bin/python. See guides/cv.md for the plan format.
"""
import argparse
import csv
import fcntl
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import docx
import pymupdf
import reportlab
from docx.shared import Mm, Pt, RGBColor
from docx.table import Table
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate


def digest(data):
    return hashlib.sha256(data).hexdigest()


def clean(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def docx_lines(container):
    for block in container.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                for cell in row.cells:
                    yield from docx_lines(cell)
        else:
            yield from block.text.splitlines()


def pdf_lines(page):
    """Keep sidebars separate. Plain sorted text joins unrelated lines at the same height."""
    lines = []
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            value = clean("".join(span["text"] for span in line["spans"]))
            if value:
                x, y, right, _ = line["bbox"]
                lines.append((y, x, right, value.replace("\u00ad", "-")))
    # A continuous gutter with several aligned starts is good evidence of a separate column.
    # Otherwise preserve each line independently in top-to-bottom order.
    lines.sort()
    width = page.rect.width
    for start in sorted({x for _, x, _, _ in lines if width * .25 < x < width * .8}):
        if sum(abs(x - start) < 3 for _, x, _, _ in lines) < 3:
            continue
        if any(x < start - 3 and right > start - 6 for _, x, right, _ in lines):
            continue
        if sum(x < start - 3 for _, x, _, _ in lines) >= 3:
            lines.sort(key=lambda pos: pos[1] >= start - 3)
            break
    return [value for _, _, _, value in lines]


def extract(path):
    path = Path(path)
    data = path.read_bytes()
    ext = path.suffix.lower()
    if ext == ".pdf":
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            lines = [line for page in pdf for line in pdf_lines(page)]
    elif ext == ".docx":
        document = docx.Document(io.BytesIO(data))
        lines = []
        for section in document.sections:
            for part in (section.header, section.first_page_header, section.even_page_header,
                         section.footer, section.first_page_footer, section.even_page_footer):
                if not part.is_linked_to_previous:
                    lines.extend(docx_lines(part))
        lines.extend(docx_lines(document))
    elif ext in (".txt", ".md"):
        lines = data.decode("utf-8-sig").splitlines()
    else:
        raise ValueError("use a PDF, DOCX or UTF-8 text CV")
    lines = [clean(line) for line in lines if line.strip()]
    if not lines:
        raise ValueError("no text extracted; check for scans and use a verified text copy")
    return {"sha256": digest(data), "lines": {f"L{i}": line for i, line in enumerate(lines, 1)}}


# Restrict free labels to neutral section names. A specialist heading can come from the original.
HEADINGS = set("""profile|summary|professional summary|personal profile|career profile|objective|
skills|key skills|core skills|technical skills|competencies|strengths|areas of expertise|
experience|employment|professional experience|employment history|work history|work experience|
relevant experience|additional experience|volunteering|volunteer experience|projects|selected projects|
education|training|qualifications|certifications|education and training|education and qualifications|
professional development|licenses|licences|achievements|key achievements|awards|languages|publications|
interests|additional information|memberships|references""".replace("\n", "").split("|"))
NUMBER = re.compile(r"[£€$¥]?\s*\d+(?:[.,]\d+)*(?:\s*[%+]|[kKmM]\b)?")
NUMBER_WORD = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|"
    r"ninety|hundred|thousand|million|billion|trillion|per ?cent|doubled|tripled)\b", re.I)
EMAIL = re.compile(r"\S+@\S+\.\S+")
PHONE = re.compile(r"(?<!\d)(?:\+?\d[ .()-]*){9,15}(?!\d)")
CONTACT = re.compile(r"@|(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|org|net|io|co|uk|me)\b", re.I)


def numbers(text):
    return {re.sub(r"\s", "", value).lower()
            for pattern in (NUMBER, NUMBER_WORD) for value in pattern.findall(text)}


def words(text):
    return set(re.findall(r"\w+", text.casefold()))


def entries(plan, source):
    """Yield the exact visible document in reading order. Both renderers use these entries."""
    if plan["source_sha256"] != source["sha256"]:
        raise ValueError("source changed; re-extract and check citations")
    lines = source["lines"]
    role = clean(plan["role"])
    if not role or CONTACT.search(role) or PHONE.search(role):
        raise ValueError("expected a job title without contact details")
    if not isinstance(plan["contact"], list) or not plan["contact"]:
        raise ValueError("contact requires at least one original line ID")
    contact = [lines[ref] for ref in plan["contact"]]
    for pattern in (EMAIL, PHONE):
        if any(map(pattern.search, lines.values())) and not any(map(pattern.search, contact)):
            raise ValueError("check the original email and phone in contact")
    yield "name", lines[plan["name"]]
    yield "target", "Target role: " + role
    joined = "  |  ".join(contact)
    if len(joined) <= 84:
        yield "contact", joined
    else:
        for line in contact:
            yield "contact", line

    if not plan["sections"]:
        raise ValueError("add at least one section")
    for section in plan["sections"]:
        title = clean(section["heading"])
        if title.casefold() not in HEADINGS and title not in lines.values():
            raise ValueError("use a neutral section heading or copy one exactly from the CV")
        if not section["items"]:
            raise ValueError("empty section")
        yield "section", title
        for item in section["items"]:
            style = item.get("style", "bullet")
            if style not in ("bullet", "paragraph", "heading"):
                raise ValueError("expected bullet, paragraph or heading")
            text = clean(item["text"])
            refs = item["sources"]
            if not text or not isinstance(refs, list) or not refs:
                raise ValueError("every item needs text and a list of source IDs")
            evidence = " ".join(lines[ref] for ref in refs)
            if numbers(text) - numbers(evidence):
                raise ValueError("unsupported number in item citing " + ", ".join(refs))
            if CONTACT.search(text) or PHONE.search(text):
                raise ValueError("use original contact lines for email addresses and links")
            if style == "heading" and words(text) - words(evidence):
                raise ValueError("copy employment or qualification headings from cited evidence")
            common = words(text) & words(evidence)
            if not common - {"a", "an", "the", "of", "in", "on", "at", "for", "to", "and", "by", "or", "with"}:
                raise ValueError("no shared terms with cited evidence")
            yield style, text


# Point sizes, line spacing and colour for both formats.
STYLES = {
    #             size, leading, before, after, colour, bold
    "name":      (24, 30, 0, 2, "18304B", True),
    "target":    (13, 17, 0, 5, "086960", True),
    "contact":   (10, 13, 0, 1, "364E63", False),
    "section":   (14, 18, 12, 4, "086960", True),
    "heading":   (11, 15, 5, 3, "18304B", True),
    "paragraph": (10.5, 15, 0, 4, "24374A", False),
    "bullet":    (10.5, 15, 0, 3, "24374A", False),
}


def render_pdf(path, content):
    fonts = Path("/usr/share/fonts/truetype/dejavu")
    regular, bold = fonts / "DejaVuSans.ttf", fonts / "DejaVuSans-Bold.ttf"
    if not (regular.exists() and bold.exists()):
        fonts = Path(reportlab.__file__).parent / "fonts"
        regular, bold = fonts / "Vera.ttf", fonts / "VeraBd.ttf"
    for label, file in (("Regular", regular), ("Bold", bold)):
        pdfmetrics.registerFont(TTFont(label, str(file)))
    story = []
    for key, text in content:
        size, leading, before, after, colour, heavy = STYLES[key]
        font = "Bold" if heavy else "Regular"
        if any(not pdfmetrics.getFont(font).face.charToGlyph.get(ord(c)) for c in text):
            raise ValueError("unsupported font character; use another verified CV format")
        bullet = key == "bullet"
        style = ParagraphStyle(key, fontName=font, fontSize=size, leading=leading,
                               spaceBefore=before, spaceAfter=after, textColor=HexColor("#" + colour),
                               keepWithNext=heavy, leftIndent=14 if bullet else 0,
                               bulletFontName=font, bulletFontSize=size, bulletIndent=2)
        story.append(Paragraph(escape(text), style, bulletText="•" if bullet else None))
    SimpleDocTemplate(str(path), pagesize=A4, invariant=True, title=content[0][1] + " | CV",
                      subject=content[1][1],
                      leftMargin=48, rightMargin=48, topMargin=38, bottomMargin=38).build(story)


def render_docx(path, content):
    document = docx.Document()
    document.core_properties.title = (content[0][1] + " | CV")[:255]
    document.core_properties.subject = content[1][1][:255]
    document.core_properties.author = document.core_properties.comments = ""
    page = document.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.top_margin = page.bottom_margin = Pt(44)
    page.left_margin = page.right_margin = Pt(54)
    for key, text in content:
        size, leading, before, after, colour, heavy = STYLES[key]
        p = document.add_paragraph(style="List Bullet" if key == "bullet" else "Normal")
        fmt = p.paragraph_format
        fmt.keep_with_next = heavy
        fmt.line_spacing, fmt.space_before, fmt.space_after = Pt(leading), Pt(before), Pt(after)
        font = p.add_run(text).font
        font.name, font.size, font.bold = "Calibri", Pt(size), heavy
        font.color.rgb = RGBColor.from_string(colour)
    # python-docx stamps ZIP entries with the current time. Fix the timestamps so
    # rebuilding the same plan with the same renderer produces the same file.
    buffer = io.BytesIO()
    document.save(buffer)
    with zipfile.ZipFile(buffer) as package, zipfile.ZipFile(path, "w") as archive:
        for info in package.infolist():
            contents = package.read(info)
            info.date_time = (1980, 1, 1, 0, 0, 0)
            archive.writestr(info, contents)


def readback(folder, content):
    def compact(text):
        return "".join(text.replace("•", "").split())

    expected = compact("".join(text for _, text in content))
    with pymupdf.open(folder / "CV.pdf") as pdf:
        pages = [page.get_text() for page in pdf]
    if not all(page.strip() for page in pages) or expected != compact("".join(pages)):
        raise ValueError("PDF text or page verification failed")
    if expected != compact("".join(docx_lines(docx.Document(folder / "CV.docx")))):
        raise ValueError("DOCX text verification failed")
    return len(pages)


def validate(job, plan, source, replace=False):
    if Path("applications.csv").exists():
        with open("applications.csv", newline="", encoding="utf-8") as f:
            row = next((r for r in csv.DictReader(f) if r["id"] == job), None)
        if not row or clean(row["role"]) != clean(plan["role"]):
            raise ValueError("job ID or title does not match the tracker")
        if replace and (row["applied"] or row["status"] not in ("WORKING", "WAITING", "QUEUED")):
            raise ValueError("cannot replace a CV after a submission attempt")
    return list(entries(plan, source))


def audit(job, plan, source, folder, replace=False):
    content = validate(job, plan, source, replace)
    return {"application": job, "plan": plan, "pages": readback(folder, content),
            "sha256": {file: digest((folder / file).read_bytes()) for file in ("CV.pdf", "CV.docx")}}


def verify(job, source, folder):
    saved = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    actual = audit(job, saved["plan"], source, folder)
    if saved != actual:
        raise ValueError("CV artifacts changed; do not upload")
    return saved


def run(args):
    source = extract(args.original)
    if args.command == "extract":
        return source
    job = args.job
    if not re.fullmatch("A[0-9]+", job):
        raise ValueError("invalid application ID")
    folder = Path("cv") / job
    if folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError("expected a local CV directory")
    if args.command == "verify":
        manifest = verify(job, source, folder)
    else:
        plan = args.plan.read_text(encoding="utf-8") if str(args.plan) != "-" else sys.stdin.read()
        plan = json.loads(plan)
        if folder.resolve() in args.original.resolve().parents:
            raise ValueError("keep the original outside the output directory")
        folder.parent.mkdir(exist_ok=True, mode=0o700)
        content = validate(job, plan, source, args.replace)
        if folder.exists() and not args.replace:
            if verify(job, source, folder)["plan"] != plan:
                raise ValueError("CV already exists; use --replace for a pre-submission revision")
        else:
            with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
                stage = Path(tmp)
                render_pdf(stage / "CV.pdf", content)
                render_docx(stage / "CV.docx", content)
                manifest = audit(job, plan, source, stage, args.replace)
                (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                                      encoding="utf-8")
                # Serialize publication with track.py begin. Publish the manifest
                # last so a partial revision fails closed on the next verify.
                with open("applications.csv.lock", "a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    validate(job, plan, source, args.replace)
                    if args.replace and folder.exists():
                        verify(job, source, folder)
                        for file in ("CV.pdf", "CV.docx", "manifest.json"):
                            os.replace(stage / file, folder / file)
                    else:
                        stage.rename(folder)
        manifest = verify(job, source, folder)
    return {"pdf": str(folder / "CV.pdf"), "docx": str(folder / "CV.docx"),
            "manifest": str(folder / "manifest.json"), "pages": manifest["pages"],
            "sha256": manifest["sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("extract", "build", "verify"):
        sub = commands.add_parser(cmd)
        if cmd != "extract":
            sub.add_argument("job", help="tracker ID, e.g. A1")
        sub.add_argument("original", type=Path)
        if cmd == "build":
            sub.add_argument("plan", type=Path, help="rewrite JSON file, or - for stdin")
            sub.add_argument("--replace", action="store_true", help="revise an unsent CV")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(run(args), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, TypeError, AttributeError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    except Exception as e:
        print(json.dumps({"error": f"CV failed to parse or render ({type(e).__name__})"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
