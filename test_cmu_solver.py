"""CMU dataset: units, offerings normalization, and synthetic AI/CS students."""
from __future__ import annotations

import json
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

    def test_medium_lightens_ai_sophomore_junior_spring(self):
        """Junior spring should step down by strength, about 42 / 39 / 36, and not delay graduation."""
        student = next(item for item in self.manifest["students"] if item["id"] == "syn_cmu_ai_soph")
        transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
        major = self.majors[student["major"]]
        start = rules.planning_start_term(transcript)
        fastest = solve_schedule(
            transcript, major, self.catalog, self.offerings, start,
            SolveOptions(num_plans=1, objective="fastest", time_limit_s=20),
        )
        self.assertTrue(fastest.feasible, fastest.diagnosis)
        loads = {}
        grads = {}
        for strength in ("low", "medium", "high"):
            result = solve_schedule(
                transcript, major, self.catalog, self.offerings, start,
                SolveOptions(
                    num_plans=1, objective="preferences", time_limit_s=20,
                    light_term="Spring 2028", light_strength=strength,
                ),
            )
            self.assertTrue(result.feasible, result.diagnosis)
            self.assertEqual(result.meta["graduation_delay_terms"], 0)
            grads[strength] = result.plans[0][-1]["term"]
            loads[strength] = sum(
                int(course.get("units") or course.get("credits") or 0)
                for term in result.plans[0] if term["term"] == "Spring 2028"
                for course in term["courses"]
            )
            goal = result.meta["goals"][0]
            self.assertEqual(goal["floor"], 36)
            self.assertGreater(goal["baseline"], goal["floor"])
            self.assertEqual(goal["target"], loads[strength])
            self.assertEqual(goal["achieved"], loads[strength])
            self.assertTrue(goal["met"])
            self.assertEqual(goal["deviation"], 0)
            verdict = rules.validate_plan(
                result.plans[0], transcript, major, self.catalog, self.offerings, start
            )
            self.assertTrue(verdict["valid"], verdict["errors"])
        self.assertEqual(grads["low"], fastest.plans[0][-1]["term"])
        self.assertEqual(grads["medium"], grads["low"])
        self.assertEqual(grads["high"], grads["low"])
        self.assertGreater(loads["low"], loads["medium"])
        self.assertGreater(loads["medium"], loads["high"])
        # Baseline is that term's no-preference load; step 3 yields about 42 / 39 / 36.
        self.assertEqual(loads["low"], 42)
        self.assertEqual(loads["medium"], 39)
        self.assertEqual(loads["high"], 36)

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

    def test_tuesday_thursday_afternoon_is_avoided(self):
        """11-411 meets only Tue/Thu afternoon. 16-385 is the other AI-core choice."""
        from solver import plan_for_student_username
        window = {"days": ["Tue", "Thu"], "start": "12:00", "end": "17:00", "hard": False}
        result = plan_for_student_username(
            "syn_cmu_ai_soph",
            options=SolveOptions(
                objective="preferences",
                avoid_windows=(window,),
                num_plans=1,
                time_limit_s=15,
            ),
        )
        self.assertTrue(result.feasible, result.diagnosis)
        self.assertEqual(result.meta.get("avoid_window_hits"), [])
        codes = [
            course["code"]
            for term in result.plans[0]
            for course in term["courses"]
        ]
        self.assertIn("16-385", codes)
        self.assertNotIn("11-411", codes)
        student = next(row for row in self.manifest["students"] if row["id"] == "syn_cmu_ai_soph")
        transcript = da._read_transcript_csv(OUT_DIR / f"banner_{student['id']}.csv")
        verdict = rules.validate_plan(
            result.plans[0], transcript, self.majors["Artificial Intelligence"],
            self.catalog, self.offerings, rules.planning_start_term(transcript),
        )
        self.assertTrue(verdict["valid"], verdict["errors"])
        nlp = self.offerings["11-411"]["schedule"]
        self.assertEqual(nlp["Fall"]["days"], ["Tue", "Thu"])
        self.assertGreaterEqual(nlp["Fall"]["start"], "12:00")
        self.assertEqual(nlp["Spring"]["days"], ["Tue", "Thu"])
        self.assertGreaterEqual(nlp["Spring"]["start"], "12:00")


