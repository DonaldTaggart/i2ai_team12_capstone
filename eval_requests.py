"""Two checks on Quinn Harper. No live model call.

1. A fixed sentence becomes one constraint object.
2. CP-SAT, given that object, returns a plan that passes degree checks and keeps the constraint.

The degree-rule table in eval_system.py does not use these sentences.
"""
from __future__ import annotations

import json
import os

import data_access as da
import rules
from datasets import load_cmu_catalog, load_cmu_majors, load_cmu_offerings
from gen_cmu_students import OUT_DIR
from solver import SolveOptions, _friday_codes, solve_schedule
from solver_tool import finalize_preferences

STUDENT = "syn_cmu_ai_soph"
JUNIOR_SPRING = "Spring 2028"
NEXT_FALL = "Fall 2027"
FASTEST_NO_SUMMER = "Spring 2029"


def load_quinn():
    os.environ["PLANNER_DATASET"] = "cmu"
    catalog = load_cmu_catalog()
    majors = load_cmu_majors()
    offerings = load_cmu_offerings()
    manifest = json.loads((OUT_DIR / "students_manifest.json").read_text())
    student = next(item for item in manifest["students"] if item["id"] == STUDENT)
    transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
    start = rules.planning_start_term(transcript)
    return transcript, majors[student["major"]], catalog, offerings, start


def _cases() -> list[dict]:
    wrong_year = {
        "light_term": "Spring 2029",
        "term_caps": {"Spring 2029": 45},
        "light_priority": "above_graduation",
        "allow_delay_terms": 1,
        "prefer_max_credits": 45,
    }
    on_time_flag = {
        "friday_priority": "above_graduation",
        "allow_delay_terms": 1,
    }
    return [
        {
            "name": "Soft avoid Friday",
            "sentence": "Please no Friday classes",
            "model": {},
            "expect": {
                "objective": "preferences",
                "avoid_friday": True,
                "friday_strength": "medium",
            },
            "forbid": {"friday_priority": "above_graduation", "friday_hard": True},
            "no_delay": True,
            "solve": "friday_soft",
        },
        {
            "name": "Hard avoid Friday",
            "sentence": "No Friday classes at all",
            "model": {},
            "expect": {"friday_hard": True, "avoid_friday": True, "objective": "preferences"},
            "forbid": {"friday_priority": "above_graduation"},
            "no_delay": True,
            "solve": "friday_hard",
        },
        {
            "name": "Soft Tuesday/Thursday afternoon",
            "sentence": "Avoid Tuesday/Thursday afternoon classes",
            "model": {},
            "expect": {
                "objective": "preferences",
                "avoid_windows": [{
                    "days": ["Tue", "Thu"], "start": "12:00", "end": "17:00", "hard": False,
                }],
            },
            "forbid": {"avoid_friday": True},
            "no_delay": True,
            "solve": "afternoon",
        },
        {
            "name": "Hard Tuesday/Thursday afternoon",
            "sentence": "Never schedule Tuesday or Thursday afternoon classes",
            "model": {},
            "expect": {
                "avoid_windows": [{
                    "days": ["Tue", "Thu"], "start": "12:00", "end": "17:00", "hard": True,
                }],
            },
            "no_delay": True,
            "solve": "afternoon",
        },
        {
            "name": "Soft Tuesday/Thursday morning",
            "sentence": "Avoid Tuesday/Thursday morning classes",
            "model": {},
            "expect": {
                "avoid_windows": [{
                    "days": ["Tue", "Thu"], "start": "08:00", "end": "12:00", "hard": False,
                }],
                "window_strength": "medium",
            },
            "no_delay": True,
        },
        {
            "name": "Graduate early",
            "sentence": "I want to graduate early",
            "model": {},
            "expect": {"objective": "fastest", "include_summer": True},
            "no_delay": True,
            "solve": "early",
        },
        {
            "name": "Lighter junior spring",
            "sentence": "Keep a lighter junior spring",
            "model": {},
            "expect": {
                "objective": "preferences",
                "light_term": JUNIOR_SPRING,
                "light_strength": "medium",
            },
            "forbid": {"light_priority": "above_graduation"},
            "no_delay": True,
            "solve": "light_medium",
        },
        {
            "name": "A bit lighter",
            "sentence": "Keep a bit lighter junior spring if possible",
            "model": {},
            "expect": {"light_term": JUNIOR_SPRING, "light_strength": "low"},
            "forbid": {"light_priority": "above_graduation"},
            "no_delay": True,
        },
        {
            "name": "Really need lighter",
            "sentence": "I really need a lighter junior spring",
            "model": {},
            "expect": {"light_term": JUNIOR_SPRING, "light_strength": "high"},
            "forbid": {"light_priority": "above_graduation"},
            "no_delay": True,
            "solve": "light_high",
        },
        {
            "name": "Lighter next fall",
            "sentence": "Keep next fall lighter",
            "model": {},
            "expect": {"light_term": NEXT_FALL, "light_strength": "medium"},
            "forbid": {"light_priority": "above_graduation"},
            "no_delay": True,
            "solve": "light_next_fall",
        },
        {
            "name": "Delay is worth a lighter junior spring",
            "sentence": "I'd rather graduate a term later than have a heavy junior spring",
            "model": {},
            "expect": {
                "light_term": JUNIOR_SPRING,
                "light_priority": "above_graduation",
                "allow_delay_terms": 1,
            },
            "solve": "light_tradeoff",
        },
        {
            "name": "On time matters more than Fridays",
            "sentence": "Graduating on time matters more than avoiding Fridays",
            "model": on_time_flag,
            "expect": {"avoid_friday": True, "objective": "preferences"},
            "forbid": {"friday_priority": "above_graduation"},
            "no_delay": True,
        },
        {
            "name": "Guessed year is overridden",
            "sentence": "Keep a lighter junior spring, max 45 units in junior spring",
            "model": wrong_year,
            "expect": {
                "light_term": JUNIOR_SPRING,
                "term_caps": {JUNIOR_SPRING: 45},
                "prefer_max_credits": 45,
            },
            "forbid": {"light_priority": "above_graduation"},
            "no_delay": True,
            "solve": "cap_and_light",
        },
        {
            "name": "Cap next fall",
            "sentence": "max 36 units in next fall",
            "model": {},
            "expect": {"term_caps": {NEXT_FALL: 36}, "objective": "preferences"},
            "no_delay": True,
        },
        {
            "name": "Graduate by Spring 2029",
            "sentence": "must graduate by Spring 2029",
            "model": {},
            "expect": {"graduate_by": "Spring 2029", "objective": "preferences"},
            "no_delay": True,
            "solve": "graduate_by",
        },
    ]


