#!/usr/bin/env bash
# Reproduce every number in RESULTS-2026-12-03.md from a clean clone.
#
#   ./reproduce.sh          offline: tests, evidence-trail checks, brief rebuilt and compared
#   ./reproduce.sh --live   also re-reads the public Sentinel-2 files and the place-name
#                           services (network; no login, no keys) and compares with the record
#
# Uses a virtual environment inside the repo (.venv, git-ignored). Nothing is installed
# globally. PYTHON selects the interpreter (default python3.12; 3.10+ is required).
set -euo pipefail
cd "$(dirname "$0")"
PYTHON="${PYTHON:-python3.12}"
LIVE="${1:-}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

step() { printf '\n== %s\n' "$1"; }

step "environment"
[ -d .venv ] || "$PYTHON" -m venv .venv
PY=.venv/bin/python
$PY -m pip install -q --disable-pip-version-check -c requirements-lock.txt -e "waterwatch[dev]" numpy scipy
$PY --version

step "A. tests (fail-closed connectors, scoring, evidence, places, extent maths, brief)"
$PY -m pytest -q waterwatch/tests

step "B. evidence trail: schema file current, 3 December audit converts without loss"
$PY -m waterwatch.evidence schema | cmp - waterwatch/waterwatch/data/evidence-trail.schema.json
$PY -m waterwatch.evidence convert-audit \
    waterwatch/benchmarks/live-connector-audit-2026-12-03.json "$TMP/audit.evidence.json"
cmp "$TMP/audit.evidence.json" waterwatch/benchmarks/live-connector-audit-2026-12-03.evidence.json
$PY -m waterwatch.evidence validate waterwatch/benchmarks/live-connector-audit-2026-12-03.evidence.json

step "F. brief rebuilt from the recorded inputs and compared byte for byte"
$PY -m waterwatch.brief --audit briefs/clark-county-nv/pulse-audit.json \
    --extent observatory/results/lake-mead-s2-water-extent.json \
    --places waterwatch/benchmarks/place-resolution-2026-12-03.json \
    --out "$TMP/brief"
for f in brief.md brief.html evidence.json basin-brief.json; do
    cmp "$TMP/brief/$f" "briefs/clark-county-nv/$f"
done
echo "brief.md, brief.html, evidence.json, basin-brief.json: identical to the committed files"
$PY -m waterwatch.evidence validate briefs/clark-county-nv/evidence.json

step "G. website demo data: valid trail, under 200 KB"
$PY -m waterwatch.evidence validate briefs/clark-county-nv/basin-brief.json
size=$(wc -c < briefs/clark-county-nv/basin-brief.json)
echo "basin-brief.json: $size bytes"
[ "$size" -lt 200000 ]

if [ "$LIVE" = "--live" ]; then
    step "C. LIVE: Sentinel-2 water extent re-read from the public files and compared"
    $PY -m pip install -q --disable-pip-version-check -c requirements-lock.txt rasterio
    $PY -m waterwatch.s2_extent --config observatory/regions/lake-mead-s2.json \
        --out "$TMP/s2" --check observatory/results/lake-mead-s2-water-extent.json

    step "D. LIVE: tricky place names re-resolved and compared"
    $PY waterwatch/benchmarks/record_place_resolution.py --output "$TMP/places.json" > "$TMP/places.txt"
    cat "$TMP/places.txt"
    $PY - "$TMP/places.json" waterwatch/benchmarks/place-resolution-2026-12-03.json <<'PYEOF'
import json, sys
def key(path):
    return [
        (r["query"], r["status"], r["kind"], r["reason"], [c["fips"] for c in r["counties"]])
        for r in json.load(open(path))["results"]
    ]
same = key(sys.argv[1]) == key(sys.argv[2])
print("place resolution matches the record" if same else "PLACE RESOLUTION DIFFERS from the record")
sys.exit(0 if same else 1)
PYEOF
else
    printf '\n(C and D live checks skipped; run ./reproduce.sh --live to re-read the public sources)\n'
fi

printf '\nALL CHECKS PASSED%s\n' "${LIVE:+ (including live re-reads)}"
