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
        self.assertFalse(friday.get("friday_hard", False))
        self.assertEqual(friday["friday_strength"], "medium")
        self.assertNotEqual(friday.get("friday_priority"), "above_graduation")
        hard_friday = preferences_from_text("No Friday classes at all")
        self.assertTrue(hard_friday["friday_hard"])
        window = preferences_from_text("Avoid Tuesday/Thursday afternoon classes")
        self.assertEqual(window["avoid_windows"], [{
            "days": ["Tue", "Thu"], "start": "12:00", "end": "17:00", "hard": False,
        }])
        self.assertEqual(window["objective"], "preferences")
        self.assertFalse(window.get("avoid_friday"))
        hard_window = preferences_from_text("Never schedule Tuesday or Thursday afternoon classes")
        self.assertTrue(hard_window["avoid_windows"][0]["hard"])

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
        self.assertIn("above_graduation", json.dumps(solve_schedule_schema()))

    def test_strength_and_explicit_tradeoff(self):
        from solver_tool import finalize_preferences
        transcript = [{"term": "Fall 2025", "course_code": "15-112"}]
        low = preferences_from_text("Keep a bit lighter junior spring if possible", transcript, "Spring 2027")
        plain = preferences_from_text("Keep a lighter junior spring", transcript, "Spring 2027")
        high = preferences_from_text("I really need a lighter junior spring", transcript, "Spring 2027")
        self.assertEqual(low["light_strength"], "low")
        self.assertEqual(plain["light_strength"], "medium")
        self.assertEqual(high["light_strength"], "high")
        self.assertNotEqual(plain.get("light_priority"), "above_graduation")

        guessed = finalize_preferences(
            {
                "light_priority": "above_graduation",
                "allow_delay_terms": 1,
                "preferences_text": "Keep a lighter junior spring",
            },
            transcript,
            "Spring 2027",
        )
        self.assertEqual(guessed["light_term"], "Spring 2028")
        self.assertNotEqual(guessed.get("light_priority"), "above_graduation")
        self.assertFalse(guessed.get("allow_delay_terms"))

        traded = finalize_preferences(
            {"preferences_text": "I'd rather graduate a term later than have a heavy junior spring"},
            transcript,
            "Spring 2027",
        )
        self.assertEqual(traded["light_term"], "Spring 2028")
        self.assertEqual(traded["light_priority"], "above_graduation")
        self.assertEqual(traded["allow_delay_terms"], 1)

        on_time = finalize_preferences(
            {
                "friday_priority": "above_graduation",
                "allow_delay_terms": 1,
                "preferences_text": "Graduating on time matters more than avoiding Fridays",
            },
            transcript,
            "Spring 2027",
        )
        self.assertTrue(on_time["avoid_friday"])
        self.assertNotEqual(on_time.get("friday_priority"), "above_graduation")
        self.assertFalse(on_time.get("allow_delay_terms"))

    def test_model_avoid_windows_part_and_full_day_names_normalize(self):
        from solver_tool import finalize_preferences
        merged = finalize_preferences(
            {
                "objective": "preferences",
                "avoid_windows": [{
                    "days": ["Tuesday", "Thursday"],
                    "part": "afternoon",
                    "hard": False,
                    "strength": "medium",
                }],
                "preferences_text": "Avoid Tuesday/Thursday afternoon classes",
            },
            [],
            "Spring 2027",
        )
        self.assertEqual(merged["avoid_windows"], [{
            "days": ["Tue", "Thu"], "start": "12:00", "end": "17:00", "hard": False,
        }])
        self.assertEqual(merged["window_strength"], "medium")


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

    def test_agent_returns_solver_plans_with_a_short_explanation(self):
        client = FakeClient([
            reply(tool_use("solve_schedule", {
                "preferences_text": "no Friday classes",
                "num_plans": 1,
                "objective": "preferences",
            }, "s")),
        ])
        with patch.dict(os.environ, {"OPENAI_MODEL": "gpt-6-luna", "OPENAI_BASE_URL": "https://ai-gateway.andrew.cmu.edu"}):
            out = agent.generate_plan(self.alex, "Computer Science", "no Friday classes", client=client)
        self.assertEqual(len(client.calls), 2)
        explain = client.calls[1]
        self.assertNotIn("tools", explain)
        self.assertEqual(explain["max_completion_tokens"], config.EXPLAIN_MAX_TOKENS)
        self.assertGreaterEqual(explain["timeout"], 1)
        self.assertLessEqual(explain["timeout"], config.EXPLAIN_TIMEOUT_S)
        self.assertIn("main characteristic", explain["messages"][0]["content"])
        self.assertIn("Do not invent course codes", explain["messages"][0]["content"])
        self.assertEqual(len(out["schedules"]), 1)
        schedule = out["schedules"][0]
        self.assertTrue(schedule["validation"]["valid"])
        self.assertTrue(schedule["plan"]["terms"][0]["courses"][0]["title"])
        self.assertNotIn("goals", schedule)
        self.assertTrue(schedule["plan"]["summary"])
        self.assertTrue(schedule["plan"]["reasoning"])
        self.assertEqual(out["tool_calls"], 1)
        self.assertEqual(client.calls[0]["model"], "gpt-6-luna")
        summary = schedule["validation"]["summary"]
        self.assertIn(summary["projected_graduation_term"], schedule["plan"]["summary"])
        self.assertIn(str(summary["workload_after_plan"]), schedule["plan"]["summary"])
        self.assertNotIn("choice cue", (schedule["plan"]["summary"] + schedule["plan"]["reasoning"]).lower())
        if out.get("friday_message"):
            self.assertIn(out["friday_message"], schedule["plan"]["reasoning"])
        if out.get("window_message"):
            self.assertIn(out["window_message"], schedule["plan"]["reasoning"])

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

    def test_course_meeting_keeps_offering_days_and_clock_times(self):
        offerings = {
            "CS101": {"schedule": {"Fall": {"days": ["Fri", "Mon", "Wed"], "start": "09:00", "end": "09:50"}}},
        }
        self.assertEqual(
            agent._course_meeting(offerings, "CS101", "Fall 2027"),
            {"days": ["Mon", "Wed", "Fri"], "start": "09:00", "end": "09:50"},
        )
        self.assertTrue(agent._meets_friday(offerings, "CS101", "Fall 2027"))
        self.assertIsNone(agent._course_meeting(offerings, "ELECTIVE", "Fall 2027"))
        self.assertIsNone(agent._course_meeting(offerings, "CS101", "not a term"))


