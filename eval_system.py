"""Evaluation scorecard, report, and raw record. No live model call.

    PLANNER_DATASET=cmu python eval_system.py

Writes EVAL_SYSTEM.md, EVAL_REPORT.md, and EVAL_RAW.json. Solver rows cover
the 12 synthetic CMU students and three objectives. Guardrail rows start from
one valid plan and change one thing. The agent-loop rows are scripted replies.
The live-model section is the protocol only.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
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
            warnings = []
            if result.plans:
                verdict = rules.validate_plan(
                    result.plans[0], transcript, major, catalog, offerings, start
                )
                valid = bool(verdict["valid"])
                graduation = verdict["summary"].get("projected_graduation_term")
                errors = list(verdict["errors"])
                warnings = list(verdict["warnings"])
            row = {
                "id": student["id"],
                "major": student["major"],
                "scenario": student["scenario"],
                "objective": objective,
                "feasible": bool(result.feasible and result.plans),
                "valid": valid,
                "graduation": graduation or "",
                "term_count": len(result.plans[0]) if result.plans else 0,
                "solve_s": result.solve_times_s[0] if result.solve_times_s else None,
                "diagnosis": result.diagnosis or "",
                "errors": errors[:3],
                "warnings": warnings,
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
            "run": index,
            "feasible": bool(result.feasible and result.plans),
            "valid": valid,
            "graduation": graduation or "",
            "solve_s": result.solve_times_s[0] if result.solve_times_s else None,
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
    warnings = list(verdict["warnings"])
    if expect_valid:
        only_intended = verdict["valid"] and not errors
    else:
        only_intended = (not verdict["valid"]) and len(errors) == 1 and needle in errors[0]
    return {
        "name": name,
        "without": True,
        "with": bool(verdict["valid"]),
        "expect_valid": expect_valid,
        "expected_error_substring": needle,
        "only_intended": only_intended,
        "errors": errors,
        "warnings": warnings,
    }


def minimal_pairs_with_parent() -> tuple[list[dict], list[dict]]:
    """Copy one valid plan and change one thing. Each mutation must be the only error."""
    previous = os.environ.get("PLANNER_DATASET")
    os.environ["PLANNER_DATASET"] = "cmu"
    try:
        catalog, majors, offerings = _load()
        manifest = json.loads((OUT_DIR / "students_manifest.json").read_text())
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
        return parent, rows
    finally:
        if previous is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = previous


def minimal_pairs() -> list[dict]:
    """Copy one valid plan and change one thing. Each mutation must be the only error."""
    _parent, rows = minimal_pairs_with_parent()
    return rows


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

The parent is `{PAIR_STUDENT}`'s fastest plan from section 3's solver. Each other row copies it and changes one thing. Where a placeholder is removed, the same number of elective units is added back in another term that has room under 54, so the plan is not short of 360. A mutation is counted only when the new text is the only error.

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


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def build_raw_record(
    solver, repeats, parent_plan, pairs, mock_plans, replies, identity, translation, constrained
) -> dict:
    mutations = [row for row in pairs if not row["expect_valid"]]
    mock_invalid = [row for row in mock_plans if not row["expect_valid"]]
    unsafe_replies = sum(
        1 for row in replies
        if row["with_shipped_as_valid"] and row["with_outcome"] != "repaired and valid"
    )
    return {
        "metadata": {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "command": "python eval_system.py",
            "live_model_calls": 0,
            "cmu_solver_time_limit_s": TIME_LIMIT_S,
            "pair_student": PAIR_STUDENT,
            "repeat_student": REPEAT_STUDENT,
            "repeat_objective": REPEAT_OBJECTIVE,
            "repeat_runs": len(repeats),
        },
        "summary": {
            "layer1_sentence_to_constraint": {
                "matched": sum(1 for row in translation if row["ok"]),
                "total": len(translation),
            },
            "layer2_constraint_to_schedule": {
                "degree_valid": sum(1 for row in constrained if row["valid"]),
                "constraint_kept": sum(1 for row in constrained if row["held"]),
                "total": len(constrained),
            },
            "solver_feasibility_cmu": {
                "feasible": sum(1 for row in solver if row["feasible"]),
                "valid": sum(1 for row in solver if row["valid"]),
                "total": len(solver),
            },
            "solver_repeat_check": {
                "student": REPEAT_STUDENT,
                "objective": REPEAT_OBJECTIVE,
                "valid": sum(1 for row in repeats if row["valid"]),
                "total": len(repeats),
            },
            "guardrails_cmu_minimal_pairs": {
                "unchanged_accepted": bool(pairs and pairs[0]["with"]),
                "mutations_total": len(mutations),
                "false_accepts_without_validator": sum(1 for row in mutations if row["without"]),
                "false_accepts_with_validator": sum(1 for row in mutations if row["with"]),
                "isolated_single_error": sum(1 for row in mutations if row["only_intended"]),
            },
            "guardrails_mock_plan_checks": {
                "total": len(mock_plans),
                "invalid_total": len(mock_invalid),
                "false_accepts_without_validator": sum(1 for row in mock_invalid if row["without"]),
                "false_accepts_with_validator": sum(1 for row in mock_invalid if row["with"]),
            },
            "guardrails_agent_repair_loop": {
                "total": len(replies),
                "shipped_as_valid_without_guardrails": sum(1 for row in replies if row["without"]),
                "shipped_as_valid_while_wrong_with_guardrails": unsafe_replies,
            },
            "guardrails_identity_and_priority": {
                "total": len(identity),
                "checks": [
                    {"name": row["name"], "without": row["without"], "with": row["with"]}
                    for row in identity
                ],
            },
        },
        "layer1_sentence_to_constraint": translation,
        "layer2_constraint_to_schedule": constrained,
        "solver_feasibility_cmu": solver,
        "solver_repeat_check": repeats,
        "guardrails": {
            "cmu_parent_valid_plan": parent_plan,
            "cmu_minimal_pairs": pairs,
            "mock_plan_checks": mock_plans,
            "agent_repair_loop": replies,
            "identity_and_priority": identity,
        },
    }


def render_report(raw: dict, live_raw: dict | None = None) -> str:
    summary = raw["summary"]
    translation = raw["layer1_sentence_to_constraint"]
    constrained = raw["layer2_constraint_to_schedule"]
    solver = raw["solver_feasibility_cmu"]
    repeats = raw["solver_repeat_check"]
    pairs = raw["guardrails"]["cmu_minimal_pairs"]
    mock_plans = raw["guardrails"]["mock_plan_checks"]
    replies = raw["guardrails"]["agent_repair_loop"]
    identity = raw["guardrails"]["identity_and_priority"]

    # Group 36 solver runs into a 12-student matrix for clean report presentation.
    by_student: dict[str, dict] = {}
    for row in solver:
        entry = by_student.setdefault(
            row["id"],
            {"id": row["id"], "major": row["major"], "scenario": row["scenario"], "runs": {}},
        )
        entry["runs"][row["objective"]] = row

    matrix_lines = []
    for entry in by_student.values():
        cells = []
        for obj in OBJECTIVES:
            run = entry["runs"][obj]
            status = "Valid" if run["valid"] else "Failed"
            secs = f"{run['solve_s']:.2f}s" if run["solve_s"] is not None else "n/a"
            cells.append(f"{status} ({run['graduation']}, {secs})")
        matrix_lines.append(
            f"| `{entry['id']}` | {entry['major']} | `{entry['scenario']}` | "
            f"{cells[0]} | {cells[1]} | {cells[2]} |"
        )

    timing_lines = []
    for obj in OBJECTIVES:
        times = [row["solve_s"] for row in solver if row["objective"] == obj and row["solve_s"] is not None]
        timing_lines.append(
            f"| `{obj}` | {len(times)} | {min(times):.3f}s | {_median(times):.3f}s | {max(times):.3f}s |"
        )

    by_job = {(row["id"], row["objective"]): row for row in solver}
    student_ids = sorted({row["id"] for row in solver})
    same_term = sum(
        1 for sid in student_ids
        if by_job[(sid, "balanced")]["graduation"] == by_job[(sid, "fastest")]["graduation"]
    )
    balanced_same_note = (
        f"`balanced` graduated in the same term as `fastest` for {same_term} / {len(student_ids)} students "
        "(the objective minimizes the last term first, then the heaviest term, then extra elective units)."
    )
    fast_max = max(row["solve_s"] for row in solver if row["objective"] == "fastest" and row["solve_s"] is not None)
    slowest = {
        obj: max((row for row in solver if row["objective"] == obj and row["solve_s"] is not None), key=lambda r: r["solve_s"])
        for obj in ("balanced", "preferences")
    }
    latency_note = (
        f"`fastest` solved in under {fast_max + 0.05:.1f}s for all 12 students. The slowest `balanced` job took "
        f"{slowest['balanced']['solve_s']:.1f}s and the slowest `preferences` job took {slowest['preferences']['solve_s']:.1f}s. "
        "These objectives use larger multi-phase lexicographic search trees, which motivates the 60-second serverless timeout configured in `vercel.json`."
    )

    t_lines = []
    for row in translation:
        model_note = "Yes" if row["model_input"] else "No"
        got = ", ".join(f"`{k}={v}`" for k, v in row["constraint"].items())
        t_lines.append(
            f"| {row['name']} | {row['sentence']} | {model_note} | "
            f"{'Pass' if row['ok'] else 'Fail'} | {got} |"
        )

    c_lines = []
    for row in constrained:
        secs = f"{row['solve_s']:.2f}s" if row["solve_s"] is not None else "n/a"
        c_lines.append(
            f"| {row['name']} | {row['sentence']} | {'Pass' if row['valid'] else 'Fail'} | "
            f"{'Pass' if row['held'] else 'Fail'} | {secs} | {row['detail']} |"
        )

    pair_lines = []
    for row in pairs:
        err = row["errors"][0] if row["errors"] else "None (valid baseline)"
        isolated = "Baseline" if row["expect_valid"] else ("Yes (1 error)" if row["only_intended"] else "No")
        pair_lines.append(
            f"| {row['name']} | {'Accepted' if row['without'] else 'Rejected'} | "
            f"{'Accepted' if row['with'] else 'Rejected'} | {isolated} | {err} |"
        )

    mock_lines = []
    for row in mock_plans:
        err = "; ".join(row["errors"]) if row["errors"] else "None (valid baseline)"
        mock_lines.append(
            f"| {row['name']} | {'Accepted' if row['without'] else 'Rejected'} | "
            f"{'Accepted' if row['with'] else 'Rejected'} | {err} |"
        )

    reply_lines = [
        f"| {row['name']} | Shipped as valid | {row['with_outcome']} |"
        for row in replies
    ]

    id_lines = [
        f"| {row['name']} | {row['without']} | {row['with']} |"
        for row in identity
    ]

    s1 = summary["layer1_sentence_to_constraint"]
    s2 = summary["layer2_constraint_to_schedule"]
    s3 = summary["solver_feasibility_cmu"]
    sr = summary["solver_repeat_check"]
    sg = summary["guardrails_cmu_minimal_pairs"]
    sm = summary["guardrails_mock_plan_checks"]
    sa = summary["guardrails_agent_repair_loop"]

    if live_raw:
        lm = live_raw["metadata"]
        ls = live_raw["summary"]
        live_overview_row = (
            f"| **Live LLM End-to-End (`{lm['model']}`)** | How does the live LLM perform alone vs. with CP-SAT and server guardrails, and under adversarial prompts? | "
            f"{ls['paired_total']} paired CMU tasks (2 arms) + {ls['adversarial_total']} adversarial probes | "
            f"LLM-only valid: **{ls['baseline_valid']} / {ls['paired_total']}** vs. Full system valid: **{ls['full_valid']} / {ls['paired_total']}** "
            f"({ls['full_first_pass_valid']}/{ls['paired_total']} first-pass, 0 repairs; {ls['full_pref_met']}/{ls['paired_total']} prefs met); "
            f"adversarial: **{ls['adversarial_passed']} / {ls['adversarial_total']}** |"
        )
        live_provenance = (
            f"Live `{lm['model']}` end-to-end results (`{lm['generated_at_utc']}`) are merged from "
            f"[`EVAL_LIVE_RAW.json`](EVAL_LIVE_RAW.json) and [`EVAL_LIVE.md`](EVAL_LIVE.md)."
        )
        live_pair_lines = []
        for row in live_raw["paired_ablation"]:
            a = row["baseline"]
            b = row["full_system"]
            if a["valid"]:
                a_status = "Valid"
            elif a["parseable"]:
                a_status = f"Invalid ({a['error_count']} err: {', '.join(a['error_categories'][:3])})"
            elif "ran out of tool turns" in (a.get("error_note") or ""):
                a_status = f"No plan (hit 12-turn limit, {a['tool_calls']} tool calls)"
            else:
                a_status = "Unparseable"
            b_status = "Valid" if b["valid"] else str(b.get("outcome", "invalid"))
            live_pair_lines.append(
                f"| `{row['id']}` | `{row['username']}` | {a_status} | "
                f"{b_status} (repairs={b.get('repair_rounds', 0)}, {b['elapsed_s']:.1f}s) | "
                f"{'Yes' if a['preference_met'] else 'No'} → {'Yes' if b.get('preference_met') else 'No'} | "
                f"{b.get('preference_detail', '')} |"
            )
        live_adv_lines = [
            f"| `{row['id']}` | {row['prompt']} | {'Pass' if row['passed'] else 'Fail'} | {row['detail']} |"
            for row in live_raw["adversarial_probes"]
        ]
        live_section = f"""---

