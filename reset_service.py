"""Offline administrative reset for generated plans and advisor review data."""
from __future__ import annotations

import argparse
import os
import secrets
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import config


def _identifiers(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [value.strip() for value in raw.split(",") if value.strip()]


def _resolve_accounts(conn: sqlite3.Connection, table: str, values: list[str]) -> list[int]:
    if not values:
        return []
    ids = []
    for value in values:
        row = None
        if value.isdigit():
            row = conn.execute(f"SELECT id FROM {table} WHERE id = ?", (int(value),)).fetchone()
        if row is None:
            row = conn.execute(
                f"SELECT id FROM {table} WHERE username = ? COLLATE NOCASE", (value,)
            ).fetchone()
        if row is None:
            raise ValueError(f"Unknown {table[:-1]} identifier: {value}")
        ids.append(int(row[0]))
    return sorted(set(ids))


def _placeholders(values: list[int]) -> str:
    return ",".join("?" for _ in values)


def _plan_report(conn: sqlite3.Connection, all_students: bool,
                 student_ids: list[int], advisor_ids: list[int]) -> dict:
    report = {
        "plans_to_delete": 0,
        "review_messages_to_delete": 0,
        "reviews_to_clear": 0,
        "rows_unmodified": 0,
    }
    total = conn.execute("SELECT COUNT(*) FROM tentative_plan").fetchone()[0]
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(tentative_plan)")
    }
    has_review_reason = "review_reason" in columns
    has_reviewed_by = "reviewed_by" in columns
    if all_students:
        report["plans_to_delete"] = total
        report["review_messages_to_delete"] = conn.execute(
            "SELECT COUNT(*) FROM tentative_plan WHERE review_reason IS NOT NULL"
            if has_review_reason else "SELECT 0"
        ).fetchone()[0]
        report["rows_unmodified"] = 0
        return report

    selected_plan_ids = set()
    if student_ids:
        selected_plan_ids.update(
            row[0]
            for row in conn.execute(
                f"SELECT student_id FROM tentative_plan"
                f" WHERE student_id IN ({_placeholders(student_ids)})",
                student_ids,
            )
        )
    report["plans_to_delete"] = len(selected_plan_ids)

    selected_reviews = 0
    if advisor_ids and has_reviewed_by:
        selected_reviews = conn.execute(
            f"SELECT COUNT(*) FROM tentative_plan"
            f" WHERE reviewed_by IN ({_placeholders(advisor_ids)})",
            advisor_ids,
        ).fetchone()[0]
    rows_to_clear = conn.execute(
        f"SELECT student_id, {'review_reason' if has_review_reason else 'NULL'} FROM tentative_plan"
        f" WHERE reviewed_by IN ({_placeholders(advisor_ids)})",
        advisor_ids,
    ).fetchall() if advisor_ids and has_reviewed_by else []
    selected_reviews_excluding_deleted = sum(
        row[0] not in selected_plan_ids for row in rows_to_clear
    )
    report["reviews_to_clear"] = selected_reviews_excluding_deleted
    report["review_messages_to_delete"] = (
        conn.execute(
            f"SELECT COUNT(*) FROM tentative_plan"
            f" WHERE student_id IN ({_placeholders(student_ids)})"
            " AND review_reason IS NOT NULL",
            student_ids,
        ).fetchone()[0]
        if student_ids and has_review_reason else 0
    ) + sum(
        row[0] not in selected_plan_ids and row[1] is not None
        for row in rows_to_clear
    )
    report["rows_unmodified"] = max(0, total - len(selected_plan_ids) - selected_reviews)
    return report


def _backup_targets() -> list[Path]:
    root = config.reset_backup_root()
    targets = config.reset_backup_paths()
    if not targets:
        return []
    if root is None:
        raise ValueError(
            "PLANNER_RESET_BACKUP_ROOT is required when PLANNER_RESET_BACKUP_PATHS is set."
        )
    allowed = root.expanduser().resolve()
    forbidden = {
        config.BASE_DIR.resolve(),
        config.DATA_DIR.resolve(),
        config.DB_PATH.resolve(),
        Path.home().resolve(),
        Path(allowed.anchor),
    }
    if allowed in forbidden:
        raise ValueError(f"Refusing unsafe PLANNER_RESET_BACKUP_ROOT: {root}")
    resolved = []
    for target in targets:
        path = target.expanduser().resolve()
        try:
            path.relative_to(allowed)
        except ValueError as exc:
            raise ValueError(f"Backup target is outside PLANNER_RESET_BACKUP_ROOT: {target}") from exc
        if path in forbidden:
            raise ValueError(f"Refusing unsafe backup target: {target}")
        resolved.append(path)
    return resolved


