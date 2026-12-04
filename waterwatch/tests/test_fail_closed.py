"""Fail-closed behaviour: an unreadable federal source must never be scored as good news.

Regression for the "93/A" defect: with every connector failing, the old code scored
quality 85, drought 100 and flood 100 from empty responses and published a 93 "A".

The connectors are exercised through ``httpx.MockTransport`` with the recorded-shape
payloads in ``connector_fixtures``; no test touches the network.
"""

import httpx
import pytest

from tests import connector_fixtures as fx
from waterwatch.climate import ClimateClient
from waterwatch.core import WaterIntel
from waterwatch.geo import bounding_box, haversine_miles, lookup_county
from waterwatch.quality import PRIORITY_CONTAMINANTS, WQP_CHARACTERISTIC_NAMES, WaterQualityClient
from waterwatch.score import WaterScorer

OK_QUALITY = {"quality_score": 85}
OK_DROUGHT = {"drought_score": 0, "drought_level": "None"}
OK_FLOOD = {"flood_score": 0, "flood_status": "normal"}

FLINT = {"lat": 43.0125, "lon": -83.6875}


def _transport(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=1.0)


def _json(payload, status=200):
    return lambda request: httpx.Response(status, json=payload)


def _status(code):
    return lambda request: httpx.Response(code, text="upstream error")


def _csv(rows, *, columns=None, total="auto"):
    """A portal result response. ``total`` is the Total-Result-Count header (None = absent)."""
    headers = {"Content-Type": "text/csv;charset=UTF-8"}
    if total == "auto":
        total = len(rows)
    if total is not None:
        headers["Total-Result-Count"] = str(total)
    return lambda request: httpx.Response(200, text=fx.wqp_csv(rows, columns), headers=headers)


def _source_of(request: httpx.Request) -> str:
    host, path = request.url.host, request.url.path
    if host == "geocoding.geo.census.gov":
        return "census"
    if host == "www.waterqualitydata.us" and path == "/data/Station/search":
        return "wqp_stations"
    if host == "www.waterqualitydata.us" and path == "/data/Result/search":
        return "wqp_results"
    if host == "echodata.epa.gov" and path.endswith("sdw_rest_services.get_systems"):
        return "echo_systems"
    if host == "echodata.epa.gov" and path.endswith("sdw_rest_services.get_qid"):
        return "echo_qid"
    if host == "usdmdataservices.unl.edu" and path.endswith(
        "/CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent"
    ):
        return "usdm"
    if host == "api.water.noaa.gov" and path == "/nwps/v1/gauges":
        return "nwps_gauges"
    if host == "api.water.noaa.gov" and path.startswith("/nwps/v1/gauges/"):
        return "nwps_gauge"
    raise AssertionError(f"unexpected request: {request.url}")


# Every source answering with its recorded shape. One county system is in violation.
RECORDED = {
    "census": _json(fx.CENSUS_OK),
    "wqp_stations": _json(fx.WQP_STATIONS_OK),
    "wqp_results": _csv(fx.WQP_RESULT_ROWS_OK),
    "echo_systems": _json(fx.ECHO_SYSTEMS_OK),
    "echo_qid": _json(fx.ECHO_QID_OK),
    "usdm": _json(fx.USDM_OK),
    "nwps_gauges": _json(fx.NWPS_GAUGES_OK),
    "nwps_gauge": _json(fx.NWPS_GAUGE_OK),
}
# The same shapes with nothing wrong anywhere: no violations, no drought, no flooding.
ALL_CLEAR = {
    **RECORDED,
    "echo_systems": _json(fx.echo_systems(query_rows=2, cv_rows=0)),
    "echo_qid": _json(fx.echo_page([fx.ECHO_ROW_CLEAN, fx.ECHO_ROW_CLEAN_2], query_rows=2)),
    "usdm": _json([fx.usdm_week()]),
}


def _federal(base=None, seen=None, **overrides):
    """Route each request to its source's responder; ``seen`` collects the requests."""
    responders = {**(base or RECORDED), **overrides}

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return responders[_source_of(request)](request)

    return handler


