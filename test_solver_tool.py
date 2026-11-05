"""Solver tool and gateway client settings. No live API key is used."""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import agent
import config
from solver_tool import preferences_from_text, resolve_light_term
from tests import ALEX_PLAN, ALEX_PLAN_ALT, FakeClient, final, reply, tool_use
from tools import ToolContext, execute_tool
import data_access as da
import seed_data


class PreferenceParseTests(unittest.TestCase):
    def test_examples(self):
        friday = preferences_from_text("Please no Friday classes")
        self.assertTrue(friday["avoid_friday"])
        self.assertTrue(friday["friday_hard"])

        early = preferences_from_text("I want to graduate early")
        self.assertEqual(early["objective"], "fastest")
        self.assertTrue(early["include_summer"])

        transcript = [{"term": "Fall 2025", "course_code": "15-112"}]
        light = preferences_from_text("Keep a lighter junior spring", transcript, "Spring 2027")
        self.assertEqual(light["objective"], "preferences")
        self.assertEqual(light["light_term"], "Spring 2028")
        self.assertEqual(resolve_light_term("Spring 2029", [], "Fall 2027"), "Spring 2029")

    def test_relative_phrase_overrides_a_guessed_year(self):
        from solver_tool import finalize_preferences, format_term_guide, resolve_term_label, solve_schedule_schema
        transcript = [{"term": "Fall 2025", "course_code": "15-112"}]
        merged = finalize_preferences(
            {
                "light_term": "Spring 2029",
                "prefer_max_credits": 45,
                "term_caps": {"Spring 2029": 45},
                "preferences_text": "lighter junior spring, max 12 credits in junior spring",
            },
            transcript,
            "Spring 2027",
        )
        self.assertEqual(merged["light_term"], "Spring 2028")
        self.assertEqual(merged["term_caps"], {"Spring 2028": 12})
        self.assertEqual(merged["prefer_max_credits"], 45)
        self.assertEqual(resolve_term_label("next fall", [], "Spring 2027"), "Fall 2027")
        self.assertEqual(resolve_term_label("this spring", [], "Spring 2027"), "Spring 2027")
        self.assertEqual(resolve_term_label("next spring", [], "Spring 2027"), "Spring 2028")
        self.assertEqual(resolve_term_label("next fall", [], "Fall 2027"), "Fall 2028")
        self.assertEqual(resolve_term_label("this fall", [], "Fall 2027"), "Fall 2027")
        guide = format_term_guide(transcript, "Spring 2027")
        self.assertIn("Spring 2028 = junior spring", guide)
        self.assertIn("Fall 2027 = junior fall", guide)
        props = solve_schedule_schema()["function"]["parameters"]["properties"]
        self.assertIn("term_caps", props)
        self.assertIn("junior spring", props["light_term"]["description"])


class SolverToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        with da._connect() as conn:
            cls.alex = conn.execute(
                "SELECT id FROM students WHERE username='alex.rivera'"
            ).fetchone()["id"]

    def test_tool_returns_validated_plans(self):
        result = execute_tool(
            "solve_schedule",
            {"objective": "fastest", "num_plans": 1, "preferences_text": "graduate early"},
            ToolContext(self.alex, "Computer Science"),
        )
        self.assertTrue(result["feasible"], result["diagnosis"])
        self.assertEqual(result["objective"], "fastest")
        self.assertTrue(result["schedules"][0]["valid"])
        self.assertLess(len(json.dumps(result)), 20000)

    def test_agent_can_call_solver_with_mocked_client(self):
        client = FakeClient([
            reply(tool_use("solve_schedule", {
                "preferences_text": "no Friday classes",
                "num_plans": 1,
                "objective": "preferences",
            }, "s")),
            final(ALEX_PLAN, ALEX_PLAN_ALT),
        ])
        with patch.dict(os.environ, {"OPENAI_MODEL": "gpt-6-luna", "OPENAI_BASE_URL": "https://ai-gateway.andrew.cmu.edu"}):
            out = agent.generate_plan(self.alex, "Computer Science", "no Friday classes", client=client)
        self.assertTrue(all(item["validation"]["valid"] for item in out["schedules"]))
        tool_message = client.calls[1]["messages"][-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertIn("feasible", tool_message["content"])
        self.assertEqual(client.calls[0]["model"], "gpt-6-luna")

    def test_client_factory_uses_gateway_env(self):
        with patch.dict(os.environ, {
            "OPENAI_API_KEY": "sk-test-not-real",
            "OPENAI_BASE_URL": "https://ai-gateway.andrew.cmu.edu",
            "OPENAI_MODEL": "gpt-6-luna",
        }):
            with patch("agent.openai.OpenAI") as ctor:
                ctor.return_value = FakeClient([final(ALEX_PLAN)])
                agent.generate_plan(self.alex, "Computer Science", "Please give me one complete schedule.")
                self.assertEqual(config.model_name(), "gpt-6-luna")
        kwargs = ctor.call_args.kwargs
        self.assertEqual(kwargs["base_url"], "https://ai-gateway.andrew.cmu.edu")
        self.assertEqual(kwargs["api_key"], "sk-test-not-real")


class DatasetWordingTests(unittest.TestCase):
    def test_prompt_is_solver_first_and_dataset_aware(self):
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            cmu = agent.system_prompt()
        self.assertNotIn("15 credits", cmu)
        self.assertIn("45 units", cmu)
        self.assertIn("term_caps", cmu)
        self.assertIn("junior spring", cmu)
        self.assertLess(cmu.find("solve_schedule"), cmu.find("get_course_offerings"))
        self.assertIn("whole offerings table", cmu)
        with patch.dict(os.environ, {"PLANNER_DATASET": "mock"}):
            mock = agent.system_prompt()
        self.assertIn("15 credits", mock)
        self.assertLess(mock.find("solve_schedule"), mock.find("get_course_offerings"))

    def test_normalize_keeps_units_and_solver_elective_size(self):
        catalog = {
            "15-122": {"title": "Principles of Imperative Computation", "credits": 12, "units": 12},
        }
        raw = {
            "terms": [{"term": "Fall 2027", "courses": [{"code": "15-122"}, {"code": "ELECTIVE"}]}],
            "notes": [],
        }
        stored = [[{
            "term": "Fall 2027",
            "courses": [
                {"code": "15-122", "credits": 12, "units": 12},
                {"code": "ELECTIVE", "credits": 12, "units": 12},
            ],
        }]]
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            plan = agent.normalize_plan(raw, catalog, stored)
            bare = agent.normalize_plan(
                {"terms": [{"term": "Fall 2027", "courses": [{"code": "ELECTIVE"}]}], "notes": []},
                {},
            )
        self.assertEqual(plan["terms"][0]["courses"][0]["units"], 12)
        self.assertEqual(plan["terms"][0]["courses"][1]["units"], 12)
        self.assertEqual(plan["terms"][0]["units"], 24)
        self.assertNotIn("credits", plan["terms"][0])
        self.assertNotIn("credits", plan["terms"][0]["courses"][0])
        self.assertNotIn("credits", plan["terms"][0]["courses"][1])
        self.assertEqual(bare["terms"][0]["courses"][0]["units"], 9)
        with patch.dict(os.environ, {"PLANNER_DATASET": "mock"}):
            mock_plan = agent.normalize_plan(
                {"terms": [{"term": "Fall 2027", "courses": [{"code": "ELECTIVE", "credits": 3}]}], "notes": []},
                {},
            )
        self.assertEqual(mock_plan["terms"][0]["courses"][0]["credits"], 3)
        self.assertNotIn("units", mock_plan["terms"][0]["courses"][0])


if __name__ == "__main__":
    unittest.main()
