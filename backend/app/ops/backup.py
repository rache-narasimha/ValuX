"""Automated PostgreSQL + Cloudflare R2 off-region backup and verification."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

import psycopg
from psycopg import pq, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import boto3
from botocore.config import Config

from ..auth import security
from ..auth.database import connection
from ..whatsapp.contacts import phone_lookup_key
from ..auth.mailer import send_email
from ..workflow.digest import digest_recipients

DEFAULT_RETENTION_DAYS = 30
MIN_RETAINED_DB_BACKUPS = 7


@dataclass(frozen=True)
class BackupConfig:
    database_url: str
    environment_name: str
    source_endpoint: str
    source_bucket: str
    source_access_key: str
    source_secret_key: str
    backup_endpoint: str
    backup_bucket: str
    backup_access_key: str
    backup_secret_key: str
    retention_days: int


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def load_config(*, require_source_r2: bool = True, require_database: bool = True) -> BackupConfig:
    """Load backup configuration from environment without logging secrets."""
    database_url = (
        _env("BACKUP_DATABASE_URL")
        or _env("MIGRATION_DATABASE_URL")
        or _env("DATABASE_URL")
    )
    if require_database and not database_url:
        raise RuntimeError("BACKUP_DATABASE_URL, MIGRATION_DATABASE_URL, or DATABASE_URL is required.")

    source_endpoint = _env("R2_ENDPOINT_URL")
    source_bucket = _env("R2_BUCKET")
    source_access = _env("R2_ACCESS_KEY_ID")
    source_secret = _env("R2_SECRET_ACCESS_KEY")
    if require_source_r2 and not all([source_endpoint, source_bucket, source_access, source_secret]):
        raise RuntimeError("R2_ENDPOINT_URL, R2_BUCKET, R2_ACCESS_KEY_ID, and R2_SECRET_ACCESS_KEY are required.")

    backup_endpoint = _env("BACKUP_R2_ENDPOINT_URL") or source_endpoint
    backup_bucket = _env("BACKUP_R2_BUCKET")
    backup_access = _env("BACKUP_R2_ACCESS_KEY_ID") or source_access
    backup_secret = _env("BACKUP_R2_SECRET_ACCESS_KEY") or source_secret
    if not all([backup_endpoint, backup_bucket, backup_access, backup_secret]):
        raise RuntimeError("BACKUP_R2_BUCKET and backup R2 credentials are required.")

    retention_raw = _env("BACKUP_RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS))
    retention_days = max(1, int(retention_raw))
    env_name = _env("VALUX_ENV_NAME") or source_bucket or "valux"
    return BackupConfig(
        database_url=database_url,
        environment_name=env_name,
        source_endpoint=source_endpoint,
        source_bucket=source_bucket,
        source_access_key=source_access,
        source_secret_key=source_secret,
        backup_endpoint=backup_endpoint,
        backup_bucket=backup_bucket,
        backup_access_key=backup_access,
        backup_secret_key=backup_secret,
        retention_days=retention_days,
    )


def _r2_client(endpoint_url: str, access_key: str, secret_key: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


def _libpq_env(database_url: str) -> dict[str, str]:
    """Parse PostgreSQL URL into PG* environment variables so URLs never appear in argv."""
    env = dict(os.environ)
    names = {opt.keyword.decode(): opt.envvar.decode()
             for opt in pq.Conninfo.get_defaults() if opt.envvar}
    for option, value in conninfo_to_dict(database_url).items():
        if option not in names:
            raise ValueError(f"Unsupported PostgreSQL connection option for CLI tools: {option}")
        env[names[option]] = value
    return env


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_dump_archive(dump_path: Path) -> int:
    result = subprocess.run(
        ["pg_restore", "--list", str(dump_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"pg_restore archive validation failed: {result.stderr.strip()}")
    toc_lines = [line for line in result.stdout.splitlines() if line.strip() and not line.startswith(";")]
    if not toc_lines:
        raise RuntimeError("pg_restore archive validation found zero database objects.")
    return len(toc_lines)


def _list_objects(client: Any, bucket: str, prefix: str = "") -> dict[str, dict[str, Any]]:
    objects: dict[str, dict[str, Any]] = {}
    paginator = client.get_paginator("list_objects_v2")
    kwargs: dict[str, Any] = {"Bucket": bucket}
    if prefix:
        kwargs["Prefix"] = prefix
    for page in paginator.paginate(**kwargs):
        for item in page.get("Contents", []):
            objects[item["Key"]] = item
    return objects


def _backup_database(config: BackupConfig, backup_client: Any, now: datetime, *, dry_run: bool) -> dict[str, Any]:
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    day_prefix = now.strftime("%Y-%m-%d")
    dump_key = f"db/{day_prefix}/{config.environment_name}-{stamp}.dump"
    sha_key = f"{dump_key}.sha256"

    if dry_run:
        with connection(config.database_url) as database:
            row = database.execute("SELECT current_database() AS db_name").fetchone()
        return {"key": dump_key, "database": row["db_name"], "dry_run": True}

    env = _libpq_env(config.database_url)
    with tempfile.TemporaryDirectory(prefix="valux-pgdump-") as tmpdir:
        dump_path = Path(tmpdir) / f"{config.environment_name}-{stamp}.dump"
        result = subprocess.run(
            ["pg_dump", "--format=custom", "--no-owner", "--no-privileges", "--file", str(dump_path)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"pg_dump failed: {result.stderr.strip()}")
        toc_entries = _verify_dump_archive(dump_path)
        sha256 = _sha256_file(dump_path)
        size_bytes = dump_path.stat().st_size
        backup_client.upload_file(str(dump_path), config.backup_bucket, dump_key)
        backup_client.put_object(
            Bucket=config.backup_bucket,
            Key=sha_key,
            Body=f"{sha256}  {dump_path.name}\n".encode("utf-8"),
            ContentType="text/plain; charset=utf-8",
        )
    return {
        "key": dump_key,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "toc_entries": toc_entries,
    }


def _sync_media_objects(config: BackupConfig, source_client: Any, backup_client: Any, *, dry_run: bool) -> dict[str, Any]:
    source_objects = _list_objects(source_client, config.source_bucket)
    backup_media = _list_objects(backup_client, config.backup_bucket, prefix="media/")

    copied = 0
    skipped = 0
    total_bytes = 0
    for key, src in sorted(source_objects.items()):
        dest_key = f"media/{key}"
        dst = backup_media.get(dest_key)
        src_etag = (src.get("ETag") or "").strip('"')
        dst_etag = (dst.get("ETag") or "").strip('"') if dst else ""
        if dst and dst.get("Size") == src.get("Size") and (not src_etag or not dst_etag or src_etag == dst_etag):
            skipped += 1
            continue
        total_bytes += int(src.get("Size") or 0)
        if not dry_run:
            response = source_client.get_object(Bucket=config.source_bucket, Key=key)
            extra = {"ContentType": response.get("ContentType") or "application/octet-stream"}
            backup_client.upload_fileobj(response["Body"], config.backup_bucket, dest_key, ExtraArgs=extra)
        copied += 1

    return {
        "source_count": len(source_objects),
        "copied": copied,
        "unchanged": skipped,
        "copied_bytes": total_bytes,
    }


def _prune_old_dumps(config: BackupConfig, backup_client: Any, now: datetime, *, dry_run: bool) -> int:
    all_db_objects = _list_objects(backup_client, config.backup_bucket, prefix="db/")
    dump_items = sorted(
        (item for key, item in all_db_objects.items() if key.endswith(".dump")),
        key=lambda item: item["LastModified"],
        reverse=True,
    )
    cutoff = now - timedelta(days=config.retention_days)
    pruned = 0
    for index, item in enumerate(dump_items):
        if index < MIN_RETAINED_DB_BACKUPS:
            continue
        if item["LastModified"].astimezone(UTC) >= cutoff:
            continue
        key = item["Key"]
        if not dry_run:
            delete_keys = [{"Key": key}]
            sha_key = f"{key}.sha256"
            if sha_key in all_db_objects:
                delete_keys.append({"Key": sha_key})
            backup_client.delete_objects(Bucket=config.backup_bucket, Delete={"Objects": delete_keys})
        pruned += 1
    return pruned


def run_backup(*, dry_run: bool = False) -> dict[str, Any]:
    """Run PostgreSQL custom dump + R2 off-region media sync + retention pruning."""
    config = load_config()
    now = datetime.now(UTC)
    source_client = _r2_client(config.source_endpoint, config.source_access_key, config.source_secret_key)
    backup_client = _r2_client(config.backup_endpoint, config.backup_access_key, config.backup_secret_key)

    db_result = _backup_database(config, backup_client, now, dry_run=dry_run)
    media_result = _sync_media_objects(config, source_client, backup_client, dry_run=dry_run)
    pruned = _prune_old_dumps(config, backup_client, now, dry_run=dry_run)
    return {
        "status": "dry_run" if dry_run else "ok",
        "timestamp": now.isoformat(),
        "environment": config.environment_name,
        "backup_bucket": config.backup_bucket,
        "database": db_result,
        "media": media_result,
        "pruned_dumps": pruned,
    }


def _download_latest_archive(config: BackupConfig, backup_client: Any, local_dump: Path) -> dict[str, Any]:
    db_objects = _list_objects(backup_client, config.backup_bucket, prefix="db/")
    dump_items = sorted(
        (item for key, item in db_objects.items() if key.endswith(".dump")),
        key=lambda item: item["LastModified"],
        reverse=True,
    )
    if not dump_items:
        raise RuntimeError(f"No database backup dumps found in bucket {config.backup_bucket}")

    latest = dump_items[0]
    dump_key = latest["Key"]
    sha_key = f"{dump_key}.sha256"
    if sha_key not in db_objects:
        raise RuntimeError(f"Checksum sidecar missing for latest backup: {sha_key}")

    with backup_client.get_object(Bucket=config.backup_bucket, Key=sha_key)["Body"] as body:
        fields = body.read(1024).split()
    if not fields or len(fields[0]) != 64:
        raise RuntimeError(f"Backup checksum mismatch for {dump_key}: invalid sidecar")
    expected_sha = fields[0].decode("ascii")

    backup_client.download_file(config.backup_bucket, dump_key, str(local_dump))
    actual_sha = _sha256_file(local_dump)
    if actual_sha != expected_sha:
        raise RuntimeError(f"Backup checksum mismatch for {dump_key}")
    return {
        "dump_key": dump_key,
        "sha256": actual_sha,
        "toc_entries": _verify_dump_archive(local_dump),
        "age_hours": round((datetime.now(UTC) - latest["LastModified"]).total_seconds() / 3600, 2),
    }


def verify_latest_backup(*, check_db_files: bool = True) -> dict[str, Any]:
    """Verify the archive and compare backup object sizes with the source database."""
    config = load_config(require_source_r2=False, require_database=check_db_files)
    backup_client = _r2_client(config.backup_endpoint, config.backup_access_key, config.backup_secret_key)
    with tempfile.TemporaryDirectory(prefix="valux-verify-backup-") as tmpdir:
        archive = _download_latest_archive(config, backup_client, Path(tmpdir) / "database.dump")

    media_checked = 0
    missing_media: list[str] = []
    if check_db_files and config.database_url:
        backup_media = _list_objects(backup_client, config.backup_bucket, prefix="media/")
        with connection(config.database_url) as database:
            rows = database.execute(
                """
                SELECT storage_key, size_bytes
                FROM app.stored_files
                WHERE storage_backend = 'object'
                  AND removed_at IS NULL
                """
            ).fetchall()
        media_checked = len(rows)
        for row in rows:
            dest_key = f"media/{row['storage_key']}"
            obj = backup_media.get(dest_key)
            if not obj or obj["Size"] != int(row["size_bytes"]):
                missing_media.append(row["storage_key"])
        if missing_media:
            raise RuntimeError(
                f"{len(missing_media)} active object file(s) missing or size-mismatched in backup bucket: "
                + ", ".join(missing_media[:5])
            )

    return {"status": "verified", **archive, "media_checked": media_checked}


def _restore_archive(archive: Path, target_url: str) -> int:
    """Restore into a fresh database, with one transaction for all SQL."""
    with connection(target_url) as db:
        occupied = db.execute("""
            SELECT EXISTS (
                SELECT 1 FROM pg_namespace
                WHERE nspname !~ '^pg_' AND nspname NOT IN ('public', 'information_schema')
            ) OR EXISTS (
                SELECT 1 FROM pg_depend
                WHERE refclassid = 'pg_namespace'::regclass AND refobjid = 'public'::regnamespace
            ) AS occupied
        """).fetchone()["occupied"]
        if occupied:
            raise RuntimeError("Restore target contains user objects. Supply an empty drill database.")
        version = db.info.server_version

    env = _libpq_env(target_url)
    restore = ["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error"]
    if version >= 170000:
        # A non-secret conninfo selects database mode. libpq takes the target from env.
        command = [*restore, "--single-transaction", "--dbname=application_name=valux_restore", str(archive)]
    else:
        sql_path = archive.with_suffix(".sql")
        subprocess.run([*restore, "--file", str(sql_path), str(archive)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Edit only the pg_restore session prologue. Identical text can legitimately
        # occur in COPY data or stored functions later in the archive.
        with sql_path.open("r+b") as sql:
            for line in iter(sql.readline, b""):
                if line.rstrip(b"\r\n") == b"SET transaction_timeout = 0;":
                    sql.seek(-len(line), os.SEEK_CUR)
                    sql.write(b"--")
                    break
                if line.startswith(b"-- Name:") or not (
                    not line.strip() or line.startswith((b"--", b"\\restrict ", b"SET "))
                ):
                    break
        command = ["psql", "-X", "--no-password", "--single-transaction",
                   "--set=ON_ERROR_STOP=1", "--file", str(sql_path)]
    result = subprocess.run(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if result.returncode:
        if b'unrecognized parameter "pg_attver"' in result.stderr:
            raise RuntimeError("The archive contains pg_attver metadata. Use a patched PostgreSQL restore target.")
        # SQL client diagnostics may include row data. Report only the command and exit status.
        raise RuntimeError(f"{command[0]} failed (exit {result.returncode}). Database restore did not complete.")
    return version


def restore_latest_backup(*, target_url: str | None = None) -> dict[str, Any]:
    target = (target_url if target_url is not None else _env("RESTORE_DATABASE_URL")).strip()
    if not target or not conninfo_to_dict(target).get("dbname"):
        raise RuntimeError("Set RESTORE_DATABASE_URL to an explicit empty drill database.")
    if not _env("AUTH_ENCRYPTION_KEY") or not _env("AUTH_RECOVERY_PEPPER"):
        raise RuntimeError("Set AUTH_ENCRYPTION_KEY and AUTH_RECOVERY_PEPPER for this backup.")
    config = load_config(require_source_r2=False, require_database=False)
    client = _r2_client(config.backup_endpoint, config.backup_access_key, config.backup_secret_key)
    with tempfile.TemporaryDirectory(prefix="valux-restore-") as tmpdir:
        path = Path(tmpdir) / "database.dump"
        archive = _download_latest_archive(config, client, path)
        version = _restore_archive(path, target)

    with connection(target) as db:
        mfa_count = 0
        for row in db.execute("SELECT secret_encrypted FROM auth.mfa_credentials"):
            security.totp_code(security.decrypt_secret(row["secret_encrypted"]), timestamp=0)
            mfa_count += 1
        contact_count = 0
        for row in db.execute("SELECT phone_encrypted, phone_key FROM app.whatsapp_contacts"):
            phone = security.decrypt_secret(row["phone_encrypted"])
            if not hmac.compare_digest(phone_lookup_key(phone), row["phone_key"]):
                raise RuntimeError("Restored WhatsApp contact failed the recovery pepper check.")
            contact_count += 1
        media_count = 0
        for row in db.execute("""
            SELECT storage_key, size_bytes, sha256 FROM app.stored_files
            WHERE storage_backend = 'object' AND removed_at IS NULL
        """):
            obj = client.get_object(Bucket=config.backup_bucket, Key=f"media/{row['storage_key']}")
            digest = hashlib.sha256()
            size = 0
            with obj["Body"] as body:
                for chunk in iter(lambda: body.read(1024 * 1024), b""):
                    digest.update(chunk)
                    size += len(chunk)
            if size != row["size_bytes"] or digest.hexdigest() != row["sha256"]:
                raise RuntimeError("Backed-up media failed its restored size or SHA-256 check.")
            media_count += 1
    return {**archive, "server_version": version, "mfa_checked": mfa_count,
            "contacts_checked": contact_count, "media_checked": media_count}


RESTORE_DRILL_STATUS_KEY = "ops/restore-drill-latest.json"


def _write_drill_status(config: BackupConfig, client: Any, payload: dict[str, Any]) -> None:
    client.put_object(
        Bucket=config.backup_bucket,
        Key=RESTORE_DRILL_STATUS_KEY,
        Body=(json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        ContentType="application/json; charset=utf-8",
    )


def _drop_drill_database(admin_url: str, db_name: str) -> None:
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))


def run_sunday_restore_drill() -> dict[str, Any]:
    """Create a clean temporary DB on the isolated drill branch, restore, verify, and drop it."""
    admin_url = _env("RESTORE_DRILL_ADMIN_URL")
    if not admin_url or not conninfo_to_dict(admin_url).get("dbname"):
        raise RuntimeError("Set RESTORE_DRILL_ADMIN_URL to the isolated drill branch database URL.")
    if not _env("AUTH_ENCRYPTION_KEY") or not _env("AUTH_RECOVERY_PEPPER"):
        raise RuntimeError("Set AUTH_ENCRYPTION_KEY and AUTH_RECOVERY_PEPPER for the restore drill.")

    config = load_config(require_source_r2=False, require_database=False)
    client = _r2_client(config.backup_endpoint, config.backup_access_key, config.backup_secret_key)
    drill_db = _env("RESTORE_DRILL_DB_NAME", "restore_drill") or "restore_drill"
    target_url = make_conninfo(admin_url, dbname=drill_db)
    started_at = datetime.now(UTC)

    _drop_drill_database(admin_url, drill_db)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(drill_db)))
    try:
        result = restore_latest_backup(target_url=target_url)
    except Exception as error:
        detail = str(error) if type(error) is RuntimeError else type(error).__name__
        _write_drill_status(
            config,
            client,
            {
                "status": "failed",
                "timestamp": datetime.now(UTC).isoformat(),
                "started_at": started_at.isoformat(),
                "environment": config.environment_name,
                "error": detail,
            },
        )
        raise
    finally:
        _drop_drill_database(admin_url, drill_db)

    status_payload = {
        "status": "ok",
        "timestamp": datetime.now(UTC).isoformat(),
        "started_at": started_at.isoformat(),
        "environment": config.environment_name,
        "dump_key": result["dump_key"],
        "sha256": result["sha256"],
        "server_version": result["server_version"],
        "mfa_checked": result["mfa_checked"],
        "contacts_checked": result["contacts_checked"],
        "media_checked": result["media_checked"],
    }
    _write_drill_status(config, client, status_payload)
    return status_payload


def _send_failure_alert(error: Exception, *, job_label: str = "Backup") -> None:
    alert_raw = _env("OPS_ALERT_TO") or _env("WORKFLOW_DIGEST_TO")
    recipients = digest_recipients(alert_raw)
    if not recipients:
        return
    env_name = _env("VALUX_ENV_NAME") or _env("R2_BUCKET") or "valux"
    subject = f"[ValuX ALERT] {job_label} failure in {env_name}"
    body = (
        f"Automated {job_label.lower()} failed for {env_name} at {datetime.now(UTC).isoformat()}.\n\n"
        f"Error: {error}\n\n"
        "Check Cloud Run Jobs execution logs immediately."
    )
    for recipient in recipients:
        send_email(recipient, subject, body)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ValuX automated database and R2 backup utility.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Execute DB + R2 backup and retention prune.")
    mode.add_argument("--verify-latest", action="store_true", help="Verify newest backup checksum, TOC, and media.")
    mode.add_argument("--restore", action="store_true", help="Restore and verify the latest backup in an empty drill database.")
    mode.add_argument(
        "--sunday-restore-drill",
        action="store_true",
        help="Run the automated weekly restore drill against an isolated drill branch DB and record status.",
    )
    mode.add_argument("--dry-run", action="store_true", help="Check connectivity and pending sync without writes.")
    parser.add_argument(
        "--skip-db-media-check",
        action="store_true",
        help="During --verify-latest, verify dump checksum/TOC without querying app.stored_files.",
    )
    options = parser.parse_args()
    if (options.restore or options.sunday_restore_drill) and options.skip_db_media_check:
        parser.error("--restore and --sunday-restore-drill always verify backed-up media")
    return options


def main() -> int:
    options = _parse_args()
    if options.sunday_restore_drill:
        try:
            result = run_sunday_restore_drill()
        except Exception as error:
            detail = str(error) if type(error) is RuntimeError else type(error).__name__
            try:
                _send_failure_alert(RuntimeError(detail), job_label="Sunday restore drill")
            except Exception as alert_error:
                print(f"Warning: failed to send restore drill alert: {alert_error}", file=sys.stderr)
            print(f"Sunday restore drill failed: {detail}", file=sys.stderr)
            return 1
        print(
            f"Sunday restore drill verified: key={result['dump_key']} server={result['server_version']} "
            f"mfa={result['mfa_checked']} contacts={result['contacts_checked']} media={result['media_checked']}"
        )
        return 0
    if options.restore:
        # Driver errors can include connection strings or restored row values.
        try:
            result = restore_latest_backup()
        except Exception as error:
            detail = str(error) if type(error) is RuntimeError else type(error).__name__
            print(f"Restore failed: {detail}", file=sys.stderr)
            return 1
        print(f"Restore verified: key={result['dump_key']} server={result['server_version']} "
              f"mfa={result['mfa_checked']} contacts={result['contacts_checked']} media={result['media_checked']}")
        return 0
    try:
        if options.verify_latest:
            result = verify_latest_backup(check_db_files=not options.skip_db_media_check)
            print(
                f"Backup verified: key={result['dump_key']} age_h={result['age_hours']} "
                f"toc={result['toc_entries']} media_checked={result['media_checked']}"
            )
            return 0
        result = run_backup(dry_run=options.dry_run)
        print(
            f"Backup {result['status']}: db={result['database']['key']} "
            f"media_copied={result['media']['copied']}/{result['media']['source_count']} "
            f"pruned={result['pruned_dumps']}"
        )
        return 0
    except Exception as error:
        if not options.dry_run:
            try:
                _send_failure_alert(error)
            except Exception as alert_error:
                print(f"Warning: failed to send backup failure alert: {alert_error}")
        raise


if __name__ == "__main__":
    raise SystemExit(main())