def _all_fail(mode):
    def handler(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ConnectTimeout("simulated timeout", request=request)
        if mode == "http_500":
            return httpx.Response(500, text="upstream error")
        if mode == "html_200":
            return httpx.Response(200, text="<html>maintenance</html>")
        if mode == "drifted_json":
            return httpx.Response(200, json={"renamed_envelope": []})
        raise AssertionError(mode)

    return handler


def _intel_with(handler) -> WaterIntel:
    intel = WaterIntel(timeout=1.0)
    intel.quality._client.close()
    intel.climate._client.close()
    intel.quality._client = _transport(handler)
    intel.climate._client = _transport(handler)
    intel.climate._now = lambda: fx.NOW
    return intel


def _pulse(handler, **location):
    intel = _intel_with(handler)
    try:
        return intel.pulse(**(location or FLINT))
    finally:
        intel.close()


def _quality_client(handler) -> WaterQualityClient:
    client = WaterQualityClient(timeout=1.0)
    client._client.close()
    client._client = _transport(handler)
    return client


def _climate_client(handler) -> ClimateClient:
    client = ClimateClient(timeout=1.0)
    client._client.close()
    client._client = _transport(handler)
    client._now = lambda: fx.NOW
    return client


@pytest.mark.parametrize("mode", ["timeout", "http_500", "html_200", "drifted_json"])
def test_total_source_failure_issues_no_grade(mode):
    pulse = _pulse(_all_fail(mode))

    score = pulse["score"]
    assert score["status"] == "unavailable"
    assert score["overall_score"] is None
    assert "grade" not in score
    assert score["abstention"]["unavailable_components"] == ["drought", "flood", "quality"]
    assert score["abstention"]["details"], "abstention must say why"
    assert pulse["quality"]["quality_score"] is None
    assert pulse["quality"]["quality_grade"] == "unavailable"
    assert pulse["drought"]["drought_score"] is None
    assert pulse["drought"]["drought_level"] is None
    assert pulse["flood"]["flood_score"] is None
    assert pulse["flood"]["flood_status"] == "unavailable"


def test_healthy_sources_still_score():
    pulse = _pulse(_federal(ALL_CLEAR))

    # Every source was read, so nothing abstains; the composite itself is withheld as
    # unvalidated and no grade is issued.
    assert pulse["score"]["status"] == "withheld"
    assert pulse["score"]["abstention"] is None
    assert pulse["score"]["overall_score"] is None and "grade" not in pulse["score"]
    assert len(pulse["score"]["findings"]) == 4
    assert pulse["quality"]["status"] == "ok"
    assert pulse["drought"]["status"] == "ok"
    assert pulse["flood"]["status"] == "ok"


def test_recorded_shapes_parse_into_real_values():
    pulse = _pulse(_federal())

    quality = pulse["quality"]
    assert quality["status"] == "ok" and quality["source_errors"] == {}
    assert quality["monitoring_stations"] == 2
    assert quality["violation_count"] == 1
    assert quality["violations"][0]["system_name"] == "NEW YORK CITY SYSTEM"
    assert quality["violations"][0]["violation_type"] == "Health-based"
    assert quality["violations"][0]["population_served"] == 8271000
    assert quality["results_screened"] == 3
    assert quality["contaminants_exceeding_limits"] == []
    assert quality["contaminants_detected"][0]["date"] == "2026-03-27"  # newest first
    assert quality["pfas_risk"] == "not_detected"
    echo = quality["source_details"]["epa_echo_violations"]
    assert echo["county_fips"] == "26049" and echo["systems_checked"] == 2
    assert quality["source_details"]["usgs_wqp_results"]["newest_observation"] == "2026-03-27"

    drought = pulse["drought"]
    assert drought["status"] == "ok"
    assert drought["drought_level"] == "D0" and drought["drought_score"] == 1
    assert drought["map_date"] == "2026-11-24"
    assert drought["trend"] == "improving"
    assert drought["area_percent"]["none"] == 34.7
    assert drought["county"]["fips"] == "26049"

    flood = pulse["flood"]
    assert flood["status"] == "ok" and flood["flood_status"] == "normal"
    assert flood["nearby_gauges"] == 3
    # Only DAVM4 reports a flood category; the other two are not polled as if they did.
    assert flood["gauges_polled"] == 1 and flood["gauges_readable"] == 1
    reading = flood["gauge_readings"][0]
    assert reading["gauge_id"] == "DAVM4" and reading["flood_category"] == "no_flooding"
    assert reading["current_level_ft"] == 3.9 and reading["forecast_level_ft"] is None
    assert reading["observed_at"] == "2026-12-03T03:00:00Z"

    # One violation and no exceedance is "fair" (60); D0 is 80; no flooding is 100.
    components = pulse["score"]["components"]
    assert [components[c]["score"] for c in ("quality", "drought", "flood")] == [60, 80, 100]


def test_requests_follow_the_documented_contracts():
    seen = []
    _pulse(_federal(seen=seen))
    by_source = {}
    for request in seen:
        by_source.setdefault(_source_of(request), []).append(request)

    stations = by_source["wqp_stations"][0].url.params
    assert stations["mimeType"] == "geojson"
    assert stations["lat"] == "43.0125" and stations["long"] == "-83.6875"

    results = by_source["wqp_results"][0].url.params
    assert results["mimeType"] == "csv" and results["sampleMedia"] == "Water"
    requested = results["characteristicName"].split(";")
    # The portal rejects the whole query if any name is not one it enumerates.
    assert "PFOS" not in requested and "PFOA" not in requested
    assert "Perfluorooctanoic acid" in requested and "Perfluorooctanesulfonate" in requested
    assert set(WQP_CHARACTERISTIC_NAMES) == set(PRIORITY_CONTAMINANTS)

    census = by_source["census"][0].url.params
    assert census["x"] == "-83.6875" and census["y"] == "43.0125"
    assert census["layers"] == "Counties" and census["format"] == "json"

    systems = by_source["echo_systems"][0].url.params
    assert systems["p_fips"] == "26049" and systems["output"] == "JSON"
    assert systems["p_act"] == "Y" and systems["p_systyp"] == "CWS"
    assert "p_lat" not in systems and "p_long" not in systems
    assert by_source["echo_qid"][0].url.params["qid"] == "245"

    usdm = by_source["usdm"][0]
    assert usdm.url.params["aoi"] == "26049" and usdm.url.params["statisticsType"] == "1"
    assert usdm.url.params["startdate"] == "11/12/2026"  # M/D/YYYY, three weeks back
    assert usdm.url.params["enddate"] == "12/3/2026"
    assert usdm.headers["accept"] == "application/json"

    gauges = by_source["nwps_gauges"][0].url.params
    assert gauges["srid"] == "EPSG_4326"
    assert float(gauges["bbox.xmin"]) < FLINT["lon"] < float(gauges["bbox.xmax"])
    assert float(gauges["bbox.ymin"]) < FLINT["lat"] < float(gauges["bbox.ymax"])
    assert "latitude" not in gauges and "distance" not in gauges
    assert by_source["nwps_gauge"][0].url.path == "/nwps/v1/gauges/DAVM4"


def test_single_failed_source_blocks_the_composite_but_reports_the_rest():
    handler = _federal(
        ALL_CLEAR,
        echo_systems=_status(503),
        usdm=_json([fx.usdm_week(d0=50.0, d1=30.0, d2=12.5)]),
    )
    pulse = _pulse(handler)

    score = pulse["score"]
    assert score["overall_score"] is None
    assert score["abstention"]["unavailable_components"] == ["quality"]
    assert any(
        "epa_echo_violations: get_systems: http_503" in d for d in score["abstention"]["details"]
    )
    assert score["components"]["quality"]["score"] is None
    assert score["components"]["drought"] == {
        "status": "ok", "score": 40, "weight": 0.30, "weighted": 12.0,
    }
    assert pulse["drought"]["drought_level"] == "D2"


def test_station_discovery_failure_is_reported_but_not_blocking():
    client = _quality_client(_federal(ALL_CLEAR, wqp_stations=_status(500)))
    try:
        payload = client.get_quality(lat=40.0, lon=-75.0)
    finally:
        client.close()

    assert payload["status"] == "ok"
    assert payload["quality_score"] == 85
    assert payload["source_errors"] == {"usgs_wqp_stations": "http_500"}


def test_drifted_station_payload_is_reported_but_not_blocking():
    client = _quality_client(_federal(ALL_CLEAR, wqp_stations=_json(fx.WQP_STATIONS_DRIFTED)))
    try:
        payload = client.get_quality(**FLINT)
    finally:
        client.close()

    assert payload["status"] == "ok"
    assert payload["monitoring_stations"] == 0
    assert payload["source_errors"]["usgs_wqp_stations"].startswith("schema_drift")


def test_gauges_found_but_none_readable_is_unavailable():
    listed = {
        "gauges": [
            {"lid": "A", "latitude": 30.1, "longitude": -90.1},
            {"lid": "B", "latitude": 29.9, "longitude": -89.9},
        ]
    }
    client = _climate_client(_federal(nwps_gauges=_json(listed), nwps_gauge=_status(404)))
    try:
        flood = client.get_flood_risk(lat=30.0, lon=-90.0)
    finally:
        client.close()

    assert flood["status"] == "unavailable"
    assert flood["flood_score"] is None
    assert flood["gauges_polled"] == 2 and flood["gauges_readable"] == 0
    assert "0 of 2 nearby gauges readable" in flood["unavailable_reasons"][0]
    assert "http_404" in flood["unavailable_reasons"][0]


def test_source_errors_do_not_leak_between_calls():
    state = {"fail": True}
    healthy = _federal(ALL_CLEAR)

    def handler(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(500)
        return healthy(request)

    client = _quality_client(handler)
    try:
        assert client.get_quality(lat=1.0, lon=1.0)["status"] == "unavailable"
        state["fail"] = False
        recovered = client.get_quality(lat=1.0, lon=1.0)
        assert recovered["status"] == "ok" and recovered["source_errors"] == {}
    finally:
        client.close()

    climate = _climate_client(handler)
    try:
        state["fail"] = True
        assert climate.get_drought(**FLINT)["status"] == "unavailable"
        assert climate.get_flood_risk(**FLINT)["status"] == "unavailable"
        state["fail"] = False
        assert climate.get_drought(**FLINT)["source_errors"] == {}
        assert climate.get_flood_risk(**FLINT)["source_errors"] == {}
    finally:
        climate.close()


# One failure per source, each with the payload that source would send. ``component`` is
# the only part of the pulse that may abstain; the other two must still be scored.
SOURCE_FAILURES = [
    # --- drifted variants: the shape changed under the client
    ("wqp_results", _csv(fx.WQP_RESULT_ROWS_DRIFTED, columns=fx.WQP_RESULT_COLUMNS_DRIFTED),
     ["quality"], "usgs_wqp_results: schema_drift: result CSV without column"),
    ("echo_qid", _json(fx.ECHO_QID_DRIFTED),
     ["quality"], "epa_echo_violations: schema_drift: system row without PWSId and CurrVioFlag"),
    ("usdm", _json(fx.USDM_DRIFTED),
     ["drought"], "usdm_drought: schema_drift: entry without a readable 'mapDate'"),
    ("nwps_gauges", _json(fx.NWPS_GAUGES_DRIFTED),
     ["flood"], "noaa_nwps_gauges: schema_drift: no 'gauges' list"),
    ("nwps_gauge", _json(fx.NWPS_GAUGE_DRIFTED),
     ["flood"], "no 'status.observed.floodCategory'"),
    ("census", _json(fx.CENSUS_DRIFTED),
     ["drought", "quality"], "county_lookup_failed: schema_drift: no 'Counties' list"),
    # --- well-formed answers that still do not show what a score would claim
    ("census", _json(fx.CENSUS_NO_COUNTY),
     ["drought", "quality"], "county_lookup_failed: no_county"),
    ("census", _status(502),
     ["drought", "quality"], "county_lookup_failed: http_502"),
    ("wqp_results", _csv(fx.WQP_RESULT_ROWS_OK, total=5),
     ["quality"], "usgs_wqp_results: incomplete: parsed 3 of 5 result rows"),
    ("wqp_results", _csv(fx.WQP_RESULT_ROWS_OK, total=None),
     ["quality"], "usgs_wqp_results: schema_drift: no 'Total-Result-Count' header"),
    ("wqp_results", _status(400),
     ["quality"], "usgs_wqp_results: http_400"),
    ("echo_systems", _json(fx.ECHO_ERROR),
     ["quality"], "epa_echo_violations: echo_error: get_systems: Rows Returned would be"),
    ("echo_systems", _json(fx.echo_systems(query_rows=0, cv_rows=0)),
     ["quality"], "epa_echo_violations: no_coverage"),
    ("echo_systems", _json(fx.echo_systems(query_rows=2, cv_rows=1)),
     ["quality"], "epa_echo_violations: inconsistent: ECHO summary reports 1 systems"),
    ("echo_qid", lambda request: httpx.Response(200, json=fx.echo_page(
        [fx.ECHO_ROW_CLEAN] if request.url.params["pageno"] == "1" else [], query_rows=2)),
     ["quality"], "epa_echo_violations: incomplete: read 1 of 2 water systems"),
    ("echo_qid", _json(fx.echo_page([fx.ECHO_ROW_CLEAN], query_rows=2)),  # page 1 served twice
     ["quality"], "epa_echo_violations: incomplete: the same water system was returned"),
    ("echo_qid", _json({"Results": {"Error": {"ErrorMessage": "QueryID 245 not found in ECHO."}}}),
     ["quality"], "epa_echo_violations: echo_error: get_qid"),
    ("usdm", _json([]),
     ["drought"], "usdm_drought: schema_drift: empty or non-list payload"),
    ("usdm", _json([fx.usdm_week(map_date="2026-10-06T00:00:00", d0=10.0)]),
     ["drought"], "usdm_drought: stale: newest map 2026-10-06 is 58 days old"),
    ("usdm", _json([fx.usdm_week(fips="32003")]),
     ["drought"], "usdm_drought: schema_drift: record is not for county 26049"),
    ("usdm", _json([{**fx.usdm_week(), "none": 0.0}]),
     ["drought"], "usdm_drought: schema_drift: 'none' and 'd0' percentages do not sum"),
    ("usdm", _json([{k: v for k, v in fx.usdm_week(d0=40.0).items() if k != "d3"}]),
     ["drought"], "usdm_drought: schema_drift: missing or non-numeric 'd3'"),
    ("nwps_gauges", _json({"gauges": []}),
     ["flood"], "noaa_nwps_gauges: no_coverage: no NWPS gauge within 50 miles"),
    ("nwps_gauges", _json({"gauges": [fx.nwps_gauge("FAR", lat=46.5, lon=-87.4)]}),
     ["flood"], "noaa_nwps_gauges: no_coverage"),
    ("nwps_gauges", _json({"gauges": fx.NWPS_GAUGES_OK["gauges"][:2]}),
     ["flood"], "0 of 2 nearby gauges report a flood category (not_defined: 1, out_of_service: 1)"),
    ("nwps_gauges", _json({"gauges": [{"lid": "DAVM4", "name": "no coordinates"}]}),
     ["flood"], "noaa_nwps_gauges: schema_drift: gauge without"),
    ("nwps_gauge", _json(fx.nwps_detail(category="not_defined")),
     ["flood"], "0 of 1 nearby gauges readable (DAVM4: not_defined)"),
    ("nwps_gauge", _json(fx.nwps_detail(category="flood_of_record")),
     ["flood"], "schema_drift: unknown flood category 'flood_of_record'"),
    ("nwps_gauge", _json(fx.nwps_detail(valid_time="2026-11-28T03:00:00Z")),
     ["flood"], "stale_observation: 122 hours old"),
    ("nwps_gauge", _json(fx.nwps_detail(valid_time="0001-01-01T00:00:00Z")),
     ["flood"], "schema_drift: no readable observation time"),
]


@pytest.mark.parametrize(
    "source,responder,components,reason",
    SOURCE_FAILURES,
    ids=[f"{row[0]}-{i}" for i, row in enumerate(SOURCE_FAILURES)],
)
def test_one_unreadable_source_makes_only_its_component_abstain(
    source, responder, components, reason
):
    pulse = _pulse(_federal(ALL_CLEAR, **{source: responder}))

    score = pulse["score"]
    assert score["overall_score"] is None and "grade" not in score
    assert score["abstention"]["unavailable_components"] == components
    assert any(reason in detail for detail in score["abstention"]["details"]), (
        score["abstention"]["details"]
    )
    inputs = {
        "quality": pulse["quality"]["quality_score"],
        "drought": pulse["drought"]["drought_score"],
        "flood": pulse["flood"]["flood_score"],
    }
    for name, value in inputs.items():
        if name in components:
            assert value is None, f"{name} was scored from a source that was not read"
            assert pulse[name]["status"] == "unavailable"
        else:
            assert value is not None and pulse[name]["status"] == "ok"
    # The best-case labels are never attached to an unread component.
    if "quality" in components:
        assert pulse["quality"]["quality_grade"] == "unavailable"
    if "drought" in components:
        assert pulse["drought"]["drought_level"] is None
    if "flood" in components:
        assert pulse["flood"]["flood_status"] == "unavailable"


def test_zero_portal_results_is_scored_only_when_the_portal_says_zero():
    client = _quality_client(_federal(ALL_CLEAR, wqp_results=_csv([])))
    try:
        payload = client.get_quality(**FLINT)
    finally:
        client.close()

    assert payload["status"] == "ok"
    assert payload["results_screened"] == 0 and payload["contaminants_detected"] == []
    assert payload["pfas_risk"] == "no_data"
    assert payload["source_details"]["usgs_wqp_results"] == {
        "records": 0,
        "newest_observation": None,
        "oldest_observation": None,
        "requested_since": "01-01-2024",
    }


def test_every_result_row_is_screened_not_just_the_echoed_ones():
    clean = [dict(fx.WQP_RESULT_ROWS_OK[0], ActivityStartDate="2026-07-01") for _ in range(60)]
    rows = clean + [dict(fx.WQP_RESULT_ROW_EXCEEDANCE, ActivityStartDate="2024-02-01")]
    client = _quality_client(_federal(ALL_CLEAR, wqp_results=_csv(rows)))
    try:
        payload = client.get_quality(**FLINT)
    finally:
        client.close()

    assert payload["results_screened"] == 61
    assert len(payload["contaminants_detected"]) == 50
    # The exceedance is the oldest row, outside the echoed 50, and is still found.
    assert len(payload["contaminants_exceeding_limits"]) == 1
    flagged = payload["contaminants_exceeding_limits"][0]
    assert flagged["canonical_contaminant"] == "Arsenic" and flagged["normalized_value"] == 20.0
    assert payload["quality_grade"] == "fair" and payload["quality_score"] == 60


def test_pfas_rows_use_the_portal_names():
    detected = dict(
        fx.WQP_RESULT_ROWS_OK[1],
        CharacteristicName="Perfluorooctane sulfonic acid",
        ResultDetectionConditionText="",
        ResultMeasureValue="9.1",
    )
    client = _quality_client(_federal(ALL_CLEAR, wqp_results=_csv([detected])))
    try:
        payload = client.get_quality(**FLINT)
    finally:
        client.close()

    row = payload["contaminants_detected"][0]
    assert row["canonical_contaminant"] == "PFOS" and row["exceeds_limit"] is True
    assert payload["pfas_risk"] == "elevated"


def test_echo_rows_are_read_across_pages():
    pages = {
        "1": fx.echo_page([fx.ECHO_ROW_CLEAN, fx.ECHO_ROW_IN_VIOLATION], query_rows=3),
        "2": fx.echo_page([fx.ECHO_ROW_CLEAN_2], query_rows=3, page=2),
    }
    handler = _federal(
        ALL_CLEAR,
        echo_systems=_json(fx.echo_systems(query_rows=3, cv_rows=1)),
        echo_qid=lambda request: httpx.Response(200, json=pages[request.url.params["pageno"]]),
    )
    client = _quality_client(handler)
    try:
        payload = client.get_quality(**FLINT)
    finally:
        client.close()

    assert payload["status"] == "ok"
    assert payload["violation_count"] == 1
    assert payload["source_details"]["epa_echo_violations"]["systems_checked"] == 3


def test_flood_category_comes_from_the_worst_readable_gauge():
    listed = {
        "gauges": [
            fx.nwps_gauge("NEAR", lat=43.02, lon=-83.69),
            fx.nwps_gauge("MID", lat=43.20, lon=-83.69, category="moderate"),
        ]
    }
    details = {
        "/nwps/v1/gauges/NEAR": fx.nwps_detail("NEAR"),
        "/nwps/v1/gauges/MID": fx.nwps_detail("MID", category="moderate", stage=11.4),
    }
    handler = _federal(
        nwps_gauges=_json(listed),
        nwps_gauge=lambda request: httpx.Response(200, json=details[request.url.path]),
    )
    client = _climate_client(handler)
    try:
        flood = client.get_flood_risk(**FLINT)
    finally:
        client.close()

    assert flood["status"] == "ok"
    assert flood["flood_status"] == "moderate_flooding" and flood["flood_score"] == 70
    assert [g["gauge_id"] for g in flood["gauge_readings"]] == ["NEAR", "MID"]
    assert flood["gauge_readings"][1]["current_level_ft"] == 11.4


def test_one_unreadable_gauge_does_not_hide_a_readable_one():
    listed = {
        "gauges": [
            fx.nwps_gauge("DOWN", lat=43.02, lon=-83.69),
            fx.nwps_gauge("UP", lat=43.20, lon=-83.69),
        ]
    }

    def gauge(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/DOWN"):
            return httpx.Response(503)
        return httpx.Response(200, json=fx.nwps_detail("UP"))

    client = _climate_client(_federal(nwps_gauges=_json(listed), nwps_gauge=gauge))
    try:
        flood = client.get_flood_risk(**FLINT)
    finally:
        client.close()

    assert flood["status"] == "ok" and flood["source_errors"] == {}
    assert flood["gauges_polled"] == 2 and flood["gauges_readable"] == 1
    assert flood["gauge_failures"] == ["DOWN: http_503"]


def test_county_lookup_reads_the_census_shape():
    client = _transport(_federal())
    try:
        county, error = lookup_county(client, **FLINT)
    finally:
        client.close()

    assert error is None
    assert county == {"fips": "26049", "name": "Genesee County", "state_fips": "26"}


def test_bounding_box_encloses_the_search_radius():
    xmin, ymin, xmax, ymax = bounding_box(43.0125, -83.6875, 50.0)
    assert haversine_miles(43.0125, -83.6875, ymax, -83.6875) == pytest.approx(50.0, rel=0.02)
    assert haversine_miles(43.0125, -83.6875, 43.0125, xmax) == pytest.approx(50.0, rel=0.02)
    assert xmin < -83.6875 < xmax and ymin < 43.0125 < ymax
    assert haversine_miles(40.7128, -74.0060, 34.0522, -118.2437) == pytest.approx(2446, rel=0.01)


@pytest.mark.parametrize(
    "quality,drought,flood,missing",
    [
        ({}, OK_DROUGHT, OK_FLOOD, "quality"),
        (OK_QUALITY, {}, OK_FLOOD, "drought"),
        (OK_QUALITY, OK_DROUGHT, {}, "flood"),
        ({"quality_score": None}, OK_DROUGHT, OK_FLOOD, "quality"),
        (OK_QUALITY, {"drought_score": "D2"}, OK_FLOOD, "drought"),
    ],
)
def test_scorer_never_substitutes_defaults_for_missing_inputs(quality, drought, flood, missing):
    result = WaterScorer().compute(quality=quality, drought=drought, flood=flood)
    assert result["overall_score"] is None
    assert "grade" not in result
    assert result["abstention"]["unavailable_components"] == [missing]
