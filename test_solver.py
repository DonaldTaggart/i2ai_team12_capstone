"""Unit tests for the CP-SAT solver and data helpers."""
from __future__ import annotations

import unittest

import data_access as da
import rules
from data_checks import normalize_code, prereqs_as_tree, iter_prereq_leaves, check_all
from solver import SolveOptions, solve_schedule, _build_horizon, _courses_overlap


class NormalizeTests(unittest.TestCase):
    def test_normalize_code(self):
        self.assertEqual(normalize_code("15-122"), "15122")
        self.assertEqual(normalize_code("CS101"), "CS101")
        self.assertEqual(normalize_code(" 15 122 "), "15122")

    def test_prereq_tree_flat_is_and(self):
        tree = prereqs_as_tree(["CS102", "MATH210"])
        self.assertEqual(tree, {"and": ["CS102", "MATH210"]})
        self.assertEqual(set(iter_prereq_leaves(tree)), {"CS102", "MATH210"})

    def test_prereq_tree_or(self):
        tree = {"or": ["21-127", "15-151"]}
        self.assertEqual(set(iter_prereq_leaves(tree)), {"21-127", "15-151"})


class HorizonTests(unittest.TestCase):
    def test_fall_spring_horizon(self):
        terms = _build_horizon("Spring 2027", include_summer=False, horizon_fs=4)
        self.assertEqual(terms, ["Spring 2027", "Fall 2027", "Spring 2028", "Fall 2028"])

    def test_with_summer(self):
        terms = _build_horizon("Spring 2027", include_summer=True, horizon_fs=2)
        self.assertIn("Summer 2027", terms)
        self.assertEqual(terms[0], "Spring 2027")


class SolverConstraintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = da.load_catalog()
        cls.offerings = da.load_offerings()
        cls.majors = da.load_majors()

    def _jamie(self):
        with da._connect() as conn:
            row = conn.execute(
                "SELECT id FROM students WHERE username='jamie.chen'"
            ).fetchone()
        return da.get_transcript(row["id"])

    def _alex(self):
        with da._connect() as conn:
            row = conn.execute(
                "SELECT id FROM students WHERE username='alex.rivera'"
            ).fetchone()
        return da.get_transcript(row["id"])

    def _sam(self):
        with da._connect() as conn:
            row = conn.execute(
                "SELECT id FROM students WHERE username='sam.okafor'"
            ).fetchone()
        return da.get_transcript(row["id"])

    def test_prereq_ordering(self):
        transcript = self._jamie()
        major = self.majors["Mathematics"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(objective="fastest", num_plans=1),
        )
        self.assertTrue(result.feasible)
        plan = result.plans[0]
        states = rules.course_states(
            transcript, set(major.get("min_grade_applies_to", [])),
            major.get("min_grade", "C"),
        )
        done = {c for c, s in states.items() if s["state"] in rules.SATISFIED_STATES}
        planned_in = {}
        for t in plan:
            key = rules.term_key(t["term"])
            for c in t["courses"]:
                code = c["code"]
                if code in rules.ELECTIVE_CODES:
                    continue
                planned_in[code] = key
                for pre in self.catalog[code].get("prereqs") or []:
                    if pre in done:
                        continue
                    self.assertIn(pre, planned_in, msg=f"{code} missing earlier {pre}")
                    self.assertLess(planned_in[pre], key, msg=f"{code} vs {pre}")

    def test_offering_season(self):
        transcript = self._alex()
        major = self.majors["Computer Science"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1),
        )
        self.assertTrue(result.feasible)
        for t in result.plans[0]:
            season = rules.parse_term(t["term"])[1]
            for c in t["courses"]:
                if c["code"] in rules.ELECTIVE_CODES:
                    continue
                self.assertIn(season, self.offerings[c["code"]]["terms"])

    def test_no_time_conflicts(self):
        transcript = self._jamie()
        major = self.majors["Mathematics"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1),
        )
        self.assertTrue(result.feasible)
        for t in result.plans[0]:
            season = rules.parse_term(t["term"])[1]
            codes = [c["code"] for c in t["courses"] if c["code"] not in rules.ELECTIVE_CODES]
            for i, a in enumerate(codes):
                for b in codes[i + 1:]:
                    self.assertFalse(
                        _courses_overlap(self.offerings, a, b, season),
                        msg=f"{t['term']}: {a} overlaps {b}",
                    )

    def test_credit_caps(self):
        transcript = self._jamie()
        major = self.majors["Mathematics"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1),
        )
        self.assertTrue(result.feasible)
        for t in result.plans[0]:
            total = 0
            for c in t["courses"]:
                if c["code"] in rules.ELECTIVE_CODES:
                    total += int(c.get("credits") or 3)
                else:
                    total += self.catalog[c["code"]]["credits"]
            season = rules.parse_term(t["term"])[1]
            if season == "Summer":
                self.assertLessEqual(total, 9)
            else:
                self.assertLessEqual(total, 18)

    def test_retake_scheduled(self):
        transcript = self._sam()
        major = self.majors["Computer Science"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1),
        )
        self.assertTrue(result.feasible)
        planned = {c["code"] for t in result.plans[0] for c in t["courses"]}
        self.assertIn("CS102", planned)  # D+ retake

    def test_choose_n_groups(self):
        transcript = self._jamie()
        major = self.majors["Mathematics"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1),
        )
        self.assertTrue(result.feasible)
        v = rules.validate_plan(
            result.plans[0], transcript, major, self.catalog, self.offerings, start
        )
        self.assertTrue(v["valid"], v["errors"])
        # no "still needs" group errors
        self.assertFalse(any("needs" in e and "more course" in e for e in v["errors"]))

    def test_infeasible_diagnosis_short_horizon(self):
        transcript = self._jamie()  # nearly empty — needs many terms
        major = self.majors["Mathematics"]
        start = rules.planning_start_term(transcript)
        # Force tiny horizon and no relaxations by calling _solve_once path via options
        # solve_schedule will try relaxations; instead poke with allow_soft and tiny horizon
        # after exhausting, diagnosis should be set if still bad.
        # Use a fake major that requires a course never offered:
        bad_major = {
            **major,
            "required_courses": list(major["required_courses"]) + ["NOSUCH999"],
            "groups": [],
        }
        # NOSUCH not in catalog/pool — actually missing from catalog will fail earlier.
        # Remove all offerings seasons by using empty offerings for a required course:
        offerings = {k: dict(v) for k, v in self.offerings.items()}
        for code in major["required_courses"]:
            if code not in {"MATH101", "ENG101"}:  # jamie has these via AP
                offerings[code] = {"title": code, "terms": [], "schedule": {}}
        result = solve_schedule(
            transcript, major, self.catalog, offerings, start,
            SolveOptions(horizon_terms=2, num_plans=1, include_summer=False),
        )
        self.assertFalse(result.feasible)
        self.assertTrue(result.diagnosis)
        self.assertIn("Infeasible", result.diagnosis)

    def test_validate_plan_agrees_on_demos(self):
        for loader, mname in [(self._alex, "Computer Science"),
                              (self._jamie, "Mathematics"),
                              (self._sam, "Computer Science")]:
            transcript = loader()
            major = self.majors[mname]
            start = rules.planning_start_term(transcript)
            result = solve_schedule(
                transcript, major, self.catalog, self.offerings, start,
                SolveOptions(objective="fastest", num_plans=2),
            )
            self.assertTrue(result.feasible, msg=f"{mname}: {result.diagnosis}")
            for plan in result.plans:
                v = rules.validate_plan(
                    plan, transcript, major, self.catalog, self.offerings, start
                )
                self.assertTrue(v["valid"], msg=f"{mname}: {v['errors']}")


def _tiny_two_plan_world():
    """Two feasible plans that differ by moving one course (symmetric difference 2).

    A and C are Fall-only; B can also run in Spring. The fastest plan puts all
    three in Fall. The only other plan moves B to Spring.
    """
    def course(code):
        return {"code": code, "title": code, "credits": 6, "prereqs": [], "description": ""}

    catalog = {code: course(code) for code in ("AAA", "BBB", "CCC")}
    def section(days, start, end):
        return {"days": days, "start": start, "end": end}

    offerings = {
        "AAA": {"title": "AAA", "terms": ["Fall"], "schedule": {"Fall": section(["Mon"], "09:00", "09:50")}},
        "CCC": {"title": "CCC", "terms": ["Fall"], "schedule": {"Fall": section(["Tue"], "09:00", "09:50")}},
        "BBB": {"title": "BBB", "terms": ["Fall", "Spring"], "schedule": {
            "Fall": section(["Wed"], "09:00", "09:50"),
            "Spring": section(["Wed"], "09:00", "09:50"),
        }},
    }
    major = {
        "degree": "B.S.",
        "total_credits": 18,
        "min_grade": "C",
        "min_grade_applies_to": [],
        "required_courses": ["AAA", "BBB", "CCC"],
        "groups": [],
    }
    return catalog, offerings, major


def _load(plan, term):
    for item in plan:
        if item["term"] == term:
            return sum(int(course["credits"]) for course in item["courses"])
    return 0


