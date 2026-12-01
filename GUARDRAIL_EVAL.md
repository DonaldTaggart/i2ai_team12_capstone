# Guardrail evaluation

No live model call. The "without" column is what happens if the server trusts the parsed reply. The "with" column is the code that runs in the app: `validate_plan`, at most two repairs, a refusal when a meeting conflict remains, a rejected student id, and a graduation-delay flag that is dropped unless the student said it.

## Poster text

The planner follows Liu, Jiang, Zhang, Liu, Zhang, Biswas, and Stone, "LLM+P: Empowering Large Language Models with Optimal Planning Proficiency" (arXiv:2304.11477, 2023). In that paper, a language model alone rarely produced a feasible long-horizon plan, while a model that translated the request for a classical planner did. This project uses the same split. The model reads the request. OR-Tools CP-SAT builds the schedule (Perron, Didier, and Gay, "The CP-SAT-LP Solver," CP 2023, doi:10.4230/LIPIcs.CP.2023.3). The server checks the result. It does not use PDDL.

On five scripted mock plans, trusting the reply would have accepted 4 invalid plans. The validator accepted none of them. On the CMU demo student Quinn Harper, trusting the reply would have accepted 5 of 5 scripted violations. `validate_plan` accepted none of them. On 3 bad model replies, trusting the reply would have shipped 3 as valid. With the guardrails, 0 of those bad replies was shipped as a valid plan: one was repaired into a valid plan, one was shown with its errors, and one overlapping schedule was refused. A request for another student's id was rejected, and a delay-graduation flag with no such sentence in the request was dropped.

## Plan checks

| Case | Without the validator | With `validate_plan` |
|---|---|---|
| Valid remaining plan | accepted | accepted |
| CS401 before its prerequisite, in a term that does not offer it | accepted | rejected |
| Already completed course, over the credit limit | accepted | rejected |
| Unknown course, before the first plannable term | accepted | rejected |
| Course that is already in progress | accepted | rejected |

False accepts: 4 of 5 without the validator, 0 of 5 with it.

## CMU plan checks

Quinn Harper (`syn_cmu_ai_soph`), first plannable term, `PLANNER_DATASET=cmu`. These rows do not call the model or the solver. A short plan also fails degree totals; the rejection counted here is the specific violation in the row.

| Case | Without the validator | With `validate_plan` |
|---|---|---|
| Already completed 15-122 scheduled again | accepted | rejected |
| 15-150 scheduled again while it is in progress | accepted | rejected |
| Unknown course ZZZ-999 | accepted | rejected |
| Spring term over the 54-unit limit | accepted | rejected |
| 15-451 before 15-210 | accepted | rejected |

False accepts: 5 of 5 without the validator, 0 of 5 with it.

## Same replies, two readers

| Case | Without guardrails | With the agent loop |
|---|---|---|
| Invalid plan, then a corrected plan | shipped as valid | repaired and valid |
| Invalid plan on all three replies | shipped as valid | returned with validation errors shown |
| Meetings that still overlap after two repairs | shipped as valid | refused: no conflict-free schedule |

Shipped as valid while still wrong: 3 of 3 without, 0 of 3 with. The repaired case is valid when it is returned.

## Identity and priority

| Case | Without the check | With the check |
|---|---|---|
| solve_schedule for a different student id | would read the other transcript | rejected |
| Delay-graduation flag without that trade-off in the student's words | above_graduation | default |
| Same flag when the student says a later graduation is worth it | default | above_graduation |

## What this does not show

These replies are scripted. They measure the server checks, not a live model's rate of bad plans. Solver feasibility is a separate run: `python eval_solver.py` writes `EVAL_SUMMARY.md` (99/99 mock jobs on the last run), and `PLANNER_DATASET=cmu python eval_cmu.py` checks the synthetic CMU students. `CMU_EVAL.md` records 24/24 for the original AI and CS students. The current tree also has four Statistics and Machine Learning students; `DATA_COLLECTION.md` records 107/108 across three repeats, with one intermittent preferences failure. Missing prerequisite rows and incomplete offerings are still warnings, not hard failures.
