"""Run in the app folder:  python check_tables.py"""
import json
from pathlib import Path

import regulation_tables as rt

here = Path(__file__).resolve().parent
kb = json.loads((here / "knowledge_base.json").read_text(encoding="utf-8"))
docs = [dict(x, category="Academic Regulations") for x in kb
        if x["category"] in ("Academic Regulations", "Curriculum Regulations")]
files = {x["file_hash"]: x["filename"] for x in docs}
print("Regulation files:", len(files))
if not files:
    print("Document types found:", sorted({x["category"] for x in kb}))

for digest, name in files.items():
    had = (rt.FOLDER / f"{digest}.json").exists()
    tables = rt.load_tables(digest)
    pdf = rt.saved_pdfs().get(digest)
    print(f"\n{name}\n  PDF copy: {pdf or 'NOT FOUND'}\n  saved before: {had}   tables now: {len(tables)}")

for question in ["I have 100 points in student activity based learning what is my grading",
                 "what is the grading for technical paper publication"]:
    r = rt.answer_table(question, docs)
    print("\nQ:", question)
    print("A:", f"{r['filename']} page {r['page']}: {r['hits'] or r['rows'][:3]}" if r else "no table matched")
