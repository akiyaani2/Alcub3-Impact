# Benchmarks

This directory holds the public benchmark pack for BasinKit.

The goal is not to pretend the toolkit has a perfect scientific benchmark suite today. The goal is to make validation more concrete, reproducible, and inspectable.

## What Lives Here

- canonical reference-location reports
- benchmark notes and rationale
- generated outputs when you choose to run them locally

## Current Pack

- `reference-locations-2026-04-09.md`

This report defines a starter set of real-world locations that stress different parts of the stack:

- urban water stress
- municipal utility context
- public water-trust context
- infrastructure reliability
- dense-city baseline
- reservoir and surface-water decline

## Live Connector Audit

- `live_connector_audit.py`
- `live-connector-audit-2026-12-03.json` and `.md` (first run)

The connector audit calls the live federal services once per location and records, per
source, HTTP status, latency, bytes, parsed-record count, the newest observation the
payload exposes and its age, and whether each Water Pulse component was scored or
abstained. It is one run from one machine: evidence of what was read at that moment, not
an availability measurement and not a validation of the scores.

Reading the 2026-12-03 run: five of its ten locations (Phoenix, Tucson, Flint, Lake Mead,
New York) had been queried during development in the 35 minutes before it, and the Water
Quality Portal answers through a cache (it sends an `X-Cache` header). Latencies for
those locations may therefore be warm-cache figures: the Phoenix result query took 8.6 s
in a trial three minutes earlier and 0.25 s in the recorded run.

## How To Run

From `waterwatch/`:

```bash
basinkit locations --json
basinkit benchmark --json
basinkit benchmark --limit 3 --output benchmarks/latest-reference-results.json
python benchmarks/live_connector_audit.py
```

## Ground Rules

- benchmark outputs should distinguish measured vs modeled signals
- generated results should be timestamped if committed later
- benchmark packs should prefer public, well-understood locations over cherry-picked marketing demos
