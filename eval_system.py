"""Evaluation scorecard. No live model call.

    PLANNER_DATASET=cmu python eval_system.py

Writes EVAL_SYSTEM.md. Solver rows cover the 12 synthetic CMU students and
three objectives. Guardrail rows start from one valid plan and change one
thing. The agent-loop rows are scripted replies. The live-model section is
the protocol only.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path

import data_access as da
import rules
from datasets import load_cmu_catalog, load_cmu_majors, load_cmu_offerings
from gen_cmu_students import OUT_DIR
from solver import SolveOptions, solve_schedule

OBJECTIVES = ("fastest", "balanced", "preferences")
PAIR_STUDENT = "syn_cmu_ai_soph"
REPEAT_STUDENT = "syn_cmu_stats_behind"
REPEAT_OBJECTIVE = "preferences"
REPEAT_RUNS = 3
TIME_LIMIT_S = 20


def _load():
    return load_cmu_catalog(), load_cmu_majors(), load_cmu_offerings()


def _student_case(student, majors):
    transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
    return transcript, majors[student["major"]], rules.planning_start_term(transcript)


def solver_rows(catalog, majors, offerings, manifest) -> list[dict]:
    rows = []
    for student in manifest["students"]:
        transcript, major, start = _student_case(student, majors)
        for objective in OBJECTIVES:
            result = solve_schedule(
                transcript, major, catalog, offerings, start,
                SolveOptions(objective=objective, num_plans=1, time_limit_s=TIME_LIMIT_S),
            )
            valid = False
            graduation = None
            errors = []
            if result.plans:
                verdict = rules.validate_plan(
                    result.plans[0], transcript, major, catalog, offerings, start
                )
                valid = bool(verdict["valid"])
                graduation = verdict["summary"].get("projected_graduation_term")
                errors = list(verdict["errors"])
            row = {
                "id": student["id"],
                "major": student["major"],
                "scenario": student["scenario"],
                "objective": objective,
                "feasible": bool(result.feasible and result.plans),
                "valid": valid,
                "graduation": graduation or "",
                "solve_s": result.solve_times_s[0] if result.solve_times_s else None,
                "diagnosis": result.diagnosis or "",
                "errors": errors[:3],
            }
            rows.append(row)
            mark = "OK" if valid else "BAD"
            print(f"{mark:4} {student['id']:22} {objective:12} {row['solve_s'] or 0:.3f}s {row['diagnosis']}")
    return rows


def repeat_preferences(catalog, majors, offerings, manifest, runs=REPEAT_RUNS) -> list[dict]:
    student = next(item for item in manifest["students"] if item["id"] == REPEAT_STUDENT)
    transcript, major, start = _student_case(student, majors)
    rows = []
    for index in range(1, runs + 1):
        result = solve_schedule(
            transcript, major, catalog, offerings, start,
            SolveOptions(objective=REPEAT_OBJECTIVE, num_plans=1, time_limit_s=TIME_LIMIT_S),
        )
        valid = False
        errors = []
        if result.plans:
            verdict = rules.validate_plan(
                result.plans[0], transcript, major, catalog, offerings, start
            )
            valid = bool(verdict["valid"])
            errors = list(verdict["errors"])
        row = {
            "run": index,
            "feasible": bool(result.feasible and result.plans),
            "valid": valid,
            "errors": errors[:3],
            "diagnosis": result.diagnosis or "",
        }
        rows.append(row)
        print(f"REPEAT {index} valid={valid} {row['diagnosis']}")
    return rows


def _quinn_plan(catalog, majors, offerings, manifest):
    student = next(item for item in manifest["students"] if item["id"] == PAIR_STUDENT)
    transcript, major, start = _student_case(student, majors)
    result = solve_schedule(
        transcript, major, catalog, offerings, start,
        SolveOptions(objective="fastest", num_plans=1, time_limit_s=TIME_LIMIT_S),
    )
    if not result.plans:
        raise RuntimeError(result.diagnosis or "Quinn has no plan")
    verdict = rules.validate_plan(result.plans[0], transcript, major, catalog, offerings, start)
    if not verdict["valid"]:
        raise RuntimeError("Quinn parent plan failed validation: " + "; ".join(verdict["errors"][:4]))
    return transcript, major, start, result.plans[0]


def _term(plan, label):
    for term in plan:
        if term["term"] == label:
            return term
    raise KeyError(label)


def _units(term, catalog) -> int:
    total = 0
    for course in term["courses"]:
        if course.get("code") == "ELECTIVE":
            total += int(course.get("units") or 0)
        else:
            total += int(catalog[course["code"]].get("units") or 0)
    return total


def _replace_elective(plan, label, units, code) -> bool:
    for course in _term(plan, label)["courses"]:
        if course.get("code") == "ELECTIVE" and int(course.get("units") or 0) == units:
            course.clear()
            course["code"] = code
            return True
    return False


def _pop_code(plan, label, code):
    courses = _term(plan, label)["courses"]
    for index, course in enumerate(courses):
        if course.get("code") == code:
            return courses.pop(index)
    return None


def _add(plan, label, course):
    _term(plan, label)["courses"].append(course)


def _compensate_electives(plan):
    """Put back the 12 elective units removed when a placeholder is replaced."""
    _add(plan, "Fall 2027", {"code": "ELECTIVE", "units": 7})
    _add(plan, "Spring 2029", {"code": "ELECTIVE", "units": 5})


def _judge(name, plan, transcript, major, catalog, offerings, start, needle, expect_valid):
    verdict = rules.validate_plan(plan, transcript, major, catalog, offerings, start)
    errors = list(verdict["errors"])
    if expect_valid:
        only_intended = verdict["valid"] and not errors
    else:
        only_intended = (not verdict["valid"]) and len(errors) == 1 and needle in errors[0]
    return {
        "name": name,
        "without": True,
        "with": bool(verdict["valid"]),
        "expect_valid": expect_valid,
        "only_intended": only_intended,
        "errors": errors[:3],
    }


def minimal_pairs() -> list[dict]:
    """Copy one valid plan and change one thing. Each mutation must be the only error."""
    previous = os.environ.get("PLANNER_DATASET")
    os.environ["PLANNER_DATASET"] = "cmu"
    try:
        catalog, majors, offerings = _load()
        manifest = __import__("json").loads((OUT_DIR / "students_manifest.json").read_text())
        transcript, major, start, parent = _quinn_plan(catalog, majors, offerings, manifest)
        rows = [
            _judge(
                "Unchanged solver plan",
                parent, transcript, major, catalog, offerings, start, "", True,
            )
        ]

        completed = copy.deepcopy(parent)
        _replace_elective(completed, "Spring 2028", 12, "15-122")
        _compensate_electives(completed)
        rows.append(_judge(
            "Replace a 12-unit elective with completed 15-122",
            completed, transcript, major, catalog, offerings, start, "already completed", False,
        ))

        in_progress = copy.deepcopy(parent)
        _replace_elective(in_progress, "Spring 2028", 12, "15-150")
        _compensate_electives(in_progress)
        rows.append(_judge(
            "Replace a 12-unit elective with in-progress 15-150",
            in_progress, transcript, major, catalog, offerings, start, "currently in progress", False,
        ))

        unknown = copy.deepcopy(parent)
        _add(unknown, "Spring 2027", {"code": "ZZZ-999"})
        rows.append(_judge(
            "Add unknown course ZZZ-999",
            unknown, transcript, major, catalog, offerings, start, "unknown course", False,
        ))

        not_offered = copy.deepcopy(parent)
        _pop_code(not_offered, "Fall 2027", "15-463")
        _replace_elective(not_offered, "Spring 2028", 12, "15-463")
        _add(not_offered, "Fall 2027", {"code": "ELECTIVE", "units": 12})
        rows.append(_judge(
            "Move fall-only 15-463 into Spring 2028",
            not_offered, transcript, major, catalog, offerings, start, "not offered in Spring", False,
        ))

        overlap_offerings = copy.deepcopy(offerings)
        for code in ("07-280", "11-411"):
            overlap_offerings[code]["schedule"]["Fall"] = {
                "days": ["Mon"], "start": "09:00", "end": "09:50",
            }
        rows.append(_judge(
            "Give 07-280 and 11-411 the same Fall meeting",
            parent, transcript, major, catalog, overlap_offerings, start, "overlaps with", False,
        ))

        overload = copy.deepcopy(parent)
        for course in _term(overload, "Spring 2027")["courses"]:
            if course.get("code") == "ELECTIVE" and int(course.get("units") or 0) == 7:
                course["units"] = 12
                break
        else:
            raise RuntimeError("Spring 2027 has no 7-unit elective")
        rows.append(_judge(
            "Raise one elective so Spring 2027 exceeds 54 units",
            overload, transcript, major, catalog, offerings, start, "exceeds the 54-unit limit", False,
        ))

        prereq = copy.deepcopy(parent)
        later = _pop_code(prereq, "Fall 2028", "07-380")
        earlier = _pop_code(prereq, "Fall 2027", "15-463")
        _add(prereq, "Fall 2027", later)
        _add(prereq, "Fall 2028", earlier)
        rows.append(_judge(
            "Schedule 07-380 in Fall 2027, before 07-280",
            prereq, transcript, major, catalog, offerings, start, "requires 07-280", False,
        ))
        return rows
    finally:
        if previous is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = previous


def render(solver, repeats, pairs, replies, identity, translation, constrained) -> str:
    valid = sum(1 for row in solver if row["valid"])
    feasible = sum(1 for row in solver if row["feasible"])
    solver_lines = []
    for row in solver:
        seconds = f"{row['solve_s']:.3f}" if row["solve_s"] is not None else ""
        problem = row["diagnosis"] or (row["errors"][0] if row["errors"] else "")
        solver_lines.append(
            f"| {row['id']} | {row['scenario']} | {row['objective']} | "
            f"{'yes' if row['feasible'] else 'no'} | {'yes' if row['valid'] else 'no'} | "
            f"{row['graduation']} | {seconds} | {problem} |"
        )
    repeat_valid = sum(1 for row in repeats if row["valid"])
    repeat_lines = []
    for row in repeats:
        problem = row["diagnosis"] or (row["errors"][0] if row["errors"] else "")
        repeat_lines.append(
            f"| {row['run']} | {'yes' if row['feasible'] else 'no'} | "
            f"{'yes' if row['valid'] else 'no'} | {problem} |"
        )
    pair_lines = []
    for row in pairs:
        shown = row["errors"][0] if row["errors"] else ""
        pair_lines.append(
            f"| {row['name']} | {'accepted' if row['without'] else 'rejected'} | "
            f"{'accepted' if row['with'] else 'rejected'} | {shown} |"
        )
    mutations = [row for row in pairs if not row["expect_valid"]]
    caught = sum(1 for row in mutations if row["only_intended"])
    reply_lines = [
        f"| {row['name']} | shipped as valid | {row['with_outcome']} |"
        for row in replies
    ]
    identity_lines = [
        f"| {row['name']} | {row['without']} | {row['with']} |"
        for row in identity
    ]
    translation_ok = sum(1 for row in translation if row["ok"])
    translation_lines = []
    for row in translation:
        got = ", ".join(f"{key}={value}" for key, value in row["constraint"].items())
        problem = "; ".join(row["problems"])
        translation_lines.append(
            f"| {row['name']} | {row['sentence']} | {'yes' if row['ok'] else 'no'} | {got} | {problem} |"
        )
    constrained_ok = sum(1 for row in constrained if row["held"])
    constrained_lines = []
    for row in constrained:
        constrained_lines.append(
            f"| {row['name']} | {row['sentence']} | {'yes' if row['valid'] else 'no'} | "
            f"{'yes' if row['held'] else 'no'} | {row['detail']} |"
        )
    return f"""# Evaluation system