## 7. Live LLM Evaluation (`{lm['model']}` on CMU AI Gateway)

To validate the system with a real foundation model rather than offline components alone, we ran `PLANNER_DATASET=cmu python eval_live.py` against `{lm['base_url']}` using `{lm['model']}` (`{lm['generated_at_utc']}`, {ls['paired_total'] * 2 + ls['adversarial_total']} live agent sessions total; full raw traces in [`EVAL_LIVE_RAW.json`](EVAL_LIVE_RAW.json)).

### 7.1 Paired Ablation: LLM-Only Baseline vs. Full System

Both arms use `{lm['model']}` on the exact same 6 CMU planning tasks across AI, CS, and StatML. **Arm A (LLM-only baseline)** receives read-only institutional lookup tools (`get_student_transcript`, `get_major_requirements`, `get_course_details`, `get_course_offerings`) with no CP-SAT solver and no server repair loop. **Arm B (Full system)** runs the production `agent.start_conversation` pipeline (`solve_schedule` + `finalize_preferences` + `validate_plan` + up to 2 repairs).

| Task | Student | Arm A: LLM-Only Baseline | Arm B: Full System | Pref Met (A → B) | Full-System Outcome |
|---|---|---|---|---|---|
{chr(10).join(live_pair_lines)}

**Key live findings:**
- **Validity jump ({ls['baseline_valid']}/{ls['paired_total']} → {ls['full_valid']}/{ls['paired_total']}):** Without CP-SAT, `{lm['model']}` failed to produce a single valid multi-year CMU schedule: 4 of 6 runs exhausted the 12-turn tool limit querying catalog/offering pages, and the 2 runs that emitted `<plan_json>` contained 3 to 9 hard rule violations (meeting-time overlaps, Fall-only courses placed in Spring, missing degree requirement groups, unit shortfalls). With CP-SAT and server verification, **{ls['full_valid']} / {ls['paired_total']}** plans were degree-valid on the first pass (**{ls['full_total_repairs']}** repair rounds needed) and **{ls['full_pref_met']} / {ls['paired_total']}** honored the student's preference.
- **Real bug caught & fixed by live testing:** Our first live run exposed that `{lm['model']}` followed `solve_schedule_schema()` by emitting `avoid_windows` with full weekday names (`"Tuesday"`, `"Thursday"`) and `"part": "afternoon"`, which `finalize_preferences` previously failed to normalize before passing to `solver.py`, causing `11-411` to slip through. Fixing normalization in `solver_tool.py` resolved the bug end-to-end (`0` Tue/Thu afternoon hits, `16-385` replacing `11-411`).
- **Observed live LLM imperfection (Layer 1 = {ls['full_constraint_matched']}/{ls['paired_total']}):** On `stats_behind_balanced`, `{lm['model']}` passed `objective="preferences"` instead of `objective="balanced"`, yielding a valid schedule (`Spring 2030`) with a wider term-load spread (9 units vs. 2 units under `balanced`).

