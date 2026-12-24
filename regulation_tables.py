"""Read the tables of a regulations PDF and answer questions from them (no AI used)."""
import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path

import fitz  # PyMuPDF

FOLDER = Path(__file__).resolve().parent / "regulation_tables"
STOP = set("a an and are as at be been by can do does for from get got have how i if in is it me "
           "much many my of on or per please regulation regulations academic table tell that the "
           "their there this to was what when which who will with am would should number".split())
NUM = r"(\d+(?:\.\d+)?)\s*%?"


def words(text):
    found = set()
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in STOP or len(w) < 2:
            continue
        w = re.sub(r"(?<=\w{3})(ings|ing|ed|es|s)$", "", w)
        w = re.sub(r"(?<=\w{3})e$", "", w)          # grade, grading, grades -> grad
        found.add("public" if w.startswith(("publish", "publica")) else w)
    return found


ALIASES = {r"sa[b]?l": "student activity based learning", r"tpp": "technical paper publication",
           r"marks?|score[d]?": "marks range", r"journal|conference|book chapter": "publication",
           r"gpa|sgpa|cgpa": "grade point average", r"si": "summer internship"}


def question_words(question):
    extra = " ".join(full for short, full in ALIASES.items() if re.search(rf"(?i)\b(?:{short})\b", question))
    return words(question + " " + extra)


@lru_cache(maxsize=1)
def saved_pdfs():
    """The PDF copies the app has already kept, found by their content."""
    found = {}
    for path in FOLDER.parent.rglob("*.pdf"):
        if not {"venv", ".venv", "site-packages"} & set(path.parts):
            found[hashlib.sha256(path.read_bytes()).hexdigest()] = path
    return found


def load_tables(digest):
    """Saved tables; rebuilt from the kept PDF if missing or made by an older version."""
    path = FOLDER / f"{digest}.json"
    tables = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if tables is None or any("title" not in t for t in tables):
        pdf = saved_pdfs().get(digest)
        if pdf:
            save_tables(pdf.read_bytes(), digest)
            tables = json.loads(path.read_text(encoding="utf-8"))
    for table in tables or []:
        if "title" not in table:          # no PDF copy: take the heading from the saved text
            heads = re.findall(r"\b\d{1,2}(?:\.\d{1,2}){1,2}\.?\s+([A-Z][^.:•●]{4,80})", table["context"])
            table["title"] = heads[-1] if heads else ""
    return tables or []


def clean(cell):
    return re.sub(r"\s+", " ", str(cell or "")).strip()


# ------------------------------------------------------------ extraction
HEADING = re.compile(r"(?m)^[ \t]*(?:\d{1,2}(?:\.\d{1,2}){1,2}\.?\s+|Table[ \-–]*[IVXL\d]+\s*[:.]\s*)([A-Z][^\n]{3,90})$")


def last_heading(text, current):
    found = HEADING.findall(text)
    return clean(found[-1]) if found else current

def extract_tables(raw):
    tables, previous_text, title = [], "", ""
    with fitz.open(stream=raw, filetype="pdf") as pdf:
        for number, page in enumerate(pdf, start=1):
            top = 0
            found = sorted(page.find_tables().tables, key=lambda t: t.bbox[1])
            for position, table in enumerate(found):
                rows = [[clean(c) for c in r] for r in table.extract()]
                rows = [r for r in rows if any(r)]
                text = page.get_text(clip=fitz.Rect(0, top, page.rect.width, table.bbox[1]))
                above, heading_here = clean(text), HEADING.search(text)
                title = last_heading(text, title)
                top = table.bbox[3]
                if len(rows) < 2 or len(rows[0]) < 2:
                    continue
                # a table continued from the previous page
                if (position == 0 and tables and tables[-1]["last_page"] == number - 1
                        and len(tables[-1]["rows"][0]) == len(rows[0]) and len(above) < 80 and not heading_here
                        and any(re.search(r"\d", c) for c in rows[0])):
                    extra = rows[1:] if rows[0] == tables[-1]["rows"][0] else rows
                    tables[-1]["rows"] += extra
                    tables[-1]["last_page"] = number
                    continue
                context = above if len(above) >= 150 else previous_text[-300:] + " " + above
                tables.append({"page": number, "last_page": number,
                               "context": context[-400:], "title": title, "rows": rows})
            rest = page.get_text(clip=fitz.Rect(0, top, page.rect.width, page.rect.height))
            title = last_heading(rest, title)
            previous_text = clean(rest)
    return tables


def save_tables(raw, digest):
    FOLDER.mkdir(exist_ok=True)
    tables = extract_tables(raw)
    (FOLDER / f"{digest}.json").write_text(json.dumps(tables, ensure_ascii=False), encoding="utf-8")
    return len(tables)


