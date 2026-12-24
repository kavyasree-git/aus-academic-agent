import hashlib
import hmac
import io
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path
import fitz  # PyMuPDF

import streamlit as st
from docx import Document
from pypdf import PdfReader
from regulation_sections import save_pdf, find_sections, render
from regulation_tables import save_tables, answer_table

from course_tools import (SYLLABUS_WORDS, ask_ollama, category_notes, PREREQ_WORDS, TYPE_Q, TYPE_WORDS, CATEGORY_WORDS, FIELD_RULES, course_facts,
                          block_prerequisite, course_type, semester_rows, detect_subject, expand_streams, prerequisites,
                          extract_rows, fact_answers, find_events, find_subject, find_syllabus, mapping_markdown,
                          parse_syllabus)

st.set_page_config(page_title="Aditya University Academic Agent", page_icon="📚", layout="wide",
                   menu_items={"Get help": None, "Report a bug": None, "About": None})

KB_PATH = Path(__file__).resolve().parent / "knowledge_base.json"
COMMON = "Common Academic Calendar (All Schools)"
SCHOOLS = ["School of Engineering", "School of Computing",
           "School of Pharmacy", "School of Business", "School of Sciences", COMMON]
ALL = "All streams (school-wide)"
BT = "Bachelor of Technology - "
AIML = BT + "Artificial Intelligence and Machine Learning"
CSE = BT + "Computer Science and Engineering"
# Add, remove or rename streams here
STREAMS = {
    "School of Engineering": [BT + n for n in [
        "Civil Engineering", "Electronics and Communication Engineering",
        "Electrical and Electronics Engineering", "Mechanical Engineering",
        "Mining Engineering", "Petroleum Technology", "Agricultural Engineering"]] + [
        "M.Tech-ES&T", "M.Tech-PE&D", "M.Tech-SE", "M.Tech-VLSI_Design"],
    "School of Computing": [
        AIML, AIML + " in association with Google Cloud",
        AIML + " in association with Microsoft",
        CSE, CSE + " - Data Science in association with Google Cloud",
        CSE + " in association with Google Cloud", CSE + " in association with SAP",
        CSE + " - Data Science", BT + "Information Technology",
        "Computer Applications-BCA", "Computer Applications-MCA",
        "M.Tech-CSE", "M.Tech-AIML", "M.Tech-AI&DS"],
    "School of Pharmacy": ["Bachelor of Pharmacy", "Doctor of Pharmacy (Pharm.D)", "Master of Pharmacy"],
    "School of Sciences": [
        "Bachelor of Science - Forensic Science",
        "Bachelor of Science - Cyber Security and Digital Forensics",
        "Master of Science - Forensic Science",
        "Master of Science - Cyber Security and Digital Forensics",
        "Master of Science - Real Estate Valuation"],
    "School of Business": ["Bachelor of Business Administration", "Master of Business Administration"],
}
ALL_REG = "All regulations"
REGULATIONS = ["2024", "2025", "2026"]  # add new years here
ALL_TYPES = "All document types"
USE_AI = False      # local AI (Ollama) for questions the exact rules cannot answer
PASSAGES = 4       # source passages shown for general questions
PLACEHOLDER_PASSWORD = "CHANGE-THIS-PASSWORD"
DOC_TYPES = ["Curriculum", "Academic Regulations", "Academic Calendar", "Other Academic Document"]
STOPWORDS = set("a an and are as at be by can do does for from how i in is it me my of on or "
                "please tell that the their there this to was what when where which who will with".split())


@st.cache_resource(show_spinner="Loading documents...")
def read_kb(stamp):
    data = json.loads(KB_PATH.read_text(encoding="utf-8")) if KB_PATH.exists() else []
    for x in data:
        if x.get("category") == "Curriculum Regulations":
            x["category"] = "Academic Regulations"
    return data


def load_kb():
    """Read the saved documents once and reuse them until the file changes."""
    try:
        return read_kb(KB_PATH.stat().st_mtime_ns if KB_PATH.exists() else 0)
    except Exception:
        st.error("knowledge_base.json is damaged. Rename it, then upload your documents again.")
        st.stop()


def save_kb(data):
    temp = KB_PATH.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temp.replace(KB_PATH)
    read_kb.clear()


def tokens(text):
    text = re.sub(r"\bsemester[ -]+i\b|\bi[ -]+semester\b", "semester 1", text.lower())
    for number, roman in enumerate(["ii", "iii", "iv", "v", "vi", "vii", "viii"], start=2):
        text = re.sub(rf"\b{roman}\b", str(number), text)
    found = re.findall(r"[a-z0-9][a-z0-9./%-]*", text)
    cleaned = (t.rstrip("./-") for t in found)
    return [t for t in cleaned if t not in STOPWORDS]


