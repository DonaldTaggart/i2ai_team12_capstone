"""Pure planning rules: terms, grades, transcript state, and plan validation.

No file or database access here, so this module is easy to test and reuse.
"""
from __future__ import annotations

import math
import re

import config

# ---------------------------------------------------------------- prerequisites
def prereqs_as_tree(prereqs):
    """Normalize a flat list (= AND), a leaf string, or an and/or tree.

    Operators are `and` and `or`. Leaves are course-code strings.
    """
    if prereqs is None or prereqs == [] or prereqs == {}:
        return None
    if isinstance(prereqs, str):
        return prereqs
    if isinstance(prereqs, list):
        if len(prereqs) == 1:
            item = prereqs[0]
            return item if isinstance(item, dict) else {"and": [item]}
        return {"and": list(prereqs)}
    if isinstance(prereqs, dict):
        return prereqs
    raise TypeError(f"Unsupported prereqs shape: {type(prereqs)!r}")


def iter_prereq_leaves(tree) -> list[str]:
    if tree is None:
        return []
    if isinstance(tree, str):
        return [tree]
    if isinstance(tree, list):
        out: list[str] = []
        for item in tree:
            out.extend(iter_prereq_leaves(item))
        return out
    if isinstance(tree, dict):
        out = []
        for key in ("and", "or"):
            if key in tree:
                out.extend(iter_prereq_leaves(tree[key]))
        return out
    return []


def format_prereq(tree) -> str:
    if isinstance(tree, str):
        return tree
    if isinstance(tree, list):
        return " AND ".join(format_prereq(item) for item in tree)
    if isinstance(tree, dict) and "and" in tree:
        inner = " AND ".join(format_prereq(item) for item in tree["and"])
        return f"({inner})" if len(tree["and"]) > 1 else inner
    if isinstance(tree, dict) and "or" in tree:
        inner = " OR ".join(format_prereq(item) for item in tree["or"])
        return f"({inner})" if len(tree["or"]) > 1 else inner
    return str(tree)


def prereq_met(tree, is_met) -> bool:
    """True when `is_met(code)` satisfies the tree. Unknown structure is treated as met."""
    if tree is None:
        return True
    if isinstance(tree, str):
        return bool(is_met(tree))
    if isinstance(tree, list):
        return all(prereq_met(item, is_met) for item in tree)
    if isinstance(tree, dict) and "and" in tree:
        return all(prereq_met(item, is_met) for item in tree["and"])
    if isinstance(tree, dict) and "or" in tree:
        return any(prereq_met(item, is_met) for item in tree["or"])
    return True


def prereq_failure_labels(tree, is_met) -> list[str]:
    """Labels for an unmet tree. A flat AND lists each missing course (mock messages)."""
    if tree is None or prereq_met(tree, is_met):
        return []
    if isinstance(tree, str):
        return [tree]
    if isinstance(tree, list) or (isinstance(tree, dict) and "and" in tree and "or" not in tree):
        children = tree if isinstance(tree, list) else tree["and"]
        labels: list[str] = []
        for item in children:
            labels.extend(prereq_failure_labels(item, is_met))
        return labels or [format_prereq(tree)]
    return [format_prereq(tree)]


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


# A standard bachelor's degree is eight Fall/Spring semesters. Summer does not count.
STANDARD_DEGREE_TERMS = 8
PACE_RULE = (
    "A standard degree is 8 Fall/Spring semesters. After N completed semesters, "
    "the pace is N/8 of the degree total. Units already earned, plus units in progress "
    "this term, are compared with that number. The current term's own share is not "
    "required until the term ends. On track means that total meets the pace. Behind "
    "means it is short, and the expected graduation moves back by the number of full "
    "terms needed to catch up."
)


def _valid_term(term: str) -> bool:
    try:
        parse_term(term)
    except ValueError:
        return False
    return True


def completed_fall_spring_terms(entry_term: str, current_term: str) -> int:
    """Fall/Spring terms from entry up to, but not including, the current term."""
    if not _valid_term(entry_term) or not _valid_term(current_term):
        return 0
    if term_key(entry_term) >= term_key(current_term):
        return 0
    count = 0
    cur = entry_term
    for _ in range(40):
        if term_key(cur) >= term_key(current_term):
            break
        if parse_term(cur)[1] != "Summer":
            count += 1
        cur = next_term(cur, include_summer=False)
    return count


def nth_fall_spring(start: str, n: int) -> str:
    """The n-th Fall/Spring term, counting `start` as 1 when it is not Summer."""
    if not _valid_term(start):
        raise ValueError(f"Invalid term {start!r}")
    cur = start
    if parse_term(cur)[1] == "Summer":
        cur = next_term(cur, include_summer=False)
    steps = max(1, int(n)) - 1
    for _ in range(steps):
        cur = next_term(cur, include_summer=False)
    return cur


