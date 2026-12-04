"""Live audit of BasinKit's federal connectors.

Runs ``WaterIntel.pulse`` once per location against the live services, with a recording
transport under each client, and writes what was measured:

* per source and location: HTTP statuses, latency, bytes, parsed-record count, the
  newest observation timestamp the payload exposes and its age in days;
* per component and location: whether it was scored or abstained, and why.

It measures one run from one machine. It says nothing about availability over time, and
nothing about whether a scored value is *right*, only whether it was computed from a
response that was actually read.

Usage (from the repository root, with BasinKit installed)::

    python waterwatch/benchmarks/live_connector_audit.py
    python waterwatch/benchmarks/live_connector_audit.py --timeout 30 --limit 3

Outputs ``live-connector-audit-<UTC date>.json`` and ``.md`` next to this file.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from waterwatch.benchmarks import load_reference_locations
from waterwatch.core import WaterIntel

# Added to the six reference locations so the run covers the Southeast coast, an
# estuary, the Gulf coast and an irrigated valley as well.
EXTRA_LOCATIONS = [
    {
        "id": "miami-fl",
        "name": "Miami, Florida",
        "lat": 25.7617,
        "lon": -80.1918,
        "expected_county_fips": "12086",
    },
    {
        "id": "chesapeake-bay-md",
        "name": "Chesapeake Bay (Annapolis), Maryland",
        "lat": 38.9784,
        "lon": -76.4922,
        "expected_county_fips": "24003",
    },
    {
        "id": "new-orleans-la",
        "name": "New Orleans, Louisiana",
        "lat": 29.9511,
        "lon": -90.0715,
        "expected_county_fips": "22071",
    },
    {
        "id": "fresno-ca",
        "name": "Fresno, California",
        "lat": 36.7378,
        "lon": -119.7871,
        "expected_county_fips": "06019",
    },
]

# source -> (component it feeds, whether the component's score depends on it)
SOURCES = {
    "census_county_lookup": ("quality, drought", True),
    "usgs_wqp_stations": ("quality", False),
    "usgs_wqp_results": ("quality", True),
    "epa_echo_violations": ("quality", True),
    "usdm_drought": ("drought", True),
    "noaa_nwps_gauges": ("flood", True),
    "noaa_nwps_gauge_status": ("flood", True),
}
# The sources each component is scored from, and the client that calls them.
COMPONENT_SOURCES = {
    "quality": ("quality", ("census_county_lookup", "epa_echo_violations", "usgs_wqp_results")),
    "drought": ("climate", ("census_county_lookup", "usdm_drought")),
    "flood": ("climate", ("noaa_nwps_gauges", "noaa_nwps_gauge_status")),
}
SCORE_KEYS = {"quality": "quality_score", "drought": "drought_score", "flood": "flood_score"}
LABEL_KEYS = {"quality": "quality_grade", "drought": "drought_level", "flood": "flood_status"}


def source_of(url: httpx.URL) -> str:
    host, path = url.host, url.path
    if host == "geocoding.geo.census.gov":
        return "census_county_lookup"
    if host == "www.waterqualitydata.us" and "/Station/" in path:
        return "usgs_wqp_stations"
    if host == "www.waterqualitydata.us" and "/Result/" in path:
        return "usgs_wqp_results"
    if host == "echodata.epa.gov":
        return "epa_echo_violations"
    if host == "usdmdataservices.unl.edu":
        return "usdm_drought"
    if host == "api.water.noaa.gov" and path.rstrip("/").endswith("/gauges"):
        return "noaa_nwps_gauges"
    if host == "api.water.noaa.gov":
        return "noaa_nwps_gauge_status"
    return f"unmapped:{host}"


class RecordingTransport(httpx.BaseTransport):
    """Passes requests to the real transport and logs status, latency and size."""

    def __init__(self, client_name: str, log: list[dict]) -> None:
        self._inner = httpx.HTTPTransport()
        self._client_name = client_name
        self._log = log

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        entry = {
            "client": self._client_name,
            "source": source_of(request.url),
            "url": str(request.url),
            "http_status": None,
            "latency_s": None,
            "bytes": None,
            "transport_error": None,
        }
        self._log.append(entry)
        started = time.perf_counter()
        try:
            response = self._inner.handle_request(request)
            body = response.read()  # latency includes the full body
        except Exception as exc:
            entry["latency_s"] = round(time.perf_counter() - started, 3)
            entry["transport_error"] = type(exc).__name__
            raise
        entry["latency_s"] = round(time.perf_counter() - started, 3)
        entry["http_status"] = response.status_code
        entry["bytes"] = len(body)
        return response

    def close(self) -> None:
        self._inner.close()


def _parse_observation(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def audit_location(location: dict, *, timeout: float) -> dict:
    log: list[dict] = []
    intel = WaterIntel(timeout=timeout)
    for name, client in (("quality", intel.quality), ("climate", intel.climate)):
        client._client.close()
        client._client = httpx.Client(timeout=timeout, transport=RecordingTransport(name, log))

    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    try:
        pulse = intel.pulse(lat=location["lat"], lon=location["lon"])
    finally:
        intel.close()
    elapsed = round(time.perf_counter() - started, 3)

    climate_errors: dict = {}
    climate_details: dict = {}
    for part in (pulse["drought"], pulse["flood"]):
        climate_errors.update(part.get("source_errors", {}))
        climate_details.update(part.get("source_details", {}))
    errors = {"quality": pulse["quality"].get("source_errors", {}), "climate": climate_errors}
    details = {"quality": pulse["quality"].get("source_details", {}), "climate": climate_details}

    def source_record(source: str, client: str | None) -> dict:
        calls = [
            e for e in log if e["source"] == source and (client is None or e["client"] == client)
        ]
        clients = [client] if client else ["quality", "climate"]
        reasons = sorted({errors[c][source] for c in clients if source in errors[c]})
        read = [details[c][source] for c in clients if source in details[c]]
        if reasons:
            outcome = "failed"
        elif read:
            outcome = "read"
        else:
            outcome = "not_called" if not calls else "no_result_recorded"
        newest = max((d.get("newest_observation") for d in read if d.get("newest_observation")),
                     default=None)
        observed = _parse_observation(newest)
        return {
            "source": source,
            "component": SOURCES[source][0],
            "feeds_score": SOURCES[source][1],
            "requests": len(calls),
            "http_statuses": [e["http_status"] for e in calls],
            "transport_errors": [e["transport_error"] for e in calls if e["transport_error"]],
            "latency_s": round(sum(e["latency_s"] or 0 for e in calls), 3),
            "bytes": sum(e["bytes"] or 0 for e in calls),
            "outcome": outcome,
            "reason": "; ".join(reasons) or None,
            "parsed_records": sum(d.get("records", 0) for d in read) if read else None,
            "newest_observation": newest,
            "staleness_days": (
                round((started_at - observed).total_seconds() / 86400, 2) if observed else None
            ),
            "details": read[0] if len(read) == 1 else (read or None),
        }

    sources = {name: source_record(name, None) for name in SOURCES}
    # The county lookup is called once by each client; a component only depends on its own call.
    per_client = {
        (client, source): source_record(source, client)
        for client, names in COMPONENT_SOURCES.values()
        for source in names
    }

    components = {}
    violations = []
    for name, (client, needed) in COMPONENT_SOURCES.items():
        payload = pulse[name]
        scored = payload.get("status") == "ok" and payload.get(SCORE_KEYS[name]) is not None
        components[name] = {
            "outcome": "scored" if scored else "abstained",
            "score_input": payload.get(SCORE_KEYS[name]),
            "label": payload.get(LABEL_KEYS[name]),
            "reasons": payload.get("unavailable_reasons", []),
        }
        if not scored:
            continue
        for source in needed:
            record = per_client[(client, source)]
            if record["outcome"] != "read" or 200 not in record["http_statuses"]:
                violations.append(
                    f"{location['id']}: {name} was scored but {source} was "
                    f"{record['outcome']} (HTTP {record['http_statuses']})"
                )
    score = pulse["score"]
    scored_overall = score.get("status") == "ok" and score.get("overall_score") is not None
    if scored_overall and any(c["outcome"] != "scored" for c in components.values()):
        violations.append(f"{location['id']}: composite scored with an abstaining component")
    components["composite"] = {
        "outcome": "scored" if scored_overall else "abstained",
        "score_input": score.get("overall_score"),
        "label": None,
        "reasons": (score.get("abstention") or {}).get("details")
        or [(score.get("composite_withheld") or {}).get("reason", "composite withheld")],
    }

    quality = pulse["quality"]
    observed_county = (details["quality"].get("census_county_lookup") or {}).get("county") or (
        details["climate"].get("census_county_lookup") or {}
    ).get("county")
    expected = location.get("expected_county_fips")
    if expected and observed_county and observed_county.get("fips") != expected:
        # The 2026-12-03 run labelled a point "Lake Mead, Nevada" that the Census placed
        # in Mohave County, Arizona. A label and its county must agree or the run fails.
        violations.append(
            f"{location['id']}: labelled for county {expected} but the point is in "
            f"{observed_county.get('name')} ({observed_county.get('fips')})"
        )
    return {
        "id": location["id"],
        "name": location["name"],
        "lat": location["lat"],
        "lon": location["lon"],
        "started_at": started_at.isoformat(timespec="seconds"),
        "elapsed_s": elapsed,
        "components": components,
        "sources": sources,
        "observed": {
            "county": (details["quality"].get("census_county_lookup") or {}).get("county")
            or (details["climate"].get("census_county_lookup") or {}).get("county"),
            "monitoring_stations": quality.get("monitoring_stations"),
            "systems_checked": (details["quality"].get("epa_echo_violations") or {}).get(
                "systems_checked"
            ),
            "systems_with_current_violation": quality.get("violation_count")
            if quality.get("status") == "ok" else None,
            "results_screened": quality.get("results_screened"),
            "results_exceeding_screening_threshold": len(
                quality.get("contaminants_exceeding_limits", [])
            ) if quality.get("status") == "ok" else None,
            "pfas_risk": quality.get("pfas_risk"),
            "drought_map_date": pulse["drought"].get("map_date"),
            "drought_area_percent": pulse["drought"].get("area_percent"),
            "nearby_gauges": pulse["flood"].get("nearby_gauges"),
            "gauges_polled": pulse["flood"].get("gauges_polled"),
            "gauges_readable": pulse["flood"].get("gauges_readable"),
            "gauge_failures": pulse["flood"].get("gauge_failures", []),
        },
        "requests": log,
        "invariant_violations": violations,
    }


def summarise(results: list[dict]) -> dict:
    summary = {}
    for source in SOURCES:
        records = [r["sources"][source] for r in results]
        called = [r for r in records if r["requests"]]
        latencies = [r["latency_s"] for r in called]
        stale = [r["staleness_days"] for r in records if r["staleness_days"] is not None]
        summary[source] = {
            "locations": len(records),
            "read": sum(r["outcome"] == "read" for r in records),
            "failed": sum(r["outcome"] == "failed" for r in records),
            "not_called": sum(r["outcome"] == "not_called" for r in records),
            "median_latency_s": round(statistics.median(latencies), 3) if latencies else None,
            "max_latency_s": max(latencies) if latencies else None,
            "total_bytes": sum(r["bytes"] for r in records),
            "min_staleness_days": min(stale) if stale else None,
            "max_staleness_days": max(stale) if stale else None,
            "failure_reasons": sorted({r["reason"] for r in records if r["reason"]}),
        }
    return summary


def _cell(value: object) -> str:
    if value is None:
        return "n/a"
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(report: dict) -> str:
    results = report["results"]
    lines = [
        f"# Live connector audit, {report['generated_at'][:10]} (UTC)",
        "",
        (
            f"Generated by `waterwatch/benchmarks/live_connector_audit.py` at "
            f"{report['generated_at']}. One `WaterIntel.pulse` call per location, run "
            f"sequentially from one machine, client timeout {report['timeout_s']:g} s, "
            f"httpx {report['httpx_version']}, Python {report['python_version']}. "
            f"Full per-request records are in `{report['json_file']}`."
        ),
        "",
        (
            "This is a single run. It shows which sources answered and were parsed at that "
            "moment; it is not an availability measurement, and a scored component means "
            "\"computed from responses that were read\", not \"validated as correct\"."
        ),
        "",
        "## Components per location",
        "",
        "| Location | County (FIPS) | Quality | Drought | Flood | Composite |",
        "|---|---|---|---|---|---|",
    ]

    def component(c: dict) -> str:
        if c["outcome"] == "scored":
            return f"scored: {c['label']} ({c['score_input']})"
        return "**abstained**: " + "; ".join(c["reasons"])

    for r in results:
        county = r["observed"]["county"]
        lines.append(
            "| " + " | ".join(
                _cell(v) for v in (
                    r["name"],
                    f"{county['name']} ({county['fips']})" if county else None,
                    component(r["components"]["quality"]),
                    component(r["components"]["drought"]),
                    component(r["components"]["flood"]),
                    component(r["components"]["composite"])
                    if r["components"]["composite"]["outcome"] == "scored"
                    else (
                        "withheld (unvalidated)"
                        if any("withheld" in x for x in r["components"]["composite"]["reasons"])
                        else "**abstained**"
                    ),
                )
            ) + " |"
        )
    lines += [
        "",
        (
            "Score inputs are BasinKit's raw component values: quality 0-100 (higher is "
            "better), drought level 0-5 (higher is worse), flood 0-100 (higher is worse)."
        ),
        "",
        "## What each scored component was computed from",
        "",
        (
            "| Location | Community water systems read / in current violation | "
            "WQP result rows screened / over a screening threshold | "
            "Drought map date; county area in D0+ / D1+ / D2+ / D3+ / D4 (%) | "
            "Gauges within 50 mi / polled / readable |"
        ),
        "|---|---|---|---|---|",
    ]
    for r in results:
        o = r["observed"]
        area = o["drought_area_percent"]
        drought = (
            f"{o['drought_map_date']}; "
            + " / ".join(f"{area[k]:g}" for k in ("d0", "d1", "d2", "d3", "d4"))
            if area
            else None
        )
        systems = f"{_cell(o['systems_checked'])} / {_cell(o['systems_with_current_violation'])}"
        samples = (
            f"{_cell(o['results_screened'])} / {_cell(o['results_exceeding_screening_threshold'])}"
        )
        gauges = (
            f"{_cell(o['nearby_gauges'])} / {_cell(o['gauges_polled'])} / "
            f"{_cell(o['gauges_readable'])}"
        )
        lines.append(
            "| " + " | ".join(_cell(v) for v in (r["name"], systems, samples, drought, gauges))
            + " |"
        )
    lines += [
        "",
        "## Sources, summarised over all locations",
        "",
        (
            "| Source | Read | Failed | Not called | Median latency (s) | Max latency (s) | "
            "Bytes (total) | Staleness of newest observation (days, min to max) |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for source, s in report["summary"].items():
        if s["min_staleness_days"] is None:
            stale = "no timestamp in payload"
        else:
            stale = f"{s['min_staleness_days']} to {s['max_staleness_days']}"
        lines.append(
            f"| `{source}` | {s['read']}/{s['locations']} | {s['failed']} | {s['not_called']} | "
            f"{_cell(s['median_latency_s'])} | {_cell(s['max_latency_s'])} | {s['total_bytes']} | "
            f"{stale} |"
        )
    lines += [
        "",
        "## Sources per location",
        "",
        (
            "| Location | Source | HTTP | Latency (s) | Bytes | Parsed records | "
            "Newest observation | Staleness (days) | Outcome |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        for source, s in r["sources"].items():
            statuses = sorted({str(x) for x in s["http_statuses"] if x is not None})
            http = ", ".join(statuses + s["transport_errors"]) or "n/a"
            if len(s["http_statuses"]) > 1:
                http += f" (x{len(s['http_statuses'])})"
            outcome = s["outcome"] if not s["reason"] else f"{s['outcome']}: {s['reason']}"
            lines.append(
                "| " + " | ".join(
                    _cell(v) for v in (
                        r["id"], f"`{source}`", http, s["latency_s"], s["bytes"],
                        s["parsed_records"], s["newest_observation"], s["staleness_days"],
                        outcome,
                    )
                ) + " |"
            )
    lines += ["", "## Fail-closed check", ""]
    if report["invariant_violations"]:
        lines.append("**Violations found** (a component was scored without its source being read):")
        lines += [f"- {v}" for v in report["invariant_violations"]]
    else:
        lines.append(
            "No component was scored unless every source it is scored from was called, "
            "answered HTTP 200 and was parsed in this run. Checked per location for "
            "quality (county lookup, ECHO, WQP results), drought (county lookup, Drought "
            "Monitor) and flood (NWPS gauge list and gauge status)."
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--timeout", type=float, default=60.0, help="client timeout in seconds")
    parser.add_argument("--limit", type=int, default=None, help="audit only the first N locations")
    parser.add_argument("--pause", type=float, default=1.0, help="seconds between locations")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument(
        "--locations",
        type=Path,
        help="JSON file {\"locations\": [{id, name, lat, lon, expected_county_fips}]} to audit "
        "instead of the reference set",
    )
    parser.add_argument("--stem", help="output file stem (default live-connector-audit-<date>)")
    args = parser.parse_args(argv)

    keys = ("id", "name", "lat", "lon", "expected_county_fips")
    if args.locations:
        chosen = json.loads(args.locations.read_text())["locations"]
        extra = []
    else:
        chosen, extra = load_reference_locations(), EXTRA_LOCATIONS
    locations = [{k: loc[k] for k in keys if k in loc} for loc in chosen] + extra
    if args.limit is not None:
        locations = locations[: args.limit]

    generated_at = datetime.now(timezone.utc)
    results = []
    for index, location in enumerate(locations):
        if index:
            time.sleep(args.pause)
        print(f"[{index + 1}/{len(locations)}] {location['name']} ...", file=sys.stderr, flush=True)
        result = audit_location(location, timeout=args.timeout)
        results.append(result)
        parts = ", ".join(f"{k}={v['outcome']}" for k, v in result["components"].items())
        print(f"    {result['elapsed_s']} s  {parts}", file=sys.stderr, flush=True)

    stem = args.stem or f"live-connector-audit-{generated_at.date().isoformat()}"
    report = {
        "toolkit": "BasinKit",
        "audit": "live_connector_audit",
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "timeout_s": args.timeout,
        "python_version": platform.python_version(),
        "httpx_version": httpx.__version__,
        "json_file": f"{stem}.json",
        "locations": len(results),
        "summary": summarise(results),
        "invariant_violations": [v for r in results for v in r["invariant_violations"]],
        "results": results,
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n")
    (args.output_dir / f"{stem}.md").write_text(render_markdown(report))
    print(f"wrote {args.output_dir / stem}.json and .md", file=sys.stderr)
    return 1 if report["invariant_violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