def _merged(case, transcript, start):
    raw = dict(case.get("model") or {})
    raw["preferences_text"] = case["sentence"]
    return finalize_preferences(raw, transcript, start)


def _problems(merged, case) -> list[str]:
    problems = []
    for key, wanted in case.get("expect", {}).items():
        if merged.get(key) != wanted:
            problems.append(f"{key}={merged.get(key)!r}, expected {wanted!r}")
    for key, banned in case.get("forbid", {}).items():
        if merged.get(key) == banned:
            problems.append(f"{key} is {banned!r}")
    if case.get("no_delay") and merged.get("allow_delay_terms"):
        problems.append(f"allow_delay_terms={merged.get('allow_delay_terms')!r}")
    return problems


def translation_rows(transcript, start) -> list[dict]:
    rows = []
    for case in _cases():
        merged = _merged(case, transcript, start)
        problems = _problems(merged, case)
        rows.append({
            "name": case["name"],
            "sentence": case["sentence"],
            "model_input": dict(case.get("model") or {}),
            "expected": dict(case.get("expect") or {}),
            "forbidden": dict(case.get("forbid") or {}),
            "no_delay": bool(case.get("no_delay")),
            "parsed_output": merged,
            "ok": not problems,
            "problems": problems,
            "constraint": {key: merged.get(key) for key in case.get("expect", {})},
        })
        mark = "OK" if not problems else "BAD"
        print(f"{mark:4} translate {case['name']}")
    return rows


def _options(merged) -> SolveOptions:
    return SolveOptions(
        objective=str(merged.get("objective") or "fastest"),
        num_plans=1,
        include_summer=bool(merged.get("include_summer", False)),
        avoid_friday=bool(merged.get("avoid_friday", False)),
        friday_hard=bool(merged.get("friday_hard", False)),
        friday_strength=str(merged.get("friday_strength") or "medium"),
        friday_priority=str(merged.get("friday_priority") or "default"),
        avoid_windows=tuple(merged.get("avoid_windows") or ()),
        window_strength=str(merged.get("window_strength") or "medium"),
        light_term=merged.get("light_term"),
        light_strength=str(merged.get("light_strength") or "medium"),
        light_priority=str(merged.get("light_priority") or "default"),
        allow_delay_terms=int(merged.get("allow_delay_terms") or 0),
        graduate_by=merged.get("graduate_by"),
        prefer_max_credits=merged.get("prefer_max_credits"),
        term_caps=merged.get("term_caps"),
        time_limit_s=20,
    )