Generated by `python eval_system.py`. Do not edit the numbers by hand. No live model call was made.

These tables answer different questions. They are not one pass rate.

## 1. Sentence to constraint

Question: does this sentence become the constraint we intended?

Student: `{PAIR_STUDENT}`. Planning start is taken from that transcript, so junior spring is Spring 2028 and next fall is Fall 2027. The parser is `finalize_preferences`. No model is called. Two rows start from a wrong model field: "On time matters more than Fridays" includes a delay flag, and "Guessed year is overridden" includes Spring 2029 plus a delay flag. The student's words replace both.

| Case | Sentence | Matches | Constraint | Problem |
|---|---|---|---|---|
{chr(10).join(translation_lines)}

Matched {translation_ok} of {len(translation)}.

## 2. Constraint to schedule

Question: given the constraint from section 1, does CP-SAT return a plan that passes degree checks and keeps that constraint?

Same student. Each row solves the object section 1 produced, not a hand-written copy. Time limit {TIME_LIMIT_S}s.

| Case | Sentence | Degree check | Constraint kept | Schedule |
|---|---|---|---|---|
{chr(10).join(constrained_lines)}

Kept {constrained_ok} of {len(constrained)}. A row can pass the degree check and still fail this table when the preference was dropped.

## 3. Solver feasibility

