import argparse
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import config
import reset_service


def args(**overrides):
    values = {
        "all": False,
        "students": None,
        "advisors": None,
        "dry_run": False,
        "confirm_service_stopped": True,
        "yes": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class ResetServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.db = root / "university.db"
        self.token = root / "session-token"
        self.backup_root = root / "backups"
        self.backup_root.mkdir()
        self.backup = self.backup_root / "university.db.backup"
        self.backup.write_text("snapshot")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE students (
                    id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT,
                    full_name TEXT, student_type TEXT, intended_major TEXT,
                    entry_term TEXT
                );
                CREATE TABLE advisors (
                    id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT,
                    full_name TEXT, last_name_from TEXT, last_name_to TEXT
                );
                CREATE TABLE tentative_plan (
                    student_id INTEGER PRIMARY KEY, major TEXT NOT NULL,
                    plan_json TEXT NOT NULL, approved_at TEXT NOT NULL,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    review_reason TEXT, reviewed_at TEXT, reviewed_by INTEGER
                );
                INSERT INTO students VALUES
                    (1, 'one', 'hash', 'One Student', 'current', 'CS', 'Fall 2027'),
                    (2, 'two', 'hash', 'Two Student', 'current', 'Math', 'Fall 2027');
                INSERT INTO advisors VALUES
                    (10, 'advisor.one', 'hash', 'Advisor One', 'A', 'L'),
                    (20, 'advisor.two', 'hash', 'Advisor Two', 'M', 'Z');
                INSERT INTO tentative_plan VALUES
                    (1, 'CS', '{"terms":[]}', '2026-01-01', 'approved', NULL,
                     '2026-01-02', 10),
                    (2, 'Math', '{"terms":[]}', '2026-01-01', 'rejected',
                     'Private feedback', '2026-01-02', 20);
                """
            )

    def tearDown(self):
        self.temp.cleanup()

    def run_reset(self, reset_args):
        backup_env = {
            "PLANNER_RESET_BACKUP_ROOT": str(self.backup_root),
            "PLANNER_RESET_BACKUP_PATHS": str(self.backup),
        }
        with patch.dict("os.environ", backup_env), \
                patch.object(config, "SESSION_RESET_TOKEN_PATH", self.token):
            return reset_service.run_reset(reset_args, self.db, self.token)

    def test_dry_run_reports_without_changing_state(self):
        before = self.db.read_bytes()
        report = self.run_reset(args(all=True, dry_run=True))
        self.assertEqual(report["plans_to_delete"], 2)
        self.assertTrue(report["dry_run"])
        self.assertEqual(self.db.read_bytes(), before)
        self.assertTrue(self.backup.exists())
        self.assertFalse(self.token.exists())

    def test_all_deletes_plans_but_preserves_accounts(self):
        report = self.run_reset(args(all=True, yes=True))
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tentative_plan").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM students").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM advisors").fetchone()[0], 2)
        self.assertEqual(report["review_messages_to_delete"], 1)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.token.stat().st_size, 32)

    def test_student_scope_deletes_only_selected_plan(self):
        self.run_reset(args(students="one"))
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute("SELECT student_id FROM tentative_plan").fetchall()
        self.assertEqual(rows, [(2,)])

    def test_advisor_scope_clears_only_that_advisors_review(self):
        self.run_reset(args(advisors="advisor.two"))
        with closing(sqlite3.connect(self.db)) as conn:
            first = conn.execute(
                "SELECT review_status, reviewed_by FROM tentative_plan WHERE student_id = 1"
            ).fetchone()
            second = conn.execute(
                "SELECT review_status, review_reason, reviewed_by"
                " FROM tentative_plan WHERE student_id = 2"
            ).fetchone()
        self.assertEqual(first, ("approved", 10))
        self.assertEqual(second, ("pending", None, None))

    def test_backup_outside_configured_root_is_rejected(self):
        outside = Path(self.temp.name) / "outside.backup"
        outside.write_text("snapshot")
        with patch.dict("os.environ", {
            "PLANNER_RESET_BACKUP_ROOT": str(self.backup_root),
            "PLANNER_RESET_BACKUP_PATHS": str(outside),
        }):
            with self.assertRaisesRegex(ValueError, "outside"):
                reset_service.run_reset(
                    args(students="one"), self.db, self.token
                )

    def test_repository_cannot_be_configured_as_backup_root(self):
        with patch.dict("os.environ", {
            "PLANNER_RESET_BACKUP_ROOT": str(config.BASE_DIR),
            "PLANNER_RESET_BACKUP_PATHS": str(config.BASE_DIR / "backups"),
        }):
            with self.assertRaisesRegex(ValueError, "unsafe PLANNER_RESET_BACKUP_ROOT"):
                reset_service.run_reset(
                    args(students="one"), self.db, self.token
                )

    def test_real_all_reset_requires_explicit_confirmation(self):
        with self.assertRaisesRegex(ValueError, "confirm-service-stopped"):
            self.run_reset(args(all=True, yes=True, confirm_service_stopped=False))
        with self.assertRaisesRegex(ValueError, "--yes"):
            self.run_reset(args(all=True, yes=False))


if __name__ == "__main__":
    unittest.main()
