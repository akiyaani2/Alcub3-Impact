"""Evidence trail: one row per figure, each carrying where it came from.

A trail is a flat list of rows. Every row states a value and its unit, the source URL(s)
and HTTP status(es) it was read from, when it was retrieved, how old the newest
underlying record was at that moment, and whether BasinKit abstained (and why). A brief
or a web page may only print a figure that exists as a row, and links to it by ``row_id``.

The JSON Schema in ``data/evidence-trail.schema.json`` is generated from the models in
this file (``python -m waterwatch.evidence schema``). ``validate_trail`` applies the
schema plus the rules a schema cannot express (unique ids, abstention consistency,
record-age arithmetic, no credentials in URLs).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SCHEMA_ID = "basinkit.evidence-trail"
SCHEMA_VERSION = "0.1"
SCHEMA_PATH = Path(__file__).resolve().parent / "data" / "evidence-trail.schema.json"

EvidenceTag = Literal["Reproduced", "Bounded", "Prototype", "Unavailable"]
RowKind = Literal["source", "figure", "component", "composite", "measurement"]
Scalar = int | float | str | bool | None

# Query-parameter names that would mean a credential leaked into a recorded URL.
SECRET_PARAM_HINTS = ("key", "token", "secret", "password", "passwd", "signature", "auth")
RECORD_AGE_TOLERANCE_DAYS = 1.0


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Place(_Strict):
    place_id: str = Field(min_length=1)
    name: str
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    county_fips: str | None = Field(default=None, pattern=r"^\d{5}$")
    county_name: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class EvidenceRow(_Strict):
    row_id: str = Field(min_length=1, description="Unique within the trail; briefs link to it.")
    place_id: str
    kind: RowKind
    figure: str = Field(min_length=1, description="Machine name of what is stated.")
    label: str | None = Field(default=None, description="Human-readable category, if any.")
    value: Scalar | list[Any] = Field(description="The figure. Null when abstained.")
    unit: str | None = None
    source_id: str | None = Field(default=None, description="Connector or catalogue name.")
    source_urls: list[str] = Field(default_factory=list)
    http_statuses: list[int] = Field(default_factory=list)
    retrieved_at: str = Field(description="UTC timestamp of the read (ISO 8601).")
    observed_at: str | None = Field(
        default=None, description="Newest record the source exposed (ISO date or timestamp)."
    )
    record_age_days: float | None = Field(
        default=None, ge=0, description="retrieved_at minus observed_at, in days."
    )
    abstained: bool
    abstain_reason: str | None = None
    derived_from: list[str] = Field(
        default_factory=list, description="row_ids this row was computed from."
    )
    spatial_basis: str | None = Field(
        default=None, description="What area the figure describes (county, radius, window)."
    )
    evidence_tag: EvidenceTag
    extra: dict[str, Any] = Field(default_factory=dict)


class EvidenceTrail(_Strict):
    schema_id: Literal["basinkit.evidence-trail"] = Field(alias="schema")
    schema_version: Literal["0.1"]
    generated_at: str
    generator: dict[str, Any]
    places: list[Place]
    rows: list[EvidenceRow]
    extra: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def json_schema() -> dict:
    schema = EvidenceTrail.model_json_schema(by_alias=True)
    schema["$id"] = f"{SCHEMA_ID}/{SCHEMA_VERSION}"
    schema["title"] = "BasinKit evidence trail"
    return schema


def _parse_time(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _url_problems(url: str) -> list[str]:
    parts = urlsplit(url)
    problems = []
    if parts.scheme != "https" or not parts.netloc:
        problems.append(f"not an https URL: {url[:80]}")
    if parts.username or parts.password:
        problems.append(f"credentials in URL: {parts.hostname}")
    for name, _ in parse_qsl(parts.query, keep_blank_values=True):
        if any(hint in name.lower() for hint in SECRET_PARAM_HINTS):
            problems.append(f"credential-like query parameter '{name}' in URL for {parts.hostname}")
    return problems


def validate_trail(document: dict) -> list[str]:
    """Return every problem found; an empty list means the trail is valid."""
    try:
        trail = EvidenceTrail.model_validate(document)
    except ValidationError as exc:
        return [f"schema: {'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]

    problems: list[str] = []
    if _parse_time(trail.generated_at) is None:
        problems.append("generated_at is not an ISO 8601 timestamp")
    place_ids = [p.place_id for p in trail.places]
    if len(set(place_ids)) != len(place_ids):
        problems.append("duplicate place_id")
    row_ids = [r.row_id for r in trail.rows]
    seen = set()
    for row_id in row_ids:
        if row_id in seen:
            problems.append(f"duplicate row_id {row_id}")
        seen.add(row_id)

    for row in trail.rows:
        where = f"row {row.row_id}"
        if row.place_id not in place_ids:
            problems.append(f"{where}: unknown place_id {row.place_id}")
        if row.abstained:
            if row.value is not None:
                problems.append(f"{where}: abstained rows must not carry a value")
            if not (row.abstain_reason and row.abstain_reason.strip()):
                problems.append(f"{where}: abstained without a reason")
        else:
            if row.value is None:
                problems.append(f"{where}: no value and not abstained")
            if row.abstain_reason:
                problems.append(f"{where}: abstain_reason on a row that did not abstain")
            if not row.source_urls and not row.derived_from:
                problems.append(f"{where}: a stated value needs a source URL or derived_from")
            if row.source_urls and not row.http_statuses:
                problems.append(f"{where}: source URLs without any HTTP status")
        for ref in row.derived_from:
            if ref not in seen:
                problems.append(f"{where}: derived_from unknown row {ref}")
        for url in row.source_urls:
            problems.extend(f"{where}: {p}" for p in _url_problems(url))
        for status in row.http_statuses:
            if not 100 <= status <= 599:
                problems.append(f"{where}: impossible HTTP status {status}")
        retrieved = _parse_time(row.retrieved_at)
        if retrieved is None:
            problems.append(f"{where}: retrieved_at is not an ISO 8601 timestamp")
        if row.observed_at is not None:
            observed = _parse_time(row.observed_at)
            if observed is None:
                problems.append(f"{where}: observed_at is not an ISO date or timestamp")
            elif retrieved is not None and row.record_age_days is not None:
                actual = (retrieved - observed).total_seconds() / 86400
                if abs(actual - row.record_age_days) > RECORD_AGE_TOLERANCE_DAYS:
                    problems.append(
                        f"{where}: record_age_days {row.record_age_days} does not match "
                        f"retrieved_at - observed_at ({actual:.2f})"
                    )
        elif row.record_age_days is not None:
            problems.append(f"{where}: record_age_days without observed_at")
    return problems


# ------------------------------------------------------------------ audit conversion

# Which connector each "observed" figure of the live audit was read from, its unit, and
# the area it describes.
_COUNTY = "county containing the point"
_OBSERVED = {
    "county": ("census_county_lookup", "county FIPS", _COUNTY),
    "monitoring_stations": ("usgs_wqp_stations", "stations", "within the search radius of the point"),
    "systems_checked": (
        "epa_echo_violations",
        "active community water systems",
        "systems serving the county containing the point, not one utility",
    ),
    "systems_with_current_violation": (
        "epa_echo_violations",
        "active community water systems",
        "systems serving the county containing the point, not one utility",
    ),
    "results_screened": (
        "usgs_wqp_results",
        "sample result rows",
        "ambient-water samples within the search radius of the point, not tap water",
    ),
    "results_exceeding_screening_threshold": (
        "usgs_wqp_results",
        "sample result rows",
        "ambient-water samples within the search radius of the point, not tap water",
    ),
    "pfas_risk": (
        "usgs_wqp_results",
        None,
        "ambient-water samples within the search radius of the point, not tap water",
    ),
    "drought_map_date": ("usdm_drought", None, _COUNTY),
    "drought_area_percent": ("usdm_drought", "percent of county area at this level or worse", _COUNTY),
    "nearby_gauges": ("noaa_nwps_gauges", "gauges", "within 50 miles of the point"),
    "gauges_polled": ("noaa_nwps_gauge_status", "gauges", "nearest gauges within 50 miles of the point"),
    "gauges_readable": ("noaa_nwps_gauge_status", "gauges", "nearest gauges within 50 miles of the point"),
    "gauge_failures": ("noaa_nwps_gauge_status", "gauges", "nearest gauges within 50 miles of the point"),
}
_COMPONENT_SOURCES = {
    "quality": ("epa_echo_violations", "usgs_wqp_results"),
    "drought": ("census_county_lookup", "usdm_drought"),
    "flood": ("noaa_nwps_gauges", "noaa_nwps_gauge_status"),
}
_COMPONENT_UNITS = {
    "quality": "0-100, higher is better (unvalidated formula)",
    "drought": "US Drought Monitor level 0-5, higher is worse",
    "flood": "0-100, higher is worse",
    "composite": "0-100 (unvalidated composite; not shown in briefs)",
}
_SOURCE_FIELDS = (
    "component", "feeds_score", "requests", "transport_errors", "latency_s", "bytes",
    "outcome", "details",
)


def audit_to_trail(audit: dict, *, source_document: str | None = None) -> dict:
    """Convert a ``live_connector_audit`` report into an evidence trail, losing nothing.

    ``trail_to_audit`` rebuilds the original report exactly; a test holds that true for
    the recorded 2026-12-03 audit.
    """
    places, rows = [], []
    for result in audit["results"]:
        pid = result["id"]
        retrieved = result["started_at"]
        county = result["observed"].get("county") or {}
        places.append(
            {
                "place_id": pid,
                "name": result["name"],
                "lat": result["lat"],
                "lon": result["lon"],
                "county_fips": county.get("fips"),
                "county_name": county.get("name"),
                "extra": {
                    "started_at": retrieved,
                    "elapsed_s": result["elapsed_s"],
                    "invariant_violations": result["invariant_violations"],
                },
            }
        )
        request_log: dict[str, list[dict]] = {}
        for seq, request in enumerate(result["requests"]):
            entry = {k: v for k, v in request.items() if k != "source"}
            entry["seq"] = seq
            request_log.setdefault(request["source"], []).append(entry)

        by_source = {}
        for name, src in result["sources"].items():
            read = src["outcome"] == "read"
            row = {
                "row_id": f"{pid}/source/{name}",
                "place_id": pid,
                "kind": "source",
                "figure": "parsed_records",
                "label": None,
                "value": src["parsed_records"] if read else None,
                "unit": "records",
                "source_id": name,
                "source_urls": [r["url"] for r in request_log.get(name, [])],
                "http_statuses": list(src["http_statuses"]),
                "retrieved_at": retrieved,
                "observed_at": src["newest_observation"],
                "record_age_days": src["staleness_days"],
                "abstained": not read,
                "abstain_reason": src["reason"] if not read else None,
                "derived_from": [],
                "spatial_basis": None,
                "evidence_tag": "Bounded" if read else "Unavailable",
                "extra": {
                    **{k: src[k] for k in _SOURCE_FIELDS},
                    "reason": src["reason"],
                    "parsed_records": src["parsed_records"],
                    "request_log": request_log.get(name, []),
                },
            }
            by_source[name] = row
            rows.append(row)

        for key, value in result["observed"].items():
            source, unit, basis = _OBSERVED[key]
            src_row = by_source[source]
            url_row = src_row
            derived = [src_row["row_id"]]
            if not src_row["source_urls"] and source == "noaa_nwps_gauge_status":
                # No per-gauge request was made: the count came from the gauge list itself.
                url_row = by_source["noaa_nwps_gauges"]
                derived.append(url_row["row_id"])
            items: list[tuple[str, Any, str | None, dict]]
            if key == "county":
                items = [(key, value["fips"], value["name"], {"county": value})] if value else [
                    (key, None, None, {"county": value})
                ]
            elif key == "drought_area_percent" and isinstance(value, dict):
                items = [(f"{key}.{level}", pct, level, {}) for level, pct in value.items()]
            else:
                items = [(key, value, None, {})]
            for figure, val, label, extra in items:
                missing = val is None
                rows.append(
                    {
                        "row_id": f"{pid}/figure/{figure}",
                        "place_id": pid,
                        "kind": "figure",
                        "figure": figure,
                        "label": label,
                        "value": val,
                        "unit": unit,
                        "source_id": source,
                        "source_urls": list(url_row["source_urls"]),
                        "http_statuses": list(url_row["http_statuses"]),
                        "retrieved_at": retrieved,
                        "observed_at": src_row["observed_at"],
                        "record_age_days": src_row["record_age_days"],
                        "abstained": missing,
                        "abstain_reason": (
                            src_row["abstain_reason"] or f"{source} did not report this figure"
                        )
                        if missing
                        else None,
                        "derived_from": derived,
                        "spatial_basis": basis,
                        "evidence_tag": "Unavailable" if missing else "Bounded",
                        "extra": extra,
                    }
                )

        for name, comp in result["components"].items():
            scored = comp["outcome"] == "scored"
            if name == "composite":
                derived = [f"{pid}/component/{c}" for c in _COMPONENT_SOURCES]
            else:
                derived = [by_source[s]["row_id"] for s in _COMPONENT_SOURCES[name]]
            rows.append(
                {
                    "row_id": f"{pid}/component/{name}",
                    "place_id": pid,
                    "kind": "composite" if name == "composite" else "component",
                    "figure": f"{name}_score_input",
                    "label": comp["label"] if scored else None,
                    "value": comp["score_input"] if scored else None,
                    "unit": _COMPONENT_UNITS[name],
                    "source_id": None,
                    "source_urls": [],
                    "http_statuses": [],
                    "retrieved_at": retrieved,
                    "observed_at": None,
                    "record_age_days": None,
                    "abstained": not scored,
                    "abstain_reason": ("; ".join(comp["reasons"]) or "abstained") if not scored else None,
                    "derived_from": derived,
                    "spatial_basis": None,
                    "evidence_tag": (
                        "Unavailable"
                        if not scored
                        else "Prototype"
                        if name in ("quality", "composite")
                        else "Bounded"
                    ),
                    "extra": {"component": comp},
                }
            )

    return {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "generated_at": audit["generated_at"],
        "generator": {
            "tool": "waterwatch.evidence.audit_to_trail",
            "source_document": source_document,
            "source_kind": "live_connector_audit",
        },
        "places": places,
        "rows": rows,
        "extra": {"audit": {k: v for k, v in audit.items() if k != "results"}},
    }


def trail_to_audit(trail: dict) -> dict:
    """Rebuild the ``live_connector_audit`` report a trail was converted from."""
    rows_by_place: dict[str, list[dict]] = {}
    for row in trail["rows"]:
        rows_by_place.setdefault(row["place_id"], []).append(row)
    results = []
    for place in trail["places"]:
        pid = place["place_id"]
        sources, observed, components, requests = {}, {}, {}, []
        for row in rows_by_place.get(pid, []):
            extra = row["extra"]
            if row["kind"] == "source":
                name = row["source_id"]
                sources[name] = {
                    "source": name,
                    "component": extra["component"],
                    "feeds_score": extra["feeds_score"],
                    "requests": extra["requests"],
                    "http_statuses": row["http_statuses"],
                    "transport_errors": extra["transport_errors"],
                    "latency_s": extra["latency_s"],
                    "bytes": extra["bytes"],
                    "outcome": extra["outcome"],
                    "reason": extra["reason"],
                    "parsed_records": extra["parsed_records"],
                    "newest_observation": row["observed_at"],
                    "staleness_days": row["record_age_days"],
                    "details": extra["details"],
                }
                for entry in extra["request_log"]:
                    requests.append((entry["seq"], name, entry))
            elif row["kind"] == "figure":
                figure = row["figure"]
                if figure == "county":
                    observed["county"] = extra["county"]
                elif figure.startswith("drought_area_percent."):
                    observed.setdefault("drought_area_percent", {})[row["label"]] = row["value"]
                else:
                    observed[figure] = row["value"]
            else:
                components[row["figure"].removesuffix("_score_input")] = extra["component"]
        ordered = []
        for _, name, entry in sorted(requests, key=lambda item: item[0]):
            ordered.append(
                {
                    "client": entry["client"],
                    "source": name,
                    **{k: v for k, v in entry.items() if k not in ("client", "seq")},
                }
            )
        results.append(
            {
                "id": pid,
                "name": place["name"],
                "lat": place["lat"],
                "lon": place["lon"],
                "started_at": place["extra"]["started_at"],
                "elapsed_s": place["extra"]["elapsed_s"],
                "components": components,
                "sources": sources,
                "observed": observed,
                "requests": ordered,
                "invariant_violations": place["extra"]["invariant_violations"],
            }
        )
    return {**trail["extra"]["audit"], "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BasinKit evidence trail tools")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("schema", help="print the JSON Schema")
    validate = sub.add_parser("validate", help="validate a trail file")
    validate.add_argument("path", type=Path)
    convert = sub.add_parser("convert-audit", help="convert a live connector audit to a trail")
    convert.add_argument("audit", type=Path)
    convert.add_argument("output", type=Path)
    args = parser.parse_args(argv)

    if args.command == "schema":
        print(json.dumps(json_schema(), indent=2))
        return 0
    if args.command == "validate":
        problems = validate_trail(json.loads(args.path.read_text()))
        for problem in problems:
            print(problem)
        print(f"{args.path}: {'INVALID' if problems else 'valid'} ({len(problems)} problems)")
        return 1 if problems else 0
    audit = json.loads(args.audit.read_text())
    trail = audit_to_trail(audit, source_document=args.audit.name)
    problems = validate_trail(trail)
    if problems or trail_to_audit(trail) != audit:
        for problem in problems:
            print(problem)
        print("conversion refused: trail invalid or not lossless")
        return 1
    args.output.write_text(json.dumps(trail, indent=2) + "\n")
    print(f"{args.output}: {len(trail['rows'])} rows, {len(trail['places'])} places, lossless")
    return 0


if __name__ == "__main__":
    sys.exit(main())
