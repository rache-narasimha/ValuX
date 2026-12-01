"""Unit tests for off-region backup URL parsing, pruning safeguards, and verification."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile

from backend.app.ops import backup


class FakeS3Client:
    def __init__(self, initial: dict[str, tuple[bytes, datetime]] | None = None):
        self.objects: dict[str, tuple[bytes, datetime]] = dict(initial or {})
        self.deleted: list[str] = []

    def get_paginator(self, _name: str):
        client = self

        class Paginator:
            def paginate(self, Bucket: str, Prefix: str = ""):
                contents = []
                for key, (body, modified) in sorted(client.objects.items()):
                    if Prefix and not key.startswith(Prefix):
                        continue
                    contents.append(
                        {
                            "Key": key,
                            "Size": len(body),
                            "ETag": f'"{hashlib.md5(body).hexdigest()}"',
                            "LastModified": modified,
                        }
                    )
                return [{"Contents": contents}]

        return Paginator()

    def get_object(self, Bucket: str, Key: str):
        body, _modified = self.objects[Key]
        return {"Body": BytesIO(body), "ContentType": "application/octet-stream"}

    def upload_fileobj(self, fileobj, Bucket: str, Key: str, ExtraArgs=None):
        self.objects[Key] = (fileobj.read(), datetime.now(UTC))

    def delete_objects(self, Bucket: str, Delete: dict):
        for item in Delete["Objects"]:
            key = item["Key"]
            self.objects.pop(key, None)
            self.deleted.append(key)


# 1. Verify database URL splits safely into PG* env vars without exposing secrets.
pg_env = backup._libpq_env("postgresql://app_user:secret%40123@db.example.com:5432/valux?sslmode=require&channel_binding=require")
assert pg_env["PGHOST"] == "db.example.com"
assert pg_env["PGPORT"] == "5432"
assert pg_env["PGUSER"] == "app_user"
assert pg_env["PGPASSWORD"] == "secret@123"
assert pg_env["PGDATABASE"] == "valux"
assert pg_env["PGSSLMODE"] == "require"
assert pg_env["PGCHANNELBINDING"] == "require"

# 2. Verify SHA-256 helper.
with tempfile.TemporaryDirectory() as tmpdir:
    sample = Path(tmpdir) / "sample.bin"
    sample.write_bytes(b"valux-backup-check")
    assert backup._sha256_file(sample) == hashlib.sha256(b"valux-backup-check").hexdigest()

# 3. Verify media sync copies only missing or changed keys.
now = datetime.now(UTC)
cfg = backup.BackupConfig(
    database_url="postgresql://unused",
    environment_name="valux-staging",
    source_endpoint="https://example.invalid",
    source_bucket="src",
    source_access_key="k",
    source_secret_key="s",
    backup_endpoint="https://example.invalid",
    backup_bucket="dst",
    backup_access_key="k",
    backup_secret_key="s",
    retention_days=30,
)
src_client = FakeS3Client({"a.pdf": (b"same", now), "b.pdf": (b"updated-bytes", now)})
dst_client = FakeS3Client({"media/a.pdf": (b"same", now - timedelta(days=1))})
sync_res = backup._sync_media_objects(cfg, src_client, dst_client, dry_run=False)
assert sync_res["copied"] == 1
assert sync_res["unchanged"] == 1
assert dst_client.objects["media/b.pdf"][0] == b"updated-bytes"

# 4. Verify pruning keeps at least MIN_RETAINED_DB_BACKUPS even if all dumps are old.
old_dumps: dict[str, tuple[bytes, datetime]] = {}
for idx in range(9):
    ts = now - timedelta(days=35 + idx)
    key = f"db/2026-01-0{idx + 1}/valux-staging-0{idx + 1}.dump"
    old_dumps[key] = (b"dump", ts)
    old_dumps[f"{key}.sha256"] = (b"sha", ts)
prune_client = FakeS3Client(old_dumps)
pruned_count = backup._prune_old_dumps(cfg, prune_client, now, dry_run=False)
assert pruned_count == 2
remaining_dumps = [k for k in prune_client.objects if k.endswith(".dump")]
assert len(remaining_dumps) == backup.MIN_RETAINED_DB_BACKUPS

print("PASS: backup libpq parsing, checksum, differential R2 sync, and minimum retention safeguard")
