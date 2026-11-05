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

Relative phrases such as "junior spring" and "next fall" are resolved on the server from the student's entry year and the planning start. The user message lists the upcoming terms with those labels.

## Preferences: hard constraints and goal programming

The model decides which preferences the student stated, whether each one is hard or soft, and the strength of each soft preference (`low`, `medium`, or `high`). Numeric weights stay in `config.py`. Deviations are scaled so 3 units and 1 credit weigh the same.

Priority is fixed:

1. Hard constraints (`term_caps`, a Friday ban, `graduate_by`).
2. On-time graduation: the fastest feasible finish under those constraints.
3. Soft goals, weighted by strength. A preferred-load baseline sits between low and medium, so a low request will not push another term over the preferred load, and medium or high will. A light term's target is the full-time minimum (36 units or 12 credits).
4. Tie-breakers: fewer elective placeholders, then filling the light term up to its target without adding placeholders.

The only reorder is an explicit student trade-off, such as "I'd rather graduate a term later than have a heavy junior spring". The model may then set `priority: "above_graduation"` or `allow_delay_terms`. Without that phrase the server drops the flag. The default allowance is one extra term. High strength alone does not delay graduation. "Graduating on time matters more" keeps the fixed order.

Each soft goal is reported with its target, achieved value, deviation, strength, and a reason when it is not met (for example, "lighter would require an extra term").

Chosen weights (`goal_strength_weights`): low 1, medium 6, high 18. Preferred-load baseline 3. One Friday-meeting course counts as 12 workload units before the dataset scale.

On the CMU AI sophomore, junior spring is Spring 2028 and the fastest finish is Spring 2029 (43 units that spring). Each grid row is three solves, one per strength. Delay is terms past that finish.

| low | medium | high | baseline | Spring 2028 units | delay | seconds |
|---|---|---|---|---|---|---|
| 1 | 4 | 12 | 2 | 45 / 36 / 36 | 0 | 1.33 |
| 1 | 6 | 18 | 3 | 45 / 36 / 36 | 0 | 1.31 |
| 1 | 8 | 24 | 4 | 45 / 36 / 36 | 0 | 0.88 |
| 2 | 5 | 15 | 3 | 45 / 36 / 36 | 0 | 0.93 |
| 1 | 10 | 30 | 5 | 45 / 36 / 36 | 0 | 0.95 |
| 1 | 3 | 9 | 3 | 45 / 45 / 36 | 0 | 1.35 |

The chosen row is low 1, medium 6, high 18, baseline 3. Medium is twice the baseline, so it reaches the 36-unit floor; low stays at the preferred 45. When medium equals the baseline, the term stays at 45. The same weights on a 15-credit mock packing fixture give 15 / 12 / 12 with no delay. Avoid-Friday on the AI sophomore drops Friday courses from 4 to 3 at every strength; the other three meetings have no Friday-free section even with one extra term.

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
