"""Run against a disposable cluster using RESTORE_TEST_ADMIN_URL and the image's PG clients."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO, StringIO
import os
from pathlib import Path
import subprocess
from unittest.mock import patch
import uuid

from cryptography.fernet import Fernet
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from backend.app.auth import security
from backend.app.ops import backup
from backend.app.whatsapp import contacts


@contextmanager
def empty_database(admin_url):
    name = "restore_test_" + uuid.uuid4().hex
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield make_conninfo(admin_url, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


class BackupBucket:
    def __init__(self, dump):
        self.objects = {
            "db/latest.dump": dump,
            "db/latest.dump.sha256": sha256(dump).hexdigest().encode(),
            "media/sample": b"report",
            "media/empty": b"",
        }

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket, Prefix):
        return [{"Contents": [{"Key": k, "LastModified": datetime.now(UTC), "Size": len(v)}
                              for k, v in self.objects.items() if k.startswith(Prefix)]}]

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key])

    def get_object(self, *, Bucket, Key):
        return {"Body": BytesIO(self.objects[Key])}

    def put_object(self, *, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = Body if isinstance(Body, (bytes, bytearray)) else bytes(Body)


def fixture_archive(source_url):
    with psycopg.connect(source_url) as db:
        db.execute("CREATE SCHEMA auth")
        db.execute("CREATE SCHEMA app")
        db.execute("CREATE TABLE auth.mfa_credentials(secret_encrypted text)")
        db.execute("CREATE TABLE app.whatsapp_contacts(phone_encrypted text, phone_key text)")
        db.execute("CREATE TABLE app.stored_files(storage_backend text, storage_key text, "
                   "size_bytes bigint, sha256 text, removed_at timestamptz)")
        db.execute("CREATE TABLE public.preserved_line(line text)")
        db.execute("INSERT INTO public.preserved_line VALUES ('SET transaction_timeout = 0;')")
        db.execute("INSERT INTO auth.mfa_credentials VALUES (%s)",
                   (security.encrypt_secret(security.new_totp_secret()),))
        phone = "+12025550142"
        db.execute("INSERT INTO app.whatsapp_contacts VALUES (%s,%s)",
                   (security.encrypt_secret(phone), contacts.phone_lookup_key(phone)))
        for key, data in (("sample", b"report"), ("empty", b"")):
            db.execute("INSERT INTO app.stored_files VALUES ('object',%s,%s,%s,NULL)",
                       (key, len(data), sha256(data).hexdigest()))
    return subprocess.check_output(["pg_dump", "-Fc"], env=backup._libpq_env(source_url))


def invoke(target):
    output = StringIO()
    with patch.dict(os.environ, RESTORE_DATABASE_URL=target), patch("sys.argv", ["backup", "--restore"]), \
            redirect_stdout(output), redirect_stderr(output):
        status = backup.main()
    return status, output.getvalue()


def run(admin_url):
    key = Fernet.generate_key().decode()
    pepper = uuid.uuid4().hex
    with patch.dict(os.environ, AUTH_ENCRYPTION_KEY=key, AUTH_RECOVERY_PEPPER=pepper,
                    BACKUP_R2_BUCKET="drill", BACKUP_R2_ACCESS_KEY_ID="fixture",
                    BACKUP_R2_SECRET_ACCESS_KEY="fixture", BACKUP_R2_ENDPOINT_URL="https://example.invalid"), \
            patch.object(security, "AUTH_ENCRYPTION_KEY", key), \
            patch.object(contacts, "AUTH_RECOVERY_PEPPER", pepper), empty_database(admin_url) as source:
        bucket = BackupBucket(fixture_archive(source))
        with patch.object(backup, "_r2_client", return_value=bucket), empty_database(admin_url) as target:
            with patch.dict(os.environ, BACKUP_DATABASE_URL=source):
                assert backup.verify_latest_backup()["media_checked"] == 2
            with patch.dict(os.environ, DATABASE_URL=target):
                status, message = invoke("")
                assert status == 1 and "RESTORE_DATABASE_URL" in message
            status, message = invoke(target)
            assert status == 0 and "mfa=1 contacts=1 media=2" in message, message
            with psycopg.connect(target) as db:
                assert db.execute("SELECT line FROM public.preserved_line").fetchone() == ("SET transaction_timeout = 0;",)
            assert "empty drill database" in invoke(target)[1]

            with empty_database(admin_url) as bad:
                with patch.dict(bucket.objects, {"db/latest.dump.sha256": b"incorrect"}):
                    assert "checksum mismatch" in invoke(bad)[1]
                with patch.dict(bucket.objects, {"media/sample": b"broken"}):
                    assert "SHA-256" in invoke(bad)[1]
            with empty_database(admin_url) as bad, patch.object(contacts, "AUTH_RECOVERY_PEPPER", "wrong"):
                assert "recovery pepper" in invoke(bad)[1]
            with empty_database(admin_url) as bad, patch.object(security, "AUTH_ENCRYPTION_KEY", Fernet.generate_key().decode()):
                assert "decrypt" in invoke(bad)[1]

            # Verify Sunday drill creates, restores, verifies, writes status JSON, and cleans up temp DB.
            with patch.dict(os.environ, RESTORE_DRILL_ADMIN_URL=admin_url, RESTORE_DRILL_DB_NAME="restore_drill_test"), \
                    patch("sys.argv", ["backup", "--sunday-restore-drill"]):
                drill_out = StringIO()
                with redirect_stdout(drill_out), redirect_stderr(drill_out):
                    assert backup.main() == 0, drill_out.getvalue()
                assert "Sunday restore drill verified:" in drill_out.getvalue()
            assert backup.RESTORE_DRILL_STATUS_KEY in bucket.objects
            with psycopg.connect(admin_url) as admin_conn:
                leftover = admin_conn.execute(
                    "SELECT 1 FROM pg_database WHERE datname = 'restore_drill_test'"
                ).fetchone()
                assert leftover is None
    print("PASS: restore CLI, archive integrity, occupied target, MFA, contact lookup, media checks, and Sunday drill")


if __name__ == "__main__":
    run(os.environ["RESTORE_TEST_ADMIN_URL"])
