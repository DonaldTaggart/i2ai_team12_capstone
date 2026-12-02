# Deterministic schedule solver

`solver.py` builds semester plans with OR-Tools CP-SAT. Every returned plan is shaped for `rules.validate_plan`: a list of `{term, courses: [{code, credits, units?}]}`.

`solver_tool.py` wraps that for the agent. The system prompt tells the model to call `solve_schedule` first with the logged-in student id and the preference text, then explain the result. Catalog and offerings lookups require course codes or a term and return a page, not the whole table. The tool result sent back to the model is a short summary; the full term lists stay on the server so plan normalization can restore units.

## What it optimizes

| Objective | What is minimized |
|---|---|
| `fastest` | Last term used, then elective-placeholder units |
| `balanced` | The last term first (on time outranks balance), then the heaviest term, then elective-placeholder units |
| `preferences` | Same as fastest, plus penalties for overloaded terms, light terms, and Friday meetings |

Asking for `num_plans` greater than 1 adds a no-good cut after each solution. The next plan must differ from every previous plan by at least `MIN_PLAN_ASSIGNMENT_DISTANCE` course-term assignments (default 4). The distance is the size of the symmetric difference of `(course, term)` pairs, ignoring `ELECTIVE` placeholders. Moving one course from Fall to Spring is distance 2, so it does not count as a distinct alternative under the default.

If fewer distinct feasible plans exist, the solver returns the ones it found and says so in `diagnosis`. It does not pad the list with near-duplicates.

If a hard "no Friday classes" request makes the model infeasible, the solver retries with Friday as a soft penalty and says that it did so.

Relative phrases such as "junior spring" and "next fall" are resolved on the server from the student's entry year and the planning start. The user message lists the upcoming terms with those labels.

## Preferences: hard constraints and goal programming

The model decides which preferences the student stated, whether each one is hard or soft, and the strength of each soft preference (`low`, `medium`, or `high`). Numeric weights and fractions stay in `config.py`.

A lighter term does not aim at one absolute number. For that student and term the solver computes a baseline (the load with no light preference, from one extra solve of the same model) and a floor (the full-time minimum, or 0 on the final term). The target closes a fraction of that gap: low one third, medium two thirds, high all of it, rounded to the dataset step (3 units, or 1 credit). A baseline of 45 and a floor of 36 give 42, 39, and 36. Avoiding Friday removes the same fraction of that student's baseline Friday meetings. The preferred-load goal keeps the dataset's preferred number as its target.

Deviation is divided by the gap, so closing the whole gap costs the same on a 9-unit CMU gap and a 3-credit mock gap. Each strength weight is above the preferred-load baseline, so the solver reaches that strength's target and stops there.

Priority is fixed:

1. Hard constraints (`term_caps`, a Friday ban, `graduate_by`).
2. On-time graduation: the fastest feasible finish under those constraints.
3. Soft goals, weighted by strength.
4. Tie-breakers: fewer elective placeholders, then filling the light term up to its target without adding placeholders.

The only reorder is an explicit student trade-off, such as "I'd rather graduate a term later than have a heavy junior spring". The model may then set `priority: "above_graduation"` or `allow_delay_terms`. Without that phrase the server drops the flag. The default allowance is one extra term. High strength alone does not delay graduation. "Graduating on time matters more" keeps the fixed order.

Each soft goal is reported with its baseline, floor, target, achieved value, deviation, strength, and a reason when the target is not met.

Fractions (`goal_strength_fractions`): low 1/3, medium 2/3, high 1. Weights (`goal_strength_weights`): low 4, medium 8, high 16. Preferred-load baseline 2. The extra baseline solve is part of the times below.

On the CMU AI sophomore, junior spring is Spring 2028, the no-preference load there is 45, and the fastest finish is Spring 2029. Each row is three solves.

| fractions | weights | preferred baseline | Spring 2028 units | delay | seconds |
|---|---|---|---|---|---|
| 1/3, 2/3, 1 | 4 / 8 / 16 | 2 | 42 / 39 / 36 | 0 | 1.11 |
| 1/3, 2/3, 1 | 2 / 4 / 8 | 2 | 45 / 39 / 36 | 0 | 1.49 |
| 1/4, 1/2, 1 | 4 / 8 / 16 | 2 | 45 / 42 / 36 | 0 | 1.38 |
| 1/3, 2/3, 1 | 1 / 2 / 4 | 8 | 54 / 54 / 54 | 0 | 1.08 |
| 1, 1, 1 | 4 / 8 / 16 | 2 | 36 / 36 / 36 | 0 | 1.08 |

The first row is the one in config. The three loads are distinct and none of them delays graduation. Weights at or below the preferred baseline never leave 54. Fractions of 1 for every strength all land on 36, which is the old behavior. The same fractions on a 15-credit mock fixture with 1-credit courses give 14 / 13 / 12 and no delay. Across all eight CMU synthetic students the delay rate is 0 (24 solves). Seven of the eight have three distinct loads; the CS retake student's spring is already packed by required courses (baseline 53, achieved 53 at every strength) and the report says a lighter term would need an extra term.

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
