"""Evaluate the solver on synthetic CMU students and distinct-plan distance."""
from __future__ import annotations

import os
import statistics
import time

os.environ["PLANNER_DATASET"] = "cmu"

import data_access as da
import rules
from datasets import load_cmu_catalog, load_cmu_majors, load_cmu_offerings
from gen_cmu_students import OUT_DIR, generate
from solver import SolveOptions, assignment_distance, solve_schedule

OBJECTIVES = ("fastest", "balanced", "preferences")


def _terms_to_graduate(plan, start_term) -> int | None:
    if not plan:
        return None
    start = rules.term_key(start_term)
    end = rules.term_key(plan[-1]["term"])
    # Count Fall/Spring terms from the plan itself (summers are extra).
    return sum(1 for term in plan if rules.parse_term(term["term"])[1] != "Summer")


def evaluate_cmu() -> list[dict]:
    generate()
    catalog = load_cmu_catalog()
    majors = load_cmu_majors()
    offerings = load_cmu_offerings()
    manifest = __import__("json").loads((OUT_DIR / "students_manifest.json").read_text())
    rows = []
    for student in manifest["students"]:
        transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
        major = majors[student["major"]]
        start = rules.planning_start_term(transcript)
        for objective in OBJECTIVES:
            opts = SolveOptions(
                objective=objective,
                num_plans=1,
                include_summer=False,
                avoid_friday=(objective == "preferences"),
                time_limit_s=20,
            )
            t0 = time.perf_counter()
            result = solve_schedule(transcript, major, catalog, offerings, start, opts)
            wall = time.perf_counter() - t0
            valid = False
            grad = None
            units = None
            n_terms = None
            errors = []
            if result.plans:
                verdict = rules.validate_plan(
                    result.plans[0], transcript, major, catalog, offerings, start
                )
                valid = verdict["valid"]
                grad = verdict["summary"].get("projected_graduation_term")
                units = verdict["summary"].get("units_after_plan")
                n_terms = _terms_to_graduate(result.plans[0], start)
                errors = verdict["errors"]
            row = {
                "id": student["id"],
                "major": student["major"],
                "scenario": student["scenario"],
                "objective": objective,
                "feasible": result.feasible,
                "valid": valid,
                "solve_s": result.solve_times_s[0] if result.solve_times_s else wall,
                "wall_s": wall,
                "graduation": grad,
                "fall_spring_terms": n_terms,
                "units": units,
                "diagnosis": result.diagnosis,
                "errors": errors[:3],
                "relaxation": result.meta.get("relaxation"),
            }
            rows.append(row)
            print(
                f"{'OK' if valid else 'BAD':4} {student['id']:22} {objective:12} "
                f"{row['solve_s']:.3f}s terms={n_terms} grad={grad} {result.diagnosis or ''}"
            )
    return rows


def evaluate_avoid_tuesday_thursday_afternoon() -> dict:
    """Quinn Harper can fill the AI core with 11-411 or 16-385.

    11-411 Natural Language Processing meets only on Tuesday/Thursday afternoon
    (Fall 14:00 and Spring 15:30). 16-385 Computer Vision meets Monday/Wednesday.
    Avoiding Tuesday/Thursday afternoons keeps 16-385 and drops 11-411.
    """
    generate()
    catalog = load_cmu_catalog()
    majors = load_cmu_majors()
    offerings = load_cmu_offerings()
    transcript = da._read_transcript_csv(OUT_DIR / "banner_syn_cmu_ai_soph.csv")
    start = rules.planning_start_term(transcript)
    window = {"days": ["Tue", "Thu"], "start": "12:00", "end": "17:00", "hard": False}
    result = solve_schedule(
        transcript, majors["Artificial Intelligence"], catalog, offerings, start,
        SolveOptions(objective="preferences", avoid_windows=(window,), num_plans=1, time_limit_s=20),
    )
    codes = [course["code"] for term in (result.plans[0] if result.plans else []) for course in term["courses"]]
    valid = False
    if result.plans:
        valid = rules.validate_plan(
            result.plans[0], transcript, majors["Artificial Intelligence"], catalog, offerings, start
        )["valid"]
    row = {
        "id": "syn_cmu_ai_soph",
        "case": "avoid_tue_thu_afternoon",
        "course": "11-411",
        "alternative": "16-385",
        "request": "Avoid Tuesday/Thursday afternoon classes",
        "feasible": result.feasible,
        "valid": valid,
        "hits": result.meta.get("avoid_window_hits"),
        "chose_16_385": "16-385" in codes,
        "kept_11_411": "11-411" in codes,
    }
    print(
        f"{'OK' if row['valid'] and row['chose_16_385'] and not row['kept_11_411'] and not row['hits'] else 'BAD':4} "
        f"avoid Tue/Thu afternoon hits={row['hits']} 16-385={row['chose_16_385']} 11-411={row['kept_11_411']}"
    )
    return row


