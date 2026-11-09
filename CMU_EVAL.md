# CMU solver evaluation

`PLANNER_DATASET=cmu python eval_cmu.py` ran the solver on the eight synthetic students in `data/cmu/synthetic/`, then checked each plan with `rules.validate_plan` in units.

**24 / 24 plans valid** (8 students × `fastest`, `balanced`, `preferences`). None of the default attempts was infeasible, so no infeasibility diagnosis was returned. Solve time is the first CP-SAT call. Median 0.280 s, mean 0.488 s, max 3.342 s (`syn_cmu_ai_fresh`, preferences).

Plans can land a few units over 360. Open gen-ed budgets are not reduced when a named course could also count, and elective placeholders are scheduled in whole blocks.

## Fastest objective

| Student | Graduates | Fall/Spring terms | Units | Solve (s) | Valid |
|---|---|---|---|---|---|
| syn_cmu_cs_fresh | Fall 2030 | 7 | 362 | 0.209 | yes |
| syn_cmu_cs_soph | Spring 2029 | 5 | 368 | 0.206 | yes |
| syn_cmu_cs_retake | Spring 2029 | 5 | 360 | 0.231 | yes |
| syn_cmu_cs_behind | Spring 2030 | 7 | 371 | 0.305 | yes |
| syn_cmu_ai_fresh | Fall 2030 | 7 | 379 | 0.412 | yes |
| syn_cmu_ai_soph | Spring 2029 | 5 | 377 | 0.254 | yes |
| syn_cmu_ai_retake | Fall 2029 | 6 | 386 | 0.172 | yes |
| syn_cmu_ai_behind | Spring 2030 | 7 | 386 | 0.228 | yes |

`balanced` uses more terms and usually finishes in Fall 2030 or Spring 2031. `preferences` tracks `fastest` except for the slower AI freshman solve above. All 24 rows are valid.

Warnings that do not fail validation: prerequisite leaves missing from `cmu_courses.json` are not enforced, and `99-101` has no meeting time in the offerings snapshot.

## Distinct alternatives

Same students, `fastest`, `num_plans=3`. "Before" is `min_assignment_distance=1` (any difference). "After" is the default of 4.

| Student | Before min distance | After min distance | Plans returned (before → after) |
|---|---|---|---|
| syn_cmu_cs_fresh | 31 | 4 | 3 → 3 |
| syn_cmu_cs_soph | 15 | 6 | 3 → 3 |
| syn_cmu_cs_retake | 24 | 4 | 3 → 3 |
| syn_cmu_cs_behind | 26 | 4 | 3 → 3 |
| syn_cmu_ai_fresh | 36 | 4 | 3 → 3 |
| syn_cmu_ai_soph | 4 | 4 | 3 → 3 |
| syn_cmu_ai_retake | 18 | 4 | 3 → 3 |
| syn_cmu_ai_behind | 23 | 4 | 3 → 3 |

The distance-4 search still returns three plans. Several of those plans sit closer together than the three the distance-1 search happened to find first. The cut only rejects a plan below 4, so a minimum of 4 is the constraint working, not a failure to diversify.

On the mock demo students a one-course move is a legal "difference" under the old cut. Minimum pairwise distance from the same run:

| Student | Distance 1 | Distance 4 |
|---|---|---|
| alex.rivera | 2 | 4 |
| jamie.chen | 28 | 18 |
| sam.okafor | 2 | 6 |

Alex's three distance-1 plans differed by 2, 2, and 4 assignments. The distance-4 plans differed by 4, 4, and 4. Jamie was already diverse; the second search found a closer set that is still at least 4 apart. A later rerun of Sam produced different pairs, because CP-SAT with four workers does not fix the search order. The tests lock the distance constraint on a two-plan fixture rather than on these demo pairs.

A two-course fixture in `test_solver.py` locks the rule: with only Fall 2027 and Spring 2028 available, distance 1 returns a second plan that moves one course (distance 2); distance 4 returns that single plan and explains that no second plan meets the minimum difference.

Mock students who are already one term from graduation (`syn_cs_near_grad`, `syn_math_near_grad`) have only one feasible assignment even at distance 1. `eval_solver.py` therefore reports 1 plan instead of 2 for those six jobs (2 students × 3 objectives) and still validates the plan it returns.

## Known limitations

- Open gen-ed buckets and "any 200-level SCS course" are unit budgets plus notes, not real course lists. Lab, same-department, and exclusion-list wording is not checked.
- A named humanities or ethics course can also sit inside the 63-unit humanities budget, so the budget can over-require.
- Prerequisite leaves missing from `cmu_courses.json` are warnings, not constraints.
- `min_grade: C` on the scraped majors is a catalog heuristic. The `uncertain` flag marks rules the scraper was not sure about.
- Offerings are a snapshot. A major option with no row is not offered. Undated sections skip the overlap check.
- 45 units is a derived planning load (360/8), not a published SCS cap. 54 is a hard cap so the planner does not file an overload.
- A short final term under 36 units warns and still passes. CMU requires associate-dean permission for that.
- Corequisites, QPA, the 180-unit residency rule, entry-year catalogs, and placement waivers beyond "already on the transcript" are not modeled.
- Statistics and Machine Learning and Information Systems load with the dataset. This table covers AI and CS only.
- CP-SAT with four search workers can return different feasible alternatives across runs. The distance constraint is what the tests lock.
- The agent path was tested with a fake OpenAI client. No live model call was made.
