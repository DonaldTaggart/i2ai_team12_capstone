"""Combine extended live-eval runs from several models into one comparison.

    python eval_compare_models.py

Reads every EVAL_LIVE_EXTENDED*_RAW.json in the repo (one per model, written by
eval_live_extended.py --label ...) and writes EVAL_MODEL_COMPARISON.md. Only
task ids present in every run are compared, so the rows are paired.
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "EVAL_MODEL_COMPARISON.md"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def rate(k: int, n: int) -> str:
    if not n:
        return "-"
    lo, hi = wilson(k, n)
    return f"{k}/{n} ({k / n:.0%}, {lo:.0%}-{hi:.0%})"


def load_runs() -> list[dict]:
    runs = []
    for path in sorted(ROOT.glob("EVAL_LIVE_EXTENDED*_RAW.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        meta = raw.get("metadata", {})
        runs.append({
            "label": meta.get("label") or meta.get("model") or path.stem,
            "model": meta.get("model", "?"),
            "file": path.name,
            "rows": {(r["id"], r.get("repeat", 0)): r for r in raw.get("rows", [])},
        })
    return runs


def main():
    runs = load_runs()
    if not runs:
        raise SystemExit("no EVAL_LIVE_EXTENDED*_RAW.json files found")
    shared = set.intersection(*(set(r["rows"]) for r in runs))
    if not shared:
        raise SystemExit("the runs share no task ids")

    main_lines, tier_lines, fid_lines = [], [], []
    check_kinds = set()
    per_run_checks = {}
    for run in runs:
        rows = [run["rows"][k] for k in sorted(shared)]
        n = len(rows)
        a = [r["baseline"] for r in rows]
        b = [r["full_system"] for r in rows]
        lat = [x["elapsed_s"] for x in b if x.get("elapsed_s") is not None]
        tok = [x.get("prompt_tokens", 0) + x.get("completion_tokens", 0) for x in b]
        failed_runs = sum(1 for x in b if x.get("outcome") in ("refused", "error"))
        called = sum(1 for x in b if x.get("solve_schedule_called"))
        main_lines.append(
            f"| {run['label']} | `{run['model']}` | {rate(sum(1 for x in a if x.get('valid')), n)} | "
            f"{rate(sum(1 for x in b if x.get('valid')), n)} | "
            f"{sum(1 for x in a if x.get('preference_met'))}/{n} | {sum(1 for x in b if x.get('preference_met'))}/{n} | "
            f"{sum(1 for x in b if x.get('first_pass_valid'))}/{n} | {called}/{n} | {failed_runs} | "
            f"{statistics.median(lat):.1f} | {round(statistics.mean(tok)) if tok else '-'} |"
        )
        cells = []
        for tier in ("easy", "medium", "hard"):
            sub = [r["full_system"] for r in rows if r["tier"] == tier]
            cells.append(f"{sum(1 for x in sub if x.get('preference_met'))}/{len(sub)}" if sub else "-")
        tier_lines.append(f"| {run['label']} | " + " | ".join(cells) + " |")
        counts = defaultdict(lambda: [0, 0])
        for x in b:
            for c in x.get("checks", []):
                kind = c["check"].split()[0]
                counts[kind][1] += 1
                counts[kind][0] += int(bool(c["ok"]))
                check_kinds.add(kind)
        per_run_checks[run["label"]] = counts

    kinds = sorted(check_kinds)
    for run in runs:
        counts = per_run_checks[run["label"]]
        fid_lines.append(
            f"| {run['label']} | " + " | ".join(
                f"{counts[k][0]}/{counts[k][1]}" if counts[k][1] else "-" for k in kinds
            ) + " |"
        )

    md = f"""# Model Comparison (extended live eval)

{len(shared)} paired tasks shared by {len(runs)} run(s): {', '.join(f'`{r["file"]}`' for r in runs)}. Built by `python eval_compare_models.py`. Rates show 95% Wilson intervals.

## Validity and fidelity

| Run | Model | LLM-only valid | Full system valid | LLM-only pref met | Full system pref met | Full first-pass valid | Called solve_schedule | Refused/errored | Full median latency (s) | Full mean tokens |
|---|---|---|---|---|---|---|---|---|---|---|
{chr(10).join(main_lines)}

In the full system, CP-SAT builds the plan and the server validates it, so validity depends little on the model. Preference fidelity (turning the request into the right constraints and reporting honestly) is where model size shows.

## Full-system preferences met, by tier

| Run | Easy | Medium | Hard |
|---|---|---|---|
{chr(10).join(tier_lines)}

## Full-system checks passed, by kind

| Run | {' | '.join(kinds)} |
|---|{'---|' * len(kinds)}
{chr(10).join(fid_lines)}

## What this does not show

Each model ran once per task, served by a single endpoint. Open models ran through vLLM's OpenAI-compatible server with its tool-call parser, so some failures may come from parsing rather than the model itself; check the raw files for malformed tool calls before drawing conclusions about a model.
"""
    OUT.write_text(md, encoding="utf-8")
    print(md)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
