# Burst test: Kafka between a spike and PostgreSQL

Run 2026-11-28 12:08 UTC on the lab machine: 1,500,000 trips of 2026-07 sent as fast as possible (`--speed 0`) while the consumer kept running (`services/stream/burst_test.py`, samples every 2 s; raw series in `burst_test.csv`).

| Measure | Value |
|---|---|
| Highest arrival rate in Kafka | 115,441 trips/s |
| Highest write rate in PostgreSQL | 57,811 rows/s |
| Highest lag (held by Kafka) | 745,000 trips |
| Lag back to zero after | 54 s |
| Rows inserted | 1,454,985 |

| Seconds | Arrived | Written and confirmed | Lag |
|---|---|---|---|
| 1.2 | 0 | 0 | 0 |
| 4.5 | 0 | 0 | 0 |
| 7.7 | 0 | 0 | 0 |
| 10.9 | 0 | 0 | 0 |
| 14.2 | 0 | 0 | 0 |
| 17.3 | 0 | 0 | 0 |
| 20.6 | 0 | 0 | 0 |
| 23.8 | 0 | 0 | 0 |
| 27.5 | 109,695 | 30,000 | 79,695 |
| 30.9 | 479,046 | 205,000 | 274,046 |
| 34.2 | 860,000 | 400,000 | 460,000 |
| 37.7 | 1,260,000 | 590,000 | 670,000 |
| 41.4 | 1,500,000 | 755,000 | 745,000 |
| 44.7 | 1,500,000 | 945,000 | 555,000 |
| 47.9 | 1,500,000 | 1,135,000 | 365,000 |
| 51.3 | 1,500,000 | 1,325,000 | 175,000 |
| 54.5 | 1,500,000 | 1,500,000 | 0 |
