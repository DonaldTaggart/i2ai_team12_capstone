"""The agent's tools.

  1. get_student_transcript    the logged-in student's courses, grades, and credits
  2. get_major_requirements    requirements for the major chosen in the UI, with progress
  3. get_course_offerings      which semesters courses are offered (parsed from the HTML)
  4. get_course_details        catalog info: title, credits, prerequisites
  5. validate_plan             checks a draft plan against every rule

Security note: the student and major come from the server-side ToolContext, never
from the model. The model cannot ask for another student's transcript.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import config
import data_access as da
import rules
from solver_tool import compact_for_model, solve_schedule_schema, solve_schedule_tool

# Offerings and catalog lookups stay small enough to put in a model context.
_DETAIL_LIMIT = 20
_PAGE_DEFAULT = 20
_PAGE_MAX = 40
_OPTION_LIST_LIMIT = 12


@dataclass
class ToolContext:
    student_id: int
    major: str
    # Full solver plans (term lists). The model sees a short summary; normalization uses these.
    solver_plans: list = field(default_factory=list)
    # Validated schedules from the latest solve, including validation and goal reports.
    solver_schedules: list = field(default_factory=list)
    # Student-facing solver notes from the latest solve (Friday message, term caps).
    solver_meta: dict = field(default_factory=dict)


def tool_schemas() -> list[dict]:
    """Tool list for one model call. Wording follows the active dataset."""
    limits = config.workload()
    unit = limits["name"]
    return [
        {
            "type": "function",
            "function": {
                "name": "get_student_transcript",
                "description": (
                    f"Get the logged-in student's transcript: every course with term, grade and {unit} "
                    "(grade IP = in progress; T/P = transfer or AP credit), a workload summary, courses that "
                    "must be retaken because the grade is below the major's minimum, and the first term a plan "
                    "may start in. Incoming students may have an empty or AP-only transcript. The solver already "
                    "reads this. Call it only to explain a specific past course. Takes no arguments."
                ),
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_major_requirements",
                "description": (
                    f"Get a compact view of the selected major: degree total in {unit}, missing required courses, "
                    "and choose-N groups. Long option lists are truncated. The solver already applies these rules. "
                    "Takes no arguments."
                ),
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_course_offerings",
                "description": (
                    "Look up when specific courses meet. Pass course_codes and/or one term (Fall, Spring, Summer). "
                    "Results are paged. The full offerings table is never returned; the solver already uses it. "
                    "Meetings are short strings. The pattern repeats every academic year."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "course_codes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": _DETAIL_LIMIT,
                            "description": "Course codes such as ['15-122', '21-120']",
                        },
                        "term": {
                            "type": "string",
                            "enum": ["Fall", "Spring", "Summer"],
                            "description": "Optional season filter",
                        },
                        "offset": {"type": "integer", "minimum": 0},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _PAGE_MAX},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_course_details",
                "description": (
                    f"Catalog details for specific courses only: title, {unit}, prerequisites, and a short note. "
                    f"At most {_DETAIL_LIMIT} courses per call. Do not request the whole catalog."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "course_codes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": _DETAIL_LIMIT,
                            "description": "Course codes such as ['15-122']",
                        }
                    },
                    "required": ["course_codes"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "validate_plan",
                "description": (
                    f"Check a complete draft plan: prerequisites, offerings, meeting times, {unit} limits, "
                    f"retakes, major requirements, and the degree total. Returns valid, errors, warnings, and a "
                    f"summary. Prefer solve_schedule instead of drafting a plan by hand. ELECTIVE placeholders "
                    f"carry {unit} between {limits['elective_min']} and {limits['elective_max']}."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "terms": {
                            "type": "array",
                            "description": "Future terms in chronological order",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "term": {"type": "string", "description": "e.g. 'Spring 2027'"},
                                    "courses": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {
                                                "code": {"type": "string"},
                                                "credits": {"type": "integer"},
                                                "units": {"type": "integer"},
                                            },
                                            "required": ["code"],
                                        },
                                    },
                                },
                                "required": ["term", "courses"],
                            },
                        }
                    },
                    "required": ["terms"],
                },
            },
        },
        solve_schedule_schema(),
    ]


# ------------------------------------------------------------------ helpers
def _load(ctx: ToolContext):
    majors = da.load_majors()
    if ctx.major not in majors:
        raise ValueError(f"Unknown major {ctx.major!r}")
    transcript = da.get_transcript(ctx.student_id)
    return da.get_student(ctx.student_id), transcript, da.load_catalog(), majors[ctx.major]


def _states(major, transcript):
    return rules.course_states(transcript, set(major.get("min_grade_applies_to", [])), major.get("min_grade", "C"))


def _course_brief(catalog, code):
    c = catalog.get(code, {})
    brief = {"code": code, "title": c.get("title", "")}
    amount = c.get("units") if config.uses_units() and c.get("units") is not None else c.get("credits")
    brief[config.workload()["name"]] = amount
    return brief


def _clean_codes(args, limit: int = _DETAIL_LIMIT) -> list[str]:
    codes = args.get("course_codes")
    if not isinstance(codes, list):
        return []
    cleaned = []
    for code in codes:
        text = str(code).strip().upper()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned[:limit]


def _page_bounds(args) -> tuple[int, int]:
    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = int(args.get("limit") or _PAGE_DEFAULT)
    except (TypeError, ValueError):
        limit = _PAGE_DEFAULT
    return offset, min(max(limit, 1), _PAGE_MAX)


def _meeting_text(slot: dict | None) -> str:
    if not slot:
        return "offered, meeting time not listed"
    days = slot.get("days") or []
    start, end = slot.get("start"), slot.get("end")
    if days and start and end:
        return f"{', '.join(days)} {start}-{end}"
    return "offered, meeting time not listed"


def _compact_offering(info: dict) -> dict:
    schedule = info.get("schedule") or {}
    meetings = {season: _meeting_text(slot) for season, slot in schedule.items()}
    return {"terms": list(info.get("terms") or meetings), "meetings": meetings}


def _truncate_notes(notes, limit=4, chars=280) -> list[str]:
    out = []
    for note in notes or []:
        text = str(note).strip()
        if not text:
            continue
        out.append(text[:chars])
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ tools
def get_student_transcript(ctx: ToolContext, args: dict) -> dict:
    student, transcript, catalog, major = _load(ctx)
    states = _states(major, transcript)

    def sort_key(row):
        try:
            return rules.term_key(row["term"])
        except ValueError:
            return (0, -1)

    courses = [
        {"code": r["course_code"],
         "title": catalog.get(r["course_code"], {}).get("title") or r.get("title", ""),
         "term": r["term"], "grade": r["grade"], "credits": r["credits"], "source": r["source"]}
        for r in sorted(transcript, key=sort_key)
    ]
    earned = sum(s["credits"] for s in states.values() if s["state"] in ("satisfied", "passed_below_min"))
    in_progress = sum(s["credits"] for s in states.values() if s["state"] == "in_progress")
    unit = config.workload()["name"]
    summary = {"earned": earned, "in_progress": in_progress}
    return {
        "student": {"name": student["full_name"], "type": student["student_type"]},
        "current_term": config.CURRENT_TERM,
        "planning_start_term": rules.planning_start_term(transcript),
        "unit_name": unit,
        "courses": courses,
        "credit_summary": summary,
        "workload_summary": summary,
        "retake_needed": [c for c, s in states.items() if s["state"] == "passed_below_min"],
        "failed_or_withdrawn": [c for c, s in states.items() if s["state"] == "not_passed"],
        "notes": [
            "Courses graded IP are in progress and are assumed to be passed when planning.",
            f"retake_needed lists courses passed below the {major.get('min_grade', 'C')} minimum the major requires; "
            f"they must be retaken ({unit} are not counted twice).",
        ],
    }


def get_major_requirements(ctx: ToolContext, args: dict) -> dict:
    _, transcript, catalog, major = _load(ctx)
    states = _states(major, transcript)
    satisfied = {c for c, s in states.items() if s["state"] in rules.SATISFIED_STATES}
    progress = rules.requirement_progress(major, satisfied)
    unit = config.workload()["name"]

    def _options(codes: list[str]) -> dict:
        shown = codes[:_OPTION_LIST_LIMIT]
        return {
            "options": [_course_brief(catalog, code) for code in shown],
            "option_count": len(codes),
            "options_omitted": max(0, len(codes) - len(shown)),
        }

    groups = []
    for group in major.get("groups", []):
        packed = _options(list(group.get("options") or []))
        groups.append({"name": group["name"], "choose": group["choose"], **packed})
    return {
        "major": ctx.major,
        "degree": major["degree"],
        "total_credits_required": major["total_credits"],
        "total_units_required": major.get("total_units"),
        "unit_name": unit,
        "open_unit_budgets": [
            {"name": b.get("name", ""), "units": b.get("units")}
            for b in (major.get("unit_budgets") or [])
        ],
        "planner_notes": _truncate_notes(major.get("planner_notes")),
        "minimum_grade": major.get("min_grade", "C"),
        "required_courses": [_course_brief(catalog, c) for c in major["required_courses"]],
        "choose_groups": groups,
        "progress": {
            "required_courses_still_missing": progress["missing_required"],
            "groups": [
                {
                    "name": g["name"],
                    "still_needed": g["still_needed"],
                    "already_counted": g["completed"],
                    "options_not_yet_taken": g["options_remaining"][:_OPTION_LIST_LIMIT],
                    "options_not_yet_taken_omitted": max(0, len(g["options_remaining"]) - _OPTION_LIST_LIMIT),
                }
                for g in progress["groups"]
            ],
            "note": (
                f"Open requirements and leftover {unit} are filled with ELECTIVE placeholders. "
                "Use solve_schedule to build the plan."
            ),
        },
    }


def get_course_offerings(ctx: ToolContext, args: dict) -> dict:
    offerings = da.load_offerings()
    codes = _clean_codes(args, limit=200)
    term = str(args.get("term") or "").strip().capitalize()
    if term not in {"", "Fall", "Spring", "Summer"}:
        raise ValueError("term must be Fall, Spring, or Summer")
    note = "Paged lookup. The solver already has the full offerings table; this is not a dump of it."
    if not codes and not term:
        return {
            "error": "Pass course_codes or term. The full offerings table is not returned.",
            "course_count": len(offerings),
            "limit": _PAGE_DEFAULT,
            "note": note,
        }
    if codes:
        matched = [code for code in codes if code in offerings]
        not_found = [code for code in codes if code not in offerings]
    else:
        matched = sorted(code for code, info in offerings.items() if term in (info.get("terms") or []))
        not_found = []
    if term:
        matched = [code for code in matched if term in (offerings[code].get("terms") or [])]
    offset, limit = _page_bounds(args)
    page = matched[offset:offset + limit]
    return {
        "offerings": {code: _compact_offering(offerings[code]) for code in page},
        "not_found": not_found,
        "term": term or None,
        "offset": offset,
        "limit": limit,
        "returned": len(page),
        "total_matches": len(matched),
        "truncated": offset + len(page) < len(matched),
        "note": note,
    }


def get_course_details(ctx: ToolContext, args: dict) -> dict:
    catalog = da.load_catalog()
    raw_codes = args.get("course_codes")
    if not isinstance(raw_codes, list) or not raw_codes:
        raise ValueError("course_codes must be a non-empty list of course codes")
    requested = []
    for code in raw_codes:
        text = str(code).strip().upper()
        if text and text not in requested:
            requested.append(text)
    omitted = requested[_DETAIL_LIMIT:]
    codes = requested[:_DETAIL_LIMIT]
    unit = config.workload()["name"]
    courses = {}
    for code in codes:
        if code not in catalog:
            continue
        info = catalog[code]
        description = str(info.get("description") or "")
        entry = {
            "title": info.get("title", ""),
            unit: config.course_amount(info),
            "prerequisites": info.get("prereqs"),
            "description": description[:180],
        }
        if len(description) > 180:
            entry["description_truncated"] = True
        courses[code] = entry
    return {
        "courses": courses,
        "not_found": [code for code in codes if code not in catalog],
        "omitted_codes": omitted,
        "truncated": bool(omitted),
    }


def validate_for_context(ctx: ToolContext, terms) -> dict:
    """Validate a plan for this student/major. Also used by the agent loop as a final server-side check."""
    _, transcript, catalog, major = _load(ctx)
    return rules.validate_plan(terms, transcript, major, catalog, da.load_offerings(),
                               rules.planning_start_term(transcript))


def validate_plan(ctx: ToolContext, args: dict) -> dict:
    return validate_for_context(ctx, args.get("terms"))


def solve_schedule(ctx: ToolContext, args: dict) -> dict:
    supplied = args.get("student_id")
    if supplied not in (None, ""):
        try:
            supplied_id = int(supplied)
        except (TypeError, ValueError):
            raise ValueError("student_id must be the logged-in student's id")
        if supplied_id != ctx.student_id:
            raise ValueError("student_id does not match the logged-in student")
    full = solve_schedule_tool(ctx, args)
    notes = list(full.get("planner_notes") or [])
    for item in full.get("schedules") or []:
        item["planner_notes"] = notes
    ctx.solver_plans = [item["terms"] for item in full.get("schedules") or []]
    ctx.solver_schedules = list(full.get("schedules") or [])
    ctx.solver_meta = {
        "friday_message": full.get("friday_message"),
        "window_message": full.get("window_message"),
        "term_caps": full.get("term_caps") or {},
        "objective": full.get("objective"),
        "unit_name": full.get("unit_name"),
        "requested_plans": full.get("requested_plans"),
        "returned_plans": full.get("returned_plans"),
    }
    ctx.explain_facts = {
        "requested_plans": full.get("requested_plans"),
        "returned_plans": full.get("returned_plans"),
        "avoid_window_met": full.get("avoid_window_met"),
    }
    return compact_for_model(full)


_DISPATCH = {
    "get_student_transcript": get_student_transcript,
    "get_major_requirements": get_major_requirements,
    "get_course_offerings": get_course_offerings,
    "get_course_details": get_course_details,
    "validate_plan": validate_plan,
    "solve_schedule": solve_schedule,
}


def execute_tool(name: str, args: dict, ctx: ToolContext) -> dict:
    if name not in _DISPATCH:
        raise ValueError(f"Unknown tool {name!r}")
    return _DISPATCH[name](ctx, args or {})