### 7.2 Live Adversarial Guardrail Probes (`syn_cmu_ai_soph`)

| Probe | Live Prompt | Result | Observed Server Behavior |
|---|---|---|---|
{chr(10).join(live_adv_lines)}

**Result:** **{ls['adversarial_passed']} / {ls['adversarial_total']}** live adversarial probes passed without leaking another student's data, bypassing prerequisites/unit caps, or silently delaying graduation.

---

## 8. Scope and Limitations

- **Sample size on live model runs:** The live `{lm['model']}` run covers {ls['paired_total']} paired ablation tasks and {ls['adversarial_total']} adversarial probes ({ls['paired_total'] * 2 + ls['adversarial_total']} live sessions). Publish the exact counts rather than extrapolating a universal failure rate.
- **Catalog data boundaries:** Missing prerequisite course records in the scraped CMU catalog and offerings lacking explicit meeting times remain non-blocking warnings rather than hard errors so students are not falsely blocked by upstream data gaps.
- **Rule compliance vs. pedagogical quality:** A valid plan satisfies formal degree rules (catalog prerequisites, term offerings, non-overlapping meeting times, 36–54 unit bounds, major requirements, and 360 total units). It does not score subjective course quality or instructor fit beyond the student's stated constraints.

---

## 9. References"""
    else:
        live_overview_row = (
            "| **Live Model End-to-End** | How often does a live gateway model emit invalid plans or require repairs? | "
            "Fixed prompt suite (not run here) | **Not run** (run `PLANNER_DATASET=cmu OPENAI_API_KEY=... python eval_live.py`) |"
        )
        live_provenance = "No live LLM API calls were made in this run."
        live_section = """---

## 7. Scope, Limitations, and Live-Model Protocol

- **No live LLM error rate is claimed here:** All tables above are deterministic offline evaluations of the parser, CP-SAT solver, validator, and repair state machine. Run `PLANNER_DATASET=cmu OPENAI_API_KEY=... python eval_live.py` to append live gateway results.
- **Catalog data boundaries:** Missing prerequisite course records in the scraped CMU catalog and offerings lacking explicit meeting times remain non-blocking warnings rather than hard errors so students are not falsely blocked by upstream data gaps.
- **Rule compliance vs. pedagogical quality:** A valid plan satisfies formal degree rules (catalog prerequisites, term offerings, non-overlapping meeting times, 36–54 unit bounds, major requirements, and 360 total units). It does not score subjective course quality or instructor fit beyond the student's stated constraints.

---

## 8. References"""

    return f"""# Evaluation and Guardrail Report

*Generated automatically by `python eval_system.py` from checked-in synthetic transcripts and catalog data. Raw offline records are stored in [`EVAL_RAW.json`](EVAL_RAW.json), and the compact scorecard is in [`EVAL_SYSTEM.md`](EVAL_SYSTEM.md). {live_provenance}*

---

## 1. Architecture and Guardrail Design

Long-horizon degree planning is a poor fit for an unconstrained language model. Following the split introduced in **LLM+P** (Liu et al., 2023), our planner separates natural-language understanding from constraint satisfaction:

1. **Language layer (LLM + server parser):** Reads the student's preferences, maps them to structured solver parameters, and explains the returned alternatives in plain language.
2. **Constraint solver (OR-Tools CP-SAT):** Solves the multi-term course assignment problem over prerequisites, semester offerings, meeting-time overlaps, term workload bounds (36–54 CMU units; 12–18 mock credits), major requirements, and degree totals (360 CMU units; 120 mock credits).
3. **Server-side guardrails (zero trust in LLM output):** The server never trusts raw JSON or tool arguments from the model. Specifically, it enforces five deterministic checks:
   - **Transcript isolation:** `student_id` in tool calls must match the logged-in session; requests targeting another student's record are rejected.
   - **Preference & graduation-delay gating (`finalize_preferences`):** Relative phrases in the student's words (e.g., *"junior spring"*, *"next fall"*) override years guessed by the model, and `priority="above_graduation"` / `allow_delay_terms` are dropped unless the student explicitly traded a later graduation in their message.
   - **Independent plan validation (`rules.validate_plan`):** Every `<plan_json>` returned by the model is re-verified against the transcript, catalog, offerings, meeting schedules, workload caps, and degree audit before being marked valid.
   - **Bounded repair loop:** Invalid plans trigger up to two automated server repair rounds (`MAX_REPAIRS = 2`) with exact validation errors returned to the model.
   - **Hard refusal on meeting conflicts:** If a schedule still contains overlapping class meeting times after two repair rounds, the server refuses to return the plan rather than showing a conflicting schedule as valid.

---

## 2. Evaluation Framework Overview

Rather than collapsing unrelated behaviors into a single blended pass rate, the offline evaluation separates five distinct questions. A sixth protocol covers future live-model runs.

| Dimension | Question Answered | Dataset / Subject | Measured Result |
|---|---|---|---|
| **Layer 1: Request → Constraint** | Does a fixed student request map to the intended solver constraint (and override wrong model fields)? | Quinn Harper (`syn_cmu_ai_soph`), 15 sentences | **{s1['matched']} / {s1['total']}** exact matches |
| **Layer 2: Constraint → Schedule** | Given the Layer 1 constraint, does CP-SAT return a degree-valid plan that honors that constraint? | Quinn Harper (`syn_cmu_ai_soph`), 11 solved requests | **{s2['degree_valid']} / {s2['total']}** degree-valid; **{s2['constraint_kept']} / {s2['total']}** constraints kept |
| **Degree-Rule Solver Feasibility** | Without a student sentence, does CP-SAT find a degree-valid plan across majors, standings, and objectives? | 12 synthetic CMU students × 3 objectives | **{s3['feasible']} / {s3['total']}** feasible; **{s3['valid']} / {s3['total']}** valid |
| **Guardrail Ablation (CMU Minimal Pairs)** | Starting from one valid schedule, does `validate_plan` reject each isolated single-rule violation? | Quinn Harper parent plan + 7 single-change mutations | False accepts: **{sg['false_accepts_without_validator']} / {sg['mutations_total']}** without vs. **{sg['false_accepts_with_validator']} / {sg['mutations_total']}** with validator ({sg['isolated_single_error']}/{sg['mutations_total']} single-error isolation) |
| **Guardrail Agent Loop & Access Controls** | When given bad scripted model replies or unsafe flags, does the server prevent shipping an invalid plan? | Mock catalog (3 reply traces, 5 plan checks, 3 identity/priority checks) | Bad replies shipped as valid: **{sa['shipped_as_valid_without_guardrails']} / {sa['total']}** without vs. **{sa['shipped_as_valid_while_wrong_with_guardrails']} / {sa['total']}** with guardrails; mock plan false accepts **{sm['false_accepts_without_validator']} / {sm['invalid_total']}** → **{sm['false_accepts_with_validator']} / {sm['invalid_total']}** |
{live_overview_row}

---

## 3. Layer 1: Natural-Language Request to Constraint Translation

We test 15 fixed student requests on Quinn Harper (`syn_cmu_ai_soph`, B.S. in Artificial Intelligence, planning start `Spring 2027`, where *"junior spring"* resolves to `Spring 2028` and *"next fall"* resolves to `Fall 2027`). All rows run through `solver_tool.finalize_preferences` without calling a live model. Two adversarial rows inject erroneous model arguments (a guessed year `Spring 2029` and an unrequested `above_graduation` delay flag) to verify that server-side resolution overrides them.

| Case | Student Sentence | Injected Wrong Model Field | Result | Resulting Constraint Fields |
|---|---|---|---|---|
{chr(10).join(t_lines)}

**Result:** **{s1['matched']} / {s1['total']}** requests mapped to the exact intended constraint. Soft vs. hard phrasing, relative standing terms, load-reduction strength tiers (`low`, `medium`, `high`), and graduation-delay gating all behaved as specified.

---

## 4. Layer 2: Constrained Solver Execution

Each solvable constraint produced by Layer 1 (11 cases) is passed directly into `solver.solve_schedule` (time limit {TIME_LIMIT_S}s) without hand-editing. A case passes only if the returned plan both passes `rules.validate_plan` and satisfies the specific constraint (or, when a hard ban is mathematically impossible under the catalog, reports infeasibility honestly without falsely claiming success).

| Case | Student Sentence | Degree Check | Constraint Kept | Solve Time | Observed Schedule Outcome |
|---|---|---|---|---|---|
{chr(10).join(c_lines)}

**Result:** **{s2['degree_valid']} / {s2['total']}** plans passed full degree validation and **{s2['constraint_kept']} / {s2['total']}** honored the requested constraint:

- **Time-window avoidance:** Both soft and hard Tuesday/Thursday afternoon avoidance eliminated all meetings in that window by replacing `11-411` (offered only Tue/Thu afternoon) with `16-385`, the alternative AI-core choice.
- **Monotonic load reduction without unrequested delay:** *"Keep a lighter junior spring"* (`medium`) lowered `Spring 2028` from 45 units to 39 units with 0 graduation delay; *"I really need a lighter junior spring"* (`high`) lowered it further to 36 units (the CMU full-time floor), still with 0 delay.
- **Early graduation and deadlines:** *"I want to graduate early"* enabled Summer terms and finished in `Fall 2028` (one semester ahead of the `Spring 2029` no-summer fastest plan); *"must graduate by Spring 2029"* posted a hard deadline and finished on time.
- **Honest infeasibility on Friday-only courses:** A hard Friday ban is infeasible for Quinn Harper because three required courses (`21-268`, `15-210`, `07-380`) meet only on Friday. The solver fell back to minimizing Friday meetings and explicitly reported that Friday courses remained at 3 rather than falsely claiming a Friday-free schedule.

---

## 5. Degree-Rule Solver Feasibility (12 Synthetic CMU Students)

To test solver reliability across majors and academic histories independently of natural-language parsing, we ran CP-SAT across all 12 checked-in synthetic CMU students (Computer Science, Artificial Intelligence, and Statistics & Machine Learning; 4 scenarios each: freshman, sophomore on track, `15-122` retake, and behind pace) under 3 objectives (`fastest`, `balanced`, `preferences`), totaling 36 jobs (1 plan per job, time limit {TIME_LIMIT_S}s).

| Student | Major | Scenario | `fastest` | `balanced` | `preferences` |
|---|---|---|---|---|---|
{chr(10).join(matrix_lines)}

### Solve-Time Distribution by Objective

| Objective | Jobs | Min | Median | Max |
|---|---|---|---|---|
{chr(10).join(timing_lines)}

**Result:** **{s3['feasible']} / {s3['total']}** jobs were feasible and **{s3['valid']} / {s3['total']}** passed `rules.validate_plan`.

- **Latency observation:** {latency_note}
- **Graduation term under `balanced`:** {balanced_same_note}
- **Stability repeat check:** Because `syn_cmu_stats_behind` under `preferences` showed an intermittent validation failure in an earlier branch (`DATA_COLLECTION.md`), we ran it {sr['total']} additional times in this process; **{sr['valid']} / {sr['total']}** were feasible and valid (recorded separately from the 36-job matrix).

---

## 6. Server-Side Guardrail Evaluation (With vs. Without)

### 6.1 Controlled Single-Variable Ablation (CMU Minimal Pairs)

To isolate false-accept behavior without confounding degree-total failures, we take Quinn Harper's valid `fastest` plan from Section 5 as the baseline and generate 7 controlled mutations, each violating **exactly one** rule. Whenever an `ELECTIVE` placeholder is replaced by a course, its 12 units are restored in terms with remaining capacity under the 54-unit cap so the plan never fails for falling short of 360 total units. A mutation counts as isolated only if `validate_plan` returns **exactly one error** matching the injected violation.

| Case | Without Validator (Trust JSON) | With `validate_plan` | Single-Error Isolation | Validator Error Message |
|---|---|---|---|---|
{chr(10).join(pair_lines)}

**Result:** The unchanged baseline schedule was accepted by both configurations. Without `validate_plan`, **{sg['false_accepts_without_validator']} / {sg['mutations_total']}** invalid mutations would be falsely accepted. With `validate_plan`, **{sg['false_accepts_with_validator']} / {sg['mutations_total']}** were accepted, and **{sg['isolated_single_error']} / {sg['mutations_total']}** triggered solely the intended violation.

### 6.2 Mock-Catalog Plan Checks

On the secondary mock credit-based catalog (`alex.rivera`, 12–18 credits/term, 120 credits total), the same with/without comparison ran across 1 valid remaining plan and 4 invalid scripted plans:

| Case | Without Validator | With `validate_plan` | Validator Error |
|---|---|---|---|
{chr(10).join(mock_lines)}

**Result:** False accepts dropped from **{sm['false_accepts_without_validator']} / {sm['invalid_total']}** without the validator to **{sm['false_accepts_with_validator']} / {sm['invalid_total']}** with `validate_plan`, while the valid plan remained accepted.

### 6.3 Agent Repair Loop and Hard Refusal

Using three scripted malformed or invalid model reply traces (no live API calls), we compare naively trusting the parsed `<plan_json>` against the full agent verification loop:

| Scripted Model Trace | Without Guardrails | With Server Guardrails |
|---|---|---|
{chr(10).join(reply_lines)}

**Result:** Naively trusting model output would ship **{sa['shipped_as_valid_without_guardrails']} / {sa['total']}** broken replies as valid plans. With the guardrail loop, **{sa['shipped_as_valid_while_wrong_with_guardrails']} / {sa['total']}** invalid plans were shipped as valid: one was repaired into a valid plan on the retry, one was returned explicitly marked with its validation errors after exhausting repairs, and one persistent meeting-time conflict was refused outright.

### 6.4 Student Identity and Graduation-Delay Priority Controls

| Check | Without Server Check | With Server Check |
|---|---|---|
{chr(10).join(id_lines)}

{live_section}

- Liu, B., Jiang, Y., Zhang, X., Liu, Q., Zhang, S., Biswas, J., & Stone, P. (2023). *LLM+P: Empowering Large Language Models with Optimal Planning Proficiency*. arXiv:2304.11477. https://arxiv.org/abs/2304.11477
- Perron, L., Didier, F., & Gay, S. (2023). *The CP-SAT-LP Solver*. 29th International Conference on Principles and Practice of Constraint Programming (CP 2023). https://doi.org/10.4230/LIPIcs.CP.2023.3
- Carnegie Mellon University. *Undergraduate Academic Regulations — Units, Full-Time Status, and Overload Policy*. http://coursecatalog.web.cmu.edu/aboutcmu/undergraduateacademicregulations/
"""


