"""CMU dataset: units, offerings normalization, and synthetic AI/CS students."""
from __future__ import annotations

import os
import unittest

import rules
from data_access import format_course_code
from data_checks import normalize_code
from datasets import load_cmu_catalog, load_cmu_majors, load_cmu_offerings
from gen_cmu_students import OUT_DIR, generate
from solver import SolveOptions, solve_schedule
import data_access as da


class CmuSolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._prev = os.environ.get("PLANNER_DATASET")
        os.environ["PLANNER_DATASET"] = "cmu"
        generate()
        cls.catalog = load_cmu_catalog()
        cls.majors = load_cmu_majors()
        cls.offerings = load_cmu_offerings()
        cls.manifest = __import__("json").loads((OUT_DIR / "students_manifest.json").read_text())

    @classmethod
    def tearDownClass(cls):
        if cls._prev is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = cls._prev

    def test_hyphenated_banner_codes_match_offerings(self):
        self.assertEqual(format_course_code("15", "122"), "15-122")
        self.assertEqual(format_course_code("CS", "101"), "CS101")
        self.assertEqual(normalize_code("15-122"), "15122")
        self.assertIn("Fall", self.offerings["15-122"]["terms"])
        self.assertEqual(self.catalog["15-122"]["units"], 12)
        self.assertIn("or", self.catalog["15-122"]["prereqs"])

    def test_unit_cap_is_not_the_mock_credit_cap(self):
        major = self.majors["Computer Science"]
        plan = [{"term": "Fall 2027", "courses": [{"code": "ELECTIVE", "units": 12}] * 4}]
        verdict = rules.validate_plan(plan, [], major, self.catalog, self.offerings, "Fall 2027")
        text = " ".join(verdict["errors"])
        self.assertNotIn("credit limit", text)
        self.assertNotIn("18-credit", text)
        self.assertIn("units", text)
        self.assertEqual(verdict["summary"]["unit_name"], "units")
        self.assertEqual(verdict["summary"]["units_required"], 360)

    def test_synthetic_students_validate_in_units(self):
        for student in self.manifest["students"]:
            with self.subTest(student=student["id"]):
                transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
                major = self.majors[student["major"]]
                start = rules.planning_start_term(transcript)
                result = solve_schedule(
                    transcript, major, self.catalog, self.offerings, start,
                    SolveOptions(num_plans=1, objective="fastest", time_limit_s=20),
                )
                self.assertTrue(result.feasible, result.diagnosis)
                verdict = rules.validate_plan(
                    result.plans[0], transcript, major, self.catalog, self.offerings, start
                )
                self.assertTrue(verdict["valid"], verdict["errors"])
                self.assertEqual(verdict["summary"]["unit_name"], "units")
                self.assertGreaterEqual(verdict["summary"]["units_after_plan"], 360)
                self.assertTrue(result.meta.get("planner_notes"))
                self.assertLess(result.solve_times_s[0], 20)

    def test_retake_is_scheduled(self):
        transcript = da._read_transcript_csv(OUT_DIR / "banner_syn_cmu_cs_retake.csv")
        major = self.majors["Computer Science"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1, time_limit_s=20),
        )
        self.assertTrue(result.feasible, result.diagnosis)
        planned = {course["code"] for term in result.plans[0] for course in term["courses"]}
        self.assertIn("15-122", planned)

    def test_distinct_plans_or_an_explanation(self):
        transcript = da._read_transcript_csv(OUT_DIR / "banner_syn_cmu_cs_fresh.csv")
        major = self.majors["Computer Science"]
        start = rules.planning_start_term(transcript)
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=2, min_assignment_distance=4, time_limit_s=20),
        )
        self.assertTrue(result.feasible, result.diagnosis)
        if len(result.plans) == 2:
            self.assertGreaterEqual(result.meta["pairwise_assignment_distances"][0], 4)
            for plan in result.plans:
                verdict = rules.validate_plan(
                    plan, transcript, major, self.catalog, self.offerings, start
                )
                self.assertTrue(verdict["valid"], verdict["errors"])
        else:
            self.assertIn("distinct", (result.diagnosis or "").lower())


if __name__ == "__main__":
    unittest.main()
