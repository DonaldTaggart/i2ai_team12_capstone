# CMU units dataset

Select it with `PLANNER_DATASET=cmu`. The default dataset stays the mock credit-hour catalog.

| File | Role |
|---|---|
| `cmu_courses.json` | 969 catalog courses: title, units, `prereq_text`, and/or `prereq_tree` |
| `cmu_majors.json` | B.S. Artificial Intelligence, Computer Science, Statistics and Machine Learning, Information Systems |
| `synthetic/` | Eight fictional Banner-format students (AI and CS only) |

Semester availability comes from `data/offerings_cmu.html`. Course codes there are unhyphenated (`15122`); the loader maps them to catalog codes (`15-122`). A section marked offered with blank days or times is still schedulable. Overlap is not checked for that section, and the validator warns instead of rejecting it. `99-101` (Computing @ Carnegie Mellon) is the common case.

`scripts/scrape_cmu_catalog.py` is the parser that produced the JSON from the public undergraduate catalog. The checked-in JSON is what the app loads; re-running the scraper needs network access and writes next to the script, not into this folder.

## Workload defaults

These are the values in `config.py`. Override them with the matching environment variables. They are planner caps, not a substitute for an advisor or associate-dean approval.

| Setting | Default | Source |
|---|---|---|
| `MIN_UNITS_PER_TERM` | 36 | Full-time status is 36 units. Dropping below 36 requires an associate dean. [Undergraduate Academic Regulations, Full-Time Status](http://coursecatalog.web.cmu.edu/aboutcmu/undergraduateacademicregulations/) |
| `MAX_UNITS_PER_TERM` | 54 | In SCS, any schedule over 54 units is an overload and needs an advisor plus the SCS associate dean. The planner does not schedule overloads. [SCS catalog, Overload](http://coursecatalog.web.cmu.edu/schools-colleges/schoolofcomputerscience/) |
| `MAX_SUMMER_UNITS` | 24 | Undergraduates are limited to 24 units in summer without advisor approval. [Undergraduate Academic Regulations, Summer Classes](http://coursecatalog.web.cmu.edu/aboutcmu/undergraduateacademicregulations/) |
| `PREFERRED_UNITS_PER_TERM` | 45 | **Derived, not a published cap.** The HUB defines a normal load as degree units divided by the number of semesters. B.S. AI and B.S. CS are 360 units; the sample four-year schedules use 8 semesters; 360/8 = 45. |
| `CMU_GRADUATION_UNITS` | unset | When set, overrides every CMU major's `total_units`. Otherwise each major uses the total on its catalog page (360 for AI and CS). |

A unit is a third of a traditional credit hour on the same regulations page ("Units").

University-wide, an advisor may approve an overload of up to 12 units above the department's normal load; a larger overload needs an associate dean ([HUB course overload](https://www.cmu.edu/hub/registrar/registration/course-overload.html)). This planner never exceeds 54, so it does not use that approval path.

**Unconfirmed.** The last planned term may fall below 36 units. The validator warns and still accepts it, matching the mock rule that the final term can be short. CMU itself requires associate-dean permission to drop below full-time status. QPA, the 180-unit residency rule, and entry-year catalog changes are not enforced.

## Open requirements

Named courses and finite "choose N" groups are scheduled as real courses. These are not:

- SCS Science and Engineering: 36 units (four courses of at least 9 units, one lab, two from the same department). The department list is a note, not a course list.
- SCS Humanities and Arts: 63 units across Dietrich and CFA, with some Tepper categories.
- "Any 200-level or higher SCS course" and other open electives: `choose` times 9 units, unless the rule states a different unit count.

Each becomes a unit budget. The solver must place at least that many units of `ELECTIVE` placeholders (up to 12 units each). The note is copied onto the plan. A named humanities or ethics course can also sit inside the 63-unit budget, so the budget can over-count. Math `21-xxx` does not count toward the 36 science units.

## Prerequisite trees

`{and: [...]}` and `{or: [...]}` are enforced. A flat list is an AND, which keeps the mock catalog's messages. A leaf that is not in `cmu_courses.json` is treated as already satisfied and reported as a warning. The solver does not pull that leaf back into the plan. `15-112` and `21-090` are in the catalog, so they are scheduled when a later course still needs them.

## Synthetic students

All eight are invented. The credit-hours column stores units. Nobody in this folder is a real student.

| Id | Major | Situation |
|---|---|---|
| `syn_cmu_cs_fresh` | Computer Science | Empty transcript, starts Fall 2027 |
| `syn_cmu_cs_soph` | Computer Science | On track through Fall 2026 |
| `syn_cmu_cs_retake` | Computer Science | D in 15-122; 15-213 not yet taken |
| `syn_cmu_cs_behind` | Computer Science | One light fall term, then a stop-out |
| `syn_cmu_ai_fresh` | Artificial Intelligence | AP credit for 21-120 only |
| `syn_cmu_ai_soph` | Artificial Intelligence | On track through Fall 2026 |
| `syn_cmu_ai_retake` | Artificial Intelligence | D in 15-122 |
| `syn_cmu_ai_behind` | Artificial Intelligence | 15-122 withdrawn in Spring 2026 |

Regenerate with `python gen_cmu_students.py`. `python seed_data.py` copies each file to `data/banner_<id>.csv` and creates a login (`demo-pass-cmu-1` through `demo-pass-cmu-8`, in the order above). Those accounts are in the same SQLite database as the mock students. Sign in with `PLANNER_DATASET=cmu` so the page and the solver use units.