def workload_totals(states: dict) -> dict:
    """Split transcript state into earned units and units still in progress."""
    earned = 0
    in_progress = 0
    for state in states.values():
        amount = int(state.get("credits") or 0)
        if state.get("state") == "satisfied":
            earned += amount
        elif state.get("state") == "in_progress":
            in_progress += amount
    return {"earned": earned, "in_progress": in_progress}


def degree_pace(entry_term: str, current_term: str, earned: int, degree_total: int,
                in_progress: int = 0, standard_terms: int = STANDARD_DEGREE_TERMS,
                unit_name: str = "units") -> dict:
    """Say whether earned + in-progress workload is keeping a standard 8-semester pace.

    The current term is still open, so its own 1/8 share is not due yet. In-progress
    units do count toward the pace through the last completed semester.
    """
    earned = max(0, int(earned or 0))
    in_progress = max(0, int(in_progress or 0))
    degree_total = max(0, int(degree_total or 0))
    standard_terms = max(1, int(standard_terms or STANDARD_DEGREE_TERMS))
    completed = completed_fall_spring_terms(entry_term, current_term)
    term_share = degree_total // standard_terms if degree_total else 0
    expected = (degree_total * completed) // standard_terms if degree_total else 0
    counted = earned + in_progress
    if completed <= 0 or counted >= expected:
        status = "on_track"
    else:
        status = "behind"
    if completed > 0 and term_share and counted >= expected + term_share:
        status = "ahead"
    labels = {"on_track": "On track", "ahead": "Ahead", "behind": "Behind"}
    if status == "behind" and term_share:
        extra = math.ceil((expected - counted) / term_share)
    else:
        extra = 0
    graduation = None
    nxt = None
    if _valid_term(entry_term):
        graduation = nth_fall_spring(entry_term, standard_terms + extra)
    if _valid_term(current_term) and _valid_term(entry_term) and term_key(entry_term) > term_key(current_term):
        nxt = entry_term
    elif _valid_term(current_term):
        nxt = next_term(current_term, include_summer=False)
    unit = unit_name or "units"
    if completed <= 0:
        summary = f"No completed semester yet, so the first term starts the {standard_terms}-semester plan."
    elif in_progress:
        summary = (
            f"Expected ~{expected} {unit} after {completed} semesters; "
            f"you have {earned} earned and {in_progress} in progress."
        )
    else:
        summary = f"Expected ~{expected} {unit} after {completed} semesters; you have {earned}."
    return {
        "status": status,
        "label": labels[status],
        "earned": earned,
        "in_progress": in_progress,
        "counted": counted,
        "expected": expected,
        "degree_total": degree_total,
        "completed_terms": completed,
        "standard_terms": standard_terms,
        "term_share": term_share,
        "extra_terms": extra,
        "expected_graduation": graduation,
        "next_term": nxt,
        "rule": PACE_RULE,
        "summary": summary,
    }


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
    limits = config.workload()
    unit = limits["name"]
    strict = set(major.get("min_grade_applies_to", []))
    states = course_states(transcript, strict, major.get("min_grade", "C"))

    def done(code: str) -> bool:
        return states.get(code, {}).get("state") in SATISFIED_STATES

    if not isinstance(plan_terms, list):
        return _result(["'terms' must be a list of {term, courses} objects"], [], {})

    # ---- pass 1: term structure, and when each course is scheduled
    start_key = term_key(start_term)
    parsed = []  # (label, key, season, [(code, credits_override, units_override)])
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
            items.append((code, c.get("credits"), c.get("units")))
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
        for code, credits_override, units_override in items:
            if code in ELECTIVE_CODES:
                raw_amount = units_override if limits["name"] == "units" and units_override is not None else credits_override
                try:
                    fallback = limits.get("elective_default", 9 if unit == "units" else 3)
                    cr = int(raw_amount if raw_amount not in (None, "") else fallback)
                except (TypeError, ValueError):
                    cr = 0
                if not limits["elective_min"] <= cr <= limits["elective_max"]:
                    errors.append(
                        f"{label}: ELECTIVE placeholder needs {unit} between "
                        f"{limits['elective_min']} and {limits['elective_max']}"
                    )
                    continue
                elective_credits += cr
                total += cr
                continue
            course = catalog.get(code)
            if course is None:
                errors.append(f"{label}: unknown course {code}")
                continue
            total += config.course_amount(course)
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
                    if offered.get("undated_ok"):
                        warnings.append(
                            f"{label}: {code} is offered in {season} but has no dated meeting; overlap was not checked"
                        )
                    else:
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
            tree = prereqs_as_tree(course.get("prereqs"))
            unknown_prereqs: list[str] = []

            def _prereq_done(pre: str, _unknown=unknown_prereqs) -> bool:
                if pre not in catalog and not done(pre) and not (pre in planned_in and planned_in[pre] < key):
                    if pre not in _unknown:
                        _unknown.append(pre)
                    return True  # not in this catalog; do not block the plan
                scheduled_earlier = pre in planned_in and planned_in[pre] < key
                return done(pre) or scheduled_earlier

            for prereq in prereq_failure_labels(tree, _prereq_done):
                errors.append(
                    f"{label}: {code} requires {prereq}, which is not completed or scheduled in an earlier term"
                )
            for pre in unknown_prereqs:
                warnings.append(
                    f"{label}: {code} lists prerequisite {pre}, which is not in the catalog; not enforced"
                )
        term_credits[label] = total
        if total > limits["max_per_term"]:
            if unit == "credits":
                errors.append(f"{label}: {total} credits exceeds the {limits['max_per_term']}-credit limit")
            else:
                errors.append(f"{label}: {total} units exceeds the {limits['max_per_term']}-unit limit")
        if season == "Summer" and total > limits["max_summer"]:
            if unit == "credits":
                errors.append(f"{label}: {total} credits exceeds the {limits['max_summer']}-credit summer limit")
            else:
                errors.append(f"{label}: {total} units exceeds the {limits['max_summer']}-unit summer limit")
        is_last = idx == len(parsed) - 1
        if season != "Summer" and items and total < limits["min_per_term"]:
            if not is_last:
                warnings.append(f"{label}: {total} {unit} is below full-time ({limits['min_per_term']})")
            elif unit == "units":
                # CMU expects associate-dean permission to drop below 36. The planner
                # allows a short final term and surfaces that as a warning.
                warnings.append(
                    f"{label}: {total} units is below the full-time minimum ({limits['min_per_term']}); "
                    "a short final term needs associate dean permission"
                )

    # ---- degree requirements after the plan
    satisfied_after = {c for c in states if done(c)} | set(planned_in)
    progress = requirement_progress(major, satisfied_after)
    for code in progress["missing_required"]:
        title = catalog.get(code, {}).get("title", "")
        errors.append(f"Requirement not met: {code} {title} is required but not completed or scheduled".replace("  ", " "))
    for g in progress["groups"]:
        if g["still_needed"] > 0:
            remaining = g["options_remaining"]
            shown = remaining[:12]
            extra = len(remaining) - len(shown)
            suffix = f" (+{extra} more)" if extra else ""
            errors.append(
                f"Requirement not met: {g['name']} needs {g['still_needed']} more course(s) "
                f"from {', '.join(shown)}{suffix}"
            )

    credit_by_code = {c: s["credits"] for c, s in states.items()}
    for code in planned_in:
        if code in catalog:
            credit_by_code[code] = max(credit_by_code.get(code, 0), config.course_amount(catalog[code]))
    total_after = sum(credit_by_code.values()) + elective_credits
    needed = config.graduation_total(major)
    budget_units = sum(int(b.get("units") or 0) for b in major.get("unit_budgets") or [])
    if budget_units and elective_credits < budget_units:
        errors.append(
            f"Open unit budgets need {budget_units} {unit} of ELECTIVE placeholders "
            f"({elective_credits} scheduled)"
        )
    if total_after < needed:
        if unit == "credits":
            errors.append(
                f"Total credits would be {total_after}, but {needed} are required "
                f"({needed - total_after} short); add courses or ELECTIVE placeholders"
            )
        else:
            errors.append(
                f"Total units would be {total_after}, but {needed} are required "
                f"({needed - total_after} short); add courses or ELECTIVE placeholders"
            )
    elif total_after - needed >= limits["overage_warn"]:
        warnings.append(
            f"Plan reaches {total_after} {unit}, {total_after - needed} more than the {needed} required"
        )

    non_empty = [label for label, _, _, items in parsed if items]
    summary = {
        "unit_name": unit,
        "workload_after_plan": total_after,
        "workload_required": needed,
        "workload_by_term": term_credits,
        "projected_graduation_term": non_empty[-1] if non_empty and not errors else None,
        "assumes_in_progress_passed": sorted(c for c, s in states.items() if s["state"] == "in_progress"),
        "open_unit_budgets": [
            {"name": b.get("name", ""), "units": int(b.get("units") or 0)}
            for b in major.get("unit_budgets") or []
        ],
        "planner_notes": list(major.get("planner_notes") or []),
    }
    if unit == "units":
        summary["units_after_plan"] = total_after
        summary["units_required"] = needed
        summary["units_by_term"] = term_credits
    else:
        summary["credits_after_plan"] = total_after
        summary["credits_required"] = needed
        summary["credits_by_term"] = term_credits
    return _result(errors, warnings, summary)


def _result(errors, warnings, summary) -> dict:
    return {
        "valid": not errors,
        "errors": errors[:_MAX_MESSAGES],
        "warnings": warnings[:_MAX_MESSAGES],
        "summary": summary,
    }