def split_chunks(text, school, category, filename, digest, page):
    text = re.sub(r"\s+", " ", text).strip()
    chunks, start, size, overlap = [], 0, 1100, 180
    while start < len(text):
        part = text[start:start + size].strip()
        if len(part) >= 30:
            chunks.append({"school": school, "category": category, "filename": filename,
                           "file_hash": digest, "page": str(page), "text": part})
        if start + size >= len(text):
            break
        start += size - overlap
    return chunks


def extract_file(upload):
    raw = upload.getvalue()
    ext = Path(upload.name).suffix.lower()
    if ext == ".pdf":
        reader = PdfReader(io.BytesIO(raw))
        return [(str(i + 1), p.extract_text() or "") for i, p in enumerate(reader.pages)]
    if ext == ".docx":
        doc = Document(io.BytesIO(raw))
        lines = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        return [("N/A", "\n".join(lines))]
    if ext in [".txt", ".md"]:
        return [("N/A", raw.decode("utf-8", errors="ignore"))]
    raise ValueError("Supported files: PDF, DOCX, TXT and MD.")


def streams_of(x):
    """The streams a stored passage belongs to (older uploads have a single 'stream')."""
    return list(x.get("streams") or [x.get("stream", ALL)])


def index_upload(upload, school, streams, regulation, category):
    digest = hashlib.sha256(upload.getvalue()).hexdigest()
    result = []
    for page, text in extract_file(upload):
        result.extend(split_chunks(text, school, category, upload.name, digest, page))
    if upload.name.lower().endswith(".pdf"):
        for page, row in extract_rows(upload.getvalue()):
            result.append({"school": school, "category": category, "filename": upload.name,
                           "file_hash": digest, "page": page, "row": row,
                           "text": " | ".join(f"{k}: {v}" for k, v in row.items())})
    if upload.name.lower().endswith(".pdf"):
        save_pdf(upload.getvalue(), digest)
        if category == "Academic Regulations":
            save_tables(upload.getvalue(), digest)
    for chunk in result:
        chunk["stream"] = streams[0]
        chunk["streams"] = list(streams)
        chunk["regulation"] = regulation
    return result, digest


def same_file(x, school, streams, regulation, digest):
    return (x["file_hash"] == digest and x["school"] == school
            and sorted(streams_of(x)) == sorted(streams)
            and x.get("regulation", ALL_REG) == regulation)


def scope(school, stream, regulation, kb):
    """stream is a list of the streams the person selected."""
    docs = kb if school == "All Schools" else [x for x in kb if x["school"] == COMMON or (
        x["school"] == school and (ALL in stream or ALL in streams_of(x)
                                   or set(stream) & set(streams_of(x))))]
    if regulation != ALL_REG:
        docs = [x for x in docs if x.get("regulation", ALL_REG) in [regulation, ALL_REG]]
    return docs


ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII"]
CODE = r"\b\d{2,4}[A-Z]{2,4}\d{2,3}\b"
ROW = re.compile(r"\s*(.+?)\s+([A-Z]{2,4}(?:/[A-Z]{2,4})?)\s+"
                 r"(?:FC|IC|AC)(?:/(?:FC|IC|AC))?(?:\s+\d+(?:\.\d+)?\b)+")


def asked_semester(question):
    q = question.lower()
    for number, roman in reversed(list(enumerate(ROMAN, start=1))):
        q = re.sub(rf"\b{roman.lower()}\b(?=[ -]*sem)|(?<=semester )\b{roman.lower()}\b", str(number), q)
    match = re.search(r"\b([1-8])(?:st|nd|rd|th)?[ -]*sem|\bsem(?:ester)?[ -]*([1-8])\b", q)
    return int(match.group(1) or match.group(2)) if match else None


def course_rows(section):
    section = re.sub(r"^.{0,300}?\bL T P(?: Total| C)?\b", "", section)
    rows = []
    for match in ROW.finditer(section):
        for part in re.split(rf"(?={CODE})", match.group(1)):
            if part.strip():
                code = re.match(CODE, part.strip())
                code = code.group(0) if code else ""
                rows.append({"Course code": code, "Subject": part.strip()[len(code):].strip(),
                             "Category": match.group(2)})
    return rows


def semester_tables(number, docs):
    files = {}
    for x in docs:
        if "row" in x:
            continue
        pages = files.setdefault((x["filename"], x["file_hash"]), {})
        old, new = pages.get(x["page"], ""), x["text"]
        overlap = next((n for n in range(min(len(old), len(new), 200), 20, -1)
                        if old.endswith(new[:n])), 0)
        pages[x["page"]] = old + ("" if overlap else " ") + new[overlap:]
    roman = ROMAN[number - 1]
    found = []
    for (name, _), pages in files.items():
        text, starts = "", []
        for page, body in pages.items():
            starts.append((len(text), page))
            text += re.sub(r"B\.\s?Tech[^|]{0,60}?Page \d+ of \d+", "", body) + " "
        best = None
        for head in re.finditer(rf"\b{roman}[ -]*SEMESTER\b|\bSEMESTER[ -:]*{roman}\b", text, re.I):
            rest = text[head.end():head.end() + 3000]
            stop = re.search(r"\b(?:VIII|VII|VI|IV|V|III|II|I)[ -]*SEMESTER\b", rest)
            section = rest[:stop.start()] if stop else rest
            rows = course_rows(section)
            if rows and (best is None or len(rows) > len(best[0])):
                page = [pg for pos, pg in starts if pos <= head.start()][-1]
                best = (rows, section, page)
        if best:
            found.append((name, *best))
    return found


