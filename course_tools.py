import difflib
import io
import json
import re
import urllib.request

import pdfplumber

CATEGORIES = {
    "MCC": "Major Core Course (major degree)", "MSC": "Minor Stream Course (minor degree)",
    "UEC": "University Open Elective Course", "MDC": "Multidisciplinary Course",
    "AEC": "Ability Enhancement Course", "SEC": "Skill Enhancement Course",
    "VAC": "Value Added Course", "SI": "Summer Internship",
    "PROJ": "Full Semester Internship or Project", "MC": "Mandatory Course",
}
HEADERS = {"l", "t", "p", "c", "code", "coursecode", "coursetitle", "coursename", "sno",
           "category", "level", "prerequisite", "broadcategoryofcourse", "credits",
           "coursecredits", "totalhours", "cie", "see", "ugc"}
NAMES = {"coursetitle", "coursename", "nameofthecourse", "nameofthesubject", "subject", "subjectname"}


def key(text):
    return re.sub(r"[^a-z]", "", text.lower())


def clean(text):
    return " ".join(text.lower().replace("&", " and ").split() if text else [])


def words(text):
    return " " + " ".join(re.findall(r"[a-z0-9+#]+", clean(text))) + " "


def extract_rows(raw):
    """Return (page number, {column: value}) for every table row in a PDF."""
    found, columns, section = [], [], ""
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            last_bottom = 0
            for table in page.find_tables():
                top = max(table.bbox[1], 0)
                if top > last_bottom + 1:
                    above = page.crop((0, last_bottom, page.width, min(top, page.height))).extract_text() or ""
                    lines = [x.strip() for x in above.splitlines()
                             if x.strip() and not re.search(r"Page \d+ of \d+", x)]
                    if lines:
                        section = lines[-1]
                last_bottom = max(table.bbox[3], last_bottom)
                header = []
                for cells in table.extract():
                    cells = [" ".join((c or "").split()) for c in cells]
                    if any(key(c) in HEADERS for c in cells):
                        header.append(cells)
                        continue
                    if header:
                        columns = [next((h[i] for h in reversed(header) if i < len(h) and h[i]), "")
                                   for i in range(len(cells))]
                        header = []
                    row = {}
                    for i, value in enumerate(cells):
                        if value:
                            name = columns[i] if i < len(columns) and columns[i] else f"Column {i + 1}"
                            row[name] = value
                    if row:
                        row["Section"] = section
                        found.append((str(number), row))
    return found


def find_subject(question, docs):
    """Table rows whose subject name or course code appears in the question."""
    asked = words(question)
    matches = []
    for doc in docs:
        for column, value in doc.get("row", {}).items():
            is_name = key(column) in NAMES and len(value) > 2
            is_code = bool(re.fullmatch(r"\d{2,4}[A-Z]{2,4}\d{2,3}", value))
            if (is_name or is_code) and words(value) in asked:
                matches.append((len(value) if is_name else 99, doc))
                break
    longest = max((size for size, _ in matches), default=0)
    return [doc for size, doc in matches if size == longest][:6]


def category_notes(row):
    codes = [c for value in row.values() if re.fullmatch(r"[A-Z]{2,4}(/[A-Z]{2,4})?", value)
             for c in value.split("/")]
    return [f"{c}: {CATEGORIES[c]}" for c in codes if c in CATEGORIES]


def ask_ollama(question, passages, model="llama3.2"):
    """Answer from the passages using a model running on this computer."""
    codes = "; ".join(f"{k} = {v}" for k, v in CATEGORIES.items())
    prompt = ("Answer the question using only the context below. If the answer is not there, "
              "say it was not found in the uploaded documents. Do not guess. Give the file "
              f"name and page.\nCategory codes: {codes}\n\nContext:\n" + "\n\n".join(passages) +
              f"\n\nQuestion: {question}\nAnswer:")
    body = json.dumps({"model": model, "prompt": prompt, "stream": False,
                       "options": {"temperature": 0, "num_ctx": 8192}}).encode()
    request = urllib.request.Request("http://localhost:11434/api/generate", body,
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=280) as response:
        return json.loads(response.read())["response"]


