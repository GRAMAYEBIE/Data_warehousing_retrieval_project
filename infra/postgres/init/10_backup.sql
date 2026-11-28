-- Backups (infra/backup, Compose service `backup`): what cannot be rebuilt is copied every
-- night, then restored into a scratch database to prove the copy works.
--   backed up: warehouse schemas ops and ml (run history, quality signals, dbt results, AI
--   audit log, forecasts and their checks) and the airflow_meta, superset_meta and
--   mlflow_meta databases (DAG history, dashboards and users, experiments);
--   rebuilt instead: bronze, silver, gold and analytics, from the raw files through the
--   monthly pipeline (their checksums are in ops.ingestion_manifest).
-- Idempotent: runs on the first start of a new volume and can be applied by hand.
\getenv backup_pw BACKUP_PASSWORD
\getenv warehouse_db POSTGRES_DB

-- backup reads everything (a backup must), may create its scratch database, and records its
-- runs; it cannot write any business table.
SELECT format('CREATE ROLE backup LOGIN CREATEDB PASSWORD %L', :'backup_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'backup') \gexec
ALTER ROLE backup PASSWORD :'backup_pw';
GRANT pg_read_all_data TO backup;
GRANT CONNECT ON DATABASE :"warehouse_db" TO backup;
SELECT format('GRANT CONNECT ON DATABASE %I TO backup', datname)
FROM pg_database WHERE datname IN ('airflow_meta', 'superset_meta', 'mlflow_meta') \gexec

CREATE TABLE IF NOT EXISTS ops.backup_runs (
    run_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at   timestamptz NOT NULL,
    finished_at  timestamptz NOT NULL DEFAULT now(),
    status       text NOT NULL CHECK (status IN ('ok', 'failed')),
    verified     boolean NOT NULL DEFAULT false,   -- restored into the scratch database
    location     text,                             -- s3://bucket/prefix of the copy
    size_bytes   bigint,
    files        jsonb,                            -- per dump: bytes, sha256, tables
    error        text
);
COMMENT ON TABLE ops.backup_runs IS
    'One row per nightly backup: what was copied, where, and whether its restore was checked.';
GRANT USAGE ON SCHEMA ops TO backup;
GRANT INSERT ON ops.backup_runs TO backup;
GRANT SELECT ON ops.backup_runs TO metrics_reader;