Question: with no student sentence, does CP-SAT return a plan that `validate_plan` accepts? This is not section 2. The preferences column is the solver's own objective, not a parsed request.

Population: the 12 synthetic CMU students checked in under `data/cmu/synthetic/`, each with `fastest`, `balanced`, and `preferences`. One plan per job. Time limit {TIME_LIMIT_S}s. The script does not regenerate the transcripts.

| Student | Scenario | Objective | Feasible | Valid | Graduates | Solve (s) | Problem |
|---|---|---|---|---|---|---|---|
{chr(10).join(solver_lines)}

Valid {valid} of {len(solver)}. Feasible {feasible} of {len(solver)}.

## 3b. The preferences job that has failed before

`{REPEAT_STUDENT}`, objective `{REPEAT_OBJECTIVE}`, {len(repeats)} runs in this process.

| Run | Feasible | Valid | Problem |
|---|---|---|---|
{chr(10).join(repeat_lines)}

Valid {repeat_valid} of {len(repeats)} in this run. This count is the repeat sample, not part of the {len(solver)} above.

## 4. Guardrail, one change at a time

Question: if the server trusts a plan JSON, and if it runs `validate_plan`, do they agree?

The parent is `{PAIR_STUDENT}`'s fastest plan from section 1's solver. Each other row copies it and changes one thing. Where a placeholder is removed, the same number of elective units is added back in another term that has room under 54, so the plan is not short of 360. A mutation is counted only when the new text is the only error.