def retrieve(question, school, stream, regulation, kb, limit):
    docs = scope(school, stream, regulation, kb)
    if not docs:
        return []
    all_tokens = [tokens(x["text"]) for x in docs]
    df = Counter()
    for ts in all_tokens:
        df.update(set(ts))
    idf = {t: math.log(1 + len(docs) / (1 + c)) for t, c in df.items()}

    def vector(ts):
        return {t: (1 + math.log(c)) * idf[t] for t, c in Counter(ts).items() if t in idf}

    def length(v):
        return math.sqrt(sum(w * w for w in v.values()))

    qv = vector(tokens(question))
    if not qv:
        return []
    scored = []
    for doc, ts in zip(docs, all_tokens):
        dv = vector(ts)
        dot = sum(w * dv.get(t, 0) for t, w in qv.items())
        if dot > 0:
            scored.append((dot / (length(qv) * length(dv)), doc))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[:limit]


def norm(text):
    """Comparable form of a text: no page footers, case, punctuation or spacing."""
    text = re.sub(r"B\.\s?Tech[^|]{0,60}?Page \d+ of \d+", " ", text)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def once(items):
    """[(key, payload, source)] -> [(payload, [sources])], one entry per distinct key."""
    groups = {}
    for key, payload, source in items:
        entry = groups.setdefault(key, [payload, []])
        if source not in entry[1]:
            entry[1].append(source)
    return [(payload, sources) for payload, sources in groups.values()]


def note(sources):
    if len(sources) == 1:
        return sources[0]
    return f"The same in {len(sources)} documents: " + "; ".join(sources)


def src(name, page):
    return f"{name}, page {page}" if page else name


def key_sentences(question, results, count=5):
    wanted = set(tokens(question))
    found, seen = [], set()
    for score, doc in results:
        for sentence in re.split(r"(?<=[.!?])\s+|\s*[•●]\s*", doc["text"]):
            overlap = len(wanted & set(tokens(sentence)))
            if overlap and norm(sentence) not in seen:
                seen.add(norm(sentence))
                found.append((overlap, score, sentence[:500], doc))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return found[:count]


def plain(text):
    """Stop document text from being read as Markdown formatting."""
    return re.sub(r"([\\`*_{}\[\]<>()#+\-.!|$~:])", r"\\\1", text)


CALENDAR_WORDS = r"internal|exam|holiday|vacation|calendar|commencement|last working|schedule"


def show_syllabus(source_note, info, title):
    st.subheader(title)
    st.caption(source_note)
    cols = st.columns(3)
    cols[0].metric("Course code", info["code"] or "-")
    cols[1].metric("L  T  P  C", info["ltpc"] or "-")
    cols[2].markdown("**Common to**  \n" + (plain(expand_streams(info["common"])) if info["common"] else "-"))
    if info["outcomes"]:
        st.markdown(f"#### Course outcomes ({len(info['outcomes'])})")
        for outcome in info["outcomes"]:
            st.markdown("- " + plain(outcome))
    for kind in ("PO", "PSO"):
        st.markdown(f"#### CO-{kind} mapping")
        table = (info.get("mapping") or {}).get(kind)
        if table:
            st.table([dict(zip(["CO"] + table["columns"], r)) for r in table["rows"]])
        else:
            st.caption(f"No CO-{kind} mapping table was found for this subject.")
    if info["units"]:
        st.markdown("#### Units")
        for unit in info["units"]:
            with st.expander(plain(f"Unit {unit['number']}: {unit['title']}"), expanded=True):
                st.markdown(plain(unit["content"]))
                if unit["practice"]:
                    st.markdown("**Practice:** " + plain(unit["practice"]))
    for label, field in (("Text books", "text_books"), ("Reference books", "reference_books")):
        if info[field]:
            st.markdown(f"#### {label}")
            st.markdown(plain(info[field]))
    if info["links"]:
        st.markdown("#### Web links")
        for link in info["links"]:
            st.markdown(f"- {link}")


