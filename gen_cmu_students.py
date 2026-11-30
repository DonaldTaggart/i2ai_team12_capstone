"""Synthetic CMU transcripts for B.S. Artificial Intelligence and B.S. Computer Science.

Four situations for each major: a freshman, a sophomore on track, a student who
must retake 15-122, and a student behind pace. Names and records are fictional.
No real student data is used.

Banner rows use numeric subject and number (`15`, `122`) so data_access rebuilds
the catalog code `15-122`. The credit-hours column stores CMU units.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import data_access as da
import rules
from datasets import load_cmu_catalog

HEADER = da._TRANSCRIPT_FIELDS
OUT_DIR = Path(__file__).resolve().parent / "data" / "cmu" / "synthetic"

# (term, code, grade). Units and titles come from the CMU catalog.
# Seasons match offerings_cmu.html and avoid same-term meeting overlaps.
_STUDENTS = [
    {
        "id": "syn_cmu_cs_fresh",
        "name": "Riley Quinn",
        "major": "Computer Science",
        "scenario": "freshman",
        "entry_term": "Fall 2027",
        "rows": [],
    },
    {
        "id": "syn_cmu_cs_soph",
        "name": "Avery Shah",
        "major": "Computer Science",
        "scenario": "sophomore_on_track",
        "entry_term": "Fall 2025",
        "rows": [
            ("Fall 2025", "15-112", "A"),
            ("Fall 2025", "21-120", "A"),
            ("Fall 2025", "07-128", "A"),
            ("Fall 2025", "99-101", "A"),
            ("Fall 2025", "85-110", "A"),
            ("Spring 2026", "15-122", "A"),
            ("Spring 2026", "21-122", "A"),
            ("Spring 2026", "21-127", "A"),
            ("Spring 2026", "17-200", "A"),
            ("Fall 2026", "15-150", "IP"),
            ("Fall 2026", "21-241", "IP"),
            ("Fall 2026", "15-213", "IP"),
            ("Fall 2026", "36-218", "IP"),
        ],
    },
    {
        "id": "syn_cmu_cs_retake",
        "name": "Jordan Blake",
        "major": "Computer Science",
        "scenario": "retake_15-122",
        "entry_term": "Fall 2025",
        "rows": [
            ("Fall 2025", "15-112", "B"),
            ("Fall 2025", "21-120", "B+"),
            ("Fall 2025", "07-128", "A"),
            ("Fall 2025", "99-101", "A"),
            ("Spring 2026", "15-122", "D"),
            ("Spring 2026", "21-122", "B"),
            ("Spring 2026", "21-127", "B"),
            ("Spring 2026", "17-200", "B+"),
            ("Fall 2026", "15-150", "IP"),
            ("Fall 2026", "21-241", "IP"),
            ("Fall 2026", "36-218", "IP"),
        ],
    },
    {
        "id": "syn_cmu_cs_behind",
        "name": "Morgan Ellis",
        "major": "Computer Science",
        "scenario": "behind_pace",
        "entry_term": "Fall 2025",
        "rows": [
            ("Fall 2025", "15-112", "C"),
            ("Fall 2025", "21-090", "C"),
            ("Fall 2025", "07-128", "W"),
        ],
    },
    {
        "id": "syn_cmu_ai_fresh",
        "name": "Parker Diaz",
        "major": "Artificial Intelligence",
        "scenario": "freshman_ap_calculus",
        "entry_term": "Fall 2027",
        "rows": [
            ("AP Exam", "21-120", "T"),
        ],
    },
    {
        "id": "syn_cmu_ai_soph",
        "name": "Quinn Harper",
        "major": "Artificial Intelligence",
        "scenario": "sophomore_on_track",
        "entry_term": "Fall 2025",
        "rows": [
            ("Fall 2025", "15-112", "A-"),
            ("Fall 2025", "21-120", "A"),
            ("Fall 2025", "07-128", "A"),
            ("Fall 2025", "99-101", "A"),
            ("Fall 2025", "85-110", "A-"),
            ("Spring 2026", "15-122", "A-"),
            ("Spring 2026", "21-122", "A-"),
            ("Spring 2026", "21-127", "B+"),
            ("Spring 2026", "17-200", "A"),
            ("Fall 2026", "15-150", "IP"),
            ("Fall 2026", "21-241", "IP"),
            ("Fall 2026", "15-213", "IP"),
            ("Fall 2026", "36-218", "IP"),
        ],
    },
    {
        "id": "syn_cmu_ai_retake",
        "name": "Reese Patel",
        "major": "Artificial Intelligence",
        "scenario": "retake_15-122",
        "entry_term": "Fall 2025",
        "rows": [
            ("Fall 2025", "15-112", "B"),
            ("Fall 2025", "21-120", "B"),
            ("Fall 2025", "07-128", "A"),
            ("Fall 2025", "99-101", "A"),
            ("Spring 2026", "15-122", "D"),
            ("Spring 2026", "21-122", "B-"),
            ("Spring 2026", "21-127", "B"),
            ("Fall 2026", "15-150", "IP"),
            ("Fall 2026", "21-241", "IP"),
            ("Fall 2026", "36-218", "IP"),
        ],
    },
    {
        "id": "syn_cmu_ai_behind",
        "name": "Skyler Brooks",
        "major": "Artificial Intelligence",
        "scenario": "behind_pace",
        "entry_term": "Fall 2025",
        "rows": [
            ("Fall 2025", "15-112", "C+"),
            ("Fall 2025", "21-120", "C"),
            ("Spring 2026", "15-122", "W"),
        ],
    },
]


_STUDENTS.extend([{'entry_term': 'Fall 2027',
  'id': 'syn_cmu_stats_fresh',
  'major': 'Statistics and Machine Learning',
  'name': 'Taylor Chen',
  'rows': [],
  'scenario': 'freshman'},
 {'entry_term': 'Fall 2025',
  'id': 'syn_cmu_stats_soph',
  'major': 'Statistics and Machine Learning',
  'name': 'Casey Lin',
  'rows': [('Fall 2025', '15-112', 'A'),
           ('Fall 2025', '21-120', 'A'),
           ('Fall 2025', '36-200', 'A'),
           ('Fall 2025', '76-101', 'A'),
           ('Fall 2025', '99-101', 'A'),
           ('Spring 2026', '15-122', 'A'),
           ('Spring 2026', '21-122', 'A'),
           ('Spring 2026', '21-127', 'B+'),
           ('Spring 2026', '85-110', 'A'),
           ('Fall 2026', '21-241', 'IP'),
           ('Fall 2026', '21-259', 'IP'),
           ('Fall 2026', '36-235', 'IP'),
           ('Fall 2026', '17-200', 'IP')],
  'scenario': 'sophomore_on_track'},
 {'entry_term': 'Fall 2025',
  'id': 'syn_cmu_stats_retake',
  'major': 'Statistics and Machine Learning',
  'name': 'Jamie Park',
  'rows': [('Fall 2025', '15-112', 'B'),
           ('Fall 2025', '21-120', 'B'),
           ('Fall 2025', '36-200', 'A'),
           ('Fall 2025', '76-101', 'A'),
           ('Spring 2026', '15-122', 'D'),
           ('Spring 2026', '21-122', 'B'),
           ('Spring 2026', '21-127', 'B'),
           ('Fall 2026', '21-241', 'IP')],
  'scenario': 'retake_15-122'},
 {'entry_term': 'Fall 2025',
  'id': 'syn_cmu_stats_behind',
  'major': 'Statistics and Machine Learning',
  'name': 'Alex Morgan',
  'rows': [('Fall 2025', '15-112', 'C'),
           ('Fall 2025', '21-120', 'C'),
           ('Fall 2025', '36-200', 'B'),
           ('Spring 2026', '15-122', 'W')],
  'scenario': 'behind_pace'}])


def _term_code(term: str) -> str:
    if term == "AP Exam":
        return "000000"
    year, season = rules.parse_term(term)
    suffix = {"Spring": "10", "Summer": "50", "Fall": "80"}[season]
    return f"{year}{suffix}"


def _split(code: str) -> tuple[str, str]:
    subject, number = code.split("-", 1)
    return subject, number


def generate(catalog: dict | None = None) -> list[dict]:
    catalog = catalog or load_cmu_catalog()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest_students = []
    for student in _STUDENTS:
        path = OUT_DIR / f"banner_{student['id']}.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(HEADER))
            writer.writeheader()
            for term, code, grade in student["rows"]:
                info = catalog[code]
                subject, number = _split(code)
                writer.writerow({
                    "SHACRSE_TERM_CODE": _term_code(term),
                    "SHACRSE_SUBJ_CODE": subject,
                    "SHACRSE_CRSE_NUMB": number,
                    "SHACRSE_CRN": "",
                    "SHACRSE_TITLE": info["title"][:80],
                    "SHACRSE_GRDE_CODE": grade,
                    "SHACRSE_CREDIT_HOURS": f"{float(info['units']):.2f}",
                    "SHACRSE_RPT_IND": "I",
                })
        manifest_students.append({
            "id": student["id"],
            "name": student["name"],
            "major": student["major"],
            "scenario": student["scenario"],
            "entry_term": student["entry_term"],
            "n_rows": len(student["rows"]),
            "path": str(path.relative_to(Path(__file__).resolve().parent)),
            "synthetic": True,
        })
    manifest = {
        "synthetic": True,
        "note": "Fictional students for solver tests. Not real people.",
        "students": manifest_students,
    }
    (OUT_DIR / "students_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest_students


if __name__ == "__main__":
    written = generate()
    print(f"Wrote {len(written)} synthetic CMU transcripts to {OUT_DIR}")
