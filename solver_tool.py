"""Tool wrapper for the CP-SAT solver.

The model turns natural-language preferences into these parameters, calls
solve_schedule, and explains the result. This module does not call an LLM.
"""
from __future__ import annotations

import re
from typing import Any

import config
import data_access as da
import rules
from solver import SolveOptions, solve_schedule

_FRIDAY_RE = re.compile(r"\b(?:no|avoid|without|not)\b(?:\W+\w+){0,4}\W+fridays?\b|\bno fridays?\b", re.I)
_EARLY_RE = re.compile(r"\b(?:graduate|graduating|graduation)\b.{0,24}\bearly\b|\bearly graduation\b", re.I)
_LIGHTER_RE = re.compile(r"\blighter\b|\blight(?:er|est)?\b", re.I)
_EXPLICIT_TERM_RE = re.compile(r"\b(spring|summer|fall)\s+(20\d{2})\b", re.I)
_RELATIVE_TERM_RE = re.compile(
    r"\b(freshman|first[- ]year|sophomore|junior|senior)\s+(spring|summer|fall)\b",
    re.I,
)
_STANDING_OFFSET = {"freshman": 0, "first-year": 0, "first year": 0, "sophomore": 1, "junior": 2, "senior": 3}

def solve_schedule_schema() -> dict:
    """Schema for one model call. The student id is checked against the session."""
    unit = config.workload()["name"]
    return {
        "type": "function",
        "function": {
            "name": "solve_schedule",
            "description": (
                "Build the degree-plan alternatives with the constraint solver. Call this first, "
                "with the logged-in student id and the student's preferences. The solver already "
                "reads the transcript, major, catalog, and offerings. Returns a short summary of "
                "each plan (course codes, workload, graduation term, validity). Preferences never "
                "override validation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "student_id": {
                        "type": "integer",
                        "description": "Logged-in student id from the user message. A different id is rejected.",
                    },
                    "objective": {
                        "type": "string",
                        "enum": ["fastest", "balanced", "preferences"],
                        "description": "fastest graduates sooner; balanced evens the load; preferences honors the fields below",
                    },
                    "num_plans": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 3,
                        "description": "How many distinct alternatives to return",
                    },
                    "include_summer": {"type": "boolean"},
                    "avoid_friday": {"type": "boolean", "description": "Prefer sections that do not meet on Friday"},
                    "friday_hard": {
                        "type": "boolean",
                        "description": "Forbid Friday meetings. If that is infeasible, Friday meetings are minimized instead.",
                    },
                    "light_term": {
                        "type": "string",
                        "description": "Term label to keep light, e.g. 'Spring 2028'",
                    },
                    "prefer_max_credits": {
                        "type": "integer",
                        "description": f"Preferred max workload per term under the preferences objective, in {unit}",
                    },
                    "preferences_text": {
                        "type": "string",
                        "description": "The student's preferences in their own words. Explicit fields above win if both are set.",
                    },
                },
                "required": ["preferences_text"],
            },
        },
    }


def _entry_year(transcript: list[dict], start_term: str) -> int:
    years = []
    for row in transcript:
        try:
            year, season = rules.parse_term(row["term"])
        except ValueError:
            continue
        years.append(year if season == "Fall" else year - 1)
    if years:
        return min(years)
    year, season = rules.parse_term(start_term)
    return year if season == "Fall" else year - 1


def resolve_light_term(text: str, transcript: list[dict], start_term: str) -> str | None:
    """Map 'junior spring' or 'Spring 2028' onto a term label."""
    explicit = _EXPLICIT_TERM_RE.search(text or "")
    if explicit:
        return f"{explicit.group(1).capitalize()} {explicit.group(2)}"
    relative = _RELATIVE_TERM_RE.search(text or "")
    if not relative:
        return None
    standing = relative.group(1).lower().replace(" ", "-")
    if standing == "first-year":
        offset = 0
    else:
        offset = _STANDING_OFFSET.get(standing, _STANDING_OFFSET.get(relative.group(1).lower(), 0))
    season = relative.group(2).capitalize()
    entry = _entry_year(transcript, start_term)
    if season == "Fall":
        return f"Fall {entry + offset}"
    return f"{season} {entry + offset + 1}"


def preferences_from_text(text: str, transcript: list[dict] | None = None, start_term: str | None = None) -> dict:
    """Map a few plain-language preferences onto solver parameters.

    'no Friday classes' -> hard Friday ban (soft fallback if infeasible).
    'lighter junior spring' -> preferences objective and a light term.
    'graduate early' -> fastest objective and summer terms.
    """
    raw = text or ""
    low = raw.lower()
    prefs: dict[str, Any] = {}
    if _FRIDAY_RE.search(low):
        prefs["avoid_friday"] = True
        prefs["friday_hard"] = True
        prefs.setdefault("objective", "preferences")
    if _EARLY_RE.search(low):
        prefs["objective"] = "fastest"
        prefs["include_summer"] = True
    elif "balanced" in low:
        prefs.setdefault("objective", "balanced")
    if _LIGHTER_RE.search(low):
        prefs.setdefault("objective", "preferences")
        light = resolve_light_term(raw, transcript or [], start_term or "Fall 2027")
        if light:
            prefs["light_term"] = light
    return prefs