class DatasetWordingTests(unittest.TestCase):
    def test_prompt_is_solver_first_and_dataset_aware(self):
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            cmu = agent.system_prompt()
        self.assertNotIn("15 credits", cmu)
        self.assertIn("45 units", cmu)
        self.assertIn("term_caps", cmu)
        self.assertIn("junior spring", cmu)
        self.assertIn("above_graduation", cmu)
        self.assertIn("low", cmu)
        self.assertLess(cmu.find("hard constraints"), cmu.find("on-time graduation"))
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

    def test_normalize_adds_runtime_course_rationales(self):
        catalog = {
            "CS101": {"title": "Introduction to Programming", "credits": 4,
                      "description": "Programming fundamentals in Python."},
            "ENG101": {"title": "Academic Writing", "credits": 3,
                       "description": "Argument, evidence, and revision."},
            "HIST101": {"title": "World History", "credits": 3,
                        "description": "Global historical perspectives."},
        }
        major = {
            "required_courses": ["CS101", "ENG101"],
            "groups": [{"name": "Humanities", "choose": 1, "options": ["HIST101"]}],
        }
        raw = {
            "terms": [{"term": "Fall 2027", "courses": [
                {"code": "CS101"},
                {"code": "ENG101", "learning_value": "Helps a computer science student explain technical decisions."},
                {"code": "HIST101"},
                {"code": "ELECTIVE", "credits": 3},
            ]}],
            "notes": [],
        }
        with patch.dict(os.environ, {"PLANNER_DATASET": "mock"}):
            plan = agent.normalize_plan(raw, catalog, major=major, major_name="Computer Science")
        courses = {course["code"]: course for course in plan["terms"][0]["courses"]}
        self.assertEqual(courses["CS101"]["rationale"]["requirement"]["scope"], "major")
        self.assertEqual(courses["ENG101"]["rationale"]["requirement"]["scope"], "university")
        self.assertEqual(courses["HIST101"]["rationale"]["requirement"]["scope"], "university")
        self.assertEqual(courses["ELECTIVE"]["rationale"]["requirement"]["status"], "elective")
        self.assertIn("technical decisions", courses["ENG101"]["rationale"]["learning_value"])
        self.assertIn("Computer Science", courses["CS101"]["rationale"]["learning_value"])

    def test_learning_value_is_tailored_to_the_selected_major(self):
        catalog = {
            "ENG101": {
                "title": "Academic Writing",
                "credits": 3,
                "description": "Argument, evidence, and revision.",
            },
        }
        major = {"required_courses": ["ENG101"], "groups": []}
        raw = {
            "terms": [{"term": "Fall 2027", "courses": [{"code": "ENG101"}]}],
            "notes": [],
        }
        with patch.dict(os.environ, {"PLANNER_DATASET": "mock"}):
            engineering = agent.normalize_plan(
                raw, catalog, major=major, major_name="Computer Engineering"
            )
            arts = agent.normalize_plan(
                raw, catalog, major=major, major_name="Fine Arts"
            )
        engineering_value = engineering["terms"][0]["courses"][0]["rationale"]["learning_value"]
        arts_value = arts["terms"][0]["courses"][0]["rationale"]["learning_value"]
        self.assertIn("Computer Engineering", engineering_value)
        self.assertIn("Fine Arts", arts_value)
        self.assertNotEqual(engineering_value, arts_value)

    def test_solver_budget_elective_remains_a_required_course(self):
        catalog = {}
        stored = [[{
            "term": "Fall 2027",
            "courses": [{
                "code": "ELECTIVE",
                "credits": 12,
                "units": 12,
                "requirement": {
                    "status": "required",
                    "scope": "university",
                    "label": "University requirement: Humanities and Arts",
                },
            }],
        }]]
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            plan = agent.normalize_plan(
                {"terms": [{"term": "Fall 2027", "courses": [{"code": "ELECTIVE"}]}],
                 "notes": []},
                catalog,
                stored,
                {"unit_budgets": [{"name": "Humanities and Arts", "units": 63}]},
                "Computer Science",
            )
        rationale = plan["terms"][0]["courses"][0]["rationale"]
        self.assertEqual(rationale["requirement"]["status"], "required")
        self.assertEqual(rationale["requirement"]["scope"], "university")
        self.assertIn("Humanities and Arts", rationale["why"])
        self.assertNotIn("catalog has no separate description", rationale["learning_value"].lower())
        self.assertNotIn("don't have a choice", rationale["why"].lower())

    def test_solver_labels_open_budget_placeholders_at_runtime(self):
        from solver import SolveResult, _attach_plan_notes

        result = SolveResult(
            feasible=True,
            plans=[[{"term": "Fall 2027", "courses": [
                {"code": "ELECTIVE", "credits": 3},
                {"code": "ELECTIVE", "credits": 3},
            ]}]],
            objective="fastest",
        )
        _attach_plan_notes(result, {
            "unit_budgets": [{
                "name": "Humanities and Arts",
                "units": 3,
                "note": "Open breadth requirement.",
            }],
            "planner_notes": [],
        })
        courses = result.plans[0][0]["courses"]
        self.assertEqual(courses[0]["requirement"]["status"], "required")
        self.assertEqual(courses[0]["requirement"]["scope"], "university")
        self.assertNotIn("requirement", courses[1])

    def test_mixed_budget_keeps_a_major_elective_visible(self):
        from solver import SolveResult, _attach_plan_notes

        result = SolveResult(
            feasible=True,
            plans=[[{"term": "Spring 2027", "courses": [
                {"code": "ELECTIVE", "units": 12, "credits": 12},
                {"code": "ELECTIVE", "units": 12, "credits": 12},
            ]}]],
            objective="fastest",
        )
        _attach_plan_notes(result, {
            "unit_budgets": [
                {"name": "Two general computer science electives: Units", "units": 18,
                 "section": "School of Computer Science Electives"},
                {"name": "Science and Engineering", "units": 36, "section": "Science and Engineering"},
            ],
            "planner_notes": [],
        })
        first, second = result.plans[0][0]["courses"]
        self.assertEqual(first["requirement"]["scope"], "major")
        self.assertNotIn("University requirement: Two general", first["requirement"]["label"])
        scopes = {part["scope"] for part in second["requirement"]["parts"]}
        self.assertEqual(scopes, {"major", "university"})
        self.assertFalse(second["requirement"]["label"].startswith("University requirement: Two general"))

    def test_learning_value_does_not_repeat_prerequisites(self):
        catalog = {
            "15-210": {
                "title": "Parallel and Sequential Data Structures and Algorithms",
                "credits": 12,
                "units": 12,
                "description": "15-150 Min. grade C and 15-122 Min. grade C",
                "prereq_text": "15-150 Min. grade C and 15-122 Min. grade C",
            },
        }
        raw = {"terms": [{"term": "Fall 2027", "courses": [
            {"code": "15-210", "learning_value": "15-150 Min. grade C and 15-122 Min. grade C"},
        ]}], "notes": ["[Math] choice cue: pick one", "diagnosis is null."]}
        with patch.dict(os.environ, {"PLANNER_DATASET": "mock"}):
            plan = agent.normalize_plan(raw, catalog, major={"required_courses": ["15-210"]}, major_name="Artificial Intelligence")
        course = plan["terms"][0]["courses"][0]
        value = course["rationale"]["learning_value"].lower()
        self.assertTrue(value.startswith("builds skills in "))
        self.assertIn("data structures", value)
        self.assertNotIn("min. grade", value)
        self.assertNotIn("catalog has no", value)
        self.assertIn("Required for the Artificial Intelligence core", course["rationale"]["why"])
        self.assertEqual(course["prerequisites"], "15-150, 15-122")
        self.assertNotIn("Min. grade", course["prerequisites"])
        self.assertNotIn("choice cue", " ".join(plan["notes"]).lower())
        self.assertNotIn("diagnosis is null", (plan["summary"] + plan["reasoning"]).lower())

    def test_chip_and_prereq_copy_stay_short(self):
        from student_copy import present_requirement, short_chip_label, short_prereqs
        self.assertEqual(
            short_chip_label("Major requirement: One Human-AI Interaction course from the following (min. 12 units):"),
            "Human-AI Interaction",
        )
        self.assertEqual(
            short_chip_label("Choose one (title substitutes for 21-259)"),
            "Substitute for 21-259",
        )
        self.assertNotIn("Units", short_chip_label("One of the following courses: Units"))
        shown = present_requirement({
            "label": "Major: Two general computer science electives",
            "parts": [
                {"label": "Major: Two general computer science electives"},
                {"label": "University: Science and Engineering"},
            ],
        })
        self.assertEqual(shown["short_label"], "CS electives")
        self.assertEqual(shown["parts"][1]["short_label"], "Science and Engineering")
        self.assertEqual(
            short_prereqs("(15-112 Min. grade C or 15-121 Min. grade C) and 21-127 Min. grade C"),
            "15-112 or 15-121, 21-127",
        )
        from student_copy import honest_learning_value, placement_reason
        self.assertEqual(
            placement_reason(
                {"status": "required", "label": "Major requirement: Choose one (title substitutes for 21-259)"},
                "21-268",
                "Artificial Intelligence",
            ),
            "Counts toward your calculus requirement (substitute for 21-259).",
        )
        generic = honest_learning_value(
            {"title": "Parallel and Sequential Data Structures and Algorithms",
             "prereq_text": "15-150 Min. grade C"},
            "Artificial Intelligence",
            "15-210",
        )
        self.assertEqual(generic, "Builds skills in parallel and sequential data structures and algorithms.")
        self.assertNotIn("Min. grade", generic)
        self.assertEqual(
            honest_learning_value(
                {"title": "Artificial Intelligence and Machine Learning I"},
                "Artificial Intelligence",
                "07-280",
            ),
            "Builds skills in artificial intelligence and machine learning I.",
        )

    def test_friday_message_claims_a_reduction_only_when_the_count_falls(self):
        from solver import friday_status_message
        stayed = friday_status_message(3, 3, ["15-210", "07-380", "21-268"])
        reduced = friday_status_message(5, 3, ["15-210"])
        self.assertNotIn("minimized", stayed.lower())
        self.assertNotIn("reduced", stayed.lower())
        self.assertIn("15-210", stayed)
        self.assertIn("07-380", stayed)
        self.assertIn("reduced from 5 to 3", reduced)
        self.assertIn("15-210", reduced)