def answer_subject(question, docs, use_ai):
    """Questions about one subject: exact facts first, then the full syllabus, then the local AI.
    An answer that is the same in several documents is shown once, with all its sources."""
    subject = detect_subject(question, docs)
    wants_syllabus = bool(re.search(SYLLABUS_WORDS, question, re.I))
    if subject:
        _, blocks = find_syllabus(subject, docs, strict=True)
    elif wants_syllabus:
        subject, blocks = find_syllabus(question, docs)
    else:
        return False
    if subject and re.search(TYPE_Q, question, re.I):
        header = [parse_syllabus(b)["ltpc"] for _, _, b in blocks]
        kinds = course_type(subject, docs, [h for h in header if h])
        for (kind, evidence), sources in once([((k, e), (k, e), src(n, p)) for k, e, n, p in kinds]):
            article = "an" if kind[0].lower() in "aeiou" else "a"
            st.markdown(f"**{plain(subject)} is {article} {kind} course.**  \n{evidence}")
            st.caption(note(sources))
        if kinds:
            st.caption("Rule used: no practical hours (P = 0) is Theory; only practical hours is Lab; "
                       "lecture or tutorial hours together with practical hours is Integrated.")
        else:
            st.warning(f"The L T P C values for '{subject}' were not found, so its type can't be decided.")
        return True
    if subject and re.search(PREREQ_WORDS, question, re.I):
        items = [((value, json.dumps(names, sort_keys=True)), (value, names), src(name, page))
                 for value, names, name, page in prerequisites(subject, docs)]
        for (value, names), sources in once(items):
            if value.strip(" -–—") == "":
                st.markdown(f"**Pre-requisite for {subject}:** none listed")
            else:
                st.markdown(f"**Pre-requisite for {subject}:** {plain(value)}")
                for abbreviation, titles in names.items():
                    if titles:
                        st.markdown(f"- {plain(abbreviation)} may stand for: {plain(', '.join(titles))}")
            st.caption("Course table: " + note(sources))
        written = [(norm(t), t, src(n, p)) for n, p, b in blocks if (t := block_prerequisite(b))]
        for text, sources in once(written):
            st.markdown(f"**Pre-requisite written in the syllabus:** {plain(text)}")
            st.caption(note(sources))
        if not items and not written:
            st.warning(f"No pre-requisite is listed for '{subject}' in the uploaded documents.")
        return True
    asks_fact = any(re.search(p, question, re.I) for p in
                    [TYPE_WORDS, CATEGORY_WORDS] + [rule[0] for rule in FIELD_RULES])
    if subject and asks_fact and not wants_syllabus:
        facts = course_facts(question, subject, docs)
        for text, sources in once([(t, t, src(n, p)) for t, n, p in facts]):
            st.markdown(text)
            st.caption("Course table: " + note(sources))
        if facts:
            return True
    if not blocks:
        if wants_syllabus:
            st.warning(f"No unit-wise syllabus for '{subject}' was found in the documents for this "
                       "selection. Check the sidebar selections, or ask the administrator to upload it.")
            return True
        return False
    parsed = [(name, page, parse_syllabus(block), block) for name, page, block in blocks]
    items = [(t, t, src(name, page)) for name, page, info, _ in parsed
             for t in fact_answers(question, info, subject, docs)]
    for text, sources in once(items):
        st.markdown(text)
        st.caption(f"{subject.title()} - {note(sources)}")
    if items:
        return True
    if use_ai and not wants_syllabus:
        unique_context = list({norm(b)[:500]: f"[{src(n, p)}] {b[:5000]}" for n, p, _, b in parsed}.values())
        try:
            with st.spinner("The local model is writing an answer..."):
                st.markdown(ask_ollama(question, unique_context))
            st.caption("AI-written from the subject's syllabus. Check it against the source page.")
            return True
        except Exception as error:
            st.warning(f"Ollama did not answer ({error}). Showing the syllabus instead.")
    if not wants_syllabus:
        st.info("I could not pick out an exact answer to that question. Ask it about the subject's "
                "syllabus, course outcomes, units or pre-requisite. "
                "The subject's course details and syllabus are below for reference.")
        details = [(json.dumps(d["row"], sort_keys=True), d["row"], src(d["filename"], d["page"]))
                   for d in find_subject(subject, docs)]
        for row, sources in once(details)[:2]:
            st.table([{"Field": k, "Value": v} for k, v in row.items()])
            st.caption(note(sources))
    for info, sources in once([(json.dumps(i, sort_keys=True), i, src(n, p)) for n, p, i, _ in parsed]):
        if wants_syllabus:
            show_syllabus(note(sources), info, f"Syllabus: {subject.title()}")
        else:
            with st.expander(f"Syllabus of {subject.title()} ({note(sources)})"):
                show_syllabus(note(sources), info, subject.title())
    return True


st.title("📚 Aditya University Academic Management Agent")
st.caption("Answers are copied from your uploaded documents. No API key or online AI is used.")

def secret(name):
    try:
        value = st.secrets.get(name, "")
    except Exception:
        value = ""
    return str(value or os.environ.get(name.upper(), ""))