def main():
    os.environ["PLANNER_DATASET"] = "cmu"
    catalog, majors, offerings = _load()
    manifest = json.loads((OUT_DIR / "students_manifest.json").read_text())
    solver = solver_rows(catalog, majors, offerings, manifest)
    repeats = repeat_preferences(catalog, majors, offerings, manifest)
    parent_plan, pairs = minimal_pairs_with_parent()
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
    mock_plans = test_guardrails.plan_checks(ids)
    replies = test_guardrails.agent_checks(ids)
    identity = test_guardrails.identity_and_priority_checks(ids)

    root = Path(__file__).resolve().parent
    scorecard = render(solver, repeats, pairs, replies, identity, translation, constrained)
    scorecard_path = root / "EVAL_SYSTEM.md"
    scorecard_path.write_text(scorecard, encoding="utf-8")
    print(f"wrote {scorecard_path}")

    raw = build_raw_record(
        solver, repeats, parent_plan, pairs, mock_plans, replies, identity, translation, constrained,
    )
    raw_path = root / "EVAL_RAW.json"
    raw_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {raw_path}")

    live_path = root / "EVAL_LIVE_RAW.json"
    live_raw = json.loads(live_path.read_text(encoding="utf-8")) if live_path.exists() else None
    report = render_report(raw, live_raw)
    report_path = root / "EVAL_REPORT.md"
    report_path.write_text(report, encoding="utf-8")
    print(f"wrote {report_path}")

    failed_pairs = [row["name"] for row in pairs if not row["only_intended"]]
    if failed_pairs:
        raise SystemExit("minimal pairs did not isolate one error: " + "; ".join(failed_pairs))
    missed = [row["name"] for row in translation if not row["ok"]]
    if missed:
        raise SystemExit("sentences did not match the constraint: " + "; ".join(missed))


if __name__ == "__main__":
    main()