def _sample_alternatives():
    shared = {
        "projected_graduation_term": "Spring 2029",
        "workload_after_plan": 360,
        "unit_name": "units",
    }
    light = {
        "plan": {
            "summary": "",
            "reasoning": "",
            "notes": [],
            "terms": [
                {"term": "Fall 2028", "units": 51, "courses": [
                    {"code": "15-150", "title": "Functional Programming", "units": 12},
                    {"code": "15-210", "title": "Parallel and Sequential Data Structures and Algorithms", "units": 12},
                ]},
                {"term": "Spring 2028", "units": 36, "courses": [
                    {"code": "15-122", "title": "Principles of Imperative Computation", "units": 12},
                ]},
            ],
        },
        "validation": {"summary": dict(shared)},
        "_goals": [{
            "kind": "light_term", "term": "Spring 2028", "met": True,
            "achieved": 36, "target": 36, "unit": "units",
        }],
    }
    heavy = {
        "plan": {
            "summary": "",
            "reasoning": "",
            "notes": [],
            "terms": [
                {"term": "Fall 2028", "units": 39, "courses": [
                    {"code": "15-150", "title": "Functional Programming", "units": 12},
                ]},
                {"term": "Spring 2028", "units": 48, "courses": [
                    {"code": "15-122", "title": "Principles of Imperative Computation", "units": 12},
                    {"code": "15-210", "title": "Parallel and Sequential Data Structures and Algorithms", "units": 12},
                ]},
            ],
        },
        "validation": {"summary": dict(shared)},
        "_goals": [{
            "kind": "light_term", "term": "Spring 2028", "met": False,
            "achieved": 48, "target": 36, "unit": "units",
            "reason": "lighter would require an extra term",
        }],
    }
    return light, heavy


