"""Place resolution against responses recorded from the live services on 2026-12-03.

No test touches the network: ``fixtures/place_resolution_recorded.json`` holds the raw
USGS (NHD, GNIS) and Census TIGERweb responses that
``benchmarks/record_place_resolution.py`` captured, replayed by exact request.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from waterwatch.places import PlaceResolver

RECORDED = json.loads((Path(__file__).parent / "fixtures" / "place_resolution_recorded.json").read_text())
REPLAY = {(c["method"], c["url"], c["body"]): c for c in RECORDED}


def _replay(request: httpx.Request) -> httpx.Response:
    call = REPLAY.get((request.method, str(request.url), request.read().decode()))
    if call is None:
        raise AssertionError(f"unrecorded request: {request.method} {request.url}")
    return httpx.Response(call["status"], text=call["text"])


def _resolve(query: str, handler=_replay) -> dict:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        return PlaceResolver(client=client).resolve(query)
    finally:
        client.close()


def test_lake_mead_nevada_resolves_to_the_reservoir_not_a_county():
    result = _resolve("Lake Mead, Nevada")
    assert result["status"] == "resolved"
    assert result["kind"] == "waterbody"
    assert {c["fips"] for c in result["counties"]} == {"32003", "04015"}
    assert result["states"] == ["AZ", "NV"]
    # The fault this fixes: one county was silently chosen, and it was the Arizona one.
    assert result["county"] is None
    assert any("No county was chosen" in note for note in result["notes"])
    assert result["candidates"][0]["mapped_area_km2"] > 500


def test_reservoir_spanning_two_states_lists_every_county():
    result = _resolve("Lake Powell, Utah")
    assert result["status"] == "resolved" and result["kind"] == "waterbody"
    assert {"49025", "49037", "49017", "04005"} <= {c["fips"] for c in result["counties"]}
    assert result["county"] is None


def test_name_shared_by_several_water_bodies_is_refused():
    result = _resolve("Lake Tahoe")
    assert result["status"] == "unresolved"
    assert result["reason"].startswith("ambiguous: 6 waterbody candidates")
    assert result["county"] is None and result["counties"] == []
    assert len(result["candidates"]) == 6


def test_water_body_in_the_wrong_state_is_refused():
    result = _resolve("Lake Mead, Florida")
    assert result["status"] == "unresolved"
    assert "touches Florida" in result["reason"]
    assert result["counties"] == []


def test_common_town_name_without_a_state_is_refused():
    result = _resolve("Springfield")
    assert result["status"] == "unresolved"
    assert "68 populated place candidates" in result["reason"]


def test_city_and_county_names_resolve_to_one_county():
    city = _resolve("Las Vegas, Nevada")
    county = _resolve("Clark County, Nevada")
    assert city["kind"] == "populated_place" and county["kind"] == "county"
    assert city["county"]["fips"] == county["county"]["fips"] == "32003"


def test_every_resolution_records_its_sources():
    result = _resolve("Lake Mead, Nevada")
    assert result["sources"] and all(s["http_status"] == 200 for s in result["sources"])
    assert all(s["url"].startswith("https://") for s in result["sources"])


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(503, text="maintenance"),
        lambda request: httpx.Response(200, text="<html>down</html>"),
        lambda request: httpx.Response(200, json={"error": {"code": 400, "message": "bad"}}),
        lambda request: httpx.Response(200, json={"features": [], "exceededTransferLimit": True}),
    ],
    ids=["http_503", "html_in_200", "arcgis_error_in_200", "truncated"],
)
def test_unreadable_source_is_unresolved_never_a_guess(handler):
    result = _resolve("Lake Mead, Nevada", handler)
    assert result["status"] == "unresolved"
    assert result["reason"].startswith("source unavailable")
    assert result["county"] is None and result["counties"] == []


def test_timeout_is_unresolved():
    def handler(request):
        raise httpx.ConnectTimeout("timed out")

    result = _resolve("Clark County, Nevada", handler)
    assert result["status"] == "unresolved" and "ConnectTimeout" in result["reason"]


def test_unknown_state_is_refused_without_a_request():
    def handler(request):
        raise AssertionError("no request expected")

    assert _resolve("Lake Mead, Atlantis", handler)["status"] == "unresolved"
