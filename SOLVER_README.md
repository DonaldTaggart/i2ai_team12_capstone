# Deterministic schedule solver

`solver.py` builds semester plans with OR-Tools CP-SAT. Every returned plan is shaped for `rules.validate_plan`: a list of `{term, courses: [{code, credits, units?}]}`.

`solver_tool.py` wraps that for the agent. The system prompt tells the model to call `solve_schedule` first with the logged-in student id and the preference text, then explain the result. Catalog and offerings lookups require course codes or a term and return a page, not the whole table. The tool result sent back to the model is a short summary; the full term lists stay on the server so plan normalization can restore units.

## What it optimizes

| Objective | What is minimized |
|---|---|
| `fastest` | Last term used, then elective-placeholder units |
| `balanced` | The heaviest term, then the last term |
| `preferences` | Same as fastest, plus penalties for overloaded terms, light terms, and Friday meetings |

Asking for `num_plans` greater than 1 adds a no-good cut after each solution. The next plan must differ from every previous plan by at least `MIN_PLAN_ASSIGNMENT_DISTANCE` course-term assignments (default 4). The distance is the size of the symmetric difference of `(course, term)` pairs, ignoring `ELECTIVE` placeholders. Moving one course from Fall to Spring is distance 2, so it does not count as a distinct alternative under the default.

If fewer distinct feasible plans exist, the solver returns the ones it found and says so in `diagnosis`. It does not pad the list with near-duplicates.

If a hard "no Friday classes" request makes the model infeasible, the solver retries with Friday as a soft penalty and says that it did so.

Relative phrases such as "junior spring" and "next fall" are resolved on the server from the student's entry year and the planning start. The user message lists the upcoming terms with those labels. A phrase like "max 12 credits in junior spring" becomes a hard `term_caps` entry for that one term. `prefer_max_credits` stays a soft target for every term.

## Run the checks

```bash
python -m unittest discover -v
python gen_students.py          # rewrite data/synthetic (seed 89112)
python eval_solver.py           # mock students, writes EVAL_SUMMARY.md
python gen_cmu_students.py      # rewrite data/cmu/synthetic
PLANNER_DATASET=cmu python eval_cmu.py
```

`data/banner_shacrse_student_export.csv` is the one-row Banner header example the transcript parser tests expect. It is not a real student.

Mock results from `eval_solver.py` are in `EVAL_SUMMARY.md`. CMU results are in `CMU_EVAL.md`.