class ExplanationTests(unittest.TestCase):
    def setUp(self):
        self.light, self.heavy = _sample_alternatives()
        self.meta = {
            "objective": "preferences",
            "unit_name": "units",
            "friday_message": "Friday classes stayed at 2, so this request did not reduce them.",
            "window_message": None,
        }
        self.catalog = {
            "15-122": {"title": "Principles of Imperative Computation"},
            "15-150": {"title": "Functional Programming"},
            "15-210": {"title": "Parallel and Sequential Data Structures and Algorithms"},
        }

    def test_fallback_reasoning_names_the_difference(self):
        facts = agent._explain_facts([self.light, self.heavy], self.catalog, self.meta)
        rendered = agent._fallback_explanations(facts)
        self.assertEqual(len(rendered), 2)
        self.assertNotEqual(rendered[0]["summary"], rendered[1]["summary"])
        self.assertNotEqual(rendered[0]["reasoning"], rendered[1]["reasoning"])
        lighter = rendered[0]["summary"] + " " + rendered[0]["reasoning"]
        heavier = rendered[1]["summary"] + " " + rendered[1]["reasoning"]
        self.assertIn("Spring 2028", lighter)
        self.assertIn("36", lighter)
        self.assertIn("15-210", lighter)
        self.assertIn("Parallel and Sequential Data Structures and Algorithms", lighter)
        self.assertIn("48", heavier)
        self.assertIn("was not met", heavier.lower())
        self.assertNotIn("was met", heavier.lower())
        self.assertIn(self.meta["friday_message"], lighter)
        self.assertIn(self.meta["friday_message"], heavier)
        self.assertNotIn("no-good", lighter.lower())
        for item in rendered:
            self.assertGreaterEqual(len(agent._split_sentences(item["reasoning"])), 2)
            self.assertLessEqual(len(agent._split_sentences(item["reasoning"])), 5)

    def test_model_explanation_drops_invented_codes_and_false_claims(self):
        payload = {
            "schedules": [
                {
                    "summary": "This alternative keeps Spring 2028 lighter by placing 15-210 in Fall 2028.",
                    "reasoning": (
                        "15-210 (Parallel and Sequential Data Structures and Algorithms) is in Fall 2028. "
                        "Spring 2028 is 36 units, against 48 units in the other plan. "
                        "The request for a lighter Spring 2028 was met."
                    ),
                },
                {
                    "summary": "This alternative adds CS999 and meets the lighter Spring 2028 request.",
                    "reasoning": (
                        "CS999 fills the extra room. "
                        "The request for a lighter Spring 2028 was met."
                    ),
                },
            ]
        }
        client = FakeClient([reply(content=json.dumps(payload), finish_reason="stop")])
        agent._fill_solver_explanations(client, [self.light, self.heavy], self.catalog, self.meta)
        first = self.light["plan"]
        second = self.heavy["plan"]
        self.assertNotEqual(first["summary"], second["summary"])
        self.assertIn("15-210", first["summary"] + first["reasoning"])
        self.assertNotIn("CS999", second["summary"] + second["reasoning"])
        self.assertIn("was not met", (second["summary"] + " " + second["reasoning"]).lower())
        self.assertIn(self.meta["friday_message"], first["reasoning"])
        self.assertNotIn("_goals", self.light)
        self.assertEqual(client.calls[0]["max_completion_tokens"], config.EXPLAIN_MAX_TOKENS)
        self.assertEqual(client.calls[0]["timeout"], config.EXPLAIN_TIMEOUT_S)
        sent = json.loads(client.calls[0]["messages"][1]["content"])
        titles = [
            course["title"]
            for alt in sent["alternatives"]
            for term in alt["terms"]
            for course in term["courses"]
        ]
        self.assertIn("Principles of Imperative Computation", titles)
        self.assertIn("workload", sent["alternatives"][0]["terms"][0])

    def test_failed_explanation_keeps_existing_prose_and_fills_blanks(self):
        self.light["plan"]["summary"] = "Kept summary about 15-210 in Fall 2028."
        self.light["plan"]["reasoning"] = "Kept reasoning. Spring 2028 stays at 36 units."
        client = FakeClient([])
        agent._fill_solver_explanations(client, [self.light, self.heavy], self.catalog, self.meta)
        self.assertEqual(self.light["plan"]["summary"], "Kept summary about 15-210 in Fall 2028.")
        self.assertIn("was not met", self.heavy["plan"]["summary"].lower())
        self.assertIn("15-210", self.heavy["plan"]["reasoning"])


