"""Scheduled hygiene and staging-guarded QA cleanup."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import os
from typing import Any

from ..auth.config import DATABASE_URL
from ..auth.database import connection, wait_for_database
from ..reports import service as report_service

DEFAULT_AUTH_RETENTION_DAYS = 7
DEFAULT_PREVIEW_RETENTION_HOURS = 24
DEFAULT_STAGING_TASK_RETENTION_DAYS = 14


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _database_url() -> str:
    return _env("CLEANUP_DATABASE_URL") or _env("MIGRATION_DATABASE_URL") or DATABASE_URL


def _positive_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    value = int(raw)
    if value < 1:
        raise RuntimeError(f"{name} must be at least 1.")
    return value


def _require_staging_environment() -> None:
    env_name = _env("VALUX_ENV_NAME").lower()
    if env_name != "staging":
        raise RuntimeError("Staging QA task cleanup is permitted only when VALUX_ENV_NAME=staging.")


def _expand_dependent_tasks(database: Any, seed_ids: list[Any]) -> list[Any]:
    """Expand task IDs recursively so linked estimation/revaluation/loan tasks are removed safely."""
    collected = list(dict.fromkeys(seed_ids))
    seen = set(collected)
    while True:
        rows = database.execute(
            """
            SELECT id FROM app.tasks
            WHERE NOT (id = ANY(%s))
              AND (
                linked_estimation_task_id = ANY(%s)
                OR reference_estimation_task_id = ANY(%s)
                OR linked_valuation_task_id = ANY(%s)
                OR loan_reference_task_id = ANY(%s)
                OR completion_blocked_by_task_id = ANY(%s)
              )
            """,
            (collected, collected, collected, collected, collected, collected),
        ).fetchall()
        added = [row["id"] for row in rows if row["id"] not in seen]
        if not added:
            return collected
        collected.extend(added)
        seen.update(added)


def _prune_stale_previews(
    database: Any,
    now: datetime,
    *,
    preview_hours: int,
    dry_run: bool,
    remove_keys: list[tuple[str, str]],
) -> int:
    cutoff = now - timedelta(hours=preview_hours)
    rows = database.execute(
        """
        SELECT a.id AS artifact_id, sf.id AS file_id, sf.storage_backend, sf.storage_key
        FROM app.task_artifacts a
        JOIN app.stored_files sf ON sf.id = a.stored_file_id
        JOIN app.tasks t ON t.id = a.task_id
        LEFT JOIN app.report_drafts rd ON rd.task_id = t.id
        WHERE a.artifact_type = 'preview_pdf'
          AND sf.removed_at IS NULL
          AND (
              t.status IN ('Closed', 'Cancelled')
              OR (
                  a.created_at < %s
                  AND a.id IS DISTINCT FROM rd.preview_artifact_id
              )
          )
        """,
        (cutoff,),
    ).fetchall()
    if not rows or dry_run:
        return len(rows)
    artifact_ids = [row["artifact_id"] for row in rows]
    file_ids = [row["file_id"] for row in rows]
    database.execute(
        "UPDATE app.report_drafts SET preview_artifact_id = NULL WHERE preview_artifact_id = ANY(%s)",
        (artifact_ids,),
    )
    database.execute(
        "UPDATE app.task_artifacts SET superseded_at = COALESCE(superseded_at, NOW()) WHERE id = ANY(%s)",
        (artifact_ids,),
    )
    database.execute(
        "UPDATE app.stored_files SET removed_at = NOW() WHERE id = ANY(%s)",
        (file_ids,),
    )
    remove_keys.extend((row["storage_backend"], row["storage_key"]) for row in rows)
    return len(rows)


def _prune_expired_auth_rows(
    database: Any,
    now: datetime,
    *,
    auth_days: int,
    dry_run: bool,
) -> tuple[int, int]:
    cutoff = now - timedelta(days=auth_days)
    if dry_run:
        sessions = database.execute(
            "SELECT COUNT(*) AS count FROM auth.sessions WHERE COALESCE(revoked_at, expires_at) < %s",
            (cutoff,),
        ).fetchone()["count"]
        tokens = database.execute(
            "SELECT COUNT(*) AS count FROM auth.account_tokens WHERE COALESCE(used_at, expires_at) < %s",
            (cutoff,),
        ).fetchone()["count"]
        return int(sessions), int(tokens)
    sessions = database.execute(
        """
        DELETE FROM auth.sessions
        WHERE COALESCE(revoked_at, expires_at) < %s
        """,
        (cutoff,),
    ).rowcount
    tokens = database.execute(
        """
        DELETE FROM auth.account_tokens
        WHERE COALESCE(used_at, expires_at) < %s
        """,
        (cutoff,),
    ).rowcount
    return int(sessions), int(tokens)


def _purge_staging_tasks(
    database: Any,
    now: datetime,
    *,
    task_days: int,
    dry_run: bool,
    remove_keys: list[tuple[str, str]],
) -> int:
    _require_staging_environment()
    cutoff = now - timedelta(days=task_days)
    seed_rows = database.execute(
        "SELECT id FROM app.tasks WHERE created_at < %s ORDER BY created_at ASC",
        (cutoff,),
    ).fetchall()
    if not seed_rows:
        return 0
    task_ids = _expand_dependent_tasks(database, [row["id"] for row in seed_rows])
    if dry_run:
        return len(task_ids)

    file_rows = database.execute(
        """
        SELECT sf.id, sf.storage_backend, sf.storage_key
        FROM app.stored_files sf
        WHERE sf.removed_at IS NULL
          AND (
            EXISTS (SELECT 1 FROM app.task_artifacts a WHERE a.stored_file_id = sf.id AND a.task_id = ANY(%s))
            OR EXISTS (SELECT 1 FROM app.report_draft_files rdf WHERE rdf.stored_file_id = sf.id AND rdf.task_id = ANY(%s))
          )
        """,
        (task_ids, task_ids),
    ).fetchall()
    all_file_ids = [
        row["id"]
        for row in database.execute(
            """
            SELECT DISTINCT stored_file_id AS id FROM app.task_artifacts WHERE task_id = ANY(%s)
            UNION
            SELECT DISTINCT stored_file_id AS id FROM app.report_draft_files WHERE task_id = ANY(%s)
            """,
            (task_ids, task_ids),
        ).fetchall()
    ]

    database.execute("UPDATE app.workflow_approvals SET result_task_id = NULL WHERE result_task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.workflow_approvals WHERE source_task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.notifications WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.whatsapp_outbox WHERE task_id = ANY(%s)", (task_ids,))
    database.execute(
        """
        UPDATE app.tasks
        SET latest_artifact_id = NULL,
            final_artifact_id = NULL,
            linked_estimation_task_id = NULL,
            linked_estimation_snapshot_id = NULL,
            reference_estimation_task_id = NULL,
            reference_estimation_snapshot_id = NULL,
            linked_valuation_task_id = NULL,
            linked_valuation_artifact_id = NULL,
            loan_reference_task_id = NULL,
            loan_reference_artifact_id = NULL,
            completion_blocked_at = NULL,
            completion_blocked_by_task_id = NULL
        WHERE id = ANY(%s)
        """,
        (task_ids,),
    )
    database.execute("UPDATE app.report_drafts SET preview_artifact_id = NULL WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.report_draft_files WHERE task_id = ANY(%s)", (task_ids,))
    database.execute(
        """
        DELETE FROM app.estimation_snapshot_items
        WHERE snapshot_id IN (SELECT id FROM app.estimation_snapshots WHERE estimation_task_id = ANY(%s))
        """,
        (task_ids,),
    )
    database.execute("DELETE FROM app.estimation_snapshots WHERE estimation_task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.task_artifacts WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.report_drafts WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.report_revisions WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.task_payments WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.task_activities WHERE task_id = ANY(%s)", (task_ids,))
    database.execute("DELETE FROM app.tasks WHERE id = ANY(%s)", (task_ids,))
    if all_file_ids:
        database.execute("DELETE FROM app.stored_files WHERE id = ANY(%s)", (all_file_ids,))
    remove_keys.extend((row["storage_backend"], row["storage_key"]) for row in file_rows)
    return len(task_ids)


def run_cleanup(*, include_staging_tasks: bool = False, dry_run: bool = False) -> dict[str, Any]:
    """Run routine DB/file hygiene and optional staging-only QA task pruning."""
    if include_staging_tasks:
        _require_staging_environment()
    auth_days = _positive_int("CLEANUP_AUTH_RETENTION_DAYS", DEFAULT_AUTH_RETENTION_DAYS)
    preview_hours = _positive_int("CLEANUP_PREVIEW_RETENTION_HOURS", DEFAULT_PREVIEW_RETENTION_HOURS)
    staging_days = _positive_int("STAGING_TASK_RETENTION_DAYS", DEFAULT_STAGING_TASK_RETENTION_DAYS)
    now = datetime.now(UTC)
    remove_keys: list[tuple[str, str]] = []
    target_url = _database_url()

    with connection(target_url) as database:
        previews_pruned = _prune_stale_previews(
            database,
            now,
            preview_hours=preview_hours,
            dry_run=dry_run,
            remove_keys=remove_keys,
        )
        sessions_pruned, tokens_pruned = _prune_expired_auth_rows(
            database,
            now,
            auth_days=auth_days,
            dry_run=dry_run,
        )
        staging_tasks_pruned = (
            _purge_staging_tasks(
                database,
                now,
                task_days=staging_days,
                dry_run=dry_run,
                remove_keys=remove_keys,
            )
            if include_staging_tasks
            else 0
        )

    if not dry_run and remove_keys:
        report_service._delete_physical(remove_keys)

    return {
        "status": "dry_run" if dry_run else "ok",
        "previews_pruned": previews_pruned,
        "sessions_pruned": sessions_pruned,
        "tokens_pruned": tokens_pruned,
        "staging_tasks_pruned": staging_tasks_pruned,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clean up expired auth rows, stale preview PDFs, and old staging QA tasks.")
    parser.add_argument("--once", action="store_true", help="Run a single cleanup pass and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Report counts without mutating rows or deleting files.")
    parser.add_argument(
        "--include-staging-tasks",
        action="store_true",
        help="Also delete old QA tasks and attachments (allowed only when VALUX_ENV_NAME=staging).",
    )
    return parser.parse_args()


def main() -> int:
    options = _parse_args()
    target_url = _database_url()
    if not target_url:
        raise RuntimeError("CLEANUP_DATABASE_URL, MIGRATION_DATABASE_URL, or DATABASE_URL is required to run cleanup.")
    wait_for_database(target_url)
    result = run_cleanup(
        include_staging_tasks=options.include_staging_tasks,
        dry_run=options.dry_run,
    )
    print(
        f"Cleanup [{result['status']}]: previews={result['previews_pruned']} "
        f"sessions={result['sessions_pruned']} tokens={result['tokens_pruned']} "
        f"staging_tasks={result['staging_tasks_pruned']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
