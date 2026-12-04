"""Geographic helpers shared by the federal connectors.

Two of the sources BasinKit reads are keyed by county, not by coordinates: EPA ECHO's
Safe Drinking Water search (``p_fips``) and the US Drought Monitor county statistics
(``aoi``). ``lookup_county`` turns a point into a county FIPS with the keyless US Census
Bureau geocoder. NOAA NWPS lists gauges by bounding box, so ``bounding_box`` and
``haversine_miles`` turn a point and a radius into that query and back into distances.
"""

from __future__ import annotations

import math

import httpx

# US Census Bureau geocoder, "geographies by coordinates" (keyless).
# Docs: https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html
CENSUS_GEOCODER_URL = "https://geocoding.geo.census.gov/geocoder/geographies/coordinates"

EARTH_RADIUS_MILES = 3958.7613
MILES_PER_DEGREE_LAT = 69.0


def lookup_county(
    client: httpx.Client, *, lat: float, lon: float
) -> tuple[dict | None, str | None]:
    """Resolve a point to its US county.

    Returns ``(county, None)`` with ``county = {"fips", "name", "state_fips"}``, or
    ``(None, reason)``. A point outside US county coverage (open ocean, another country)
    is a failure with reason ``no_county``, never a default county.
    """
    try:
        resp = client.get(
            CENSUS_GEOCODER_URL,
            params={
                "x": str(lon),
                "y": str(lat),
                "benchmark": "Public_AR_Current",
                "vintage": "Current_Current",
                "layers": "Counties",
                "format": "json",
            },
        )
        if resp.status_code != 200:
            return None, f"http_{resp.status_code}"
        data = resp.json()
        geographies = (
            data.get("result", {}).get("geographies")
            if isinstance(data, dict) and isinstance(data.get("result"), dict)
            else None
        )
        if not isinstance(geographies, dict):
            return None, "schema_drift: no 'result.geographies' object"
        if not geographies:
            return None, "no_county: point is outside US county coverage"
        counties = geographies.get("Counties")
        if not isinstance(counties, list):
            return None, "schema_drift: no 'Counties' list"
        if not counties:
            return None, "no_county: point is outside US county coverage"
        county = counties[0]
        geoid = county.get("GEOID") if isinstance(county, dict) else None
        if not (isinstance(geoid, str) and len(geoid) == 5 and geoid.isdigit()):
            return None, "schema_drift: county without a 5-digit GEOID"
        return {
            "fips": geoid,
            "name": str(county.get("NAME") or ""),
            "state_fips": geoid[:2],
        }, None
    except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
        return None, type(exc).__name__


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two points, in statute miles."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def bounding_box(lat: float, lon: float, radius_miles: float) -> tuple[float, float, float, float]:
    """Return ``(xmin, ymin, xmax, ymax)`` in WGS84 degrees enclosing the radius."""
    dlat = radius_miles / MILES_PER_DEGREE_LAT
    cos_lat = max(0.01, math.cos(math.radians(lat)))
    dlon = radius_miles / (MILES_PER_DEGREE_LAT * cos_lat)
    return (
        max(-180.0, lon - dlon),
        max(-90.0, lat - dlat),
        min(180.0, lon + dlon),
        min(90.0, lat + dlat),
    )
