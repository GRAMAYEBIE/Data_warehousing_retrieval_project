"""Burst test: does Kafka protect PostgreSQL from a spike of trips?

Run on the server, from the project folder (standard library only):
    python3 services/stream/burst_test.py --month 2026-09 --trips 400000

The producer sends `--trips` trips as fast as it can (--speed 0) while the consumer keeps
running. Every few seconds the test reads, without touching the pipeline:
  - produced: the end offset of the topic (what arrived in Kafka);
  - consumed: the offset committed by the consumer group (what was written and confirmed);
  - lag: produced - consumed (what Kafka is holding for the database);
  - inserted: rows inserted into stream.yellow_trips (PostgreSQL's statistics).
Expected: the producer's rate far above the database's, the lag absorbing the difference,
the insert rate steady (batches of 5,000 in one transaction), the lag back to zero after.
Writes docs/evidence/stream/burst_test.md and .csv.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import subprocess
import time
from pathlib import Path

COMPOSE = ["docker", "compose", "--profile", "core", "--profile", "stream"]
TOPIC, GROUP = "trips.yellow.raw", "stream-to-postgres"
INSERTED_SQL = (
    "SELECT n_tup_ins FROM pg_stat_user_tables "
    "WHERE schemaname = 'stream' AND relname = 'yellow_trips'"
)


def sh(cmd: list[str]) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def offsets() -> tuple[int, int]:
    """(end offset of the topic, offset committed by the consumer group), all partitions."""
    out = sh([*COMPOSE, "exec", "-T", "kafka", "/opt/kafka/bin/kafka-consumer-groups.sh",
              "--bootstrap-server", "localhost:9092", "--describe", "--group", GROUP])  # fmt: skip
    end = committed = 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1] == TOPIC and parts[3].isdigit():
            committed += int(parts[3])
            end += int(parts[4])
    return end, committed


def inserted() -> int:
    out = sh([*COMPOSE, "exec", "-T", "postgres", "sh", "-c",
              f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "{INSERTED_SQL}"'])  # fmt: skip
    return int(out.strip() or 0)


def sample(t0: float) -> dict:
    end, committed = offsets()
    return {"seconds": round(time.monotonic() - t0, 1), "produced": end,
            "consumed": committed, "lag": end - committed, "inserted": inserted()}  # fmt: skip


def rate(rows: list[dict], key: str) -> float:
    """Highest rate of `key` between two samples, per second."""
    pairs = zip(rows, rows[1:], strict=False)
    return max(((b[key] - a[key]) / max(b["seconds"] - a["seconds"], 0.1) for a, b in pairs),
               default=0.0)  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-09")
    parser.add_argument("--trips", type=int, default=400_000)
    parser.add_argument("--every", type=float, default=2.0, help="seconds between samples")
    parser.add_argument("--out", default="docs/evidence/stream")
    args = parser.parse_args()

    t0 = time.monotonic()
    rows = [sample(t0)]
    while rows[0]["produced"] == 0:  # the group tool can answer empty (rebalancing): again
        time.sleep(1)
        rows = [sample(t0)]
    producer = subprocess.Popen(
        [*COMPOSE, "run", "--rm", "--no-deps", "-T", "stream-producer", "produce",
         "--month", args.month, "--speed", "0", "--limit", str(args.trips)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    started = dt.datetime.now(dt.UTC)
    while True:
        time.sleep(args.every)
        current = sample(t0)
        if current["produced"] == 0:  # an empty answer of the group tool: not a sample
            continue
        rows.append(current)
        print(rows[-1], flush=True)
        done = producer.poll() is not None
        if done and rows[-1]["lag"] == 0 and rows[-1]["produced"] > rows[0]["produced"]:
            break
        if time.monotonic() - t0 > 3600:
            print("stopped after one hour")
            break
    base = dict(rows[0])  # a copy: rows[0] itself is made relative below
    for r in rows:  # relative to the start of the test
        for k in ("produced", "consumed", "inserted"):
            r[k] -= base[k]

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "burst_test.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    peak_lag = max(r["lag"] for r in rows)
    drained = rows[-1]["seconds"]
    lines = [
        "# Burst test: Kafka between a spike and PostgreSQL",
        "",
        f"Run {started:%Y-%m-%d %H:%M} UTC on the lab machine: {args.trips:,} trips of "
        f"{args.month} sent as fast as possible (`--speed 0`) while the consumer kept running "
        "(`services/stream/burst_test.py`, samples every "
        f"{args.every:g} s; raw series in `burst_test.csv`).",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Highest arrival rate in Kafka | {rate(rows, 'produced'):,.0f} trips/s |",
        f"| Highest write rate in PostgreSQL | {rate(rows, 'inserted'):,.0f} rows/s |",
        f"| Highest lag (held by Kafka) | {peak_lag:,} trips |",
        f"| Lag back to zero after | {drained:,.0f} s |",
        f"| Rows inserted | {rows[-1]['inserted']:,} |",
        "",
        "| Seconds | Arrived | Written and confirmed | Lag |",
        "|---|---|---|---|",
        *[
            f"| {r['seconds']:g} | {r['produced']:,} | {r['consumed']:,} | {r['lag']:,} |"
            for r in rows
        ],  # fmt: skip
        "",
    ]
    (out / "burst_test.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
