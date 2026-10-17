"""Pure planning rules: terms, grades, transcript state, and plan validation.

No file or database access here, so this module is easy to test and reuse.
"""
from __future__ import annotations

import re

import config

# ---------------------------------------------------------------- terms
SEASONS = ["Spring", "Summer", "Fall"]  # chronological order within a calendar year
_TERM_RE = re.compile(r"^\s*(Spring|Summer|Fall)\s+(\d{4})\s*$", re.I)


def parse_term(term: str) -> tuple[int, str]:
    m = _TERM_RE.match(term or "")
    if not m:
        raise ValueError(f"Invalid term {term!r}; use a form like 'Fall 2027'")
    return int(m.group(2)), m.group(1).capitalize()


def term_key(term: str) -> tuple[int, int]:
    year, season = parse_term(term)
    return year, SEASONS.index(season)


def format_term(year: int, season: str) -> str:
    return f"{season} {year}"


def next_term(term: str, include_summer: bool = False) -> str:
    year, season = parse_term(term)
    if season == "Spring":
        return format_term(year, "Summer" if include_summer else "Fall")
    if season == "Summer":
        return format_term(year, "Fall")
    return format_term(year + 1, "Spring")


def planning_start_term(transcript: list[dict]) -> str:
    """First term a plan may use: the term after the student's latest transcript
    term (in-progress included), but never earlier than the term after today's."""
    keys = []
    for row in transcript:
        try:
            keys.append(term_key(row["term"]))
        except ValueError:  # e.g. "AP Exam" or "Transfer"
            continue
    if not keys:
        return config.NEW_STUDENT_START_TERM
    year, idx = max(keys)
    nxt = next_term(format_term(year, SEASONS[idx]))
    floor = next_term(config.CURRENT_TERM)
    return nxt if term_key(nxt) >= term_key(floor) else floor


# ---------------------------------------------------------------- grades
_GRADE_ORDER = ["F", "D-", "D", "D+", "C-", "C", "C+", "B-", "B", "B+", "A-", "A", "A+"]
GRADE_RANK = {g: i for i, g in enumerate(_GRADE_ORDER)}
PASS_THROUGH = {"P", "T"}  # pass / transfer / AP credit: counts toward anything


def passed(grade: str) -> bool:
    return grade in PASS_THROUGH or GRADE_RANK.get(grade, -1) >= GRADE_RANK["D-"]


def meets(grade: str, minimum: str) -> bool:
    return grade in PASS_THROUGH or GRADE_RANK.get(grade, -1) >= GRADE_RANK[minimum]


# ---------------------------------------------------------------- transcript state
SATISFIED_STATES = {"satisfied", "in_progress"}  # in-progress is assumed to be passed


def course_states(transcript, strict_codes, strict_min="C", default_min="D-") -> dict:
    """Collapse all attempts at each course into one state.

    satisfied         a passing grade that meets the minimum for this course
    in_progress       currently enrolled (grade 'IP'); assumed to be passed
    passed_below_min  credit earned, but below the major's minimum grade -> retake needed
    not_passed        only F / W so far
    """
    by_code: dict[str, list[dict]] = {}
    for row in transcript:
        by_code.setdefault(row["course_code"].upper(), []).append(row)
    out = {}
    for code, rows in by_code.items():
        threshold = strict_min if code in strict_codes else default_min
        grades = [r["grade"].upper() for r in rows]
        if any(meets(g, threshold) for g in grades):
            state = "satisfied"
        elif "IP" in grades:
            state = "in_progress"
        elif any(passed(g) for g in grades):
            state = "passed_below_min"
        else:
            state = "not_passed"
        credits = 0
        if state != "not_passed":  # credit counts once per course, however many attempts
            credits = max(r["credits"] for r in rows if passed(r["grade"].upper()) or r["grade"].upper() == "IP")
        out[code] = {"state": state, "credits": credits, "grades": grades}
    return out


# ---------------------------------------------------------------- degree progress
def requirement_progress(major: dict, satisfied: set[str]) -> dict:
    """What is still missing for a major, given a set of satisfied course codes.
    A course counts toward at most one requirement."""
    missing = [c for c in major["required_courses"] if c not in satisfied]
    used = set(major["required_courses"])
    groups = []
    for g in major.get("groups", []):
        available = [c for c in g["options"] if c in satisfied and c not in used]
        picked = available[: g["choose"]]
        used.update(picked)
        groups.append({
            "name": g["name"],
            "choose": g["choose"],
            "completed": picked,
            "still_needed": g["choose"] - len(picked),
            "options_remaining": [c for c in g["options"] if c not in satisfied],
        })
    return {"missing_required": missing, "groups": groups}


