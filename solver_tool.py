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
_LIGHTER_RE = re.compile(r"\blighter\b|\blight(?:er|est)?\b|\blight\b", re.I)
_EXPLICIT_TERM_RE = re.compile(r"\b(spring|summer|fall)\s+(20\d{2})\b", re.I)
_RELATIVE_TERM_RE = re.compile(
    r"\b(freshman|first[- ]year|sophomore|junior|senior)\s+(spring|summer|fall)\b",
    re.I,
)
_NEXT_THIS_RE = re.compile(r"\b(next|this|following)\s+(spring|summer|fall)\b", re.I)
_CAP_RE = re.compile(
    r"\b(?:max(?:imum)?|at most|no more than|cap(?:ped)?(?:\s+at)?)\s+(\d+)\s*(?:units?|credits?|cr)?"
    r"\s+(?:in|during|for)\s+"
    r"((?:freshman|first[- ]year|sophomore|junior|senior|next|this|following)\s+(?:spring|summer|fall)"
    r"|(?:spring|summer|fall)\s+20\d{2})",
    re.I,
)
_STANDINGS = ("freshman", "sophomore", "junior", "senior")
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
                        "description": (
                            "Term to keep light. Pass a relative label such as 'junior spring' or 'next fall', "
                            "or an absolute label copied from the term list in the user message ('Spring 2028'). "
                            "The server resolves relative labels. Do not guess the year."
                        ),
                    },
                    "term_caps": {
                        "type": "object",
                        "additionalProperties": {"type": "integer"},
                        "description": (
                            f"Hard maximum {unit} for specific terms. Keys are absolute labels ('Spring 2028') "
                            "or relative labels ('junior spring', 'next fall'). Values are the max for that term only. "
                            f"Use this when the student says 'max N {unit} in <term>'. This is not prefer_max_credits."
                        ),
                    },
                    "prefer_max_credits": {
                        "type": "integer",
                        "description": (
                            f"Soft target for every term under the preferences objective, in {unit}. "
                            "A single-term maximum belongs in term_caps, not here."
                        ),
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


def _standing_offset(name: str) -> int:
    key = name.lower().replace(" ", "-")
    if key == "first-year":
        return 0
    return _STANDING_OFFSET.get(key, _STANDING_OFFSET.get(name.lower(), 0))


def _standing_term(entry: int, standing: str, season: str) -> str:
    """Fall of year 0 is freshman fall. Spring of that year is the following calendar year."""
    offset = _standing_offset(standing)
    season = season.capitalize()
    if season == "Fall":
        return f"Fall {entry + offset}"
    return f"{season} {entry + offset + 1}"


def _season_on_or_after(start_term: str, season: str, *, skip_if_same: bool) -> str:
    """First term of `season` at or after `start_term`.

    When the start term is already that season and skip_if_same is set, use the next year.
    'this fall' does not skip. 'next fall' skips when planning already starts in the fall.
    """
    year, start_season = rules.parse_term(start_term)
    season = season.capitalize()
    if start_season == season and not skip_if_same:
        return f"{season} {year}"
    cursor = start_term
    if start_season == season and skip_if_same:
        cursor = rules.next_term(start_term)
    for _ in range(6):
        cursor_year, cursor_season = rules.parse_term(cursor)
        if cursor_season == season and rules.term_key(cursor) >= rules.term_key(start_term):
            if skip_if_same and cursor == start_term:
                cursor = rules.next_term(cursor)
                continue
            return f"{season} {cursor_year}"
        cursor = rules.next_term(cursor, include_summer=True)
    return f"{season} {year + 1}"


def resolve_term_label(text: str, transcript: list[dict] | None, start_term: str) -> str | None:
    """Resolve one term phrase: 'junior spring', 'next fall', or 'Spring 2028'."""
    raw = (text or "").strip()
    if not raw:
        return None
    entry = _entry_year(transcript or [], start_term)
    standing = _RELATIVE_TERM_RE.search(raw)
    if standing:
        return _standing_term(entry, standing.group(1), standing.group(2))
    pointer = _NEXT_THIS_RE.search(raw)
    if pointer:
        kind, season = pointer.group(1).lower(), pointer.group(2)
        skip = kind in {"next", "following"}
        return _season_on_or_after(start_term, season, skip_if_same=skip)
    explicit = _EXPLICIT_TERM_RE.search(raw)
    if explicit:
        return f"{explicit.group(1).capitalize()} {explicit.group(2)}"
    return None


def resolve_light_term(text: str, transcript: list[dict], start_term: str) -> str | None:
    """Map a light-term request onto an absolute term.

    A standing or next/this phrase wins over a calendar year in the same sentence,
    so 'junior spring' is not replaced by a guessed year.
    """
    relative = _RELATIVE_TERM_RE.search(text or "") or _NEXT_THIS_RE.search(text or "")
    if relative:
        return resolve_term_label(relative.group(0), transcript, start_term)
    return resolve_term_label(text or "", transcript, start_term)


def term_guide(transcript: list[dict], start_term: str, count: int = 8) -> list[tuple[str, str]]:
    """Upcoming fall/spring terms at or after the planning start, with class-year labels."""
    entry = _entry_year(transcript, start_term)
    start_key = rules.term_key(start_term)
    rows: list[tuple[str, str]] = []
    for offset in range(6):
        standing = _STANDINGS[offset] if offset < len(_STANDINGS) else f"year {offset + 1}"
        for season, year in (("Fall", entry + offset), ("Spring", entry + offset + 1)):
            label = f"{season} {year}"
            if rules.term_key(label) < start_key:
                continue
            rows.append((label, f"{standing} {season.lower()}"))
            if len(rows) >= count:
                return rows
    return rows


def format_term_guide(transcript: list[dict], start_term: str) -> str:
    entry = _entry_year(transcript, start_term)
    lines = [
        f"Planning start: {start_term}.",
        f"Class standing is counted from Fall {entry} as freshman fall.",
        "Upcoming terms, with the labels the solver accepts:",
    ]
    for label, name in term_guide(transcript, start_term):
        lines.append(f"- {label} = {name}")
    lines.append(
        "Pass these words for a relative request ('junior spring', 'next fall', 'this spring'). "
        "The server turns them into a term. Do not calculate the year yourself."
    )
    return "\n".join(lines)


def _caps_from_text(text: str, transcript: list[dict], start_term: str) -> dict[str, int]:
    caps: dict[str, int] = {}
    for match in _CAP_RE.finditer(text or ""):
        label = resolve_term_label(match.group(2), transcript, start_term)
        if label:
            caps[label] = int(match.group(1))
    return caps


def _resolved_caps(raw_caps, transcript: list[dict], start_term: str) -> dict[str, int]:
    if not isinstance(raw_caps, dict):
        return {}
    resolved: dict[str, int] = {}
    for key, value in raw_caps.items():
        if value is None:
            continue
        label = resolve_term_label(str(key), transcript, start_term)
        if label:
            resolved[label] = int(value)
    return resolved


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
    caps = _caps_from_text(raw, transcript or [], start_term or "Fall 2027")
    if caps:
        prefs["term_caps"] = caps
        prefs.setdefault("objective", "preferences")
    return prefs


def finalize_preferences(raw: dict | None, transcript: list[dict], start_term: str) -> dict:
    """Merge model arguments with phrases resolved from the student's words.

    A relative phrase in preferences_text ('junior spring', 'next fall') overrides an
    absolute light_term the model guessed. A 'max N in <term>' phrase becomes term_caps
    and overrides caps the model attached to a different year.
    """
    raw = dict(raw or {})
    text = raw.pop("preferences_text", None)
    parsed = preferences_from_text(text, transcript, start_term) if text else {}
    explicit = {key: value for key, value in raw.items() if value is not None}
    merged = {**parsed, **explicit}
    if text and (_RELATIVE_TERM_RE.search(text) or _NEXT_THIS_RE.search(text)) and _LIGHTER_RE.search(text):
        light = resolve_light_term(text, transcript, start_term)
        if light:
            merged["light_term"] = light
            merged.setdefault("objective", "preferences")
    elif merged.get("light_term"):
        resolved = resolve_term_label(str(merged["light_term"]), transcript, start_term)
        if resolved:
            merged["light_term"] = resolved
    text_caps = _caps_from_text(text or "", transcript, start_term)
    if text_caps:
        merged["term_caps"] = text_caps
    else:
        resolved_caps = _resolved_caps(merged.get("term_caps"), transcript, start_term)
        if resolved_caps:
            merged["term_caps"] = resolved_caps
        else:
            merged.pop("term_caps", None)
    return merged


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
    merged = finalize_preferences(preferences, transcript, start)
    opts = SolveOptions(
        objective=str(merged.get("objective") or "fastest"),
        num_plans=int(merged.get("num_plans") or 2),
        include_summer=bool(merged.get("include_summer", False)),
        avoid_friday=bool(merged.get("avoid_friday", False)),
        friday_hard=bool(merged.get("friday_hard", False)),
        light_term=merged.get("light_term"),
        prefer_max_credits=merged.get("prefer_max_credits"),
        min_assignment_distance=merged.get("min_assignment_distance"),
        term_caps=merged.get("term_caps"),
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
            "workload_after_plan": summary.get("workload_after_plan", summary.get("units_after_plan", summary.get("credits_after_plan"))),
            "workload_required": summary.get("workload_required", summary.get("units_required", summary.get("credits_required"))),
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
