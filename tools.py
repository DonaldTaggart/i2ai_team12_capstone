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

from dataclasses import dataclass

import config
import data_access as da
import rules
from solver_tool import SOLVE_SCHEDULE_SCHEMA, solve_schedule_tool


@dataclass
class ToolContext:
    student_id: int
    major: str


# ------------------------------------------------------------------ schemas
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_student_transcript",
            "description": (
                "Get the logged-in student's transcript: every course with term, grade and credits "
                "(grade IP = in progress; T/P = transfer or AP credit), a credit summary, courses that "
                "must be retaken because the grade is below the major's minimum, and the first term a plan "
                "may start in. Incoming students may have an empty or AP-only transcript. Takes no arguments."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_major_requirements",
            "description": (
                "Get degree requirements for the major the student selected: total credits, minimum grade, "
                "required courses, and choose-N groups (electives, general education). Includes the student's "
                "progress: which required courses are still missing and how many courses each group still needs. "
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
                "Get which semesters (Fall, Spring, Summer) each course is offered and its meeting days, start "
                "time, and end time for each semester. Avoid scheduling courses whose meeting days and times "
                "overlap in the same term. The pattern repeats every academic year. Pass course_codes to look "
                "up specific courses, or omit it for every course."
            ),
            "parameters": {
                "type": "object",
                "properties": {"course_codes": {"type": "array", "items": {"type": "string"},
                                                "description": "Course codes such as ['CS101', 'MATH102']"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_course_details",
            "description": "Get catalog details (title, credits, prerequisites, description) for specific courses.",
            "parameters": {
                "type": "object",
                "properties": {"course_codes": {"type": "array", "items": {"type": "string"}, "maxItems": 60,
                                                "description": "Course codes such as ['CS210']"}},
                "required": ["course_codes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "validate_plan",
            "description": (
                "Check a complete draft plan. Verifies prerequisites are completed or scheduled in an EARLIER term, "
                "each course is offered in its semester, meeting days and times do not overlap within a term, "
                "credit limits per term, no repeats of completed courses, "
                "all major requirements are met, and total credits reach the degree total. Returns valid, errors, "
                "warnings, and a summary. Call it after drafting and again after every fix until valid is true. "
                "Only list courses still to be taken; use code 'ELECTIVE' (with credits) for free-elective filler."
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
                                            "code": {"type": "string", "description": "Course code, or 'ELECTIVE'"},
                                            "credits": {"type": "integer", "description": "Only for ELECTIVE placeholders"},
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
    SOLVE_SCHEDULE_SCHEMA,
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
    brief = {"code": code, "title": c.get("title", ""), "credits": c.get("credits")}
    if c.get("units") is not None:
        brief["units"] = c["units"]
    return brief


def _clean_codes(args) -> list[str]:
    codes = args.get("course_codes")
    if not isinstance(codes, list):
        return []
    return [str(c).strip().upper() for c in codes][:60]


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
    return {
        "student": {"name": student["full_name"], "type": student["student_type"]},
        "current_term": config.CURRENT_TERM,
        "planning_start_term": rules.planning_start_term(transcript),
        "courses": courses,
        "credit_summary": {"earned": earned, "in_progress": in_progress},
        "retake_needed": [c for c, s in states.items() if s["state"] == "passed_below_min"],
        "failed_or_withdrawn": [c for c, s in states.items() if s["state"] == "not_passed"],
        "notes": [
            "Courses graded IP are in progress and are assumed to be passed when planning.",
            f"retake_needed lists courses passed below the {major.get('min_grade', 'C')} minimum the major requires; "
            "they must be retaken (credit is not counted twice).",
        ],
    }


def get_major_requirements(ctx: ToolContext, args: dict) -> dict:
    _, transcript, catalog, major = _load(ctx)
    states = _states(major, transcript)
    satisfied = {c for c, s in states.items() if s["state"] in rules.SATISFIED_STATES}
    progress = rules.requirement_progress(major, satisfied)
    return {
        "major": ctx.major,
        "degree": major["degree"],
        "total_credits_required": major["total_credits"],
        "total_units_required": major.get("total_units"),
        "unit_name": config.workload()["name"],
        "open_unit_budgets": major.get("unit_budgets") or [],
        "planner_notes": major.get("planner_notes") or [],
        "minimum_grade": major.get("min_grade", "C"),
        "minimum_grade_applies_to": major.get("min_grade_applies_to", []),
        "required_courses": [_course_brief(catalog, c) for c in major["required_courses"]],
        "choose_groups": [
            {"name": g["name"], "choose": g["choose"], "options": [_course_brief(catalog, c) for c in g["options"]]}
            for g in major.get("groups", [])
        ],
        "progress": {
            "required_courses_still_missing": progress["missing_required"],
            "groups": [{"name": g["name"], "still_needed": g["still_needed"],
                        "already_counted": g["completed"], "options_not_yet_taken": g["options_remaining"]}
                       for g in progress["groups"]],
            "note": "Free-elective credits fill the gap between the credits these requirements add up to and the degree total.",
        },
    }


def get_course_offerings(ctx: ToolContext, args: dict) -> dict:
    offerings = da.load_offerings()
    codes = _clean_codes(args)
    if not codes:
        return {"offerings": offerings,
                "note": "The pattern repeats every academic year; meeting days and times are semester-specific."}
    found = {c: offerings[c] for c in codes if c in offerings}
    return {"offerings": found, "not_found": [c for c in codes if c not in offerings],
            "note": "The pattern repeats every academic year; meeting days and times are semester-specific."}


def get_course_details(ctx: ToolContext, args: dict) -> dict:
    catalog = da.load_catalog()
    codes = _clean_codes(args)
    if not codes:
        raise ValueError("course_codes must be a non-empty list of course codes")
    return {
        "courses": {c: {"title": catalog[c]["title"], "credits": catalog[c]["credits"],
                        "prerequisites": catalog[c]["prereqs"], "description": catalog[c]["description"]}
                    for c in codes if c in catalog},
        "not_found": [c for c in codes if c not in catalog],
    }


def validate_for_context(ctx: ToolContext, terms) -> dict:
    """Validate a plan for this student/major. Also used by the agent loop as a final server-side check."""
    _, transcript, catalog, major = _load(ctx)
    return rules.validate_plan(terms, transcript, major, catalog, da.load_offerings(),
                               rules.planning_start_term(transcript))


def validate_plan(ctx: ToolContext, args: dict) -> dict:
    return validate_for_context(ctx, args.get("terms"))


def solve_schedule(ctx: ToolContext, args: dict) -> dict:
    return solve_schedule_tool(ctx, args)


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