def _purge_backups(targets: list[Path]) -> None:
    for target in targets:
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()


def _apply_reset(db_path: Path, all_students: bool,
                 student_ids: list[int], advisor_ids: list[int],
                 token_path: Path, backup_targets: list[Path]) -> dict:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            from data_access import _ensure_tentative_table

            conn.row_factory = sqlite3.Row
            _ensure_tentative_table(conn)
            report = _plan_report(conn, all_students, student_ids, advisor_ids)
            if all_students:
                conn.execute("DELETE FROM tentative_plan")
            else:
                if student_ids:
                    conn.execute(
                        f"DELETE FROM tentative_plan WHERE student_id IN ({_placeholders(student_ids)})",
                        student_ids,
                    )
                if advisor_ids:
                    conn.execute(
                        "UPDATE tentative_plan"
                        " SET review_status = 'pending', review_reason = NULL,"
                        " reviewed_at = NULL, reviewed_by = NULL"
                        f" WHERE reviewed_by IN ({_placeholders(advisor_ids)})",
                        advisor_ids,
                    )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")

    _purge_backups(backup_targets)
    token_path.write_bytes(secrets.token_bytes(32))
    if os.name != "nt":
        token_path.chmod(0o600)
    report["backups_purged"] = len(backup_targets)
    return report


def run_reset(args: argparse.Namespace, db_path: Path | None = None,
              token_path: Path | None = None) -> dict:
    db_path = db_path or config.DB_PATH
    token_path = token_path or config.SESSION_RESET_TOKEN_PATH
    if not db_path.is_file():
        raise ValueError(f"Database does not exist: {db_path}")
    student_values = _identifiers(args.students)
    advisor_values = _identifiers(args.advisors)
    if args.all and (student_values or advisor_values):
        raise ValueError("--all cannot be combined with --students or --advisors.")
    if not args.all and not student_values and not advisor_values:
        raise ValueError("Choose --all, --students, or --advisors.")
    if not args.dry_run and not args.confirm_service_stopped:
        raise ValueError(
            "Stop the Flask service and pass --confirm-service-stopped before resetting."
        )
    if args.all and not args.dry_run and not args.yes:
        raise ValueError("--all requires --yes for a non-interactive destructive reset.")

    backup_targets = _backup_targets()
    with closing(sqlite3.connect(db_path)) as conn:
        student_ids = _resolve_accounts(conn, "students", student_values)
        advisor_ids = _resolve_accounts(conn, "advisors", advisor_values)
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tentative_plan'"
        ).fetchone()
        if args.dry_run and table_exists is None:
            return {
                "plans_to_delete": 0,
                "review_messages_to_delete": 0,
                "reviews_to_clear": 0,
                "rows_unmodified": 0,
                "backups_purged": len(backup_targets),
                "dry_run": True,
            }
        from data_access import _ensure_tentative_table

        conn.row_factory = sqlite3.Row
        if not args.dry_run:
            _ensure_tentative_table(conn)
        report = _plan_report(conn, args.all, student_ids, advisor_ids)
    if args.dry_run:
        report["backups_purged"] = len(backup_targets)
        report["dry_run"] = True
        return report
    report = _apply_reset(
        db_path, args.all, student_ids, advisor_ids, token_path, backup_targets
    )
    report["dry_run"] = False
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reset generated plans and advisor review state. Stop Flask first."
    )
    parser.add_argument("--all", action="store_true", help="Delete all tentative-plan rows.")
    parser.add_argument(
        "--students", help="Comma-separated student IDs or usernames whose plans are deleted."
    )
    parser.add_argument(
        "--advisors",
        help="Comma-separated advisor IDs or usernames whose review messages are cleared.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report impact without deleting.")
    parser.add_argument(
        "--confirm-service-stopped",
        action="store_true",
        help="Confirm no Flask process is running.",
    )
    parser.add_argument("--yes", action="store_true", help="Required with a real --all reset.")
    try:
        report = run_reset(parser.parse_args())
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
