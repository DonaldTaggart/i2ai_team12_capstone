# CMU Data Collection and Quality Improvement

## Overview

This update expands the CMU course catalog, improves
prerequisite coverage, and introduces synthetic students
for Statistics and Machine Learning.

## Data Sources

- CMU 2026–2027 Undergraduate Course Catalog
- CMU Electrical and Computer Engineering course listings
- Existing CMU seasonal course offerings dataset

Only public academic data was collected.
All student records are synthetic.

## Results

| Metric | Before | After |
|---|---:|---:|
| Raw catalog records | 969 | 988 |
| Missing prerequisite codes | 85 | 76 |
| CMU synthetic students | 8 | 12 |
| Majors with demo accounts | 2 | 3 |
| Solver evaluation scenarios | 24 | 36 |

- Added 19 course records.
- Resolved 9 missing prerequisite codes (10.6% reduction).
- Introduced no new missing prerequisite codes.
- Preserved all original course records.
- Added four synthetic Statistics and Machine Learning
  students: freshman, sophomore, retake, and behind pace.
- Successfully created all four new demo accounts.

## Evaluation

All original 24 AI and CS evaluation cases passed
after the catalog expansion.

The first expanded evaluation passed 35 of 36 cases.

Three subsequent stability runs produced:

| Run | Passed | Total |
|---|---:|---:|
| 1 | 35 | 36 |
| 2 | 36 | 36 |
| 3 | 36 | 36 |
| Total | 107 | 108 |

Repeated evaluation pass rate: 99.1%.

## Known Limitations

- 76 prerequisite codes remain missing from the catalog.
- The current solver may treat missing prerequisite
  records as satisfied.
- Course 18-453 has catalog data but no offering record.
- Fractional-unit writing courses 76-106, 76-107,
  and 76-108 were not added due to integer-unit constraints.
- Graduate-level enrollment restrictions and
  anti-requisites are not fully modeled.
- Statistics and Machine Learning degree requirements
  contain existing approximate parsing rules.
- Synthetic transcript histories have not been fully
  audited for historical scheduling feasibility.
- One intermittent validation failure was observed for
  syn_cmu_stats_behind under the preferences objective,
  involving the linear algebra requirement
  (21-240, 21-241, or 21-242).
- The root cause of this intermittent failure remains
  unresolved.

## Reproduction

Run the following commands from the repository root:

    python gen_cmu_students.py
    python seed_data.py
    PLANNER_DATASET=cmu python -c "from eval_cmu import evaluate_cmu; evaluate_cmu()"

Note: seed_data.py rebuilds the local demo database.
Back up existing local records before running it.

## Data Protection

No real student transcripts, grades, or personal
information were collected or stored.
All added student personas are fictional.