def admin_ready():
    password = secret("admin_password") or secret("admin_password_sha256")
    return bool(secret("admin_user") and password and password != PLACEHOLDER_PASSWORD)


def check_login(user, password):
    same_user = hmac.compare_digest(user.encode(), secret("admin_user").encode())
    if secret("admin_password_sha256"):
        offered, wanted = hashlib.sha256(password.encode()).hexdigest(), secret("admin_password_sha256").lower()
    else:
        offered, wanted = password, secret("admin_password")
    return same_user and hmac.compare_digest(offered.encode(), wanted.encode())


def login_page():
    st.title("Administrator login")
    if not admin_ready():
        st.error("Admin login is not set up. Put admin_user and admin_password in "
                 ".streamlit/secrets.toml (see the template), then restart the app.")
        return
    with st.form("login"):
        user = st.text_input("Username")
        password = st.text_input("Password", type="password")
        go = st.form_submit_button("Log in")
    if go:
        if st.session_state.get("fails", 0) >= 5:
            st.error("Too many failed attempts. Close this page and try again later.")
        elif check_login(user, password):
            st.session_state["admin"] = True
            st.session_state["fails"] = 0
            st.rerun()
        else:
            st.session_state["fails"] = st.session_state.get("fails", 0) + 1
            time.sleep(1.5)
            st.error("Wrong username or password.")


def guess_type(name):
    low = name.lower()
    if "calendar" in low or "calender" in low:
        return "Academic Calendar"
    if "regulation" in low:
        return "Academic Regulations"
    if any(word in low for word in ("rubric", "corner", "assessment")):
        return "Other Academic Document"
    return "Curriculum"

def exam_kinds(text):
    """Which calendar events a question or a calendar row is about."""
    t = " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "
    exam = r"(?:ie|mid|internal(?: exam(?:ination)?s?| assessment)?)"
    kinds = set()
    for kind, number, word in (("ie1", "(?:1|i)", "(?:first|1st)"), ("ie2", "(?:2|ii)", "(?:second|2nd)")):
        if re.search(rf"\b{exam} ?{number}\b|\b{word} (?:mid|internal)", t):
            kinds.add(kind)
    if not kinds and re.search(r"\b(?:ie|mids?|internals?)\b", t):
        kinds = {"ie1", "ie2"}
    if re.search(r"\b(?:sem|semester) (?:end |final )?exam|\b(?:sem|semester) end\b|\bend (?:sem|semester)\b|"
                 r"\b(?:final|end) exam|\b(?:is|are) see\b| see (?:exam|date)", t) or re.search(r"\bSEE\b", text):
        kinds.add("see")
    if re.search(r"\bpractical|\blab exam", t):
        kinds = {"practical"}
    last = (r"\blast (?:working|instruction(?:al)?|teaching|class) ?(?:day|date)?\b|"
            r"\blast (?:day|date) (?:of|for) (?:the )?(?:class|instruction|working|teaching)|"
            r"\b(?:end|closure|close|closing|completion|conclusion) of (?:the )?(?:class|instruction|teaching)|"
            r"\b(?:class ?work|classes|instructions?) (?:ends?|closes?|completes?|concludes?)\b|"
            r"\bclass ?work\b.{0,20}\blast\b")
    if re.search(r"holiday|vacation", t):
        kinds.add("holiday")
    if re.search(last, t):
        kinds.add("last")
    elif re.search(r"commencement|class ?work|reopen", t):
        kinds.add("start")
    if not kinds and re.search(r"\bexam", t):
        kinds = {"ie1", "ie2", "see"}
    return kinds


def semesters_in(text):
    """Semester numbers (1-8) that a calendar heading or a question refers to."""
    t = text.lower()
    value = {r.lower(): n for n, r in enumerate(ROMAN, start=1)}
    value.update({str(n): n for n in range(1, 9)})
    num = r"(?:viii|vii|vi|iv|v|iii|ii|i|[1-8])(?:st|nd|rd|th)?"
    found = []
    for m in re.finditer(rf"\b((?:{num}\b\s*(?:,|&|and)?\s*)+)[\s\-]*sem", t):
        found += re.findall(rf"\b{num}\b", m.group(1))
    found += re.findall(rf"\bsem(?:ester)?s?[\s\-:]*({num})\b", t)
    numbers = {value[re.sub(r"(?<=\d)(st|nd|rd|th)", "", f)] for f in found}
    year = re.search(rf"\b({num})[\s\-]*(?:year|b\.?\s?tech)\b", t)
    if year and numbers and numbers <= {1, 2}:          # "II Year II Semester" is semester 4
        y = value[re.sub(r"(?<=\d)(st|nd|rd|th)", "", year.group(1))]
        numbers = {(y - 1) * 2 + s for s in numbers}
    return numbers