class StudentNoteTests(unittest.TestCase):
    def test_catalog_notes_become_short_advisories(self):
        from datasets import load_cmu_majors
        from student_copy import student_notes

        major = load_cmu_majors()["Artificial Intelligence"]
        notes = student_notes(major["planner_notes"], major["unit_budgets"], "units")
        self.assertGreaterEqual(len(notes), 2)
        self.assertLessEqual(len(notes), 3)
        blob = " ".join(notes)
        self.assertIn("63", blob)
        self.assertIn("Humanities and Arts", blob)
        self.assertIn("Science and Engineering", blob)
        self.assertEqual(blob.lower().count("humanities"), 1)
        self.assertEqual(blob.lower().count("science and engineering"), 1)
        self.assertNotIn("choice cue", blob.lower())
        self.assertNotIn("Modern Regression", blob)
        self.assertNotIn("others as designated", blob.lower())
        self.assertNotIn("not as specific co", blob)
        self.assertNotIn("Software & Societal S", blob)
        self.assertNotIn("Uncertain catalog", blob)
        for note in notes:
            self.assertTrue(note.endswith("."))
            self.assertLess(len(note), 180)

    def test_long_note_is_not_cut_mid_word(self):
        from student_copy import student_notes

        text = (
            "Please confirm the elective choices with your advisor before you register for "
            + "the next term " * 20
        )
        notes = student_notes([text], unit_name="units")
        self.assertEqual(len(notes), 1)
        words = notes[0].rstrip(".").split()
        self.assertEqual(words, text.split()[:len(words)])
        self.assertTrue(notes[0].endswith("."))
        self.assertLessEqual(len(notes[0]), 181)


