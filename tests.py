"""Run:  python -m unittest tests -v     (no API key needed)"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import agent
import app as webapp
import config
import data_access as da
import rules
import seed_data
import tools
from tools import ToolContext


def ids():
    return {u: da.authenticate(u, p)["id"] for u, p, *_ in seed_data.STUDENTS}


def term(label, *codes):
    return {"term": label, "courses": [{"code": c, "credits": 3} for c in codes]}


E = "ELECTIVE"
# A known-good plan for Alex Rivera (CS major, 81 credits earned/in progress)
ALEX_PLAN = [
    term("Spring 2027", "CS301", "CS320", "CS340", E, E),
    term("Fall 2027", "CS401", "CS360", E, E, E),
    term("Spring 2028", "CS402", E, E, E),
]
ALEX_PLAN_ALT = [
    term("Spring 2027", "CS301", "CS320", "CS340", E),
    term("Fall 2027", "CS401", "CS360", E, E, E, E),
    term("Spring 2028", "CS402", E, E, E),
]


class DotenvStartupTests(unittest.TestCase):
    def test_dotenv_loads_before_config_and_preserves_environment(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            shutil.copy2(root / "app.py", temp / "app.py")
            (temp / ".env").write_text(
                "OPENAI_API_KEY=dotenv-key\n"
                "OPENAI_BASE_URL=https://dotenv.example/v1\n"
                "OPENAI_MODEL=dotenv-model\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "PYTHON_DOTENV_DISABLED"):
                env.pop(name, None)
            env["PYTHONPATH"] = str(root)
            script = (
                "import runpy, sys; "
                "runpy.run_path(sys.argv[1]); "
                "import agent, config; "
                "client = agent.make_openai_client(); "
                "assert client.api_key == sys.argv[2]; "
                "assert str(client.base_url) == 'https://dotenv.example/v1/'; "
                "assert config.MODEL == 'dotenv-model'"
            )
            for existing_key in (None, "environment-key"):
                with self.subTest(existing_key=existing_key):
                    case_env = env.copy()
                    if existing_key:
                        case_env["OPENAI_API_KEY"] = existing_key
                    result = subprocess.run(
                        [sys.executable, "-c", script, str(temp / "app.py"), existing_key or "dotenv-key"],
                        cwd=root,
                        env=case_env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)


class PaceTests(unittest.TestCase):
    def test_standard_eight_semester_pace(self):
        on_track = rules.degree_pace("Fall 2025", "Fall 2026", earned=80, degree_total=360, in_progress=44)
        self.assertEqual(on_track["completed_terms"], 2)
        self.assertEqual(on_track["expected"], 90)
        self.assertEqual(on_track["status"], "on_track")
        self.assertEqual(on_track["expected_graduation"], "Spring 2029")
        self.assertEqual(on_track["next_term"], "Spring 2027")
        self.assertIn("8 Fall/Spring", on_track["rule"])
        self.assertIn("in progress", on_track["rule"])
        self.assertEqual(
            on_track["summary"],
            "Expected ~90 units after 2 semesters; you have 80 earned and 44 in progress.",
        )

        behind = rules.degree_pace("Fall 2025", "Fall 2026", earned=22, degree_total=360, in_progress=0)
        self.assertEqual(behind["status"], "behind")
        self.assertEqual(
            behind["summary"],
            "Expected ~90 units after 2 semesters; you have 22.",
        )
        self.assertGreater(behind["extra_terms"], 0)
        self.assertNotEqual(behind["expected_graduation"], "Spring 2029")

        ahead = rules.degree_pace("Fall 2025", "Fall 2026", earned=140, degree_total=360, in_progress=0)
        self.assertEqual(ahead["status"], "ahead")
        self.assertEqual(ahead["extra_terms"], 0)

        incoming = rules.degree_pace("Fall 2027", "Fall 2026", earned=10, degree_total=360, in_progress=0)
        self.assertEqual(incoming["completed_terms"], 0)
        self.assertEqual(incoming["status"], "on_track")
        self.assertEqual(incoming["next_term"], "Fall 2027")
        self.assertEqual(incoming["expected_graduation"], "Spring 2031")

    def test_mock_credit_pace_uses_the_same_rule(self):
        pace = rules.degree_pace("Fall 2024", "Fall 2026", earned=60, degree_total=120, in_progress=15)
        self.assertEqual(pace["completed_terms"], 4)
        self.assertEqual(pace["expected"], 60)
        self.assertEqual(pace["status"], "ahead")


class DataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        cls.ids = ids()

    def test_login(self):
        self.assertIsNotNone(da.authenticate("alex.rivera", "demo-pass-1"))
        self.assertIsNone(da.authenticate("alex.rivera", "wrong"))
        self.assertIsNone(da.authenticate("nobody", "demo-pass-1"))
        self.assertIsNone(da.authenticate("' OR 1=1 --", "x"))

    def test_offerings_parse(self):
        off = da.load_offerings()
        self.assertEqual(off["CS101"]["terms"], ["Fall", "Spring", "Summer"])
        self.assertEqual(off["CS401"]["terms"], ["Fall"])
        self.assertEqual(off["CS101"]["schedule"]["Fall"]["days"], ["Mon", "Wed", "Fri"])
        self.assertEqual(off["CS101"]["schedule"]["Fall"]["start"], "09:00")
        self.assertEqual(len(off), len(da.load_catalog()))

    def test_planning_start_term(self):
        t = lambda u: rules.planning_start_term(da.get_transcript(self.ids[u]))
        self.assertEqual(t("alex.rivera"), "Spring 2027")
        self.assertEqual(t("jamie.chen"), "Fall 2027")  # AP-only transcript

    def test_transcript_csv_mapping_and_student_isolation(self):
        for username, *_ in seed_data.STUDENTS:
            self.assertTrue((config.DATA_DIR / f"banner_{username}.csv").is_file())
        alex = da.get_transcript(self.ids["alex.rivera"])
        jamie = da.get_transcript(self.ids["jamie.chen"])
        sam = da.get_transcript(self.ids["sam.okafor"])
        self.assertEqual((alex[0]["course_code"], alex[0]["term"]), ("CS101", "Fall 2024"))
        self.assertEqual(alex[0]["crn"], "")
        self.assertEqual({row["source"] for row in jamie}, {"AP"})
        self.assertIn(("CS102", "D+"), {(row["course_code"], row["grade"]) for row in sam})
        self.assertNotEqual(alex, sam)

    def test_transcript_csv_uses_course_number_not_crn(self):
        export = da._read_transcript_csv(config.DATA_DIR / "banner_shacrse_student_export.csv")
        first = export[0]
        self.assertEqual(first["course_code"], "ENGL1101")
        self.assertEqual(first["crn"], "10023")
        self.assertNotEqual(first["course_code"], first["crn"])
        self.assertEqual(first["term"], "Spring 2025")
        self.assertEqual(first["title"], "English Composition I")

    def test_transcript_csv_rejects_nonmatching_header(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.csv"
            path.write_text("SHACRSE_CRSE_NUMB,SHACRSE_CRN\n1101,10023\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exactly these columns"):
                da._read_transcript_csv(path)

    def test_missing_transcript_csv_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(config, "DATA_DIR", Path(directory)):
            with self.assertRaises(FileNotFoundError):
                da.get_transcript(self.ids["alex.rivera"])

    def test_seed_does_not_create_sql_transcript_table(self):
        with closing(da._connect()) as conn:
            tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertNotIn("transcript", tables)


class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        cls.ids = ids()

    def run_tool(self, user, major, name, args=None):
        return tools.execute_tool(name, args or {}, ToolContext(self.ids[user], major))

    def test_transcript_alex(self):
        r = self.run_tool("alex.rivera", "Computer Science", "get_student_transcript")
        self.assertEqual(r["credit_summary"], {"earned": 66, "in_progress": 15})
        self.assertEqual(r["retake_needed"], [])

    def test_transcript_sam_needs_retake(self):
        r = self.run_tool("sam.okafor", "Computer Science", "get_student_transcript")
        self.assertEqual(r["retake_needed"], ["CS102"])
        self.assertEqual(r["failed_or_withdrawn"], [])  # MATH102 W was re-enrolled (in progress)

    def test_transcript_jamie_ap(self):
        r = self.run_tool("jamie.chen", "Mathematics", "get_student_transcript")
        self.assertEqual(r["credit_summary"]["earned"], 7)
        self.assertEqual({c["source"] for c in r["courses"]}, {"AP"})

    def test_major_requirements_progress(self):
        r = self.run_tool("alex.rivera", "Computer Science", "get_major_requirements")
        self.assertEqual(set(r["progress"]["required_courses_still_missing"]), {"CS301", "CS320", "CS401", "CS402"})
        cs_el = next(g for g in r["progress"]["groups"] if g["name"] == "CS Electives")
        self.assertEqual(cs_el["still_needed"], 2)  # CS350 is in progress

    def test_offerings_and_details(self):
        r = self.run_tool("alex.rivera", "Computer Science", "get_course_offerings", {"course_codes": ["cs402", "NOPE1"]})
        self.assertEqual(r["offerings"]["CS402"]["terms"], ["Spring"])
        self.assertEqual(r["not_found"], ["NOPE1"])
        self.assertIn("meetings", r["offerings"]["CS402"])
        self.assertNotIn("schedule", r["offerings"]["CS402"])
        d = self.run_tool("alex.rivera", "Computer Science", "get_course_details", {"course_codes": ["CS301"]})
        self.assertEqual(d["courses"]["CS301"]["prerequisites"], ["CS201", "CS102"])
        dumped = self.run_tool("alex.rivera", "Computer Science", "get_course_offerings", {})
        self.assertIn("error", dumped)
        self.assertNotIn("CS101", dumped)

    def test_unknown_tool_and_major(self):
        with self.assertRaises(ValueError):
            tools.execute_tool("drop_tables", {}, ToolContext(1, "Computer Science"))
        with self.assertRaises(ValueError):
            tools.execute_tool("get_major_requirements", {}, ToolContext(1, "Basket Weaving"))

    def test_student_isolation(self):
        """Tools take the student from the server context, so model-supplied ids are ignored."""
        r = self.run_tool("jamie.chen", "Mathematics", "get_student_transcript", {"student_id": self.ids["alex.rivera"]})
        self.assertEqual(r["student"]["name"], "Jamie Chen")


class ValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        cls.ids = ids()

    def validate(self, user, major, terms):
        return tools.validate_for_context(ToolContext(self.ids[user], major), terms)

    def test_valid_plan(self):
        r = self.validate("alex.rivera", "Computer Science", ALEX_PLAN)
        self.assertTrue(r["valid"], r["errors"])
        self.assertEqual(r["summary"]["projected_graduation_term"], "Spring 2028")
        self.assertEqual(r["summary"]["credits_after_plan"], 123)

    def test_wrong_semester_and_prereq(self):
        bad = [term("Spring 2027", "CS401", "CS301", "CS320", E, E)] + ALEX_PLAN[1:]
        r = self.validate("alex.rivera", "Computer Science", bad)
        self.assertFalse(r["valid"])
        text = " ".join(r["errors"])
        self.assertIn("CS401 is not offered in Spring", text)
        self.assertIn("CS401 requires CS301", text)  # same-term prereq doesn't count

    def test_overlapping_meetings_are_rejected(self):
        catalog = da.load_catalog()
        offerings = da.load_offerings()
        offerings["CS101"]["schedule"]["Fall"] = {
            "days": ["Mon", "Wed"], "start": "09:00", "end": "09:50",
        }
        offerings["MATH101"]["schedule"]["Fall"] = {
            "days": ["Wed", "Fri"], "start": "09:30", "end": "10:20",
        }
        r = rules.validate_plan(
            [term("Fall 2027", "CS101", "MATH101")],
            [], {"total_credits": 120, "required_courses": [], "groups": []},
            catalog, offerings, "Fall 2027",
        )
        self.assertIn("MATH101 overlaps with CS101 (Wed)", " ".join(r["errors"]))

    def test_back_to_back_meetings_are_allowed(self):
        offerings = da.load_offerings()
        offerings["CS101"]["schedule"]["Fall"] = {
            "days": ["Mon"], "start": "09:00", "end": "09:50",
        }
        offerings["MATH101"]["schedule"]["Fall"] = {
            "days": ["Mon"], "start": "09:50", "end": "10:40",
        }
        r = rules.validate_plan(
            [term("Fall 2027", "CS101", "MATH101")],
            [], {"total_credits": 120, "required_courses": [], "groups": []},
            da.load_catalog(), offerings, "Fall 2027",
        )
        self.assertNotIn("overlaps", " ".join(r["errors"]))

    def test_same_time_on_disjoint_days_is_allowed(self):
        offerings = da.load_offerings()
        offerings["CS101"]["schedule"]["Fall"] = {
            "days": ["Mon"], "start": "09:00", "end": "09:50",
        }
        offerings["MATH101"]["schedule"]["Fall"] = {
            "days": ["Tue"], "start": "09:00", "end": "09:50",
        }
        r = rules.validate_plan(
            [term("Fall 2027", "CS101", "MATH101")],
            [], {"total_credits": 120, "required_courses": [], "groups": []},
            da.load_catalog(), offerings, "Fall 2027",
        )
        self.assertNotIn("overlaps", " ".join(r["errors"]))

    def test_missing_meeting_schedule_is_invalid(self):
        offerings = da.load_offerings()
        del offerings["CS101"]["schedule"]["Fall"]
        r = rules.validate_plan(
            [term("Fall 2027", "CS101")],
            [], {"total_credits": 120, "required_courses": [], "groups": []},
            da.load_catalog(), offerings, "Fall 2027",
        )
        self.assertIn("no valid Fall meeting days and time for CS101", " ".join(r["errors"]))

    def test_missing_requirement_and_credits(self):
        r = self.validate("alex.rivera", "Computer Science", ALEX_PLAN[:1])
        text = " ".join(r["errors"])
        self.assertIn("CS401", text)
        self.assertIn("Total credits", text)

    def test_completed_course_and_overload(self):
        bad = [term("Spring 2027", "CS101", "CS301", "CS320", "CS340", E, E, E, E)] + ALEX_PLAN[1:]
        text = " ".join(self.validate("alex.rivera", "Computer Science", bad)["errors"])
        self.assertIn("CS101 is already completed", text)
        self.assertIn("credit limit", text)

    def test_term_order_start_and_unknown_course(self):
        r = self.validate("alex.rivera", "Computer Science",
                          [term("Fall 2026", "CS301"), term("Spring 2027", "ZZZ999"), term("Spring 2027", "CS320")])
        text = " ".join(r["errors"])
        self.assertIn("before the first plannable term", text)
        self.assertIn("unknown course ZZZ999", text)
        self.assertIn("chronological order", text)

    def test_retake_is_allowed_and_credit_counted_once(self):
        # Sam: CS102 (D+) must be retaken; retaking must not be flagged as "already completed".
        r = self.validate("sam.okafor", "Computer Science", [term("Spring 2027", "CS102")])
        self.assertNotIn("CS102 is already", " ".join(r["errors"]))
        self.assertIn("CS210", " ".join(r["errors"]))  # prereq CS102 only scheduled, plan incomplete

    def test_in_progress_course_cannot_be_rescheduled(self):
        r = self.validate("alex.rivera", "Computer Science", [term("Spring 2027", "CS220")])
        self.assertIn("CS220 is currently in progress", " ".join(r["errors"]))

    def test_incoming_student_with_ap_credit(self):
        r = self.validate("jamie.chen", "Mathematics", [term("Fall 2027", "MATH101", "MATH102")])
        self.assertIn("MATH101 is already completed", " ".join(r["errors"]))  # AP credit is respected


# ---- scripted fake OpenAI client for the agent loop
def tool_use(name, args, id_="t1"):
    return SimpleNamespace(
        id=id_,
        type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
    )


def reply(*tool_calls, content=None, finish_reason="tool_calls"):
    message = SimpleNamespace(role="assistant", content=content, tool_calls=list(tool_calls))
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice])


def final(*plan_terms):
    body = {"schedules": [
        {"summary": f"Alternative {i + 1}. Graduate Spring 2028.",
         "reasoning": "Balances courses across available terms.",
         "terms": terms, "notes": ["Confirm with your advisor."]}
        for i, terms in enumerate(plan_terms)
    ]}
    text = f"<plan_json>\n{json.dumps(body)}\n</plan_json>"
    return reply(content=text, finish_reason="stop")


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        # snapshot the message list: the agent keeps appending to the same list object
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


class AgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        cls.ids = ids()

    def test_happy_path_and_tool_results(self):
        client = FakeClient([
            reply(tool_use("get_student_transcript", {}, "a")),
            reply(tool_use("validate_plan", {"terms": ALEX_PLAN}, "b")),
            final(ALEX_PLAN, ALEX_PLAN_ALT),
        ])
        out = agent.generate_plan(self.ids["alex.rivera"], "Computer Science", "no summers", client=client)
        self.assertEqual(len(out["schedules"]), 2)
        self.assertTrue(all(item["validation"]["valid"] for item in out["schedules"]))
        self.assertEqual(out["tool_calls"], 2)
        self.assertEqual(out["schedules"][0]["plan"]["terms"][0]["credits"], 15)
        self.assertEqual(out["schedules"][0]["plan"]["terms"][0]["courses"][0]["title"], "Operating Systems")
        # the transcript tool result reached the model for the right student
        sent = client.calls[1]["messages"][-1]
        self.assertEqual(sent["role"], "tool")
        self.assertEqual(sent["tool_call_id"], "a")
        self.assertEqual(json.loads(sent["content"])["student"]["name"], "Alex Rivera")
        # preferences were delivered, and the planning tools were offered
        self.assertIn("no summers", client.calls[0]["messages"][1]["content"])
        tool_names = [item["function"]["name"] for item in client.calls[0]["tools"]]
        self.assertEqual(tool_names[:5], [
            "get_student_transcript", "get_major_requirements", "get_course_offerings",
            "get_course_details", "validate_plan",
        ])
        self.assertIn("solve_schedule", tool_names)
        self.assertEqual(client.calls[0]["tools"][0]["type"], "function")
        self.assertEqual(client.calls[0]["messages"][0]["role"], "system")
        self.assertIn("exactly 2", client.calls[0]["messages"][1]["content"])

    def test_repair_loop_fixes_invalid_plan(self):
        bad = [term("Spring 2027", "CS401")]
        bad_alt = [term("Spring 2027", "CS320"), term("Fall 2027", "CS401", "CS360")]
        client = FakeClient([final(bad, bad_alt), final(ALEX_PLAN, ALEX_PLAN_ALT)])
        out = agent.generate_plan(self.ids["alex.rivera"], "Computer Science", client=client)
        self.assertTrue(all(item["validation"]["valid"] for item in out["schedules"]))
        feedback = client.calls[1]["messages"][-1]["content"]
        self.assertIn("Server-side validation found errors", feedback)

    def test_gives_up_but_flags_invalid_plan(self):
        bad = [term("Spring 2027", "CS401")]
        bad_alt = [term("Spring 2027", "CS320"), term("Fall 2027", "CS401", "CS360")]
        client = FakeClient([final(bad, bad_alt)] * 3)
        out = agent.generate_plan(self.ids["alex.rivera"], "Computer Science", client=client)
        self.assertFalse(out["schedules"][0]["validation"]["valid"])

    def test_never_returns_a_plan_with_persistent_meeting_conflicts(self):
        offerings = da.load_offerings()
        for code in ("CS101", "MATH101"):
            offerings[code]["schedule"]["Fall"] = {
                "days": ["Mon"], "start": "09:00", "end": "09:50",
            }
        conflicting_plan = [term("Fall 2027", "CS101", "MATH101")]
        conflicting_plan_alt = [term("Fall 2027", "CS101", "MATH101", "CS220")]
        client = FakeClient([final(conflicting_plan, conflicting_plan_alt)] * 3)
        with patch.object(da, "load_offerings", return_value=offerings):
            with self.assertRaisesRegex(agent.PlanError, "conflict-free schedule"):
                agent.generate_plan(
                    self.ids["alex.rivera"], "Computer Science", client=client,
                )

    def test_tool_error_is_reported_not_raised(self):
        client = FakeClient([
            reply(tool_use("get_course_details", {}, "x")), final(ALEX_PLAN, ALEX_PLAN_ALT),
        ])
        agent.generate_plan(self.ids["alex.rivera"], "Computer Science", client=client)
        result = client.calls[1]["messages"][-1]
        self.assertEqual(result["role"], "tool")
        self.assertIn("Error:", result["content"])

    def test_malformed_reply_triggers_retry(self):
        garbage = reply(content="Here you go!", finish_reason="stop")
        client = FakeClient([garbage, final(ALEX_PLAN, ALEX_PLAN_ALT)])
        out = agent.generate_plan(self.ids["alex.rivera"], "Computer Science", client=client)
        self.assertTrue(all(item["validation"]["valid"] for item in out["schedules"]))

    def test_schedule_count_defaults_overrides_and_caps(self):
        self.assertEqual(agent.resolve_schedule_count(""), (2, None))
        self.assertEqual(agent.resolve_schedule_count("Please give me one schedule."), (1, None))
        self.assertEqual(agent.resolve_schedule_count("Show me 3 complete alternatives."), (3, None))
        self.assertEqual(agent.resolve_schedule_count("I would like fewer schedules."), (1, None))
        self.assertEqual(agent.resolve_schedule_count("Please provide more options."), (3, None))
        self.assertEqual(agent.resolve_schedule_count("I want 8 plans."), (
            3, "You requested 8 alternatives, but the maximum is 3; showing 3.",
        ))

    def test_preference_override_reaches_agent_prompt(self):
        client = FakeClient([final(ALEX_PLAN)])
        conv, result = agent.start_conversation(
            self.ids["alex.rivera"], "Computer Science", "Please give me one complete schedule.",
            client=client,
        )
        self.assertEqual(conv.schedule_count, 1)
        self.assertEqual(len(result["schedules"]), 1)
        self.assertIn("exactly 1", client.calls[0]["messages"][1]["content"])

    def test_agent_rejects_missing_or_duplicate_alternatives(self):
        one_schedule = final(ALEX_PLAN)
        duplicate_schedules = final(ALEX_PLAN, ALEX_PLAN)
        client = FakeClient([one_schedule] * 3)
        with self.assertRaisesRegex(agent.PlanError, "requested number of distinct alternatives"):
            agent.generate_plan(self.ids["alex.rivera"], "Computer Science", client=client)
        client = FakeClient([duplicate_schedules] * 3)
        with self.assertRaisesRegex(agent.PlanError, "requested number of distinct alternatives"):
            agent.generate_plan(self.ids["alex.rivera"], "Computer Science", client=client)


class FeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()
        cls.ids = ids()

    def test_revision_reuses_history_and_includes_reasoning(self):
        client = FakeClient([
            final(ALEX_PLAN, ALEX_PLAN_ALT),
            reply(content="not json", finish_reason="stop"),
            final(ALEX_PLAN, ALEX_PLAN_ALT),
        ])
        conv, first = agent.start_conversation(self.ids["alex.rivera"], "Computer Science", client=client)
        out = agent.revise_plan(conv, "Please keep terms light", client=client)
        self.assertTrue(all(item["validation"]["valid"] for item in out["schedules"]))
        self.assertEqual(conv.turns, 2)
        feedback_calls = [
            call for call in client.calls
            if "<student_feedback>" in str(call["messages"][-1].get("content") or "")
        ]
        self.assertEqual(len(feedback_calls), 1)
        sent = feedback_calls[0]["messages"]
        self.assertIn("Please keep terms light", sent[-1]["content"])
        self.assertEqual(sent[1]["role"], "user")  # original request still in context
        explained = [call for call in client.calls if call.get("max_completion_tokens") == config.EXPLAIN_MAX_TOKENS]
        self.assertGreaterEqual(len(explained), 1)

    def test_failed_revision_rolls_back(self):
        client = FakeClient([
            final(ALEX_PLAN, ALEX_PLAN_ALT),
            reply(content="not json", finish_reason="stop"),
            reply(content="no", finish_reason="length"),
        ])
        conv, _ = agent.start_conversation(self.ids["alex.rivera"], "Computer Science", client=client)
        before = list(conv.messages)
        with self.assertRaises(agent.PlanError):
            agent.revise_plan(conv, "change it", client=client)
        self.assertEqual(conv.messages, before)
        self.assertEqual(conv.turns, 1)

    def test_reasoning_is_normalized(self):
        plan = agent.normalize_plan({"reasoning": "x" * 5000, "terms": []}, da.load_catalog())
        self.assertEqual(len(plan["reasoning"]), 1500)


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_data.seed()

    def setUp(self):
        self.c = webapp.app.test_client()

    def login(self, user="alex.rivera", pw="demo-pass-1"):
        return self.c.post("/login", data={"username": user, "password": pw})

    def test_redirects_when_logged_out(self):
        self.assertEqual(self.c.get("/").status_code, 302)
        self.assertEqual(self.c.post("/api/plan", json={"major": "Computer Science"}).status_code, 401)

    def test_bad_login(self):
        r = self.login(pw="nope")
        self.assertEqual(r.status_code, 401)
        self.assertIn(b"Invalid username or password", r.data)

    def test_index_shows_own_transcript_only(self):
        self.assertEqual(self.login().status_code, 302)
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("Alex Rivera", html)
        self.assertIn("Computer Science", html)
        self.assertIn("Data Structures", html)  # a course from Alex's transcript
        self.assertNotIn("Jamie Chen", html)
        self.assertIn(">Credits<", html)
        self.assertIn('const UNIT_NAME = "credits"', html)
        self.assertIn("12–18", html)

    def test_cmu_demo_login_shows_units(self):
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            self.assertEqual(self.login("syn_cmu_cs_soph", "demo-pass-cmu-2").status_code, 302)
            html = self.c.get("/").get_data(as_text=True)
        self.assertIn("Avery Shah", html)
        self.assertIn("15-122", html)
        self.assertIn(">Units<", html)
        self.assertIn('const UNIT_NAME = "units"', html)
        self.assertIn("36–54", html)
        self.assertNotIn(">Credits<", html)
        self.assertIn("Artificial Intelligence", html)

    def test_api_plan_validates_major_and_uses_session_student(self):
        self.login("jamie.chen", "demo-pass-2")
        self.assertEqual(self.c.post("/api/plan", json={"major": "Nope"}).status_code, 400)
        fake_conv = agent.Conversation(0, "Mathematics", [])
        with patch.object(webapp, "start_conversation", return_value=(fake_conv, {"schedules": []})) as gp:
            r = self.c.post("/api/plan", json={"major": "Mathematics", "preferences": "x" * 900})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["schedule_count"], 2)
        student_id, major, prefs = gp.call_args.args
        self.assertEqual(da.get_student(student_id)["username"], "jamie.chen")
        self.assertEqual(len(prefs), 500)

    def test_plan_error_becomes_502(self):
        self.login()
        with patch.object(webapp, "start_conversation", side_effect=agent.PlanError("boom")):
            r = self.c.post("/api/plan", json={"major": "Computer Science"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (502, "boom"))

    def test_openai_error_becomes_502(self):
        self.login()
        with patch.object(webapp, "start_conversation", side_effect=webapp.openai.OpenAIError("API unavailable")):
            r = self.c.post("/api/plan", json={"major": "Computer Science"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("planning service is unavailable", r.get_json()["error"])

    def test_feedback_flow_and_ownership(self):
        self.login()
        conv = agent.Conversation(self._sid("alex.rivera"), "Computer Science", [])
        cid = webapp._store_conversation(conv)
        self.assertEqual(self.c.post("/api/plan/feedback", json={"conversation_id": cid, "feedback": " "}).status_code, 400)
        self.assertEqual(self.c.post("/api/plan/feedback", json={"conversation_id": "nope", "feedback": "hi"}).status_code, 404)
        with patch.object(webapp, "revise_plan", return_value={"schedules": []}) as rp:
            r = self.c.post("/api/plan/feedback", json={"conversation_id": cid, "feedback": "Move CS301"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(rp.call_args.args, (conv, "Move CS301"))
        self.assertEqual(r.get_json()["conversation_id"], cid)
        # another student cannot use this conversation
        other = webapp.app.test_client()
        other.post("/login", data={"username": "jamie.chen", "password": "demo-pass-2"})
        self.assertEqual(other.post("/api/plan/feedback", json={"conversation_id": cid, "feedback": "hi"}).status_code, 404)
        conv.turns = webapp.MAX_TURNS
        self.assertEqual(self.c.post("/api/plan/feedback", json={"conversation_id": cid, "feedback": "hi"}).status_code, 409)

    def test_checklist_statuses(self):
        self.login("sam.okafor", "demo-pass-3")
        r = self.c.get("/api/checklist?major=Computer Science")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        by = {i["code"]: i for i in data["required"]}
        self.assertEqual(by["CS102"]["status"], "not_fulfilled")
        self.assertTrue(by["CS102"]["retake_needed"])
        self.assertIn("fulfilled", {i["status"] for i in data["required"]})
        self.assertEqual(self.c.get("/api/checklist?major=Nope").status_code, 400)
        self.c.post("/logout")
        self.assertEqual(self.c.get("/api/checklist?major=Computer Science").status_code, 401)

    def test_approve_tentative_plan(self):
        self.login()
        sid = self._sid("alex.rivera")
        conv = agent.Conversation(sid, "Computer Science", [])
        plan = {"terms": [], "summary": "v1"}
        alt = {"terms": [], "summary": "selected alternative"}
        valid = {"valid": True}
        invalid = {"valid": False}
        conv.results = {
            1: {"schedules": [{"plan": plan, "validation": valid}]},
            2: {"schedules": [{"plan": plan, "validation": valid},
                              {"plan": alt, "validation": valid}]},
            3: {"schedules": [{"plan": plan, "validation": invalid}]},
        }
        cid = webapp._store_conversation(conv)
        ok = lambda t, i=0: self.c.post(
            "/api/plan/approve", json={"conversation_id": cid, "turn": t, "schedule_index": i},
        )
        self.assertEqual(ok(1).status_code, 200)
        self.assertEqual(ok(2, 1).status_code, 200)
        self.assertEqual(da.get_tentative_plan(sid)["plan"]["summary"], "selected alternative")
        self.assertEqual(ok(3).status_code, 409)
        self.assertEqual(ok(2, 8).status_code, 400)
        self.assertEqual(ok(9).status_code, 404)
        self.assertEqual(
            self.c.get("/api/plan/tentative").get_json()["tentative"]["plan"]["summary"],
            "selected alternative",
        )
        raw_notes = [
            "[Math and Statistics] plus Modern Regression:",
            "[Artificial Intelligence] others as designated by the AI Undergraduate Program",
            "Science/Engineering: minimum 36 units from MCS and/or CIT; not expanded to a finite course list",
            "Humanities/Arts: minimum 63 units from Dietrich and/or CFA; finite lists only where the major page spells them out",
            "Science and Engineering: Minimum 36 units from approved departments. Scheduled here as ELECTIVE units, not as specific courses. Open unit budget of 36 units is filled with ELECTIVE placeholders, not specific courses.",
            "Humanities and Arts: Minimum 63 units from Dietrich College. Scheduled here as ELECTIVE units, not as specific courses. Open unit budget of 63 units is filled with ELECTIVE placeholders, not specific courses.",
        ]
        da.save_tentative_plan(sid, "Computer Science", {"terms": [{"term": "Fall 2027", "courses": []}], "summary": "saved", "notes": raw_notes})
        cleaned = self.c.get("/api/plan/tentative").get_json()["tentative"]["plan"]["notes"]
        blob = " ".join(cleaned)
        self.assertLessEqual(len(cleaned), 3)
        self.assertIn("Humanities and Arts", blob)
        self.assertIn("63", blob)
        self.assertNotIn("Modern Regression", blob)
        self.assertNotIn("others as designated", blob.lower())
        self.assertNotIn("not as specific co", blob)
        self.assertEqual(blob.lower().count("humanities"), 1)
        self.assertEqual(blob.lower().count("science and engineering"), 1)
        advisor = self._advisor_client()
        advisor_notes = advisor.get(f"/api/advisor/students/{sid}/plan").get_json()["tentative"]["plan"]["notes"]
        self.assertEqual(advisor_notes, cleaned)
        other = webapp.app.test_client()
        other.post("/login", data={"username": "jamie.chen", "password": "demo-pass-2"})
        self.assertEqual(other.post("/api/plan/approve", json={"conversation_id": cid, "turn": 1}).status_code, 404)

    def test_signed_plan_approves_without_server_memory(self):
        import itsdangerous.timed as timed
        self.login()
        sid = self._sid("alex.rivera")
        transcript = da.get_transcript(sid)
        major = da.load_majors()["Computer Science"]
        plan = agent.normalize_plan(
            {"terms": ALEX_PLAN, "summary": "Graduates on the solver schedule.",
             "reasoning": "Required courses stay in order.", "notes": ["Confirm electives."]},
            da.load_catalog(), major=major, major_name="Computer Science",
        )
        validation = rules.validate_plan(
            plan["terms"], transcript, major, da.load_catalog(), da.load_offerings(),
            rules.planning_start_term(transcript),
        )
        self.assertTrue(validation["valid"], validation["errors"])
        token = webapp.sign_plan(sid, "Computer Science", plan)
        webapp.CONVERSATIONS.clear()
        saved = self.c.post("/api/plan/approve", json={"plan_token": token, "conversation_id": "missing"})
        self.assertEqual(saved.status_code, 200)
        stored = da.get_tentative_plan(sid)
        self.assertEqual(stored["plan"]["summary"], "Graduates on the solver schedule.")
        self.assertEqual(stored["major"], "Computer Science")

        other = webapp.app.test_client()
        other.post("/login", data={"username": "jamie.chen", "password": "demo-pass-2"})
        self.assertEqual(other.post("/api/plan/approve", json={"plan_token": token}).status_code, 404)
        self.assertEqual(da.get_tentative_plan(sid)["plan"]["summary"], "Graduates on the solver schedule.")

        bad = agent.normalize_plan(
            {"terms": [term("Spring 2027", "CS401")], "summary": "Too short.",
             "reasoning": "This skips requirements.", "notes": []},
            da.load_catalog(), major=major, major_name="Computer Science",
        )
        rejected = self.c.post("/api/plan/approve", json={"plan_token": webapp.sign_plan(sid, "Computer Science", bad)})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(da.get_tentative_plan(sid)["plan"]["summary"], "Graduates on the solver schedule.")

        tampered = list(token)
        midpoint = len(tampered) // 2
        tampered[midpoint] = "A" if tampered[midpoint] != "A" else "B"
        self.assertEqual(
            self.c.post("/api/plan/approve", json={"plan_token": "".join(tampered)}).status_code, 404,
        )
        with patch.object(timed.time, "time", return_value=0):
            expired = webapp.sign_plan(sid, "Computer Science", plan)
        self.assertEqual(self.c.post("/api/plan/approve", json={"plan_token": expired}).status_code, 404)

        conv = agent.Conversation(sid, "Computer Science", [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "plan please"},
        ])
        conv.messages.append(SimpleNamespace(
            role="assistant", content=None,
            tool_calls=[SimpleNamespace(
                id="s", type="function",
                function=SimpleNamespace(name="solve_schedule", arguments='{"num_plans": 1}'),
            )],
        ))
        conv.messages.append({"role": "tool", "tool_call_id": "s", "content": "{\"feasible\": true}"})
        conversation_token = webapp.sign_conversation(conv)
        self.assertEqual(
            self.c.post("/api/plan/approve", json={"plan_token": conversation_token}).status_code, 404,
        )
        restored = webapp.read_conversation_token(conversation_token, sid)
        self.assertEqual(restored.messages[2]["tool_calls"][0]["function"]["name"], "solve_schedule")
        self.assertIsNone(webapp.read_conversation_token(conversation_token, sid + 1))

    def test_feedback_token_works_without_server_memory(self):
        self.login()
        sid = self._sid("alex.rivera")
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("plan_token", html)
        self.assertIn("conversation_token", html)
        conv = agent.Conversation(sid, "Computer Science", [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "plan please"},
        ])
        token = webapp.sign_conversation(conv)
        webapp.CONVERSATIONS.clear()

        def fake_revise(restored, feedback):
            self.assertEqual(restored.student_id, sid)
            self.assertIn("plan please", restored.messages[1]["content"])
            restored.messages.append({"role": "user", "content": feedback})
            restored.turns += 1
            return {"schedules": []}

        with patch.object(webapp, "revise_plan", side_effect=fake_revise):
            response = self.c.post("/api/plan/feedback", json={
                "conversation_token": token,
                "conversation_id": "missing",
                "feedback": "Move CS301",
            })
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["conversation_token"])
        self.assertNotEqual(body["conversation_id"], "missing")
        resumed = webapp.read_conversation_token(body["conversation_token"], sid)
        self.assertEqual(resumed.turns, 2)
        self.assertIn("Move CS301", resumed.messages[-1]["content"])
        other = webapp.app.test_client()
        other.post("/login", data={"username": "jamie.chen", "password": "demo-pass-2"})
        self.assertEqual(
            other.post("/api/plan/feedback", json={"conversation_token": token, "feedback": "hi"}).status_code,
            404,
        )

    def test_plan_response_carries_tokens_that_work_on_a_fresh_instance(self):
        self.login()
        sid = self._sid("alex.rivera")
        transcript = da.get_transcript(sid)
        major = da.load_majors()["Computer Science"]
        plan = agent.normalize_plan(
            {"terms": ALEX_PLAN, "summary": "Signed from the response.",
             "reasoning": "The solver order is unchanged.", "notes": []},
            da.load_catalog(), major=major, major_name="Computer Science",
        )
        validation = rules.validate_plan(
            plan["terms"], transcript, major, da.load_catalog(), da.load_offerings(),
            rules.planning_start_term(transcript),
        )
        self.assertTrue(validation["valid"], validation["errors"])
        conv = agent.Conversation(sid, "Computer Science", [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "Please give me one complete schedule."},
        ], schedule_count=1)
        result = {"schedules": [{"plan": plan, "validation": validation}]}
        with patch.object(webapp, "start_conversation", return_value=(conv, result)):
            created = self.c.post("/api/plan", json={
                "major": "Computer Science",
                "preferences": "Please give me one complete schedule.",
            })
        self.assertEqual(created.status_code, 200)
        body = created.get_json()
        webapp.CONVERSATIONS.clear()
        approved = self.c.post("/api/plan/approve", json={"plan_token": body["schedules"][0]["plan_token"]})
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(da.get_tentative_plan(sid)["plan"]["summary"], "Signed from the response.")

        def fake_revise(restored, feedback):
            restored.turns += 1
            restored.messages.append({"role": "user", "content": feedback})
            return {"schedules": [{"plan": plan, "validation": validation}]}

        with patch.object(webapp, "revise_plan", side_effect=fake_revise):
            revised = self.c.post("/api/plan/feedback", json={
                "conversation_token": body["conversation_token"],
                "feedback": "Keep the morning free",
            })
        self.assertEqual(revised.status_code, 200)
        revised_body = revised.get_json()
        self.assertNotEqual(revised_body["conversation_token"], body["conversation_token"])
        webapp.CONVERSATIONS.clear()
        again = self.c.post("/api/plan/approve", json={"plan_token": revised_body["schedules"][0]["plan_token"]})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(da.get_tentative_plan(sid)["plan"]["summary"], "Signed from the response.")

    def _sid(self, username):
        return ids()[username]

    def _advisor_client(self, user="advisor.brooks", pw="advisor-pass-2"):
        c = webapp.app.test_client()
        r = c.post("/login", data={"username": user, "password": pw, "role": "advisor"})
        self.assertEqual(r.status_code, 302)
        return c

    def test_advisor_login_separate_from_student(self):
        bad = self.c.post("/login", data={"username": "advisor.brooks", "password": "advisor-pass-2"})
        self.assertEqual(bad.status_code, 401)  # advisor creds need the advisor tab
        adv = self._advisor_client()
        self.assertEqual(adv.get("/advisor").status_code, 200)
        self.assertEqual(adv.get("/").status_code, 302)
        self.login()
        self.assertEqual(self.c.get("/advisor").status_code, 302)
        self.assertEqual(self.c.get("/api/advisor/students").status_code, 401)

    def test_advisor_caseload_and_review(self):
        sam, jamie = self._sid("sam.okafor"), self._sid("jamie.chen")
        brooks = self._advisor_client()
        names = [s["full_name"] for s in brooks.get("/api/advisor/students").get_json()["students"]]
        self.assertEqual(names, [
            "Alex Morgan", "Sam Okafor", "Jamie Park",
            "Reese Patel", "Riley Quinn", "Alex Rivera", "Avery Shah",
        ])
        self.assertEqual(brooks.get(f"/api/advisor/students/{jamie}/plan").status_code, 404)  # Chen is A–L
        self.assertEqual(brooks.post(f"/api/advisor/students/{jamie}/review", json={"decision": "approve"}).status_code, 404)

        review = lambda body: brooks.post(f"/api/advisor/students/{sam}/review", json=body)
        self.assertEqual(review({"decision": "approve"}).status_code, 409)  # nothing submitted yet
        da.save_tentative_plan(sam, "Computer Science", {"terms": [], "summary": "s"})
        self.assertEqual(review({"decision": "reject", "reason": "  "}).status_code, 400)
        self.assertEqual(review({"decision": "maybe"}).status_code, 400)
        self.assertEqual(review({"decision": "reject", "reason": "Take CS102 first."}).status_code, 200)
        t = da.get_tentative_plan(sam)
        self.assertEqual((t["review_status"], t["review_reason"]), ("rejected", "Take CS102 first."))
        blocked = review({"decision": "approve"})
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("submit a new plan", blocked.get_json()["error"])
        self.assertEqual(da.get_tentative_plan(sam)["review_status"], "rejected")
        da.save_tentative_plan(sam, "Computer Science", {"terms": []})  # new plan resets review
        self.assertEqual(da.get_tentative_plan(sam)["review_status"], "pending")
        self.assertEqual(review({"decision": "approve"}).status_code, 200)
        self.assertEqual(da.get_tentative_plan(sam)["review_status"], "approved")

    def test_advisor_pending_alerts_only_include_latest_unreviewed_plans(self):
        sam, alex = self._sid("sam.okafor"), self._sid("alex.rivera")
        da.save_tentative_plan(sam, "Computer Science", {"terms": []})
        da.save_tentative_plan(alex, "Computer Science", {"terms": []})
        da.review_tentative_plan(alex, 2, "approved")

        advisor = self._advisor_client()
        data = advisor.get("/api/advisor/students").get_json()
        pending_ids = {item["id"] for item in data["pending_alerts"]}
        self.assertIn(sam, pending_ids)
        self.assertNotIn(alex, pending_ids)

        advisor.post(
            f"/api/advisor/students/{sam}/review",
            json={"decision": "reject", "reason": "Needs revision."},
        )
        pending_ids = {
            item["id"]
            for item in advisor.get("/api/advisor/students").get_json()["pending_alerts"]
        }
        self.assertNotIn(sam, pending_ids)

    def test_student_sees_rejection_reason(self):
        sam = self._sid("sam.okafor")
        da.save_tentative_plan(sam, "Computer Science", {"terms": []})
        self._advisor_client().post(f"/api/advisor/students/{sam}/review", json={"decision": "reject", "reason": "Too heavy."})
        self.login("sam.okafor", "demo-pass-3")
        t = self.c.get("/api/plan/tentative").get_json()["tentative"]
        self.assertEqual((t["review_status"], t["review_reason"]), ("rejected", "Too heavy."))

    def test_existing_tentative_plans_get_runtime_rationales_for_both_roles(self):
        sam = self._sid("sam.okafor")
        plan = {"terms": [{"term": "Fall 2027", "courses": [
            {"code": "CS301", "title": "Operating Systems", "credits": 3},
            {"code": "ELECTIVE", "title": "Free elective", "credits": 3},
        ]}]}
        da.save_tentative_plan(sam, "Computer Science", plan)

        self.login("sam.okafor", "demo-pass-3")
        student = self.c.get("/api/plan/tentative").get_json()["tentative"]
        advisor = self._advisor_client().get(
            f"/api/advisor/students/{sam}/plan"
        ).get_json()["tentative"]

        for tentative in (student, advisor):
            courses = {c["code"]: c for c in tentative["plan"]["terms"][0]["courses"]}
            self.assertEqual(courses["CS301"]["rationale"]["requirement"]["scope"], "major")
            self.assertEqual(courses["ELECTIVE"]["rationale"]["requirement"]["status"], "elective")
            self.assertTrue(courses["CS301"]["rationale"]["learning_value"])
        self.assertNotIn("rationale", da.get_tentative_plan(sam)["plan"]["terms"][0]["courses"][0])

    def test_infeasible_request_is_explained(self):
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            self.login("syn_cmu_ai_soph", "demo-pass-cmu-6")
            response = self.c.post("/api/plan", json={
                "major": "Artificial Intelligence",
                "preferences": "I must graduate by Spring 2027 and cap every term at 36 units",
            })
        self.assertEqual(response.status_code, 422)
        body = response.get_json()
        self.assertFalse(body["feasible"])
        self.assertIn("summary", body["infeasible"])
        self.assertTrue(body["infeasible"]["reasons"])
        self.assertTrue(body["infeasible"]["suggestions"])
        self.assertNotIn("distinct alternatives", body["error"].lower())
        self.assertNotIn("502", body["error"])

    def test_checklist_includes_pace_and_groups(self):
        with patch.dict(os.environ, {"PLANNER_DATASET": "cmu"}):
            self.login("syn_cmu_ai_soph", "demo-pass-cmu-6")
            data = self.c.get("/api/checklist?major=Artificial Intelligence").get_json()
        self.assertEqual(data["pace"]["status"], "on_track")
        self.assertEqual(data["pace"]["expected_graduation"], "Spring 2029")
        titles = [card["title"] for card in data["cards"]]
        self.assertEqual(titles, ["Required core", "Major choices", "Electives", "General education"])
        by_title = {card["title"]: card for card in data["cards"]}
        self.assertIn("courses", by_title["Required core"]["count_label"])
        self.assertIn("units", by_title["Electives"]["count_label"])
        self.assertNotIn("courses", by_title["Electives"]["count_label"])
        humanities = [
            row["label"] for row in by_title["General education"]["rows"]
            if "humanities" in row["label"].lower()
        ]
        self.assertEqual(humanities, ["Humanities and Arts"])
        self.assertTrue(by_title["General education"]["count_label"].endswith("units")
                        or "units" in by_title["General education"]["count_label"])
        notes = " ".join(row.get("note") or "" for card in data["cards"] for row in card["rows"])
        self.assertIn("Open slot: pick any course that fits this requirement.", notes)
        self.assertNotIn("Not a specific course yet.", notes)
        core = by_title["Required core"]["rows"]
        self.assertEqual(len(core), 1)
        self.assertTrue(core[0]["items"])
        self.assertTrue(all(item.get("code") and item.get("status") for item in core[0]["items"]))
        electives = by_title["Electives"]["rows"]
        self.assertEqual(len(electives), 1)
        self.assertEqual(electives[0]["unit"], "units")
        self.assertEqual(electives[0]["total"], 18)
        self.assertEqual(electives[0]["items"], [])
        self.assertEqual(data["pace"]["earned"], 80)
        self.assertEqual(data["pace"]["in_progress"], 44)
        self.assertEqual(data["pace"]["expected"], 90)

    def test_student_home_copy_does_not_ask_students_to_approve(self):
        page = Path("templates/index.html").read_text()
        advisor = Path("templates/advisor.html").read_text()
        self.assertIn("No plan yet. Generate one below.", page)
        self.assertIn("Save this as my plan", page)
        self.assertIn("Pace target:", page)
        self.assertIn("no course chosen yet", page)
        self.assertNotIn("Approve one of the generated alternatives", page)
        self.assertNotIn("Approve this alternative", page)
        self.assertNotIn("has not approved a tentative plan", advisor)

    def test_logout(self):
        self.login()
        self.c.post("/logout")
        self.assertEqual(self.c.get("/").status_code, 302)


if __name__ == "__main__":
    unittest.main()