def distinct_stats(cases: list[dict]) -> list[dict]:
    """cases: {label, transcript, major, catalog, offerings, start} already loaded for one dataset."""
    out = []
    for case in cases:
        record = {"label": case["label"]}
        for distance in (1, 4):
            result = solve_schedule(
                case["transcript"], case["major"], case["catalog"], case["offerings"], case["start"],
                SolveOptions(num_plans=3, min_assignment_distance=distance, objective="fastest", time_limit_s=20),
            )
            distances = result.meta.get("pairwise_assignment_distances") or []
            record[f"n_{distance}"] = len(result.plans)
            record[f"min_{distance}"] = min(distances) if distances else None
            record[f"diag_{distance}"] = result.diagnosis
        out.append(record)
        print(
            f"DIST {case['label']:22} before n={record['n_1']} min={record['min_1']} "
            f"after n={record['n_4']} min={record['min_4']}"
        )
    return out


if __name__ == "__main__":
    cmu_rows = evaluate_cmu()
    avoid_row = evaluate_avoid_tuesday_thursday_afternoon()
    # Distinctness on the CMU cohort plus the mock demos (dataset switch).
    catalog = load_cmu_catalog()
    majors = load_cmu_majors()
    offerings = load_cmu_offerings()
    manifest = __import__("json").loads((OUT_DIR / "students_manifest.json").read_text())
    cases = []
    for student in manifest["students"]:
        transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
        cases.append({
            "label": student["id"].replace("syn_cmu_", ""),
            "transcript": transcript,
            "major": majors[student["major"]],
            "catalog": catalog,
            "offerings": offerings,
            "start": rules.planning_start_term(transcript),
        })
    cmu_distinct = distinct_stats(cases)

    os.environ["PLANNER_DATASET"] = "mock"
    mock_catalog = da.load_catalog()
    mock_offerings = da.load_offerings()
    mock_majors = da.load_majors()
    mock_cases = []
    with da._connect() as conn:
        demo_rows = conn.execute("SELECT id, username, intended_major FROM students").fetchall()
    for row in demo_rows:
        if row["username"].startswith("syn_cmu_"):
            continue  # CMU demo logins are covered by the CMU section above
        transcript = da.get_transcript(row["id"])
        mock_cases.append({
            "label": row["username"],
            "transcript": transcript,
            "major": mock_majors[row["intended_major"]],
            "catalog": mock_catalog,
            "offerings": mock_offerings,
            "start": rules.planning_start_term(transcript),
        })
    mock_distinct = distinct_stats(mock_cases)

    import json
    from pathlib import Path
    Path("/tmp/cmu_eval_rows.json").write_text(json.dumps({
        "avoid_tue_thu_afternoon": avoid_row,
        "cmu": cmu_rows,
        "cmu_distinct": cmu_distinct,
        "mock_distinct": mock_distinct,
    }, indent=2), encoding="utf-8")
    print("wrote /tmp/cmu_eval_rows.json")