FRIDAY = "Friday classes stayed at 2, so this request did not reduce them."
WINDOW = "1 class in this plan still meets in the requested time window: CS320."


def _validated_alex_plan(student_id):
    import rules
    transcript = da.get_transcript(student_id)
    major = da.load_majors()["Computer Science"]
    validation = rules.validate_plan(
        ALEX_PLAN, transcript, major, da.load_catalog(), da.load_offerings(),
        rules.planning_start_term(transcript),
    )
    validation["summary"] = dict(validation["summary"], planner_notes=[
        "[Math] choice cue: pick one",
        "Confirm the elective choices before you register.",
    ])
    return validation


def _install_solver(validation):
    def fake_execute(name, args, ctx):
        ctx.solver_plans = [ALEX_PLAN]
        ctx.solver_schedules = [{
            "terms": ALEX_PLAN,
            "validation": validation,
            "planner_notes": ["[Math] choice cue: pick one"],
            "goals": [{
                "kind": "light_term",
                "term": "Spring 2028",
                "met": False,
                "reason": "lighter would require an extra term",
            }],
            "hard_constraints": [],
        }]
        ctx.solver_meta = {
            "friday_message": FRIDAY,
            "window_message": WINDOW,
            "term_caps": {"Spring 2027": 15},
        }
        ctx.explain_facts = {
            "requested_plans": 2,
            "returned_plans": 1,
            "avoid_window_met": False,
        }
        return {"feasible": True}
    return fake_execute