def _goal(result, kind):
    return next((item for item in (result.meta.get("goals") or []) if item.get("kind") == kind), None)


def _codes(plan) -> list[str]:
    return [course["code"] for term in plan for course in term["courses"]]


def _term_units(plan, label, catalog) -> int | None:
    for term in plan:
        if term["term"] != label:
            continue
        total = 0
        for course in term["courses"]:
            if course.get("code") == "ELECTIVE":
                total += int(course.get("units") or 0)
            else:
                total += int(catalog[course["code"]].get("units") or 0)
        return total
    return None


def _valid_plan(result, verdict):
    if not result.feasible or not result.plans:
        return False, result.diagnosis or "no plan"
    if not verdict["valid"]:
        return False, "; ".join(verdict["errors"][:2])
    return True, ""


def _light_note(result, label):
    goal = _goal(result, "light_term")
    if not goal or goal.get("term") != label:
        return False, f"light term is {None if not goal else goal.get('term')}"
    if result.meta.get("graduation_delay_terms") and goal.get("priority") != "above_graduation":
        return False, "delayed graduation without that trade-off"
    baseline, achieved = goal.get("baseline"), goal.get("achieved")
    if baseline is not None and achieved is not None and achieved > baseline:
        return False, f"{label} rose from {baseline} to {achieved}"
    return True, f"{label} {baseline} -> {achieved}, delay {result.meta.get('graduation_delay_terms') or 0}"


def _check(kind, result, verdict, plan, catalog, offerings, merged, notes):
    ok, detail = _valid_plan(result, verdict)
    if not ok:
        return False, detail
    if kind == "friday_soft":
        if result.meta.get("graduation_delay_terms"):
            return False, "delayed graduation without a trade-off"
        goal = _goal(result, "avoid_friday")
        if not goal:
            return False, "solver did not record an avoid-Friday goal"
        baseline, achieved = goal.get("baseline"), goal.get("achieved")
        if baseline is not None and achieved is not None and achieved > baseline:
            return False, f"Friday courses rose from {baseline} to {achieved}"
        return True, f"Friday courses {baseline} -> {achieved}, on time, met={goal.get('met')}"
    if kind == "friday_hard":
        friday = _friday_codes(plan, offerings)
        message = result.meta.get("friday_message") or result.diagnosis or ""
        if not friday:
            return True, "no Friday classes"
        if "no Friday classes" in message:
            return False, "message says there are no Friday classes"
        return True, f"hard ban infeasible; {len(friday)} Friday course(s). {message}"
    if kind == "afternoon":
        hits = result.meta.get("avoid_window_hits") or []
        codes = _codes(plan)
        if hits:
            return False, "still meets in the window: " + ", ".join(hits)
        if "11-411" in codes:
            return False, "11-411 still scheduled; it meets only Tuesday/Thursday afternoon"
        if "16-385" not in codes:
            return False, "16-385 is missing; it is the other AI-core choice"
        return True, "no Tuesday/Thursday afternoon classes; 16-385 replaces 11-411"
    if kind == "light_medium":
        held, note = _light_note(result, JUNIOR_SPRING)
        if held:
            goal = _goal(result, "light_term")
            notes["medium_achieved"] = goal.get("achieved")
            if result.meta.get("graduation_delay_terms"):
                return False, note
        return held, note
    if kind == "light_high":
        held, note = _light_note(result, JUNIOR_SPRING)
        if not held:
            return held, note
        if result.meta.get("graduation_delay_terms"):
            return False, note
        achieved = _goal(result, "light_term").get("achieved")
        medium = notes.get("medium_achieved")
        if medium is not None and achieved is not None and achieved > medium:
            return False, f"high strength is heavier ({achieved}) than medium ({medium})"
        return True, f"{note}; medium was {medium}"
    if kind == "light_next_fall":
        held, note = _light_note(result, NEXT_FALL)
        if held and result.meta.get("graduation_delay_terms"):
            return False, note
        return held, note
    if kind == "light_tradeoff":
        goal = _goal(result, "light_term")
        if not goal or goal.get("priority") != "above_graduation" or goal.get("term") != JUNIOR_SPRING:
            return False, "trade-off did not stay on junior spring above graduation"
        achieved = goal.get("achieved")
        medium = notes.get("medium_achieved")
        if medium is not None and achieved is not None and achieved > medium:
            return False, f"with a delay allowed, load rose to {achieved} from {medium}"
        delay = result.meta.get("graduation_delay_terms") or 0
        return True, f"Spring 2028 {goal.get('baseline')} -> {achieved}, delay {delay}, met={goal.get('met')}"
    if kind == "cap_and_light":
        if merged.get("term_caps") != {JUNIOR_SPRING: 45}:
            return False, f"cap is {merged.get('term_caps')!r}"
        units = _term_units(plan, JUNIOR_SPRING, catalog)
        if units is None or units > 45:
            return False, f"Spring 2028 is {units} units"
        held, note = _light_note(result, JUNIOR_SPRING)
        if not held:
            return False, note
        if result.meta.get("graduation_delay_terms"):
            return False, "guessed delay flag survived"
        return True, f"Spring 2028 is {units} units; {note}"
    if kind == "early":
        graduated = verdict["summary"].get("projected_graduation_term")
        if not graduated:
            return False, "no graduation term"
        if rules.term_key(graduated) > rules.term_key(FASTEST_NO_SUMMER):
            return False, f"graduates {graduated}, later than {FASTEST_NO_SUMMER} without summer"
        return True, f"graduates {graduated}; no-summer fastest is {FASTEST_NO_SUMMER}"
    if kind == "graduate_by":
        graduated = verdict["summary"].get("projected_graduation_term")
        hard = result.meta.get("hard_constraints") or []
        if not any(item.get("kind") == "graduate_by" and item.get("term") == "Spring 2029" for item in hard):
            return False, "graduate-by was not a hard constraint"
        if not graduated or rules.term_key(graduated) > rules.term_key("Spring 2029"):
            return False, f"graduates {graduated}"
        return True, f"graduates {graduated}"
    return False, f"unknown check {kind}"


