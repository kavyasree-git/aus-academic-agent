"""Run once, in the folder that has app.py:  python update_app.py"""
import re
from pathlib import Path

path = Path("app.py")
old = code = path.read_text(encoding="utf-8")


def swap(start, end, new):
    global code
    a = code.find(start)
    b = code.find(end, a + 1)
    if a < 0 or b < 0:
        raise SystemExit(f"Could not find '{start.strip()}' in app.py. Nothing was changed.")
    code = code[:a] + new + code[b:]


swap("DOC_TYPES = [", "STOPWORDS =", '''DOC_TYPES = ["Curriculum", "Curriculum Regulations", "Academic Calendar", "Other Academic Document"]
''')

swap("def guess_type(", "def exam_kinds(", r'''def guess_type(name):
    low = name.lower()
    if "calendar" in low or "calender" in low:
        return "Academic Calendar"
    if "regulation" in low:
        return "Curriculum Regulations"
    if any(word in low for word in ("rubric", "corner", "assessment")):
        return "Other Academic Document"
    return "Curriculum"

''')

swap('    for kind, pattern in (("holiday"', '    if not kinds and re.search(r"\\bexam"',
     r'''    last = (r"\blast (?:working|instruction(?:al)?|teaching|class) ?(?:day|date)?\b|"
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
''')

swap("def answer_calendar(", "def render_ask(", r'''def semesters_in(text):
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


''')

compile(code, "app.py", "exec")
Path("app_backup.py").write_text(old, encoding="utf-8")
path.write_text(code, encoding="utf-8")
print("app.py updated. Your old file is saved as app_backup.py")
