"""Evaluate CP-SAT solver on demo + synthetic students; write eval_results.json + EVAL_SUMMARY.md."""
from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

import config
import data_access as da
import rules
from gen_students import generate
from solver import SolveOptions, solve_schedule

OBJECTIVES = ["fastest", "balanced", "preferences"]
OUT_JSON = config.BASE_DIR / "eval_results.json"
OUT_MD = config.BASE_DIR / "EVAL_SUMMARY.md"


def _load_demo_cases():
    cases = []
    with da._connect() as conn:
        rows = conn.execute("SELECT id, username, intended_major FROM students").fetchall()
    for row in rows:
        if row["username"].startswith("syn_cmu_"):
            continue  # CMU demo logins are evaluated by eval_cmu.py
        transcript = da.get_transcript(row["id"])
        cases.append({
            "id": row["username"],
            "source": "demo",
            "major": row["intended_major"],
            "transcript": transcript,
            "tags": ["demo"],
        })
    return cases


def _load_synthetic_cases():
    synth_dir = config.DATA_DIR / "synthetic"
    man_path = synth_dir / "students_manifest.json"
    if not man_path.exists():
        generate()
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    cases = []
    for s in manifest["students"]:
        path = config.BASE_DIR / s["path"]
        transcript = da._read_transcript_csv(path)
        cases.append({
            "id": s["id"],
            "source": "synthetic",
            "major": s["major"],
            "transcript": transcript,
            "tags": s.get("scenario_tags", []),
        })
    return cases


def _summarize_plan(plan):
    credits = []
    for t in plan:
        total = 0
        for c in t["courses"]:
            if c["code"] in rules.ELECTIVE_CODES:
                total += int(c.get("credits") or 3)
            else:
                total += 0  # filled below if we had catalog; keep structural
        credits.append({"term": t["term"], "n_courses": len(t["courses"])})
    return {
        "n_terms": len(plan),
        "graduation_term": plan[-1]["term"] if plan else None,
        "term_course_counts": credits,
    }


def evaluate(objectives=None, num_plans=2, include_demo=True):
    objectives = objectives or OBJECTIVES
    catalog = da.load_catalog()
    offerings = da.load_offerings()
    majors = da.load_majors()

    cases = []
    if include_demo:
        cases.extend(_load_demo_cases())
    cases.extend(_load_synthetic_cases())

    results = []
    for case in cases:
        major = majors[case["major"]]
        start = rules.planning_start_term(case["transcript"])
        for obj in objectives:
            opts = SolveOptions(
                objective=obj,
                num_plans=num_plans,
                include_summer=False,
                avoid_friday=(obj == "preferences"),
                prefer_max_credits=15 if obj == "preferences" else None,
            )
            t0 = time.perf_counter()
            result = solve_schedule(
                case["transcript"], major, catalog, offerings, start, opts
            )
            wall = time.perf_counter() - t0
            entry = {
                "student_id": case["id"],
                "source": case["source"],
                "major": case["major"],
                "tags": case["tags"],
                "objective": obj,
                "feasible": result.feasible,
                "diagnosis": result.diagnosis,
                "n_plans": len(result.plans),
                "solve_times_s": result.solve_times_s,
                "wall_time_s": wall,
                "plans": [],
            }
            for plan in result.plans:
                # fill credits for summary using catalog
                credits_by_term = {}
                for t in plan:
                    total = 0
                    for c in t["courses"]:
                        if c["code"] in rules.ELECTIVE_CODES:
                            total += int(c.get("credits") or 3)
                        else:
                            total += int(catalog[c["code"]]["credits"])
                    credits_by_term[t["term"]] = total
                validation = rules.validate_plan(
                    plan, case["transcript"], major, catalog, offerings, start
                )
                entry["plans"].append({
                    "n_terms": len(plan),
                    "graduation_term": plan[-1]["term"] if plan else None,
                    "credits_by_term": credits_by_term,
                    "valid": validation["valid"],
                    "errors": validation["errors"],
                    "warnings": validation["warnings"],
                    "summary": validation.get("summary"),
                })
            # disagreements
            if result.feasible:
                entry["all_plans_valid"] = all(p["valid"] for p in entry["plans"])
                entry["distinct_plan_count"] = len({
                    tuple((t["term"], tuple(sorted(c["code"] for c in t["courses"])))
                          for t in plan)
                    for plan in result.plans
                })
            else:
                entry["all_plans_valid"] = False
                entry["distinct_plan_count"] = 0
            results.append(entry)
            status = "OK" if entry.get("all_plans_valid") else (
                "INFEAS" if not result.feasible else "INVALID"
            )
            print(f"{status:7} {case['id']:28} {obj:12} plans={entry['n_plans']} "
                  f"t={wall:.3f}s {result.diagnosis or ''}")

    payload = {
        "n_students": len(cases),
        "objectives": objectives,
        "results": results,
    }
    OUT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_summary(payload)
    return payload