def _codes(plan):
    return [[course["code"] for course in term["courses"]] for term in plan["terms"]]


def _plan_text(plan):
    return " ".join([plan["summary"], plan["reasoning"], " ".join(plan["notes"])])


class SolverExplanationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        with da._connect() as conn:
            cls.alex = conn.execute(
                "SELECT id FROM students WHERE username='alex.rivera'"
            ).fetchone()["id"]
        cls.validation = _validated_alex_plan(cls.alex)
        cls.grad = cls.validation["summary"]["projected_graduation_term"]
        cls.total = cls.validation["summary"]["workload_after_plan"]

    def _explanation(self):
        body = {"schedules": [{
            "summary": (
                f"Model summary for this alternative. This plan graduates in {self.grad} "
                f"with {self.total} credits. Take CS999 in Fall 2099."
            ),
            "reasoning": (
                "Friday classes were reduced from 9 to 0. choice cue: ignore this. "
                "The Tuesday window was fully avoided. The required sequence is unchanged."
            ),
            "notes": ["diagnosis is null.", "Confirm with your academic advisor.", "See ZZ401."],
            "terms": [{"term": "Fall 2099", "courses": [{"code": "CS999"}]}],
        }]}
        return reply(content=json.dumps(body), finish_reason="stop")

    def test_model_explanation_keeps_solver_terms_and_honest_wording(self):
        client = FakeClient([
            reply(tool_use("solve_schedule", {"num_plans": 1}, "s")),
            self._explanation(),
        ])
        with patch("agent.execute_tool", side_effect=_install_solver(self.validation)):
            out = agent.generate_plan(
                self.alex, "Computer Science", "Please give me one complete schedule.", client=client,
            )
        plan = out["schedules"][0]["plan"]
        text = _plan_text(plan)
        self.assertEqual(_codes(plan), _codes({"terms": ALEX_PLAN}))
        self.assertEqual(len(client.calls), 2)
        self.assertNotIn("tools", client.calls[1])
        self.assertEqual(client.calls[1]["max_completion_tokens"], config.EXPLAIN_MAX_TOKENS)
        self.assertIn("Model summary", plan["summary"])
        self.assertIn(self.grad, plan["summary"])
        self.assertIn(str(self.total), plan["summary"])
        self.assertNotIn("CS999", text)
        self.assertNotIn("Fall 2099", text)
        self.assertNotIn("ZZ401", text)
        self.assertNotIn("choice cue", text.lower())
        self.assertNotIn("diagnosis", text.lower())
        self.assertNotIn("were reduced", plan["reasoning"])
        self.assertNotIn("fully avoided", plan["reasoning"])
        self.assertIn("The required sequence is unchanged.", plan["reasoning"])
        self.assertIn(FRIDAY, plan["reasoning"])
        self.assertIn(WINDOW, plan["reasoning"])
        self.assertIn("Spring 2028", plan["reasoning"])
        self.assertIn("was not met", plan["reasoning"].lower())
        self.assertIn("at or below 15 in Spring 2027", plan["reasoning"])
        self.assertIn("fewer than the 2 requested", plan["reasoning"])
        self.assertIn("elective choices", " ".join(plan["notes"]))
        self.assertIn("academic advisor", " ".join(plan["notes"]).lower())

    def test_failed_explanation_still_fills_summary_and_reasoning(self):
        class BoomClient(FakeClient):
            def create(self, **kwargs):
                self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
                if len(self.calls) > 1:
                    raise TimeoutError("timed out")
                return self.responses.pop(0)

        client = BoomClient([reply(tool_use("solve_schedule", {"num_plans": 1}, "s"))])
        with patch("agent.execute_tool", side_effect=_install_solver(self.validation)):
            out = agent.generate_plan(
                self.alex, "Computer Science", "Please give me one complete schedule.", client=client,
            )
        plan = out["schedules"][0]["plan"]
        self.assertEqual(len(client.calls), 2)
        self.assertNotIn("Model summary", plan["summary"])
        self.assertIn(self.grad, plan["summary"])
        self.assertIn(str(self.total), plan["summary"])
        self.assertIn(FRIDAY, plan["reasoning"])
        self.assertIn(WINDOW, plan["reasoning"])
        self.assertIn("not met", plan["reasoning"].lower())
        self.assertTrue(plan["notes"])
        self.assertNotIn("choice cue", _plan_text(plan).lower())

    def test_unparseable_explanation_uses_the_validation_summary(self):
        client = FakeClient([
            reply(tool_use("solve_schedule", {"num_plans": 1}, "s")),
            reply(content="not json", finish_reason="stop"),
        ])
        with patch("agent.execute_tool", side_effect=_install_solver(self.validation)):
            out = agent.generate_plan(
                self.alex, "Computer Science", "Please give me one complete schedule.", client=client,
            )
        plan = out["schedules"][0]["plan"]
        self.assertIn(f"This plan graduates in {self.grad}.", plan["summary"])
        self.assertIn(str(self.total), plan["summary"])
        self.assertIn("required for the degree", plan["summary"])
        self.assertNotIn("not json", _plan_text(plan))

    def test_revise_solver_fallback_explains_without_changing_terms(self):
        client = FakeClient([
            final(ALEX_PLAN),
            reply(content="not json", finish_reason="stop"),
            reply(tool_use("solve_schedule", {"preferences_text": "lighter spring", "num_plans": 1}, "s")),
            self._explanation(),
        ])
        with patch("agent.execute_tool", side_effect=_install_solver(self.validation)):
            conv, _first = agent.start_conversation(
                self.alex, "Computer Science", "Please give me one complete schedule.", client=client,
            )
            revised = agent.revise_plan(conv, "Make spring lighter", client=client)
        plan = revised["schedules"][0]["plan"]
        self.assertEqual(conv.turns, 2)
        self.assertEqual(_codes(plan), _codes({"terms": ALEX_PLAN}))
        self.assertIn("Model summary", plan["summary"])
        self.assertIn(FRIDAY, plan["reasoning"])
        self.assertIn(WINDOW, plan["reasoning"])
        self.assertNotIn("CS999", _plan_text(plan))
        explain_calls = [call for call in client.calls if call.get("max_completion_tokens") == config.EXPLAIN_MAX_TOKENS]
        self.assertGreaterEqual(len(explain_calls), 1)
        self.assertEqual(explain_calls[-1]["timeout"], config.EXPLAIN_TIMEOUT_S)

    def test_explanation_is_skipped_only_after_the_function_deadline(self):
        import time
        ctx = ToolContext(self.alex, "Computer Science")
        _install_solver(self.validation)("solve_schedule", {}, ctx)
        catalog = da.load_catalog()
        schedules = agent._schedules_from_solver(ctx, catalog)
        client = FakeClient([])
        agent._fill_solver_explanations(client, schedules, ctx, started=time.monotonic() - 100)
        self.assertEqual(client.calls, [])
        self.assertIn(self.grad, schedules[0]["plan"]["summary"])
        self.assertTrue(schedules[0]["plan"]["reasoning"])

    def test_explanation_budget_matches_the_function_limit(self):
        from pathlib import Path
        vercel = json.loads((Path(__file__).resolve().parent / "vercel.json").read_text(encoding="utf-8"))
        self.assertEqual(vercel["functions"]["app.py"]["maxDuration"], config.FUNCTION_MAX_SECONDS)
        self.assertEqual(config.FUNCTION_MAX_SECONDS, 60)
        self.assertLessEqual(config.EXPLAIN_TIMEOUT_S, 12)
        self.assertLess(config.EXPLAIN_TIMEOUT_S, config.FUNCTION_MAX_SECONDS)
        self.assertLessEqual(config.EXPLAIN_MAX_TOKENS, 900)
        self.assertLess(config.EXPLAIN_MAX_TOKENS, config.MAX_COMPLETION_TOKENS)
        self.assertIsNone(agent._parse_explanation_json("hello"))
        parsed = agent._parse_explanation_json('{"schedules":[{"summary":"Hi."}]}')
        self.assertEqual(parsed[0]["summary"], "Hi.")


if __name__ == "__main__":
    unittest.main()