def answer_calendar(question):
    """Dates from the calendars of the selected school, stream and regulation."""
    wanted = exam_kinds(question)
    if not wanted or re.search(r"mark|attendance|pass|credit|pattern|eligib|syllabus", question, re.I):
        return False
    asked_for = semesters_in(re.sub(r"(?i)\b(ie|mid|internal)[\s\-–]*(ii|i|1|2)\b", " ", question))
    calendars = [d for d in kb if d["category"] == "Academic Calendar" and "row" in d]

    def matching(docs):
        exact, general = [], []
        for d in docs:
            row = d["row"]
            if any(str(k).strip().lower() == str(v).strip().lower() for k, v in row.items()):
                continue
            section = str(row.get("Section", ""))
            fields = {k: str(v) for k, v in row.items()
                      if k != "Section" and not re.match(r"(?i)(s\.? ?)?no\b", k)}
            if not wanted & exam_kinds(" ".join(fields.values())):
                continue
            dates = [v for k, v in fields.items() if k.lower() in ("from", "to")]
            title = next((v for k, v in fields.items() if k.lower() not in ("from", "to")), "")
            line = f"{title}, {section}: {' to '.join(dates)}" if dates else " | ".join(fields.values())
            item = (norm(line), line, src(d["filename"], d["page"]))
            semesters = semesters_in(section + " " + " ".join(fields.values()))
            if not asked_for or asked_for & semesters:
                exact.append(item)
            elif not semesters:
                general.append(item)
        return exact or general

    items = matching(scope(school_filter, stream_filter, regulation_filter, calendars))
    if not items:
        items = matching(calendars)
        if items:
            st.info("Nothing was found for your sidebar selection. These are from other calendars.")
    for line, sources in once(items):
        st.success(plain(line))
        st.caption(note(sources))
    if not items:
        st.warning("No academic calendar entry matches that event and semester.")
    return True


def answer_regulation(question, docs):
    """Show the matching regulation section exactly as printed, without serial numbers."""
    if re.match(r"(?i)\s*when\b|.*\bdates?\b", question) or exam_kinds(question) & {"last", "start"}:
        return False                      # leave date questions to the calendar
    found = find_sections(question, docs)
    for name, title, path, index in found:
        st.subheader(plain(re.sub(r"^[\d.]+\s*", "", title)))
        for page, picture in render(path, index):
            st.image(picture)
            st.caption(src(name, page))
    return bool(found)

def answer_from_table(question, docs):
    result = answer_table(question, docs)
    if not result:
        return False
    header = [h or f"Column {i}" for i, h in enumerate(result["header"], start=1)]
    header = [h if h not in header[:i] else f"{h} ({i + 1})" for i, h in enumerate(header)]
    if result["hits"]:
        for row in result["hits"]:
            st.success("  \n".join(f"**{plain(k)}:** {plain(v or '-')}" for k, v in zip(header, row)))
    else:
        st.info("This table matches your question.")
    st.caption(plain(src(result["filename"], result["page"])))
    with st.expander("Full table", expanded=not result["hits"]):
        st.table([dict(zip(header, row)) for row in result["rows"]])
    return True

def answer_last_classday(question):
    """The calendar has no such row: classwork ends with Internal/Sessional Examinations II."""
    q = question.lower()
    if not (re.search(r"\blast\b", q) and re.search(r"class ?work|classes|instruction|working day", q)) \
            or re.search(r"regist|drop|fee", q):
        return False
    semester = asked_semester(question)
    found = {}
    for d in kb:
        if d["category"] != "Academic Calendar" or "row" not in d:
            continue
        row = d["row"]
        text = " ".join(str(v) for k, v in row.items() if k != "Section")
        if not re.search(r"(?i)(internal|sessional)\s+examinations?\W*(ii|2)\b", text):
            continue
        section = str(row.get("Section", ""))
        if semester and asked_semester(section) != semester:
            continue
        dates = re.findall(r"\d{2}\.\d{2}\.\d{4}", text)
        if dates:
            found[(section, dates[-1])] = src(d["filename"], d["page"])
    for (section, date), source in found.items():
        st.success(plain(f"Last working day for classwork, {section}: {date}"))
        st.caption(plain(f"Taken as the last day of Internal/Sessional Examinations II. {source}"))
    if not found:
        st.warning("The academic calendar does not give a last classwork day for this semester.")
    return True

