"""CMU courses, majors, and offerings, alongside the mock dataset.

PLANNER_DATASET=cmu selects this data. The default remains the mock catalog.
Course codes use the catalog form (15-122). offerings_cmu.html stores 15122;
both sides are joined with normalize_code.

Open-ended rules (gen-ed unit floors, "any 200-level SCS course") become unit
budgets filled with ELECTIVE placeholders. Notes are copied onto the major so
the solver can surface them. They are not expanded into invented course lists.
"""
from __future__ import annotations

import json

from bs4 import BeautifulSoup

import config
from data_checks import normalize_code

_OFFERED_MARKS = {"✓", "✔", "yes", "y", "x", "offered"}

# SCS general education floors stated in prose, not as a finite course list.
# Science and Engineering: 36 units from approved MCS/CIT departments.
# Humanities and Arts: 63 units from Dietrich and/or CFA (some Tepper courses count).
# Source: School of Computer Science overview, General Education
# http://coursecatalog.web.cmu.edu/schools-colleges/schoolofcomputerscience/
_GEN_ED_BUDGETS = [
    {
        "name": "Science and Engineering",
        "units": 36,
        "note": (
            "Minimum 36 units from approved Mellon College of Science and College of "
            "Engineering departments, with at least four undergraduate courses of 9 units "
            "or more, one laboratory course, and two courses from the same department. "
            "Scheduled here as ELECTIVE units, not as specific courses."
        ),
    },
    {
        "name": "Humanities and Arts",
        "units": 63,
        "note": (
            "Minimum 63 units from Dietrich College and/or the College of Fine Arts "
            "(selected Tepper courses may also count). Scheduled here as ELECTIVE units, "
            "not as specific courses."
        ),
    },
]


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_cmu_catalog() -> dict[str, dict]:
    """Catalog shaped like the mock one, plus `units` and prereq trees.

    `credits` mirrors `units` so older readers still see a number. Validation
    and the solver prefer `units` when PLANNER_DATASET=cmu.
    """
    courses = _read_json(config.CMU_COURSES_PATH)
    majors = _read_json(config.CMU_MAJORS_PATH)
    catalog: dict[str, dict] = {}
    for code, info in courses.items():
        units = info.get("units")
        if not isinstance(units, (int, float)) or units <= 0:
            continue
        units = int(units)
        tree = info.get("prereq_tree")
        if tree in (None, [], {}):
            tree = []
        catalog[code] = {
            "code": code,
            "title": info.get("title") or code,
            "units": units,
            "credits": units,
            "prereqs": tree,
            "prereq_text": info.get("prereq_text") or "",
            # The scrape has no course description. Do not reuse the prerequisite
            # formula as one; the planner shows prerequisites on their own line.
            "description": "",
        }
    for major in majors.values():
        titles = major.get("course_titles") or {}
        for code, units in (major.get("course_units") or {}).items():
            if code in catalog or not isinstance(units, (int, float)) or units <= 0:
                continue
            units = int(units)
            catalog[code] = {
                "code": code,
                "title": titles.get(code) or code,
                "units": units,
                "credits": units,
                "prereqs": [],
                "prereq_text": "",
                "description": "",
                "uncertain": True,
            }
    return catalog


def prepare_major(raw: dict) -> dict:
    """Solver-ready major: finite groups stay, open rules become unit budgets."""
    groups = []
    budgets = []
    for group in raw.get("groups") or []:
        options = [code for code in (group.get("options") or []) if code]
        open_ended = bool(group.get("open_ended")) or not options
        if open_ended:
            choose = int(group.get("choose") or 1)
            units = int(group["units"]) if group.get("units") else choose * 9
            budgets.append({
                "name": group.get("name") or "Open elective",
                "units": units,
                "note": (group.get("rule_text") or "").strip(),
                "section": group.get("section") or "",
            })
            continue
        groups.append({
            "name": group.get("name") or "Choice",
            "choose": int(group.get("choose") or 1),
            "options": options,
            "bundle_options": list(group.get("bundle_options") or []),
            "section": group.get("section") or "",
        })
    present = {budget["name"] for budget in budgets}
    for budget in _GEN_ED_BUDGETS:
        if budget["name"] not in present:
            budgets.append(dict(budget))
    total_units = int(raw.get("total_units") or raw.get("total_credits") or 360)
    planner_notes = [note for note in (raw.get("notes") or []) if note]
    for budget in budgets:
        detail = budget["note"] or "No finite course list."
        planner_notes.append(
            f"{budget['name']}: {detail} Open unit budget of {budget['units']} units "
            "is filled with ELECTIVE placeholders, not specific courses."
        )
    if raw.get("uncertain"):
        planner_notes.append(
            "Uncertain catalog interpretations: " + "; ".join(raw["uncertain"])
        )
    return {
        "degree": raw.get("degree", "B.S."),
        "school": raw.get("school", ""),
        "source_url": raw.get("source_url", ""),
        "total_units": total_units,
        "total_credits": total_units,
        "min_grade": raw.get("min_grade", "C"),
        "min_grade_applies_to": list(raw.get("min_grade_applies_to") or []),
        "required_courses": list(raw.get("required_courses") or []),
        "required_courses_detail": list(raw.get("required_courses_detail") or []),
        "groups": groups,
        "unit_budgets": budgets,
        "planner_notes": planner_notes,
        "uncertain": list(raw.get("uncertain") or []),
    }


def load_cmu_majors() -> dict[str, dict]:
    """B.S. AI, B.S. CS, and the other majors present in the scrape."""
    raw = _read_json(config.CMU_MAJORS_PATH)
    return {name: prepare_major(major) for name, major in raw.items()}


def _parse_offerings_by_norm() -> dict[str, dict]:
    html = config.CMU_OFFERINGS_PATH.read_text(encoding="utf-8")
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="offerings") or soup.find("table")
    if table is None:
        raise ValueError("offerings_cmu.html contains no <table>")
    headers = [th.get_text(strip=True).lower() for th in table.find_all("th")]
    by_norm: dict[str, dict] = {}
    for tr in table.find_all("tr"):
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        if not cells:
            continue
        row = dict(zip(headers, cells))
        raw_code = row.get("course", "").strip().upper()
        if not raw_code:
            continue
        terms = []
        schedule = {}
        undated = False
        for season in ("Fall", "Spring", "Summer"):
            if row.get(season.lower(), "").lower() not in _OFFERED_MARKS:
                continue
            terms.append(season)
            days = [day.strip() for day in row.get(f"{season.lower()} days", "").split(",") if day.strip()]
            start = row.get(f"{season.lower()} start", "").strip()
            end = row.get(f"{season.lower()} end", "").strip()
            schedule[season] = {"days": days, "start": start, "end": end}
            if not days or not start or not end:
                undated = True
        by_norm[normalize_code(raw_code)] = {
            "title": row.get("title", ""),
            "terms": terms,
            "schedule": schedule,
            "undated_ok": undated,
        }
    return by_norm


def load_cmu_offerings() -> dict[str, dict]:
    """Offerings keyed by catalog codes (15-122), not the 15122 form in the HTML."""
    by_norm = _parse_offerings_by_norm()
    catalog = load_cmu_catalog()
    offerings: dict[str, dict] = {}
    for code, course in catalog.items():
        info = by_norm.get(normalize_code(code))
        if info is None:
            continue
        offerings[code] = {
            "title": course.get("title") or info["title"],
            "terms": list(info["terms"]),
            "schedule": info["schedule"],
            "undated_ok": info["undated_ok"],
        }
    return offerings