class CmuToolPayloadTests(unittest.TestCase):
    """A solver-first CMU turn must stay well under ~50k tokens."""

    @classmethod
    def setUpClass(cls):
        cls._prev = os.environ.get("PLANNER_DATASET")
        os.environ["PLANNER_DATASET"] = "cmu"
        import seed_data
        seed_data.seed()
        cls.student_id = da.authenticate("syn_cmu_cs_fresh", "demo-pass-cmu-1")["id"]

    @classmethod
    def tearDownClass(cls):
        if cls._prev is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = cls._prev

    def test_lookups_and_solver_result_are_bounded(self):
        import agent
        from tools import ToolContext, execute_tool

        ctx = ToolContext(self.student_id, "Computer Science")
        full_offerings = json.dumps(da.load_offerings())
        self.assertGreater(len(full_offerings), 100_000)

        bare = execute_tool("get_course_offerings", {}, ctx)
        self.assertIn("error", bare)
        self.assertLess(len(json.dumps(bare)), 2_000)

        page = execute_tool("get_course_offerings", {"term": "Fall", "limit": 20}, ctx)
        self.assertLessEqual(page["returned"], 20)
        self.assertGreater(page["total_matches"], 20)
        self.assertTrue(page["truncated"])
        self.assertLess(len(json.dumps(page)), 12_000)
        self.assertNotIn("schedule", json.dumps(page["offerings"]))

        one = execute_tool("get_course_offerings", {"course_codes": ["15-122"]}, ctx)
        self.assertIn("meetings", one["offerings"]["15-122"])

        details = execute_tool(
            "get_course_details",
            {"course_codes": ["15-122"] + [f"00-{i:03d}" for i in range(25)]},
            ctx,
        )
        self.assertEqual(details["courses"]["15-122"]["units"], 12)
        self.assertTrue(details["truncated"])
        self.assertLessEqual(len(details["courses"]), 20)
        self.assertLess(len(json.dumps(details)), 8_000)

        major = execute_tool("get_major_requirements", {}, ctx)
        self.assertLess(len(json.dumps(major)), 20_000)

        with self.assertRaises(ValueError):
            execute_tool(
                "solve_schedule",
                {"student_id": self.student_id + 99, "preferences_text": "graduate early"},
                ctx,
            )

        result = execute_tool(
            "solve_schedule",
            {"student_id": self.student_id, "num_plans": 2, "preferences_text": "graduate early"},
            ctx,
        )
        encoded = json.dumps(result)
        self.assertTrue(result["feasible"], result.get("diagnosis"))
        self.assertNotIn("validation", result["schedules"][0])
        self.assertLess(len(encoded), 20_000)
        self.assertTrue(ctx.solver_plans)
        self.assertIn("units", ctx.solver_plans[0][0]["courses"][0])

        prompt = agent.system_prompt()
        opening = agent._opening_message("Computer Science", "graduate early", 2, self.student_id)
        self.assertLess(len(prompt + opening + encoded) // 4, 50_000)

    def test_friday_hard_fallback_is_honest(self):
        from solver import SolveOptions, plan_for_student_username
        result = plan_for_student_username(
            "syn_cmu_ai_soph",
            options=SolveOptions(
                objective="preferences", avoid_friday=True, friday_hard=True,
                num_plans=1, time_limit_s=8,
            ),
        )
        self.assertTrue(result.feasible, result.diagnosis)
        message = (result.meta.get("friday_message") or "") + " " + (result.diagnosis or "")
        lowered = message.lower()
        self.assertNotIn("minimized", lowered)
        self.assertIn("15-210", message)
        self.assertIn("07-380", message)
        goal = next(item for item in result.meta.get("goals") or [] if item.get("kind") == "avoid_friday")
        self.assertEqual(goal["strength"], "high")
        self.assertGreaterEqual(goal["achieved"], goal["baseline"])
        self.assertNotIn("reduced", lowered)


if __name__ == "__main__":
    unittest.main()