| Case | Trust the JSON | `validate_plan` | Error |
|---|---|---|---|
{chr(10).join(pair_lines)}

Unchanged plan accepted: {"yes" if pairs and pairs[0]["with"] else "no"}. Mutations whose only error is the intended one: {caught} of {len(mutations)}.

## 5. After a bad reply

Question: given a scripted reply, what does the server return? These are not samples from a model. The mock catalog is enough, because this table is about the repair loop.

| Case | Trust the reply | Server |
|---|---|---|
{chr(10).join(reply_lines)}

Shipped as valid while still wrong: {sum(1 for row in replies if row["with_shipped_as_valid"] and row["with_outcome"] != "repaired and valid")} of {len(replies)}. The repaired case is valid when it is returned.

## 5b. Identity and priority

These checks do not depend on the course catalog.

| Case | Without the check | With the check |
|---|---|---|
{chr(10).join(identity_lines)}

## 6. Live model

Not run. This file does not contain a model error rate.

When it is run, use a fixed list and record every request: the first `<plan_json>` valid or not, how many repairs, and whether the result was a valid plan, a plan shown with errors, or a refusal. Also record a mismatched student id and a delay-graduation flag that the student's words did not ask for. The list to start from is Quinn Harper, "avoid Tuesday/Thursday afternoon classes", and Quinn Harper, "make junior spring lighter". Publish the count of requests that were actually sent. Do not turn that count into a general rate.

## Scope

Section 1 is the sentence parser. Section 2 checks those parsed constraints on one student. Section 3 checks degree rules with no sentence. A missing prerequisite row and an offering without a meeting time stay warnings. A pass does not score whether a plan is a good plan beyond the rule that row names.
"""


def main():
    os.environ["PLANNER_DATASET"] = "cmu"
    catalog, majors, offerings = _load()
    manifest = __import__("json").loads((OUT_DIR / "students_manifest.json").read_text())
    solver = solver_rows(catalog, majors, offerings, manifest)
    repeats = repeat_preferences(catalog, majors, offerings, manifest)
    pairs = minimal_pairs()
    from eval_requests import constrained_solver_rows, load_quinn, translation_rows

    transcript, major, request_catalog, request_offerings, start = load_quinn()
    translation = translation_rows(transcript, start)
    constrained = constrained_solver_rows(
        transcript, major, request_catalog, request_offerings, start,
    )
    # Agent-loop fixtures use the mock catalog and the demo database.
    os.environ["PLANNER_DATASET"] = "mock"
    import test_guardrails

    ids = test_guardrails._ids()
    replies = test_guardrails.agent_checks(ids)
    identity = test_guardrails.identity_and_priority_checks(ids)
    report = render(solver, repeats, pairs, replies, identity, translation, constrained)
    destination = Path(__file__).resolve().parent / "EVAL_SYSTEM.md"
    destination.write_text(report, encoding="utf-8")
    print(f"wrote {destination}")
    failed_pairs = [row["name"] for row in pairs if not row["only_intended"]]
    if failed_pairs:
        raise SystemExit("minimal pairs did not isolate one error: " + "; ".join(failed_pairs))
    missed = [row["name"] for row in translation if not row["ok"]]
    if missed:
        raise SystemExit("sentences did not match the constraint: " + "; ".join(missed))


if __name__ == "__main__":
    main()