def _write_summary(payload: dict) -> None:
    results = payload["results"]
    lines = ["# Solver evaluation summary", ""]
    lines.append(f"Students: {payload['n_students']} (demo + synthetic)")
    lines.append(f"Objectives: {', '.join(payload['objectives'])}")
    lines.append(f"Total solve jobs: {len(results)}")
    lines.append("")

    def rate(pred):
        subset = [r for r in results if pred(r)]
        if not subset:
            return "n/a"
        ok = sum(1 for r in subset if r.get("all_plans_valid"))
        feas = sum(1 for r in subset if r["feasible"])
        return f"valid {ok}/{len(subset)} ({100*ok/len(subset):.1f}%), feasible {feas}/{len(subset)}"

    lines.append("## Overall")
    lines.append(f"- {rate(lambda r: True)}")
    lines.append("")
    lines.append("## Per objective")
    for obj in payload["objectives"]:
        lines.append(f"- **{obj}**: {rate(lambda r, o=obj: r['objective'] == o)}")
    lines.append("")
    lines.append("## Per source")
    for src in sorted({r["source"] for r in results}):
        lines.append(f"- **{src}**: {rate(lambda r, s=src: r['source'] == s)}")
    lines.append("")

    times = [t for r in results for t in r.get("solve_times_s") or []]
    walls = [r["wall_time_s"] for r in results]
    if times:
        lines.append("## Solve time (per CP-SAT call, seconds)")
        lines.append(f"- n={len(times)} median={statistics.median(times):.3f} "
                     f"mean={statistics.mean(times):.3f} max={max(times):.3f}")
        lines.append(f"- wall-clock per job: median={statistics.median(walls):.3f} "
                     f"max={max(walls):.3f}")
        lines.append("")

    infeas = [r for r in results if not r["feasible"]]
    invalid = [r for r in results if r["feasible"] and not r.get("all_plans_valid")]
    lines.append("## Infeasible cases")
    if not infeas:
        lines.append("- none")
    else:
        for r in infeas:
            lines.append(f"- {r['student_id']} / {r['objective']}: {r['diagnosis']}")
    lines.append("")
    lines.append("## Feasible but validate_plan failed (disagreements)")
    if not invalid:
        lines.append("- none")
    else:
        for r in invalid:
            for i, p in enumerate(r["plans"]):
                if not p["valid"]:
                    lines.append(f"- {r['student_id']} / {r['objective']} plan{i}: {p['errors'][:3]}")
    lines.append("")
    lines.append("## Notes")
    lines.append("- Solver plans are checked with the app's own `rules.validate_plan`.")
    lines.append("- Relaxations (summer / longer horizon / soft min credits) are applied automatically on infeasibility.")
    lines.append("- Synthetic students generated by `gen_students.py` (seed in manifest).")
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {OUT_JSON} and {OUT_MD}")


if __name__ == "__main__":
    evaluate()