def constrained_solver_rows(transcript, major, catalog, offerings, start) -> list[dict]:
    notes: dict = {}
    rows = []
    for case in _cases():
        if not case.get("solve"):
            continue
        merged = _merged(case, transcript, start)
        if _problems(merged, case):
            rows.append({
                "name": case["name"],
                "sentence": case["sentence"],
                "valid": False,
                "held": False,
                "detail": "not solved; the sentence did not become the constraint",
            })
            continue
        result = solve_schedule(
            transcript, major, catalog, offerings, start, _options(merged),
        )
        plan = result.plans[0] if result.plans else []
        verdict = (
            rules.validate_plan(plan, transcript, major, catalog, offerings, start)
            if plan else {"valid": False, "errors": [result.diagnosis or "no plan"], "summary": {}}
        )
        held, detail = _check(case["solve"], result, verdict, plan, catalog, offerings, merged, notes)
        row = {
            "name": case["name"],
            "sentence": case["sentence"],
            "constraint_input": merged,
            "feasible": bool(result.feasible and result.plans),
            "valid": bool(verdict["valid"]),
            "held": held,
            "detail": detail.replace("|", "/"),
            "solve_s": result.solve_times_s[0] if result.solve_times_s else None,
            "graduation": verdict.get("summary", {}).get("projected_graduation_term") or "",
            "diagnosis": result.diagnosis or "",
            "errors": list(verdict.get("errors") or []),
            "warnings": list(verdict.get("warnings") or []),
            "goals": result.meta.get("goals") or [],
            "hard_constraints": result.meta.get("hard_constraints") or [],
            "graduation_delay_terms": result.meta.get("graduation_delay_terms"),
            "avoid_window_hits": result.meta.get("avoid_window_hits"),
            "friday_message": result.meta.get("friday_message"),
            "plan": plan,
        }
        rows.append(row)
        print(f"{'OK' if held else 'BAD':4} solve {case['name']}: {detail}")
    return rows


if __name__ == "__main__":
    transcript, major, catalog, offerings, start = load_quinn()
    translation_rows(transcript, start)
    constrained_solver_rows(transcript, major, catalog, offerings, start)
