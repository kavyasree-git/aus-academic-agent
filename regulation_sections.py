"""Show a regulation section exactly as it is printed in the uploaded PDF (text, tables, formulas)."""
import re
from functools import lru_cache
from pathlib import Path

import fitz  # PyMuPDF

PDF_DIR = Path(__file__).resolve().parent / "pdf_store"
HEADING = re.compile(r"^(\d{1,2}\.(?:\d{1,2}(?:\.\d{1,2})?)?)\s*([A-Z].{2,150})$")
FOOTER = re.compile(r"Page\s+\d+\s+of\s+\d+", re.I)
# words that do not help to identify a section
SKIP = set("a an and are as at be by can do does for from how i in is it me my of on or please tell "
           "that the their there this to was what when where which who will with give show explain "
           "about get need regulation course b tech btech detail rule calculate calculation computed "
           "compute procedure minimum required requirement criteria absolute".split())


def words(text):
    found = re.findall(r"[a-z]+", text.lower())
    found = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in found]
    return {w for w in found if w not in SKIP}


def save_pdf(raw, digest):
    PDF_DIR.mkdir(exist_ok=True)
    (PDF_DIR / f"{digest}.pdf").write_bytes(raw)


def page_lines(page):
    """Visual lines of a page as (top, bottom, text, is_bold)."""
    spans = [s for b in page.get_text("dict")["blocks"] for line in b.get("lines", [])
             for s in line["spans"] if s["text"].strip()]
    rows = []
    for s in sorted(spans, key=lambda s: (s["bbox"][1], s["bbox"][0])):
        if rows and abs(rows[-1][0]["bbox"][1] - s["bbox"][1]) < 4:
            rows[-1].append(s)
        else:
            rows.append([s])
    result = []
    for row in rows:
        row.sort(key=lambda s: s["bbox"][0])
        bold = all(s["flags"] & 16 or "bold" in s["font"].lower() for s in row)
        text = " ".join(s["text"].strip() for s in row)
        result.append((min(s["bbox"][1] for s in row), max(s["bbox"][3] for s in row), text, bold))
    return result


@lru_cache(maxsize=32)
def headings(path):
    """[(page, top, level, title)] for every bold numbered heading."""
    found = []
    with fitz.open(path) as doc:
        for number, page in enumerate(doc):
            for top, _, text, bold in page_lines(page):
                match = HEADING.match(text)
                if bold and match and not re.search(r"\.{4,}", text):  # skip contents pages
                    level = len(match.group(1).rstrip(".").split("."))
                    found.append((number, top, level, text))
    return tuple(found)


def render(path, index):
    """Pictures of the pages from this heading up to the next heading of the same or a higher level."""
    heads = headings(path)
    start_page, start_top, level, _ = heads[index]
    end = next((h for h in heads[index + 1:] if h[2] <= level), None)
    pictures = []
    with fitz.open(path) as doc:
        last = end[0] if end else len(doc) - 1
        for number in range(start_page, min(last, start_page + 5) + 1):
            page = doc[number]
            lines = page_lines(page)
            top = start_top - 4 if number == start_page else 0
            bottom = end[1] - 3 if end and number == end[0] else page.rect.height
            for line_top, _, text, _ in lines:
                if FOOTER.search(text) and line_top > page.rect.height * 0.8:
                    bottom = min(bottom, line_top - 3)
            words_on_page = page.get_text("words")
            for head in heads:                    # hide serial numbers such as 7.1, 7.2
                if head[0] != number:
                    continue
                for w in words_on_page:
                    if abs(w[1] - head[1]) < 4 and re.fullmatch(r"\d{1,2}\.(\d{1,2}(\.\d{1,2})?\.?)?", w[4]):
                        page.draw_rect(fitz.Rect(w[:4]), color=(1, 1, 1), fill=(1, 1, 1))
            if number == start_page:              # the title is shown as text, so start below it
                top = max((b for a, b, _, _ in lines if abs(a - start_top) < 1), default=top) - 1
            boxes = [fitz.Rect(0, a, 1, b) for a, b, _, _ in lines if a >= top and b <= bottom + 2]
            if not boxes:
                continue
            drawn = [d["rect"].y1 for d in page.get_drawings() if top <= d["rect"].y1 <= bottom]
            low = min(bottom, max([r.y1 for r in boxes] + drawn) + 6)
            clip = fitz.Rect(0, max(top, 0), page.rect.width, low)
            pictures.append((number + 1, page.get_pixmap(dpi=150, clip=clip).tobytes("png")))
    return pictures


def find_sections(question, docs):
    """Best matching section in each uploaded regulation: [(filename, title, path, index)]."""
    asked = words(question)
    if not asked or re.search(r"syllabus|\bunits?\b|outcomes?|pre.?requisite|semester subjects",
                              question, re.I):
        return []
    files = {x["file_hash"]: x["filename"] for x in docs if x["category"] == "Curriculum Regulations"}
    scored = []
    for digest, name in files.items():
        path = PDF_DIR / f"{digest}.pdf"
        if not path.exists():
            continue
        for index, (_, _, _, title) in enumerate(headings(str(path))):
            in_title = words(title)
            common = asked & in_title
            cover = len(common) / len(asked)          # share of the question found in the heading
            if common and cover >= 0.6:
                score = (cover, len(common) / len(in_title))
                scored.append((score, name, title, str(path), index))
    if not scored:
        return []
    best = max(s[0] for s in scored)
    return [s[1:] for s in scored if s[0] == best]
