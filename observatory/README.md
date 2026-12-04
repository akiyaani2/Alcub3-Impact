# Impact Observatory

## What is real and what is a stand-in

- **Real:** `python -m waterwatch.s2_extent` reads real Sentinel-2 L2A pixels (bands B03 and
  B08) from public cloud-optimised files, with no login, and writes a water mask area for
  Lake Mead on two pinned dates (`observatory/results/lake-mead-s2-water-extent.json`).
  The area is a pixel count under a stated rule. It is not validated against a reference.
- **Stand-in:** the four-step "Public Pipeline" below (`scripts/*.py`) still runs on
  synthetic bands (`generate_mock_bands`, seeded random numbers) when `--mock` is used.
  Its outputs are a demonstration of the plumbing, not measurements of any place.

```bash
pip install -e "waterwatch[satellite]"
python -m waterwatch.s2_extent --config observatory/regions/lake-mead-s2.json \
    --out /tmp/s2 --check observatory/results/lake-mead-s2-water-extent.json
```

Impact Observatory is the Labs-facing proof surface inside ALCUB3 Impact.

This folder contains reproducible satellite and geospatial workflows for public demos, early monitoring, and inspectable water-intelligence experiments.

## Public Pipeline

The current public pipeline is intentionally simple:

1. search for available scenes
2. create a local imagery manifest
3. compute NDWI
4. detect water coverage and change

## Reproducible Demo

Use the mock path for a deterministic end-to-end run without external credentials:

```bash
python observatory/scripts/process_region.py --region lake-mead --start 2025-01 --end 2026-04
python observatory/scripts/download_imagery.py --results observatory/outputs/lake-mead-search-results.json --mock
python observatory/scripts/compute_ndwi.py --input observatory/data/lake-mead/imagery-manifest.json
python observatory/scripts/detect_water.py --input observatory/outputs/lake-mead/ndwi-manifest.json
```

## What This Is Not Yet

- not a production orchestration system
- not a full Earth observation platform
- not authenticated Copernicus downloading at scale

It is a credible public Labs surface that can be inspected, reproduced, and extended.