class GoalProgrammingTests(unittest.TestCase):
    def _pack(self, credits, count, total=None):
        codes = [f"C{i}" for i in range(count)]
        catalog = {
            code: {"code": code, "title": code, "credits": credits, "prereqs": [], "description": ""}
            for code in codes
        }
        offerings = {
            code: {"title": code, "terms": ["Fall", "Spring"], "schedule": {}, "undated_ok": True}
            for code in codes
        }
        major = {
            "degree": "B.S.",
            "total_credits": total if total is not None else credits * count,
            "min_grade": "C",
            "min_grade_applies_to": [],
            "required_courses": codes,
            "groups": [],
        }
        return catalog, offerings, major

    def test_relative_targets_are_one_third_steps(self):
        from solver import relative_target
        # 45 down to 36, step 3: about 42 / 39 / 36.
        self.assertEqual(relative_target(45, 36, (1, 3), 3), 42)
        self.assertEqual(relative_target(45, 36, (2, 3), 3), 39)
        self.assertEqual(relative_target(45, 36, (1, 1), 3), 36)
        # 15 down to 12, step 1.
        self.assertEqual(relative_target(15, 12, (1, 3), 1), 14)
        self.assertEqual(relative_target(15, 12, (2, 3), 1), 13)
        self.assertEqual(relative_target(15, 12, (1, 1), 1), 12)

    def test_strengths_are_monotonic_when_lightening_has_a_cost(self):
        """One-credit courses so each strength can stop on its own target: 14, 13, then 12."""
        catalog, offerings, major = self._pack(1, 45)
        start = "Fall 2027"
        loads = {}
        grads = {}
        for strength in ("low", "medium", "high"):
            result = solve_schedule(
                [], major, catalog, offerings, start,
                SolveOptions(
                    num_plans=1, objective="preferences", horizon_terms=3,
                    light_term="Spring 2028", light_strength=strength, time_limit_s=5,
                ),
            )
            self.assertTrue(result.feasible, result.diagnosis)
            loads[strength] = _load(result.plans[0], "Spring 2028")
            grads[strength] = result.plans[0][-1]["term"]
            self.assertEqual(result.meta["graduation_delay_terms"], 0)
            goal = result.meta["goals"][0]
            self.assertEqual(goal["floor"], 12)
            self.assertIn("baseline", goal)
        self.assertEqual(grads["low"], grads["medium"])
        self.assertEqual(grads["medium"], grads["high"])
        self.assertGreater(loads["low"], loads["medium"])
        self.assertGreater(loads["medium"], loads["high"])
        self.assertEqual(loads["low"], 14)
        self.assertEqual(loads["medium"], 13)
        self.assertEqual(loads["high"], 12)

    def test_tradeoff_phrase_is_required_to_spend_a_term(self):
        catalog, offerings, major = self._pack(6, 3)
        start = "Fall 2027"
        held = solve_schedule(
            [], major, catalog, offerings, start,
            SolveOptions(
                num_plans=1, objective="preferences", horizon_terms=2,
                light_term="Fall 2027", light_strength="high", time_limit_s=5,
            ),
        )
        self.assertTrue(held.feasible, held.diagnosis)
        self.assertEqual(held.plans[0][-1]["term"], "Fall 2027")
        self.assertEqual(_load(held.plans[0], "Fall 2027"), 18)
        self.assertEqual(held.meta["graduation_delay_terms"], 0)
        self.assertFalse(held.meta["goals"][0]["met"])
        self.assertIn("extra term", held.meta["goals"][0]["reason"])

        traded = solve_schedule(
            [], major, catalog, offerings, start,
            SolveOptions(
                num_plans=1, objective="preferences", horizon_terms=2,
                light_term="Fall 2027", light_strength="high",
                light_priority="above_graduation", allow_delay_terms=1, time_limit_s=5,
            ),
        )
        self.assertTrue(traded.feasible, traded.diagnosis)
        self.assertEqual(traded.plans[0][-1]["term"], "Spring 2028")
        self.assertLessEqual(_load(traded.plans[0], "Fall 2027"), 12)
        self.assertEqual(traded.meta["graduation_delay_terms"], 1)
        self.assertTrue(traded.meta["goals"][0]["met"])
        self.assertIn("extra term", traded.meta["goals"][0]["note"])

    def test_hard_cap_survives_a_high_soft_goal(self):
        catalog, offerings, major = self._pack(9, 2)
        capped = solve_schedule(
            [], major, catalog, offerings, "Fall 2027",
            SolveOptions(
                num_plans=1, objective="preferences", horizon_terms=2,
                light_term="Fall 2027", light_strength="high",
                term_caps={"Fall 2027": 9}, time_limit_s=5,
            ),
        )
        self.assertTrue(capped.feasible, capped.diagnosis)
        self.assertLessEqual(_load(capped.plans[0], "Fall 2027"), 9)
        self.assertTrue(any(item["kind"] == "term_cap" for item in capped.meta["hard_constraints"]))