def _item_status(state: dict | None) -> str:
    if state is None:
        return "not_fulfilled"
    return {"satisfied": "fulfilled", "in_progress": "in_progress"}.get(state["state"], "not_fulfilled")


def requirement_checklist(major: dict, states: dict, catalog: dict) -> dict:
    """Per-course checklist of a major's requirements: fulfilled / in_progress / not_fulfilled.
    Group slots are filled the same way as requirement_progress (one course counts once)."""

    def item(code):
        st = states.get(code)
        return {"code": code, "title": catalog.get(code, {}).get("title", ""),
                "credits": catalog.get(code, {}).get("credits"), "status": _item_status(st),
                "grade": ", ".join(st["grades"]) if st else "",
                "retake_needed": bool(st and st["state"] == "passed_below_min")}

    required = [item(c) for c in major["required_courses"]]
    used = set(major["required_courses"])
    groups = []
    for g in major.get("groups", []):
        items = [item(c) for c in g["options"]]
        counted = [i for i in items if i["status"] != "not_fulfilled" and i["code"] not in used][: g["choose"]]
        used.update(i["code"] for i in counted)
        counted_codes = {i["code"] for i in counted}
        for i in items:
            i["counts"] = i["code"] in counted_codes
        groups.append({"name": g["name"], "choose": g["choose"], "items": items,
                       "fulfilled": sum(i["status"] == "fulfilled" for i in counted),
                       "in_progress": sum(i["status"] == "in_progress" for i in counted)})
    return {"required": required, "groups": groups}


# ---------------------------------------------------------------- plan validation
ELECTIVE_CODES = {"ELECTIVE", "FREE ELECTIVE", "FREE-ELECTIVE"}
_MAX_MESSAGES = 40
_WEEKDAYS = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _meeting_interval(schedule: dict) -> tuple[set[str], int, int] | None:
    """Return validated meeting days and minute bounds, or None for bad data."""
    days = schedule.get("days")
    if (not isinstance(days, list) or not days
            or not all(isinstance(day, str) and day in _WEEKDAYS for day in days)):
        return None
    start, end = schedule.get("start"), schedule.get("end")
    if (not isinstance(start, str) or not _TIME_RE.fullmatch(start)
            or not isinstance(end, str) or not _TIME_RE.fullmatch(end)):
        return None
    start_minutes = int(start[:2]) * 60 + int(start[3:])
    end_minutes = int(end[:2]) * 60 + int(end[3:])
    if end_minutes <= start_minutes:
        return None
    return set(days), start_minutes, end_minutes


