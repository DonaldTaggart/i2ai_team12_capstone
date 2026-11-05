"""Solver tool and gateway client settings. No live API key is used."""
from __future__ import annotations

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
        self.assertTrue(result["schedules"][0]["validation"]["valid"])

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


if __name__ == "__main__":
    unittest.main()