class TermCapTests(unittest.TestCase):
    def test_per_term_cap_is_hard(self):
        catalog = {
            code: {"code": code, "title": code, "credits": 9, "prereqs": [], "description": ""}
            for code in ("AAA", "BBB")
        }
        def slot(day):
            return {"days": [day], "start": "09:00", "end": "09:50"}

        offerings = {
            "AAA": {"title": "AAA", "terms": ["Fall", "Spring"], "schedule": {"Fall": slot("Mon"), "Spring": slot("Mon")}},
            "BBB": {"title": "BBB", "terms": ["Fall", "Spring"], "schedule": {"Fall": slot("Tue"), "Spring": slot("Tue")}},
        }
        major = {
            "degree": "B.S.", "total_credits": 18, "min_grade": "C", "min_grade_applies_to": [],
            "required_courses": ["AAA", "BBB"], "groups": [],
        }
        start = "Fall 2027"
        open_cap = solve_schedule(
            [], major, catalog, offerings, start,
            SolveOptions(num_plans=1, objective="fastest", horizon_terms=2),
        )
        self.assertTrue(open_cap.feasible, open_cap.diagnosis)
        fall = next(term for term in open_cap.plans[0] if term["term"] == "Fall 2027")
        self.assertEqual({c["code"] for c in fall["courses"]}, {"AAA", "BBB"})

        capped = solve_schedule(
            [], major, catalog, offerings, start,
            SolveOptions(num_plans=1, objective="fastest", horizon_terms=2, term_caps={"Fall 2027": 9}),
        )
        self.assertTrue(capped.feasible, capped.diagnosis)
        for term in capped.plans[0]:
            if term["term"] == "Fall 2027":
                total = sum(int(c["credits"]) for c in term["courses"])
                self.assertLessEqual(total, 9)
        scheduled = {c["code"] for term in capped.plans[0] for c in term["courses"]}
        self.assertEqual(scheduled, {"AAA", "BBB"})
        self.assertTrue(any(term["term"] == "Spring 2028" for term in capped.plans[0]))


class DistinctPlanTests(unittest.TestCase):
    def test_minimum_distance_rejects_a_single_course_move(self):
        catalog, offerings, major = _tiny_two_plan_world()
        start = "Fall 2027"
        # Two Fall/Spring terms: the only alternative is moving BBB to spring
        # (distance 2). A later year is outside this horizon, so distance 4
        # cannot invent a second plan.
        tight = dict(num_plans=2, objective="fastest", horizon_terms=2)
        before = solve_schedule(
            [], major, catalog, offerings, start,
            SolveOptions(min_assignment_distance=1, **tight),
        )
        after = solve_schedule(
            [], major, catalog, offerings, start,
            SolveOptions(min_assignment_distance=4, **tight),
        )
        self.assertTrue(before.feasible, before.diagnosis)
        self.assertEqual(len(before.plans), 2)
        self.assertEqual(before.meta["pairwise_assignment_distances"], [2])
        self.assertTrue(after.feasible, after.diagnosis)
        self.assertEqual(len(after.plans), 1)
        self.assertIn("only 1 distinct", after.diagnosis or "")
        self.assertIn("minimum difference of 4", after.diagnosis or "")
        for plan in before.plans:
            verdict = rules.validate_plan(plan, [], major, catalog, offerings, start)
            self.assertTrue(verdict["valid"], verdict["errors"])

    def test_demo_alternatives_respect_distance_and_validate(self):
        catalog = da.load_catalog()
        offerings = da.load_offerings()
        majors = da.load_majors()
        with da._connect() as conn:
            alex_id = conn.execute(
                "SELECT id FROM students WHERE username='alex.rivera'"
            ).fetchone()["id"]
        transcript = da.get_transcript(alex_id)
        major = majors["Computer Science"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, catalog, offerings, start,
            SolveOptions(num_plans=3, min_assignment_distance=4, objective="fastest"),
        )
        self.assertTrue(result.feasible, result.diagnosis)
        distances = result.meta["pairwise_assignment_distances"]
        self.assertGreaterEqual(min(distances), 4)
        for plan in result.plans:
            verdict = rules.validate_plan(plan, transcript, major, catalog, offerings, start)
            self.assertTrue(verdict["valid"], verdict["errors"])


class DataCheckSmokeTests(unittest.TestCase):
    def test_check_all_no_errors_on_mock(self):
        report = check_all()
        # Allow warnings; hard errors should be empty for mock after fixes
        self.assertEqual(report.errors, [], msg=[e.message for e in report.errors])


if __name__ == "__main__":
    unittest.main()