# ------------------------------------------------------------ matching
def span(cell):
    """A cell such as '90-100', '>= 90', '100 and above' or 'Below 40' as (low, high)."""
    t = clean(cell).lower().replace("–", "-").replace("—", "-").replace("≥", ">=").replace("≤", "<=")
    t = re.sub(r"\b(points?|marks?|credits?|hours?)\b", "", t).strip()
    inf = math.inf
    m = re.search(rf"{NUM}\s*(?:-|to)\s*(?:less than|below|<)\s*{NUM}", t)
    if m:
        return float(m[1]), float(m[2]) - 0.001
    m = re.search(rf"{NUM}\s*(?:<=|<)\s*[a-z]+\s*(<=|<)\s*{NUM}", t)          # 80 <= x < 90
    if m:
        return float(m[1]), float(m[3]) - (0.001 if m[2] == "<" else 0)
    m = re.search(rf"(?:>=|>)\s*{NUM}\s*(?:and|&|but)?\s*<(=?)\s*{NUM}", t)
    if m:
        return float(m[1]), float(m[3]) - (0 if m[2] else 0.001)
    m = re.search(rf"{NUM}\s*(?:-|to)\s*{NUM}", t)
    if m:
        return float(m[1]), float(m[2])
    m = re.search(rf"(?:>=|at ?least|minimum(?: of)?)\s*{NUM}|{NUM}\s*(?:and|&|or) (?:above|more)|{NUM}\s*\+", t)
    if m:
        return float(next(g for g in m.groups() if g)), inf
    m = re.search(rf"(?:>|above|more than)\s*{NUM}", t)
    if m:
        return float(m[1]) + 0.001, inf
    m = re.search(rf"<=\s*{NUM}|up ?to\s*{NUM}|{NUM}\s*(?:and|&|or) (?:below|less)", t)
    if m:
        return -inf, float(next(g for g in m.groups() if g))
    m = re.search(rf"(?:<|below|less than)\s*{NUM}", t)
    if m:
        return -inf, float(m[1]) - 0.001
    m = re.fullmatch(NUM, t)
    if m:
        return float(m[1]), float(m[1])
    return None


def question_numbers(question):
    q = re.sub(r"(?i)\b(?:19|20)\d\d\b|\br\s?\d{2}\b|\bsem(?:ester)?[ -]*\d\b|\b\d(?:st|nd|rd|th)\b|\bie[ -]?\d\b",
               " ", question)
    return [float(n) for n in re.findall(r"(?<![A-Za-z])\d+(?:\.\d+)?", q)]


def flip(rows):
    """Turn a sideways table (ranges written across the columns) into a normal one."""
    first = [span(c) for c in rows[0][1:]]
    if len(first) >= 2 and all(first) and not all(span(r[0]) for r in rows[1:]):
        return [list(c) for c in zip(*rows)]
    return rows


def pick_rows(question, rows):
    header, body = rows[0], rows[1:]
    asked = words(question)
    # 1. a number in the question that falls in a range
    for number in question_numbers(question):
        choices = []
        for col, name in enumerate(header):
            if re.match(r"(?i)\s*(s\.?\s*no|sl\.?\s*no|serial)", name):
                continue
            spans = [span(r[col]) for r in body]
            for i, s in enumerate(spans):            # repair a misprint such as "110-39"
                if s and s[1] < s[0]:
                    higher = [o[0] for o in spans if o and o[0] > s[0]]
                    spans[i] = (s[0], min(higher) - 0.001 if higher else math.inf)
            if sum(s is not None for s in spans) < max(1, len(body) / 2):
                continue
            hits = [r for r, s in zip(body, spans) if s and s[0] <= number <= s[1]]
            if not hits and all(s is not None for s in spans):       # gap such as 89.5
                hits = [r for r, s in zip(body, spans) if s[0] <= math.floor(number) <= s[1]]
            if hits:
                is_range = any(s and s[0] != s[1] for s in spans)
                choices.append((len(words(name) & asked), is_range, -col, hits))
        choices = [c for c in choices if c[0] or c[1]]   # ignore unrelated columns of single numbers
        if choices:
            return max(choices, key=lambda c: c[:3])[3]
    # 2. a grade letter such as "grade A+" or "O grade"
    letters = re.findall(r"(?i:grade)\s+['\"]?([A-Z][+]?)(?![A-Za-z])|(?<![A-Za-z])([A-Z][+]?)['\"]?\s+(?i:grade)"
                         r"|(?<![A-Za-z])([A-DOSF][+])", question)
    wanted = {x for group in letters for x in group if x}
    if wanted:
        hits = [r for r in body if wanted & set(r)]
        if hits:
            return hits
    # 3. the words of one row's label
    scored = [(len(words(r[0]) & asked - words(" ".join(header))), r) for r in body]
    best = max((s for s, _ in scored), default=0)
    hits = [r for s, r in scored if s == best]
    return hits if best and len(hits) <= 2 else []


def answer_table(question, docs):
    """The best matching table for the question, with the matching row(s), or None."""
    asked = question_words(question)
    files = {d["file_hash"]: d["filename"] for d in docs if d["category"] == "Academic Regulations"}
    candidates = []
    for digest, name in files.items():
        for table in load_tables(digest):
            rows = flip(table["rows"])
            if re.search(r"(?i)abbreviation", " ".join(rows[0])) \
                    and not re.search(r"(?i)abbreviat|full ?form|stands? for", question):
                continue
            title = words(table.get("title", ""))
            header = words(" ".join(rows[0]))
            context = words(table["context"])
            cells = words(" ".join(" ".join(r) for r in rows[1:]))
            nearby = len(asked & (title | header | context))
            anywhere = len(asked & (title | header | context | cells))
            if nearby >= 2 or (anywhere >= 2 and asked & {"grad", "point", "tabl"}):
                candidates.append((title, header, context, cells, name, table["page"], rows))
    results = []
    for title, header, context, cells, name, page, rows in candidates:
        hits = pick_rows(question, rows)
        # the section heading counts most, words inside the table least
        score = sum(4 if w in title else 2 if w in header else 1 if w in context
                    else 0.5 if w in cells else 0 for w in asked) + (2 if hits else 0)
        results.append((score, {"filename": name, "page": page, "header": rows[0],
                                "rows": rows[1:], "hits": hits}))
    return max(results, key=lambda r: r[0])[1] if results else None