def validate_plan(plan_terms, transcript, major, catalog, offerings, start_term) -> dict:
    """Check a proposed plan against prerequisites, offerings, credit limits and
    the major's requirements. Returns {valid, errors, warnings, summary}."""
    errors: list[str] = []
    warnings: list[str] = []
    strict = set(major.get("min_grade_applies_to", []))
    states = course_states(transcript, strict, major.get("min_grade", "C"))

    def done(code: str) -> bool:
        return states.get(code, {}).get("state") in SATISFIED_STATES

    if not isinstance(plan_terms, list):
        return _result(["'terms' must be a list of {term, courses} objects"], [], {})

    # ---- pass 1: term structure, and when each course is scheduled
    start_key = term_key(start_term)
    parsed = []  # (label, key, season, [(code, credits_override)])
    prev_key = None
    planned_in: dict[str, tuple] = {}
    for t in plan_terms:
        label = str(t.get("term", "")).strip() if isinstance(t, dict) else ""
        try:
            key = term_key(label)
        except ValueError as e:
            errors.append(str(e))
            continue
        season = parse_term(label)[1]
        if prev_key is not None and key <= prev_key:
            errors.append(f"{label}: terms must be listed in chronological order with no repeats")
        prev_key = key if prev_key is None else max(prev_key, key)
        if key < start_key:
            errors.append(f"{label}: is before the first plannable term ({start_term})")
        items = []
        for c in t.get("courses") or []:
            code = str(c.get("code", "")).strip().upper()
            items.append((code, c.get("credits")))
            if code not in ELECTIVE_CODES:
                if code in planned_in:
                    errors.append(f"{label}: {code} is scheduled more than once")
                else:
                    planned_in[code] = key
        parsed.append((label, key, season, items))

    if parsed and parsed[0][1] > start_key:
        warnings.append(f"Plan starts in {parsed[0][0]}, but {start_term} is the next available term")

    # ---- pass 2: per-course and per-term checks
    elective_credits = 0
    term_credits: dict[str, int] = {}
    for idx, (label, key, season, items) in enumerate(parsed):
        total = 0
        scheduled_meetings = []
        if not items:
            warnings.append(f"{label}: term has no courses")
        for code, credits_override in items:
            if code in ELECTIVE_CODES:
                try:
                    cr = int(credits_override or 3)
                except (TypeError, ValueError):
                    cr = 0
                if not 1 <= cr <= 6:
                    errors.append(f"{label}: ELECTIVE placeholder needs credits between 1 and 6")
                    continue
                elective_credits += cr
                total += cr
                continue
            course = catalog.get(code)
            if course is None:
                errors.append(f"{label}: unknown course {code}")
                continue
            total += course["credits"]
            state = states.get(code, {}).get("state")
            if state in SATISFIED_STATES:
                label_state = "already completed" if state == "satisfied" else "currently in progress"
                errors.append(f"{label}: {code} is {label_state}; remove it")
            offered = offerings.get(code)
            if offered is None:
                errors.append(f"{label}: no offering information for {code}")
            elif season not in offered["terms"]:
                errors.append(f"{label}: {code} is not offered in {season} (offered: {', '.join(offered['terms']) or 'never'})")
            else:
                schedule = offered.get("schedule", {}).get(season)
                meeting = _meeting_interval(schedule) if isinstance(schedule, dict) else None
                if meeting is None:
                    errors.append(f"{label}: no valid {season} meeting days and time for {code}")
                else:
                    days, start, end = meeting
                    for other_code, other_days, other_start, other_end in scheduled_meetings:
                        if days & other_days and start < other_end and other_start < end:
                            errors.append(
                                f"{label}: {code} overlaps with {other_code} "
                                f"({', '.join(sorted(days & other_days))})"
                            )
                    scheduled_meetings.append((code, days, start, end))
            for prereq in course.get("prereqs", []):
                scheduled_earlier = prereq in planned_in and planned_in[prereq] < key
                if not (done(prereq) or scheduled_earlier):
                    errors.append(f"{label}: {code} requires {prereq}, which is not completed or scheduled in an earlier term")
        term_credits[label] = total
        if total > config.MAX_CREDITS_PER_TERM:
            errors.append(f"{label}: {total} credits exceeds the {config.MAX_CREDITS_PER_TERM}-credit limit")
        if season == "Summer" and total > config.MAX_SUMMER_CREDITS:
            errors.append(f"{label}: {total} credits exceeds the {config.MAX_SUMMER_CREDITS}-credit summer limit")
        is_last = idx == len(parsed) - 1
        if season != "Summer" and items and total < config.MIN_CREDITS_PER_TERM and not is_last:
            warnings.append(f"{label}: {total} credits is below full-time ({config.MIN_CREDITS_PER_TERM})")

    # ---- degree requirements after the plan
    satisfied_after = {c for c in states if done(c)} | set(planned_in)
    progress = requirement_progress(major, satisfied_after)
    for code in progress["missing_required"]:
        title = catalog.get(code, {}).get("title", "")
        errors.append(f"Requirement not met: {code} {title} is required but not completed or scheduled".replace("  ", " "))
    for g in progress["groups"]:
        if g["still_needed"] > 0:
            errors.append(f"Requirement not met: {g['name']} needs {g['still_needed']} more course(s) from {', '.join(g['options_remaining'])}")

    credit_by_code = {c: s["credits"] for c, s in states.items()}
    for code in planned_in:
        if code in catalog:
            credit_by_code[code] = max(credit_by_code.get(code, 0), catalog[code]["credits"])
    total_after = sum(credit_by_code.values()) + elective_credits
    needed = major["total_credits"]
    if total_after < needed:
        errors.append(f"Total credits would be {total_after}, but {needed} are required ({needed - total_after} short); add courses or ELECTIVE placeholders")
    elif total_after - needed >= 4:
        warnings.append(f"Plan reaches {total_after} credits, {total_after - needed} more than the {needed} required")

    non_empty = [label for label, _, _, items in parsed if items]
    summary = {
        "credits_after_plan": total_after,
        "credits_required": needed,
        "credits_by_term": term_credits,
        "projected_graduation_term": non_empty[-1] if non_empty and not errors else None,
        "assumes_in_progress_passed": sorted(c for c, s in states.items() if s["state"] == "in_progress"),
    }
    return _result(errors, warnings, summary)


def _result(errors, warnings, summary) -> dict:
    return {
        "valid": not errors,
        "errors": errors[:_MAX_MESSAGES],
        "warnings": warnings[:_MAX_MESSAGES],
        "summary": summary,
    }