CALENDAR_WORDS = r"exam|internal|\bmid\b|holiday|vacation|commence|class ?work|calendar|reopen"


def calendar_text(text):
    """Make 'II B.Tech', 'Mid-1' and 'Internal Examination - I' comparable."""
    text = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
    for number, roman in enumerate(["i", "ii", "iii", "iv", "v", "vi", "vii", "viii"], start=1):
        text = re.sub(rf"\b{roman}\b", str(number), text)
    text = re.sub(r"\b(\d) ?(?:st|nd|rd|th)\b", r"\1", text)
    text = re.sub(r"\bmid(?: term| sem(?:ester)?)?\b", "internal", text)
    return re.sub(r"\bexam(?:ination)?s?\b", "exam", text)


def semesters_in(text):
    """Semester numbers (1 to 8), including headings like 'II & III B.Tech II Semester'."""
    pattern = r"\b((?:[1-4] (?:and )?)+)(?:year )?(?:b ?tech )?(?:year )?([12]) sem(?:ester)?\b"
    found = set()
    for years, half in re.findall(pattern, text):
        found.update(2 * (int(y) - 1) + int(half) for y in re.findall(r"[1-4]", years))
    for pair in re.findall(r"\b([1-8]) sem(?:ester)?\b|\bsem(?:ester)? ([1-8])\b", re.sub(pattern, " ", text)):
        found.update(int(n) for n in pair if n)
    return found