def solve_schedule_tool(ctx, preferences: dict | None = None) -> dict[str, Any]:
    """Run the solver for the student and major on the tool context."""
    preferences = dict(preferences or {})
    majors = da.load_majors()
    if ctx.major not in majors:
        raise ValueError(f"Unknown major {ctx.major!r}")
    transcript = da.get_transcript(ctx.student_id)
    catalog = da.load_catalog()
    offerings = da.load_offerings()
    start = rules.planning_start_term(transcript)
    text = preferences.pop("preferences_text", None)
    parsed = preferences_from_text(text, transcript, start) if text else {}
    explicit = {key: value for key, value in preferences.items() if value is not None}
    merged = {**parsed, **explicit}
    opts = SolveOptions(
        objective=str(merged.get("objective") or "fastest"),
        num_plans=int(merged.get("num_plans") or 2),
        include_summer=bool(merged.get("include_summer", False)),
        avoid_friday=bool(merged.get("avoid_friday", False)),
        friday_hard=bool(merged.get("friday_hard", False)),
        light_term=merged.get("light_term"),
        prefer_max_credits=merged.get("prefer_max_credits"),
        min_assignment_distance=merged.get("min_assignment_distance"),
    )
    result = solve_schedule(transcript, majors[ctx.major], catalog, offerings, start, opts)
    validated = []
    for plan in result.plans:
        validation = rules.validate_plan(
            plan, transcript, majors[ctx.major], catalog, offerings, start
        )
        validated.append({"terms": plan, "validation": validation})
    requested = result.meta.get("requested_plans", opts.num_plans)
    returned = len(result.plans)
    return {
        "feasible": result.feasible,
        "objective": result.objective,
        "diagnosis": result.diagnosis,
        "solve_times_s": result.solve_times_s,
        "schedules": validated,
        "requested_plans": requested,
        "returned_plans": returned,
        "distinct_note": result.diagnosis if returned < requested else None,
        "planner_notes": result.meta.get("planner_notes") or [],
        "unit_name": result.meta.get("unit_name"),
        "meta": {
            key: result.meta.get(key)
            for key in (
                "missing_required", "retakes", "earned_credits", "credit_gap",
                "groups_still_needed", "relaxation", "min_assignment_distance",
                "pairwise_assignment_distances", "unit_budgets",
            )
            if key in result.meta
        },
    }


def _course_amount(course: dict, unit_name: str) -> int:
    if unit_name == "units" and course.get("units") is not None:
        return int(course["units"])
    return int(course.get("credits") or 0)


def compact_for_model(full: dict) -> dict:
    """Short solver payload for the model. Full term lists stay on ToolContext."""
    unit = full.get("unit_name") or config.workload()["name"]
    limits = config.workload()
    schedules = []
    for item in full.get("schedules") or []:
        validation = item.get("validation") or {}
        summary = validation.get("summary") or {}
        terms = []
        for term in item.get("terms") or []:
            courses = []
            for course in term.get("courses") or []:
                amount = _course_amount(course, unit)
                courses.append({"code": course.get("code"), unit: amount})
            terms.append({
                "term": term.get("term"),
                unit: sum(course[unit] for course in courses),
                "courses": courses,
            })
        warnings = list(validation.get("warnings") or [])
        errors = list(validation.get("errors") or [])
        schedules.append({
            "valid": bool(validation.get("valid")),
            "graduation": summary.get("projected_graduation_term"),
            "workload_after_plan": summary.get("units_after_plan", summary.get("credits_after_plan")),
            "workload_required": summary.get("units_required", summary.get("credits_required")),
            "errors": errors[:6],
            "warnings": warnings[:6],
            "warning_count": len(warnings),
            "terms": terms,
        })
    notes = []
    for note in full.get("planner_notes") or []:
        text = str(note).strip()
        if text:
            notes.append(text[:320])
        if len(notes) >= 4:
            break
    diagnosis = full.get("diagnosis")
    return {
        "feasible": full.get("feasible"),
        "objective": full.get("objective"),
        "unit_name": unit,
        "workload_limits": {
            "min_per_term": limits["min_per_term"],
            "max_per_term": limits["max_per_term"],
            "max_summer": limits["max_summer"],
            "preferred_per_term": limits["preferred_per_term"],
        },
        "requested_plans": full.get("requested_plans"),
        "returned_plans": full.get("returned_plans"),
        "diagnosis": None if diagnosis is None else str(diagnosis)[:500],
        "distinct_note": full.get("distinct_note"),
        "planner_notes": notes,
        "schedules": schedules,
    }