def render_ask():
    if not ready:
        st.info("Select the school, stream, regulation and document type in the sidebar, "
                "then ask your question.")
        return
    if not search_kb:
        st.warning("No documents are available for this document type yet. "
                   "Please contact the administrator.")
        return
    with st.form("ask"):
        question = st.text_input("Your question", placeholder="What is the classwork commencement date?")
        asked = st.form_submit_button("Search")
    docs_in_scope = scope(school_filter, stream_filter, regulation_filter, search_kb)
    #docs_in_scope = scope(school_filter, stream_filter, regulation_filter, search_kb)
    if asked and answer_last_classday(question):      # new
        return                                        # new
    if asked and answer_from_table(question, docs_in_scope):
        return
    # Regulation sections come first: show the printed section and stop
    if asked and answer_regulation(question, docs_in_scope):
        return
    if asked and answer_calendar(question):
        return
    if asked and question.strip() and not re.search(CALENDAR_WORDS, question, re.I):
        if answer_subject(question, docs_in_scope, USE_AI):
            asked = False
    events = find_events(question, docs_in_scope) if asked else []
    matches = find_subject(question, docs_in_scope) if asked else []
    if asked and question.strip() and USE_AI and not events:
        found = events + matches + [d for _, d in retrieve(question, school_filter, stream_filter,
                                                           regulation_filter, search_kb, 8)]
        passages = list({norm(d["text"]): f"[{src(d['filename'], d['page'])}] {d['text'][:1500]}"
                         for d in found}.values())
        if passages:
            try:
                with st.spinner("The local model is writing an answer..."):
                    st.markdown(ask_ollama(question, passages))
                st.caption("AI-written. Check it against the sources.")
            except Exception as error:
                st.warning(f"Ollama did not answer ({error}). Check that it is installed and running.")
    lines = []
    for doc in events:
        row = {k: v for k, v in doc["row"].items() if k != "Section" and not re.match(r"(?i)(s\.? ?)?no\b", k)}
        dates = [v for k, v in row.items() if k.lower() in ("from", "to")]
        title = next((v for k, v in row.items() if k.lower() not in ("from", "to")), "")
        line = (f"{title}, {doc['row'].get('Section', '')}: {' to '.join(dates)}" if dates
                else " | ".join(f"{k}: {v}" for k, v in row.items()))
        lines.append((norm(line), line, src(doc["filename"], doc["page"])))
    for line, sources in once(lines):
        st.success(plain(line))
        st.caption(note(sources))
    details = [(json.dumps(d["row"], sort_keys=True), d["row"], src(d["filename"], d["page"])) for d in matches]
    for row, sources in once(details):
        st.subheader("Course details")
        st.caption(note(sources))
        st.table([{"Field": k, "Value": v} for k, v in row.items()])
        for extra in category_notes(row):
            st.write(extra)
    about_courses = re.search(r"subject|course|syllabus", question, re.I)
    semester = asked_semester(question) if asked and about_courses and not events else None
    if asked and not events and re.search(r"exam|holiday|vacation|calendar", question, re.I):
        st.warning("No matching academic calendar entry was found. Check the school, stream, "
                   "regulation and document type selected in the sidebar.")
    by_rows = semester_rows(semester, docs_in_scope) if semester else []
    tables = by_rows or (semester_tables(semester, docs_in_scope) if semester else [])
    if by_rows:
        grouped = once([(json.dumps(rows, sort_keys=True), rows, src(n, p)) for n, p, rows in by_rows])
    else:
        grouped = once([(json.dumps(rows, sort_keys=True), (rows, section), src(n, p))
                        for n, rows, section, p in tables])
    for payload, sources in grouped:
        rows, section = payload if not by_rows else (payload, "")
        st.subheader(f"Semester {ROMAN[semester - 1]} subjects")
        st.caption(note(sources))
        st.table(rows)
        if section:
            with st.expander("Check against the original text"):
                st.markdown(plain(section))
    if semester and not tables:
        st.warning(f"No {ROMAN[semester - 1]} SEMESTER course table could be read. "
                   "The closest passages are shown instead.")
    if asked and question.strip() and not tables and not matches and not events:
        results = retrieve(question, school_filter, stream_filter, regulation_filter, search_kb, PASSAGES * 3)
        groups = once([(norm(d["text"]), (score, d), src(d["filename"], d["page"])) for score, d in results])
        groups = groups[:PASSAGES]
        if not groups:
            st.warning("Nothing matching was found. Try other words, or check the selected school.")
        else:
            also = {id(d): sources for (_, d), sources in groups}
            st.subheader("Answer")
            for _, _, sentence, doc in key_sentences(question, [pair for pair, _ in groups]):
                sources = also.get(id(doc), [src(doc["filename"], doc["page"])])
                st.markdown(f"- {plain(sentence)}  \n  **{plain(note(sources))}**")
            st.subheader("Source passages")
            for (score, doc), sources in groups:
                with st.expander(plain(f"{note(sources)} | {doc['school']} | match {score:.2f}")):
                    st.markdown(plain(doc["text"]))
                    
