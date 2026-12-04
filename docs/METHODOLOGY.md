# Methodology

This document is the public trust layer for ALCUB3 Impact.

It explains what the current public product surfaces are doing, what kind of evidence they rely on, and where the current limits are. It is intentionally simpler than an internal research brief and more precise than marketing copy.

## Evidence Tiers

Every public-facing claim should fit one of four categories.

### Measured

Direct observations from public sources such as:

- regulatory records
- gauges
- public station data
- official drought classifications

### Estimated

Defensible approximations where direct facility-level data is unavailable.

Examples:

- AI water footprint estimates
- reporting outputs built from modeled workload assumptions

### Modeled

Probabilistic inference built from validated signals and correlates.

Examples:

- PFAS risk indicators
- groundwater health inference
- infrastructure risk surfaces

### Roadmap

An intended capability that should not yet be treated as an operational claim.

## Current Public Methods

### Water Pulse v0.1

The current public Water Pulse score is a simplified composite intended to make first-use water visibility legible without overstating certainty.

Current public components:

- **Water quality**
  - primary evidence type: measured
  - current source family: EPA drinking-water and violation records
  - current implementation note: selected contaminants are screened against public EPA threshold references when units are compatible
- **Drought**
  - primary evidence type: measured
  - current source family: public drought classifications
- **Flood**
  - primary evidence type: measured
  - current source family: public flood / gauge state signals

This public score is a trust-building first release, not a final scientific standard.

#### Abstention (fail-closed) rule

A Water Pulse score is only issued when all three weighted components could be read.
If a federal source errors, times out, or answers with a payload BasinKit does not
recognise (for example an HTML maintenance page or a renamed JSON envelope), that
component is reported as `status: "unavailable"` with the reason, and the composite is
withheld: `overall_score` and `grade` are `null`, and `abstention.details` lists every
source that failed. No partial composite is computed from the surviving components.

Missing data is never scored as good conditions. Before this rule, an unreadable source
was indistinguishable from "no violations / no drought / no flooding", so a location
with every connector down received 85 / 100 / 100 on the three components and a
composite of 93 ("A").

Known remaining gap: a source that answers correctly but has no coverage for a
location (no monitoring stations, no gauges within range) is still scored as clear.
`monitoring_stations`, `nearby_gauges`, `gauges_polled` and `gauges_readable` expose
that coverage so a consumer can discount it.

#### Composite grade withheld (since 2026-12-03)

No overall score and no letter grade is published. In the first live audit of 10 places
(2026-12-03 UTC), 8 of 10 quality inputs sat at the formula's floor of 10: the formula
subtracts 10 per county water system in violation and 5 per sample row over a screening
threshold, and was written before real data was read. The weighted number therefore
mostly restated the drought level. `WaterScorer.compute` now returns
`status: "withheld"`, `overall_score: null`, no `grade` key, and a `findings` list with
what each component actually read (counts and categories with their spatial basis).
`WaterScorer.unvalidated_composite` keeps the arithmetic for research use only. The grade
returns when the formula has been validated against a reference chosen before scoring.

#### Evidence trail

Every figure BasinKit states is a row in an evidence trail: value, unit, source URL(s),
HTTP status(es), retrieved-at, newest-record date and age, and whether BasinKit abstained
and why. The schema is `waterwatch/waterwatch/data/evidence-trail.schema.json`
(generated from `waterwatch/evidence.py`); `python -m waterwatch.evidence validate FILE`
checks a trail, including rules a schema cannot express (abstained rows carry no value,
stated values carry a source, record age matches the dates, no credentials in URLs).

#### Place names

`waterwatch.places.resolve_place` resolves a name to a water body (USGS National
Hydrography Dataset), a county or a single populated place, or returns
`status: "unresolved"` with the reason. A reservoir that touches several counties
resolves to the water body with every county listed and no county chosen.

The current score payload and public methodology version should be treated consistently as **`v0.1`**.

## AI Water Footprint

The current footprint surface should be understood as an estimate, not a facility-specific measurement.

Working public model shape:

```text
water_liters = energy_per_query_kwh × workload_volume × water_usage_effectiveness
```

Important caveats:

- exact per-facility water usage is rarely public
- Scope 2 water can materially change total impact
- location and season matter
- raw liters alone are not sufficient for meaningful impact comparison

The long-term direction is stress-weighted impact, not just volume reporting.

## Adjusted Water Impact Direction

The core research direction is to move from raw water volume toward an adjusted impact model that reflects local stress.

That means:

- a liter in one basin should not be treated the same as a liter in another
- seasonal variation matters
- future climate stress should eventually matter

This work is research-backed, but the public product should only expose it as it becomes operationally defensible.

## Next Modeled Layers

The strongest next modeled surfaces are:

- **PFAS risk**
  - risk layer, not direct diagnosis
- **Groundwater health**
  - especially relevant where aquifers underpin drinking water
- **Infrastructure risk**
  - pipe age, violation history, nearby facilities, flood exposure
- **Portfolio / property risk**
  - institutional layer for property, infrastructure, and capital decisions

These should always be labeled as modeled unless backed by direct observation.

## Open Questions

The public methodology is still evolving. Important open questions include:

- how to communicate uncertainty without making the product unusable
- how to compare local scores across very different data densities
- how to version methodology changes clearly
- how to separate what is product-useful from what is still research-only

## Versioning Guidance

Methodology changes should be versioned when:

- score weights change
- source inputs change materially
- a component moves from estimated to measured
- a modeled layer becomes product-visible

Suggested public format:

- `v0.1` — initial public score
- `v0.2` — source expansion or logic revision
- `v1.0` — stable, defended public method

## Limitations

- Public water data often lags current conditions
- Coverage is uneven across regions
- Regulatory records do not equal full real-time water truth
- AI water accounting remains infrastructure-sensitive
- Modeled outputs can be useful without being diagnostic

## Canonical Deeper Work

This file is the public product-facing summary.

As the broader ALCUB3 research surface matures, canonical deeper methods, benchmark notes, and reports should live there. Impact should keep the approachable trust layer because product users need a readable explanation, not a paper archive.

For the public source map behind this repo, see [SOURCES.md](SOURCES.md).
