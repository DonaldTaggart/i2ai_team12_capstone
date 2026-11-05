"""Tool wrapper for the CP-SAT solver.

The model turns natural-language preferences into these parameters, calls
solve_schedule, and explains the result. This module does not call an LLM.
"""
from __future__ import annotations

import re
from typing import Any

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

SOLVE_SCHEDULE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "solve_schedule",
        "description": (
            "Deterministically build 1–3 degree-plan alternatives with a constraint solver. "
            "Encodes prerequisites (including and/or trees), offerings, meeting conflicts, "
            "workload caps, major requirements, and retakes. Use it when the student asks "
            "for a plan, including preferences such as no Friday classes, a lighter term, "
            "or graduating early. Returns plans shaped for validate_plan plus any open "
            "unit-budget notes. Preferences never override validation."
        ),
        "parameters": {
            "type": "object",
            "properties": {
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
                    "description": "Preferred max workload per term under the preferences objective (credits or units)",
                },
                "preferences_text": {
                    "type": "string",
                    "description": "Optional natural-language preferences. Explicit fields above win if both are set.",
                },
            },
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