def render_admin():
    kb = load_kb()
    round_no = st.session_state.get("round", 0)
    for kind, message in st.session_state.pop("log", []):
        getattr(st, kind)(message)
    st.subheader("Upload documents")
    st.caption("Choose the school, stream and regulation once, then add all of its files together.")
    school = st.selectbox("School", SCHOOLS, key="a_school")
    streams = st.multiselect("Stream(s): choose several when the files are common to them",
                             [ALL] + STREAMS.get(school, []), key="a_stream",
                             placeholder="Select one or more streams")
    if ALL in streams:
        streams = [ALL]
    regulation = st.selectbox("Regulation", REGULATIONS + [ALL_REG], key="a_reg")
    uploads = st.file_uploader("Files (PDF, DOCX, TXT, MD)", type=["pdf", "docx", "txt", "md"],
                               accept_multiple_files=True, key=f"files{round_no}")
    types = {up.name: st.selectbox(f"Document type: {up.name}", DOC_TYPES,
                                   index=DOC_TYPES.index(guess_type(up.name)),
                                   key=f"type{round_no}-{up.name}") for up in uploads}
    replace = st.checkbox("Replace files with the same name for this school, stream and regulation",
                          value=True)
    if st.button("Upload and index", type="primary", disabled=not uploads or not streams):
        log = []
        with st.spinner("Reading and indexing the files..."):
            for up in uploads:
                try:
                    chunks, digest = index_upload(up, school, streams, regulation, types[up.name])
                    if not chunks:
                        log.append(("warning", f"{up.name}: no readable text. Scanned PDFs need OCR first."))
                        continue
                    kb = [x for x in kb if not same_file(x, school, streams, regulation, digest)]
                    if replace:
                        kb = [x for x in kb if not (x["filename"] == up.name and x["school"] == school
                              and sorted(streams_of(x)) == sorted(streams) and x.get("regulation", ALL_REG) == regulation)]
                    kb.extend(chunks)
                    save_kb(kb)
                    log.append(("success", f"{up.name}: indexed {len(chunks)} passages as {types[up.name]}."))
                except Exception as error:
                    log.append(("error", f"{up.name}: could not be read ({error})."))
        st.session_state["log"] = log
        st.session_state["round"] = round_no + 1
        st.rerun()

    st.subheader("Uploaded documents")
    files = sorted({(x["school"], tuple(streams_of(x)), x.get("regulation", ALL_REG),
                     x["category"], x["filename"], x["file_hash"]) for x in kb})
    if not files:
        st.write("Nothing uploaded yet.")
    for sc, sm, reg, cat, name, digest in files:
        ident = hashlib.md5(f"{sc}{sm}{reg}{cat}{name}{digest}".encode()).hexdigest()[:12]
        sm = list(sm)
        left, right = st.columns([5, 2])
        left.write(f"**{name}**  \n{sc} | {'; '.join(sm)} | Regulation: {reg} | {cat}")
        if st.session_state.get("pending") == ident:
            if right.button("Yes, delete", key=f"yes{ident}", type="primary"):
                save_kb([x for x in kb if not same_file(x, sc, sm, reg, digest)])
                st.session_state["pending"] = None
                st.session_state["log"] = [("success", f"{name} was deleted.")]
                st.rerun()
            if right.button("Cancel", key=f"no{ident}"):
                st.session_state["pending"] = None
                st.rerun()
        elif right.button("Delete", key=f"del{ident}"):
            st.session_state["pending"] = ident
            st.rerun()


# ---------------------------------------------------------------- page
is_admin = st.session_state.get("admin", False)
if "admin" in st.query_params and not is_admin:
    login_page()
    st.stop()

kb = load_kb()
def short(name):
    return (name.replace("Bachelor of Technology - ", "B.Tech - ")
            .replace("Artificial Intelligence and Machine Learning", "AI & ML")
            .replace("Computer Science and Engineering", "CSE")
            .replace(" in association with ", " - "))
with st.sidebar:
    st.header("Select your programme")
    school_filter = st.selectbox("School", ["All Schools"] + SCHOOLS[:-1], index=None,
                                 placeholder="Select school")
    stream_filter = st.multiselect("Stream (one or more)", [ALL] + STREAMS.get(school_filter, []),
                                   format_func=short,
                                   placeholder="Select one or more streams",
                                   disabled=school_filter is None)
    regulation_filter = st.selectbox("Regulation", REGULATIONS + [ALL_REG], index=None,
                                     placeholder="Select regulation")
    type_filter = st.selectbox("Document type", [ALL_TYPES] + DOC_TYPES, index=None,
                               placeholder="Select document type")
    if is_admin:
        st.divider()
        if st.button("Log out"):
            st.session_state["admin"] = False
            st.rerun()

ready = None not in (school_filter, regulation_filter, type_filter) and bool(stream_filter)
search_kb = kb if type_filter in (None, ALL_TYPES) else [x for x in kb if x["category"] == type_filter]

if is_admin:
    ask_tab, admin_tab = st.tabs(["Ask a question", "Manage documents (admin)"])
    with ask_tab:
        render_ask()
    with admin_tab:
        render_admin()
else:
    render_ask()
