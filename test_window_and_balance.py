"""Regression tests for three issues found by eval_live_extended.py.

1. A time window with no days ("no classes before 10am") was dropped.
2. Classes left in a requested window, and a relaxed hard window, were not disclosed.
3. The balanced objective delayed graduation to even out term loads.
"""
from __future__ import annotations

import json
import os
import unittest

import rules
from datasets import load_cmu_catalog, load_cmu_majors, load_cmu_offerings
from eval_system import _student_case
from gen_cmu_students import OUT_DIR
from solver import SolveOptions, solve_schedule, window_status_message
from solver_tool import _window_from_goal


class WindowWithoutDaysTests(unittest.TestCase):
    def test_time_range_without_days_covers_weekdays(self):
        window = _window_from_goal({"start": "08:00", "end": "10:00", "hard": True})
        self.assertEqual(window["days"], ["Mon", "Tue", "Wed", "Thu", "Fri"])
        self.assertTrue(window["hard"])

    def test_part_without_days_covers_weekdays(self):
        window = _window_from_goal({"part": "morning"})
        self.assertEqual(window["days"], ["Mon", "Tue", "Wed", "Thu", "Fri"])

    def test_unrecognized_days_are_still_rejected(self):
        self.assertIsNone(_window_from_goal({"days": ["Funday"], "start": "08:00", "end": "10:00"}))

    def test_named_days_are_kept(self):
        window = _window_from_goal({"days": ["Tuesday", "Thursday"], "part": "afternoon"})
        self.assertEqual(window["days"], ["Tue", "Thu"])


class WindowMessageTests(unittest.TestCase):
    def test_no_hits_no_message(self):
        self.assertIsNone(window_status_message([]))

    def test_lists_classes_left_in_window(self):
        text = window_status_message(["15-122", "21-241"])
        self.assertIn("2 classes", text)
        self.assertIn("15-122", text)
        self.assertIn("21-241", text)
        self.assertNotIn("strict rule", text)

    def test_says_when_a_strict_rule_was_relaxed(self):
        text = window_status_message(["15-122"], softened=True)
        self.assertIn("1 class", text)
        self.assertIn("strict rule", text)

    def test_names_courses_only_offered_in_window(self):
        text = window_status_message(["15-122", "21-241"], unavoidable=["21-241"])
        self.assertIn("only offered at that time: 21-241", text)


class CmuSolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # CMU unit limits (36-54 per term) come from the dataset setting.
        cls._previous_dataset = os.environ.get("PLANNER_DATASET")
        os.environ["PLANNER_DATASET"] = "cmu"
        cls.catalog = load_cmu_catalog()
        cls.majors = load_cmu_majors()
        cls.offerings = load_cmu_offerings()
        cls.manifest = json.loads((OUT_DIR / "students_manifest.json").read_text())

    @classmethod
    def tearDownClass(cls):
        if cls._previous_dataset is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = cls._previous_dataset

    def _case(self, student_id):
        student = next(s for s in self.manifest["students"] if s["id"] == student_id)
        return _student_case(student, self.majors)

    def _grad(self, transcript, major, start, **opts):
        result = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1, time_limit_s=20, **opts),
        )
        self.assertTrue(result.plans, result.diagnosis)
        verdict = rules.validate_plan(result.plans[0], transcript, major, self.catalog, self.offerings, start)
        self.assertTrue(verdict["valid"], verdict["errors"][:3])
        return result, verdict["summary"]["projected_graduation_term"]

    def test_balanced_graduates_as_early_as_fastest(self):
        for student_id in ("syn_cmu_cs_retake", "syn_cmu_ai_behind"):
            with self.subTest(student=student_id):
                transcript, major, start = self._case(student_id)
                _, fastest = self._grad(transcript, major, start, objective="fastest")
                _, balanced = self._grad(transcript, major, start, objective="balanced")
                self.assertLessEqual(rules.term_key(balanced), rules.term_key(fastest))

    def test_infeasible_hard_window_is_disclosed(self):
        transcript, major, start = self._case("syn_cmu_ai_soph")
        everything = {"days": ["Mon", "Tue", "Wed", "Thu", "Fri"], "start": "00:00", "end": "23:59", "hard": True}
        result, _ = self._grad(
            transcript, major, start, objective="preferences", avoid_windows=(everything,),
        )
        self.assertTrue(result.meta.get("hard_windows_softened"))
        self.assertIn("strict rule", result.meta.get("window_message") or "")


if __name__ == "__main__":
    unittest.main()
