"""Nightly backup of what cannot be rebuilt, restored at once to prove it works.

What is copied (pg_dump, custom format):
  - warehouse, schemas ops and ml: run history, quality signals, dbt results, AI audit log,
    forecasts and their checks;
  - the airflow_meta, superset_meta and mlflow_meta databases.
What is not: bronze, silver, gold and analytics (98 % of the 102 GB warehouse). They are
rebuilt from the raw files by the monthly pipeline, whose checksums are kept in
ops.ingestion_manifest (README, "Backups and recovery").

Each run: dump -> upload to the backup bucket (RustFS, and an off-site S3 bucket when
OFFSITE_S3_* is set) -> restore every dump into the scratch database `backup_check` and
compare it with the source (tables, and rows of the warehouse tables) -> keep 7 daily and
6 monthly copies -> one row in ops.backup_runs (alerts BackupMissing, BackupFailed).

Usage: python backup.py run | loop | pack   (pack: the latest copy as a tar on stdout,
for `make backup-pull`, the copy kept off the machine).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import boto3

WAREHOUSE = os.environ.get("POSTGRES_DB", "warehouse")
DUMPS = {  # file name -> (database, pg_dump options)
    "warehouse_ops_ml.dump": (WAREHOUSE, ["--schema=ops", "--schema=ml"]),
    "airflow_meta.dump": ("airflow_meta", []),
    "superset_meta.dump": ("superset_meta", []),
    "mlflow_meta.dump": ("mlflow_meta", []),
}
# Tables whose rows are compared after the restore: written by the pipeline only, so the
# count does not move between the dump and the check. The metadata databases change every
# few seconds (scheduler heartbeats): their restore is checked table by table.
COUNTED = {"warehouse_ops_ml.dump"}
SCRATCH = "backup_check"  # the only database this script ever drops
PREFIX = "postgres/"
KEEP_DAILY, KEEP_MONTHLY = 7, 6


def psql(db: str, sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["psql", "-X", "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", sql],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    return [line.split("\t") for line in out.splitlines() if line]


def tables(db: str, schemas: list[str] | None) -> list[str]:
    where = (
        "table_schema IN (" + ",".join(f"'{s}'" for s in schemas) + ")"
        if schemas
        else "table_schema NOT IN ('pg_catalog', 'information_schema')"
    )
    rows = psql(
        db,
        "SELECT table_schema || '.' || table_name FROM information_schema.tables "
        f"WHERE table_type = 'BASE TABLE' AND {where} ORDER BY 1",
    )
    return [r[0] for r in rows]


def counts(db: str, names: list[str]) -> dict[str, int]:
    if not names:
        return {}
    union = " UNION ALL ".join(f"SELECT '{t}', count(*) FROM {t}" for t in names)
    return {t: int(n) for t, n in psql(db, union)}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def targets() -> list[tuple[object, str]]:
    """(S3 client, bucket): the local object store, and the off-site one when configured."""
    out = [(_client("S3"), os.environ.get("BACKUP_BUCKET", "backups"))]
    if os.environ.get("OFFSITE_S3_ENDPOINT_URL"):
        out.append((_client("OFFSITE_S3"), os.environ["OFFSITE_S3_BUCKET"]))
    for s3, bucket in out:
        try:
            s3.head_bucket(Bucket=bucket)
        except Exception:  # noqa: BLE001 - absent: created (an off-site bucket must exist)
            s3.create_bucket(Bucket=bucket)
    return out


def _client(prefix: str):
    return boto3.client(
        "s3",
        endpoint_url=os.environ[f"{prefix}_ENDPOINT_URL"],
        aws_access_key_id=os.environ[f"{prefix}_ACCESS_KEY"],
        aws_secret_access_key=os.environ[f"{prefix}_SECRET_KEY"],
        region_name=os.environ.get(f"{prefix}_REGION", "us-east-1"),
    )


def to_keep(
    stamps: list[str], daily: int = KEEP_DAILY, monthly: int = KEEP_MONTHLY
) -> set[str]:
    """Copies kept: the `daily` latest, and the latest copy of each of the `monthly` latest
    months. Stamps sort in time order (YYYYMMDDTHHMMSSZ)."""
    ordered = sorted(stamps, reverse=True)
    keep = set(ordered[:daily])
    months: dict[str, str] = {}
    for s in ordered:
        months.setdefault(s[:6], s)  # the latest copy of the month
    keep |= set(sorted(months.values(), reverse=True)[:monthly])
    return keep


def stamps(s3, bucket: str) -> list[str]:
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=PREFIX, Delimiter="/"
    )
    return sorted(
        p["Prefix"][len(PREFIX) : -1]
        for page in pages
        for p in page.get("CommonPrefixes", [])
    )


def prune(s3, bucket: str) -> list[str]:
    all_stamps = stamps(s3, bucket)
    removed = [s for s in all_stamps if s not in to_keep(all_stamps)]
    for stamp in removed:
        listed = s3.list_objects_v2(Bucket=bucket, Prefix=f"{PREFIX}{stamp}/")
        for obj in listed.get("Contents", []):
            s3.delete_object(Bucket=bucket, Key=obj["Key"])
    return removed


def verify(folder: Path, manifest: dict) -> None:
    """Restore each dump into the scratch database; compare tables (and rows) with the
    manifest written at dump time. Raises on any difference."""
    for name, info in manifest["files"].items():
        if sha256(folder / name) != info["sha256"]:
            raise RuntimeError(f"{name}: checksum differs from the one recorded")
        psql("postgres", f"DROP DATABASE IF EXISTS {SCRATCH}")
        psql("postgres", f"CREATE DATABASE {SCRATCH}")
        subprocess.run(
            ["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
             "-d", SCRATCH, str(folder / name)],
            check=True, capture_output=True, text=True,
        )  # fmt: skip
        restored = tables(SCRATCH, info["schemas"])
        if restored != info["tables"]:
            missing = sorted(set(info["tables"]) - set(restored))
            raise RuntimeError(f"{name}: tables missing after restore: {missing[:5]}")
        if info.get("rows"):
            # Counted just before the dump: a log (AI audit) may gain a row in between, so a
            # restored table may have more rows, never fewer.
            got = counts(SCRATCH, list(info["rows"]))
            lost = {
                t: (n, got.get(t))
                for t, n in info["rows"].items()
                if (got.get(t) or 0) < n
            }
            if lost:
                raise RuntimeError(
                    f"{name}: rows lost in the restore: {dict(list(lost.items())[:5])}"
                )
    psql("postgres", f"DROP DATABASE IF EXISTS {SCRATCH}")


RECORD_SQL = (
    "INSERT INTO ops.backup_runs (started_at, status, verified, location, size_bytes, files, "
    "error) VALUES (:'started', :'status', :'verified', :'location', :'size', :'files', "
    "nullif(:'error', ''))"
)


def record(started: dt.datetime, status: str, verified: bool, location: str,
           size: int, files: dict, error: str | None) -> None:  # fmt: skip
    values = {
        "started": started.isoformat(), "status": status, "verified": str(verified).lower(),
        "location": location, "size": size, "files": json.dumps(files), "error": error or "",
    }  # fmt: skip
    options = [part for k, v in values.items() for part in ("-v", f"{k}={v}")]
    subprocess.run(
        # psql substitutes :'variables' in a script, not in a -c command: SQL on stdin.
        ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", WAREHOUSE, *options, "-f", "-"],
        input=RECORD_SQL, check=True, capture_output=True, text=True,
    )  # fmt: skip


def run() -> int:
    started = dt.datetime.now(dt.UTC)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    files: dict[str, dict] = {}
    location, size = "", 0
    try:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, (db, options) in DUMPS.items():
                schemas = [
                    o.split("=", 1)[1] for o in options if o.startswith("--schema=")
                ]
                listed = tables(db, schemas or None)
                rows = counts(db, listed) if name in COUNTED else {}
                subprocess.run(
                    [
                        "pg_dump",
                        "-Fc",
                        "-Z",
                        "6",
                        *options,
                        "-f",
                        str(folder / name),
                        db,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                files[name] = {
                    "database": db, "schemas": schemas or None, "tables": listed, "rows": rows,
                    "bytes": (folder / name).stat().st_size, "sha256": sha256(folder / name),
                }  # fmt: skip
            manifest = {"stamp": stamp, "files": files}
            (folder / "manifest.json").write_text(json.dumps(manifest, indent=1))
            verify(folder, manifest)
            size = sum(f["bytes"] for f in files.values())
            for s3, bucket in targets():
                for path in sorted(folder.iterdir()):
                    s3.upload_file(str(path), bucket, f"{PREFIX}{stamp}/{path.name}")
                removed = prune(s3, bucket)
                print(
                    f"{bucket}: copy {stamp} uploaded, {len(removed)} old copies removed"
                )
            location = (
                f"s3://{os.environ.get('BACKUP_BUCKET', 'backups')}/{PREFIX}{stamp}"
            )
        summary = {
            n: {k: v for k, v in f.items() if k != "tables"} for n, f in files.items()
        }
        record(started, "ok", True, location, size, summary, None)
        print(f"backup {stamp}: {size / 1e6:.1f} MB, restored and checked")
        return 0
    except Exception as exc:  # noqa: BLE001 - recorded, then the run fails
        detail = getattr(exc, "stderr", "") or ""
        message = f"{type(exc).__name__}: {exc} {detail}".strip()[:1000]
        print(f"backup {stamp} FAILED: {message}", file=sys.stderr)
        try:
            record(started, "failed", False, location, size, {}, message)
        except Exception as again:  # noqa: BLE001 - the database itself may be the problem
            print(f"the failure could not be recorded: {again}", file=sys.stderr)
        return 1


def hours_since_last_ok() -> float | None:
    rows = psql(
        WAREHOUSE,
        "SELECT extract(epoch FROM now() - max(finished_at)) / 3600 FROM ops.backup_runs "
        "WHERE status = 'ok' AND verified",
    )
    value = rows[0][0] if rows and rows[0] else ""
    return float(value) if value else None


def due(now: dt.datetime, hour: int, since_last: float | None) -> bool:
    """A backup is due at BACKUP_HOUR when the last one is older than 20 hours, and at once
    when it is older than 26 hours (a night missed: the machine was off or restarting)."""
    if since_last is None:
        return True
    return since_last > 26 or (now.hour == hour and since_last > 20)


def loop() -> None:
    """Checks every 5 minutes whether a backup is due (BACKUP_HOUR, UTC); BACKUP_HOUR=off
    (development copy): never. Observed: sleeping until the next 02:30 in one go missed two
    nights when the server restarted at the wrong moment; a missed night is now caught up as
    soon as the server is back."""
    setting = os.environ.get("BACKUP_HOUR", "2")
    if setting == "off":
        print("nightly backups are off in this environment", flush=True)
        while True:
            time.sleep(86400)
    hour = int(setting)
    print(
        f"backups every day at {hour:02d}:30 UTC, missed nights caught up", flush=True
    )
    while True:
        try:
            if due(dt.datetime.now(dt.UTC), hour, hours_since_last_ok()):
                run()
        except Exception as exc:  # noqa: BLE001 - the database may be restarting: next check
            print(
                f"backup check failed, retried in 5 minutes: {exc}",
                file=sys.stderr,
                flush=True,
            )
        time.sleep(300)


def pack() -> int:
    """The latest copy as a tar on stdout: `make backup-pull` keeps it off the machine."""
    s3, bucket = targets()[0]
    latest = stamps(s3, bucket)[-1]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        listed = s3.list_objects_v2(Bucket=bucket, Prefix=f"{PREFIX}{latest}/")
        for obj in listed.get("Contents", []):
            data = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
            info = tarfile.TarInfo(f"{latest}/{obj['Key'].rsplit('/', 1)[1]}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    sys.stdout.buffer.write(buffer.getvalue())
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "loop":
        loop()
    sys.exit({"run": run, "pack": pack}[command]())