def find_events(question, docs):
    """Academic calendar rows for the asked event and semester."""
    if not re.search(CALENDAR_WORDS, question.lower()):
        return []
    docs = [d for d in docs if d["category"] == "Academic Calendar"
            or re.search(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b", d["text"])]
    asked = calendar_text(question)
    wanted = semesters_in(asked)
    pages = {}
    for d in docs:
        page = (d["file_hash"], d["page"])
        pages[page] = pages.get(page, "") + " " + d["text"]
    pages = {page: semesters_in(calendar_text(text)) for page, text in pages.items()}
    rows = []
    for d in docs:
        if "row" not in d:
            continue
        own = semesters_in(calendar_text(d["row"].get("Section", "")))
        found = own or pages[(d["file_hash"], d["page"])]
        if not wanted or wanted & found:
            rows.append((calendar_text(" ".join(v for k, v in d["row"].items() if k != "Section")), d))
    if "internal" in asked:
        rows = [(t, d) for t, d in rows if "internal" in t]
        number = re.search(r"internal(?: exam)? ([123])\b|\b([123]) internal", asked)
        if number:
            k = number.group(1) or number.group(2)
            exact = [(t, d) for t, d in rows
                     if re.search(rf"\b{k} internal|internal(?: exam)? {k}\b", t)]
            rows = exact or rows
    else:
        terms = set(re.findall(CALENDAR_WORDS, asked))
        rows = [(t, d) for t, d in rows if any(term in t for term in terms)]
    return [d for _, d in rows][:8]


SYLLABUS_WORDS = r"syll?[a-z]{0,2}bus|\bunits?\b|course (?:outcomes|objectives)|text ?books?"
FILLER = set("what is the syllabus sylabus syllubus of for in a an give me show tell please subject course "
             "outcomes objectives units unit textbook textbooks text books and are cse".split())


FOOTER = re.compile(r"B\.\s?Tech[^|]{0,40}?Curriculum-\d{4}\s+Page \d+ of \d+")
PAREN = r"\((?:[^()]|\([^()]*\))*\)"
NEXT_HEADER = re.compile(r"\bL\s*T\s*P\s*C\s+Course Code", re.I)


def find_syllabus(question, docs, strict=False):
    """Find a subject's syllabus: its own header ('<Title> L T P C Course Code ...') then its units.
    Course lists in tables are ignored. Small spelling mistakes in the question are tolerated."""
    files = {}
    for d in docs:
        if "row" in d:
            continue
        pages = files.setdefault((d["filename"], d["file_hash"]), {})
        old, new = pages.get(d["page"], ""), d["text"]
        overlap = next((n for n in range(min(len(old), len(new), 200), 20, -1)
                        if old.endswith(new[:n])), 0)
        pages[d["page"]] = old + ("" if overlap else " ") + new[overlap:]
    vocabulary = {w for pages in files.values() for text in pages.values()
                  for w in re.findall(r"[a-z+#]+", text.lower())}
    words_in = re.findall(r"[a-z0-9+#]+", question.lower())
    if strict:  # an exact subject title taken from the course list
        asked = [w for w in words_in if w != "and"]
    else:
        asked = [w for w in words_in if w not in FILLER]
        asked = [(difflib.get_close_matches(w, vocabulary, 1, 0.8) or [w])[0] for w in asked]
    subject = " ".join(asked)
    if not asked:
        return subject, []
    title = (r"(?<![A-Za-z])" + r"[\s\-/]+(?:(?:and|&)[\s\-/]+)?".join(map(re.escape, asked)) +
             rf"(?![A-Za-z])[\s*#]*(?:{PAREN})?[\s*#]*\bL\s*T\s*P\s*C\b")
    found = []
    for (name, _), pages in files.items():
        text, starts = "", []
        for page, body in pages.items():
            starts.append((len(text), page))
            text += body + " "
        for match in re.finditer(title, text, re.I):
            before = text[:match.start()].split()
            if before and before[-1].isalpha() and before[-1][0].isupper():
                continue  # the title is only the tail of a longer title
            nxt = NEXT_HEADER.search(text, match.end())
            end = nxt.start() if nxt else min(len(text), match.end() + 12000)
            block = text[match.start():end]
            tail = max([m.end() for m in re.finditer(r"https?://\S+|Page \d+ of \d+", block)] or [0])
            if tail and tail > len(block) - 300:
                block = block[:tail]
            block = FOOTER.sub(" ", block).strip()
            if not re.search(r"\b(?:UNIT|MODULE)\s*[-–:]?\s*(?:I|1)\b", block, re.I):
                continue
            page = [pg for pos, pg in starts if pos <= match.start()][-1]
            found.append((name, page, block))
            break
    return subject, found


# ---------- finding the subject a question is about ----------
def split_titles(value):
    """Split 'Java Programming*/ Full Stack...' into two titles, but keep 'CI/CD using DevOps' whole."""
    return re.split(r"(?<=[*#\s])/|/(?=\s)", value)


def catalog_titles(docs):
    titles = set()
    for d in docs:
        for column, value in d.get("row", {}).items():
            if key(column) in NAMES:
                for part in split_titles(value):
                    title = re.sub(r"[*#]+", "", part).strip()
                    if 4 <= len(title) <= 80 and re.search(r"[A-Za-z]{4}", title):
                        titles.add(title)
    return titles


def detect_subject(question, docs):
    """The longest course title from the course lists that the question mentions (spelling tolerant)."""
    asked = set(re.findall(r"[a-z0-9+#]+", question.lower()))
    best = None
    for title in catalog_titles(docs):
        parts = [w for w in re.findall(r"[a-z0-9+#]+", title.lower()) if w != "and"]
        if parts and all(w in asked or (len(w) >= 5 and difflib.get_close_matches(w, asked, 1, 0.85))
                         for w in parts):
            if best is None or len(title) > len(best):
                best = title
    return best


# ---------- reading one syllabus block ----------
EXPAND = {"CE": "Civil Engineering", "EEE": "Electrical and Electronics Engineering",
          "ME": "Mechanical Engineering", "ECE": "Electronics and Communication Engineering",
          "CSE": "Computer Science and Engineering", "IT": "Information Technology",
          "AIML": "Artificial Intelligence and Machine Learning", "CSE(DS)": "CSE - Data Science",
          "PT": "Petroleum Technology", "Min.E": "Mining Engineering"}


def parse_syllabus(block):
    info = {"code": "", "ltpc": "", "common": "", "outcomes": [], "units": [],
            "text_books": "", "reference_books": "", "links": []}
    code = re.search(r"Course Code:\s*(\S+)(?:\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+))?", block)
    if code:
        info["code"] = code.group(1)
        if code.group(2):
            info["ltpc"] = " ".join(code.groups()[1:])
    common = re.search(r"\((Common to(?:[^()]|\([^()]*\))*)\)", block[:500])
    if common:
        info["common"] = common.group(1)[len("Common to"):].strip(" :")
    seen = {}
    for number, text in re.findall(
            r"\bCO\s?(\d+)\s*:\s*(.*?)(?=\s+CO\s?\d+\s*:|\s+Mapping of|\s+UNIT\b|\s+Text Books|$)", block, re.S):
        seen.setdefault(int(number), text.strip())
    info["outcomes"] = [f"CO{n}: {t}" for n, t in sorted(seen.items())]
    first = re.search(r"\bUNIT\s*[-–]?\s*(?:[IVX]+|\d)\b", block, re.I)
    ends = [m.start() for m in re.finditer(r"Text Books?\s*:?|Reference Books?\s*:?|Web Links?\s*:?", block, re.I)]
    ends = [e for e in ends if first and e > first.start()]
    if first:
        body = block[first.start(): ends[0] if ends else len(block)]
        for part in re.split(r"(?=\bUNIT\s*[-–]?\s*(?:[IVX]+|\d)\b)", body, flags=re.I):
            m = re.match(r"UNIT\s*[-–]?\s*([IVX]+|\d)\s*[:\-–]?\s*(.*)", part.strip(), re.S | re.I)
            if m:
                main, *practice = re.split(r"(?=\bPractice\s*\()", m.group(2).strip())
                title = main.split(":")[0] if ":" in main[:90] else " ".join(main.split()[:8])
                info["units"].append({"number": m.group(1).upper(), "title": title.strip(),
                                      "content": main.strip(), "practice": " ".join(practice).strip()})
    for label, field in (("Text Books?", "text_books"), ("Reference Books?", "reference_books")):
        m = re.search(rf"{label}\s*:?\s*(.*?)(?=Reference Books?|Web Links?|$)", block, re.I | re.S)
        if m and m.start() > (first.start() if first else 0):
            info[field] = m.group(1).strip()
    info["links"] = re.findall(r"https?://\S+", block)
    info["mapping"] = parse_mapping(block)
    return info


MAP_HEAD = re.compile(r"((?:\b(?:PSO|PO)\s*-?\s*\d+\b\s*){1,20})(?=CO\s?\d+\s)")


def parse_mapping(block):
    """CO-PO and CO-PSO tables, separate or combined: {'PO': {'columns', 'rows'}, 'PSO': {...}}."""
    tables = {}
    for head in MAP_HEAD.finditer(block):
        columns = [f"{k}{n}" for k, n in re.findall(r"(PSO|PO)\s*-?\s*(\d+)", head.group(1))]
        row = re.compile(r"\s*CO\s?(\d+)((?:\s+[0-3\-–—]){1,%d})(?=\s|$)" % len(columns))
        position, rows = head.end(), []
        while True:
            m = row.match(block, position)
            if not m:
                break
            values = m.group(2).split()
            rows.append([f"CO{m.group(1)}"] + values + ["-"] * (len(columns) - len(values)))
            position = m.end()
        for kind in ("PO", "PSO"):
            wanted = [i for i, col in enumerate(columns) if col.startswith(kind) and
                      (kind == "PSO" or not col.startswith("PSO"))]
            if rows and wanted and kind not in tables:
                tables[kind] = {"columns": [columns[i] for i in wanted],
                                "rows": [[r[0]] + [r[i + 1] for i in wanted] for r in rows]}
    return tables


def mapping_markdown(tables, which=("PO", "PSO")):
    out = []
    for kind in which:
        if tables and kind in tables:
            t = tables[kind]
            out += [f"**CO-{kind} mapping**", "", "| CO | " + " | ".join(t["columns"]) + " |",
                    "|" + "---|" * (len(t["columns"]) + 1)]
            out += ["| " + " | ".join(r) + " |" for r in t["rows"]] + [""]
        else:
            out.append(f"No CO-{kind} mapping table was found in this syllabus.\n")
    return "\n".join(out)


def expand_streams(common):
    names = [x.strip() for x in re.split(r",|&|\band\b", common) if x.strip()]
    return ", ".join(f"{n} ({EXPAND[n]})" if n in EXPAND else n for n in names)


def streams_listing(subject, docs):
    """Streams whose uploaded curriculum lists this subject."""
    found = set()
    for d in docs:
        if any(key(k) in NAMES and subject.lower() in re.sub(r"[*#]", "", v).lower()
               for k, v in d.get("row", {}).items()):
            found.add(f"{', '.join(d.get('streams') or [d.get('stream', 'All streams')])} ({d['filename']})")
    return sorted(found)


def fact_answers(question, info, subject, docs):
    """Exact answers for common fact questions about one subject. Empty list if none apply."""
    q, out = question.lower(), []
    mapping_q = bool(re.search(r"\bpos?\b|\bpsos?\b|mapping|program(?:me)? (?:specific )?outcomes?|co[ -/]+po", q))
    if mapping_q:
        wants_pso = re.search(r"\bpsos?\b|specific", q)
        wants_po = re.search(r"\bpos?\b|co[ -/]+po|program(?:me)? outcomes?|mapping", q)
        which = tuple(k for k, w in (("PO", wants_po and not (wants_pso and not re.search(r"\bpos?\b|co[ -/]+po", q))),
                                      ("PSO", wants_pso or re.search(r"mapping", q))) if w)
        out.append(mapping_markdown(info.get("mapping"), which or ("PO", "PSO")))
    if re.search(r"common to|which (?:streams?|branches|departments|programs?|programmes)|shared (?:by|with)|offered (?:to|for|in)", q):
        text = f"**Common to:** {expand_streams(info['common'])}" if info["common"] else \
            "The syllabus header does not say 'Common to'."
        listing = streams_listing(subject, docs)
        if listing:
            text += "\n\n**Listed in the uploaded curriculum of:** " + "; ".join(listing)
        out.append(text)
    if re.search(r"how many\s+co(?:'?s)?\b|how many course outcomes?|number of (?:co(?:'?s)?|course outcomes?)", q):
        out.append(f"**Number of course outcomes: {len(info['outcomes'])}**\n\n" + "\n".join(
            f"- {o}" for o in info["outcomes"]))
    elif not mapping_q and re.search(r"\bco(?:'?s)?\b|course outcomes?", q):
        out.append("**Course outcomes**\n\n" + "\n".join(f"- {o}" for o in info["outcomes"]))
    if re.search(r"how many units|number of units|unit (?:names|titles)", q):
        out.append(f"**Number of units: {len(info['units'])}**\n\n" + "\n".join(
            f"- Unit {u['number']}: {u['title']}" for u in info["units"]))
    if re.search(r"text ?books?", q) and info["text_books"]:
        out.append("**Text books:** " + info["text_books"])
    if re.search(r"reference books?", q) and info["reference_books"]:
        out.append("**Reference books:** " + info["reference_books"])
    if re.search(r"web links?|nptel|links?\b", q) and info["links"]:
        out.append("**Web links**\n\n" + "\n".join(f"- {u}" for u in info["links"]))
    if re.search(r"course code|code of|l t p c|ltpc|credits?", q) and info["code"]:
        out.append(f"**Course code:** {info['code']}" + (f"  \n**L T P C:** {info['ltpc']}" if info["ltpc"] else ""))
    return out


# ---------- prerequisites ----------
PREREQ_WORDS = r"pre[\s-]*requisites?|prereq"
SKIP = {"and", "of", "for", "to", "the", "using", "in", "with", "a", "an", "on", "through"}


def expand_abbreviation(abbr, titles):
    """Course titles whose initials spell an abbreviation such as PPSC or DS."""
    wanted = re.sub(r"[^A-Za-z]", "", abbr).upper()
    found = []
    for title in titles:
        words = re.findall(r"[A-Za-z]+", title)
        full = "".join(w[0] for w in words).upper()
        short = "".join(w[0] for w in words if w.lower() not in SKIP).upper()
        if len(wanted) >= 2 and wanted in (full, short):
            found.append(title)
    return sorted(found)


def prerequisites(subject, docs):
    """[(value, expanded names, file, page)] from the 'Pre-requisite' column of the course tables."""
    titles = catalog_titles(docs)
    result, seen = [], set()
    for d in docs:
        row = d.get("row")
        if not row:
            continue
        names = [re.sub(r"[*#]", "", p).strip().lower() for k, v in row.items()
                 if key(k) in NAMES for p in split_titles(v)]
        if subject.lower() not in names:
            continue
        for k, v in row.items():
            if key(k).startswith("prerequisite") or key(k).startswith("prereq"):
                marker = (v, d["filename"], d["page"])
                if marker not in seen:
                    seen.add(marker)
                    parts = [x.strip() for x in re.split(r"[,/&]|\band\b", v) if x.strip()]
                    result.append((v, {p: expand_abbreviation(p, titles) for p in parts},
                                   d["filename"], d["page"]))
    return result


def block_prerequisite(block):
    m = re.search(r"Pre-?\s*requisites?\s*[:\-]\s*(.{3,200}?)(?=\s+Course Outcomes|\s+CO\s?1|\s+UNIT\b|$)",
                  block, re.I)
    return m.group(1).strip() if m else ""


def semester_rows(number, docs):
    """Subjects of one semester from the table rows whose heading is that semester: [(file, page, rows)]."""
    found = {}
    for d in docs:
        row = d.get("row")
        section = (row or {}).get("Section", "")
        if not row or number not in semesters_in(calendar_text(section)):
            continue
        if not any(key(k) in NAMES or key(k) in ("coursecode", "code") for k in row):
            continue
        shown = {k: v for k, v in row.items() if k != "Section"}
        found.setdefault((d["filename"], d["page"]), []).append(shown)
    return [(name, page, rows) for (name, page), rows in found.items()]


# ---------- Theory, Lab or Integrated ----------
TYPE_Q = (r"\b(?:theory|lab|laboratory|integrated)\b[^?]*\bor\b|\bor\b[^?]*\b(?:theory|lab|laboratory|integrated)\b"
          r"|\btype of (?:the )?(?:course|subject)|\b(?:what|which) type")


def course_type(subject, docs, ltpc_texts=()):
    """Theory, Lab or Integrated from L T P C: practical hours with lecture or tutorial hours = Integrated."""
    candidates = []  # (file, page, L, T, P, C)
    for d in docs:
        row = d.get("row")
        if not row:
            continue
        names = [re.sub(r"[*#]", "", p).strip().lower() for k, v in row.items()
                 if key(k) in NAMES for p in split_titles(v)]
        if subject.lower() not in names:
            continue
        number = {key(k): m.group(0) for k, v in row.items()
                  if key(k) in ("l", "t", "p", "c", "credits") and (m := re.match(r"\d+(?:\.\d+)?", v))}
        if "l" in number or "p" in number:
            candidates.append((d["filename"], d["page"], int(float(number.get("l", 0))),
                               int(float(number.get("t", 0))), int(float(number.get("p", 0))),
                               number.get("c", number.get("credits"))))
    for text in ltpc_texts:
        parts = [int(x) for x in re.findall(r"\d+", text)]
        if len(parts) == 4:
            candidates.append(("syllabus header", "", *parts))
    results, seen = [], set()
    for name, page, l, t, p, credits in candidates:
        if p > 0 and (l > 0 or t > 0):
            kind = "Integrated"
        elif p > 0:
            kind = "Lab"
        elif re.search(r"\b(lab|laboratory)\b", subject, re.I) and l == 0 and t == 0:
            kind = "Lab"
        else:
            kind = "Theory"
        evidence = f"L={l}, T={t}, P={p}" + (f", C={credits}" if credits is not None else "")
        if (kind, evidence) not in seen:
            seen.add((kind, evidence))
            results.append((kind, evidence, name, page))
    return results


# ---------- facts read straight from a subject's table row ----------
TYPE_WORDS = r"\blab\b|laborator|theory|integrated|practical"
FIELD_RULES = [
    (r"credits?|\bc value\b", ("c", "credits", "totalcredits"), "Credits"),
    (r"\bcie\b|internal marks|continuous", ("cie",), "CIE marks"),
    (r"\bsee\b|external marks|end exam", ("see",), "SEE marks"),
    (r"total marks|\bmarks\b", ("cie", "see", "total"), "Marks (CIE, SEE, Total)"),
    (r"\bhours\b|contact", ("totalhours",), "Total hours"),
    (r"\blevel\b", ("level",), "Level"),
]
CATEGORY_WORDS = r"open elective|\bmajor\b|\bminor\b|categor|\bmcc\b|\bmsc\b|\buec\b|\bmdc\b|\bsec\b|\bvac\b"


def number(value):
    m = re.match(r"\s*(\d+(?:\.\d+)?)", value or "")
    return float(m.group(1)) if m else None


def subject_rows(subject, docs):
    wanted = subject.lower()
    rows = []
    for d in docs:
        row = d.get("row")
        if row and any(key(k) in NAMES and wanted in [re.sub(r"[*#]", "", p).strip().lower()
                                                    for p in [v] + v.split("/")] for k, v in row.items()):
            rows.append(d)
    return rows


def course_type_from_rows(subject, docs):
    """Theory, Lab or Integrated from the L, T, P hours, one answer per distinct table row."""
    answers, seen = [], set()
    for d in subject_rows(subject, docs):
        values = {key(k): v for k, v in d["row"].items()}
        if not any(k in values for k in ("l", "t", "p")):
            continue
        hours = [number(values.get(k, "")) or 0 for k in ("l", "t", "p")]
        l, t, p = hours
        if "lab" in subject.lower() and l == 0 and t == 0:
            kind = "a **Lab course** (practical hours only)"
        elif p > 0 and (l > 0 or t > 0):
            kind = "an **Integrated course** (theory together with lab/practical hours)"
        elif p > 0:
            kind = "a **Lab course** (practical hours only)"
        elif l > 0 or t > 0:
            kind = "a **Theory course** (lecture/tutorial hours, no practical hours)"
        else:
            continue
        marker = (kind, tuple(hours))
        if marker not in seen:
            seen.add(marker)
            credit = number(values.get("c", values.get("credits", "")))
            answers.append((f"**{subject}** is {kind}. L = {l:g}, T = {t:g}, P = {p:g}"
                            + (f", Credits = {credit:g}." if credit is not None else "."),
                            d["filename"], d["page"]))
    return answers


def course_facts(question, subject, docs):
    """Answers to questions about type, credits, marks, level and category of one subject."""
    q, out = question.lower(), []
    if re.search(TYPE_WORDS, q):
        out += course_type_from_rows(subject, docs)
    for d in subject_rows(subject, docs):
        values = {key(k): (k, v) for k, v in d["row"].items()}
        lines = []
        for pattern, columns, label in FIELD_RULES:
            if re.search(pattern, q):
                parts = [f"{values[c][0]}: {values[c][1]}" for c in columns if c in values]
                if parts:
                    lines.append(f"**{label}:** " + ", ".join(parts))
        if re.search(CATEGORY_WORDS, q):
            bits = [v for k, v in d["row"].items() if key(k) == "category"]
            bits.append(d["row"].get("Section", ""))
            text = "; ".join(b for b in bits if b)
            notes = category_notes({**d["row"], "x": d["row"].get("Section", "")})
            if "(" in d["row"].get("Section", ""):
                code = re.search(r"\(([A-Z/]{2,9})\)", d["row"]["Section"])
                notes += [f"{code.group(1)}: {CATEGORIES[code.group(1)]}"] if code and code.group(1) in CATEGORIES else []
            lines.append(f"**Category:** {text}" + (f" ({'; '.join(dict.fromkeys(notes))})" if notes else ""))
        if lines:
            out.append(("  \n".join(lines), d["filename"], d["page"]))
    return out
