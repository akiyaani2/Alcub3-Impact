"""Climate and weather data for water — NOAA, Drought.gov, NWPS."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx

from waterwatch.geo import bounding_box, haversine_miles, lookup_county

# NOAA National Water Prediction Service. Gauges are listed by bounding box
# (bbox.xmin/ymin/xmax/ymax + srid); there is no latitude/longitude/distance filter.
# Docs: https://api.water.noaa.gov/nwps/v1/docs/
NWPS_BASE = "https://api.water.noaa.gov/nwps/v1"
# US Drought Monitor data services. County statistics are keyed by county FIPS ("aoi"),
# not by coordinates, and are returned as JSON only when asked for via the Accept header.
# Docs: https://droughtmonitor.unl.edu/DmData/DataDownload/WebServiceInfo.aspx
DROUGHT_BASE = "https://usdmdataservices.unl.edu/api"
# NOAA Climate Data Online
CDO_BASE = "https://www.ncei.noaa.gov/cdo-web/api/v2"


# Drought level descriptions
DROUGHT_LEVELS = {
    "None": {"level": 0, "description": "No drought", "risk": "low"},
    "D0": {"level": 1, "description": "Abnormally dry", "risk": "low"},
    "D1": {"level": 2, "description": "Moderate drought", "risk": "moderate"},
    "D2": {"level": 3, "description": "Severe drought", "risk": "high"},
    "D3": {"level": 4, "description": "Extreme drought", "risk": "very_high"},
    "D4": {"level": 5, "description": "Exceptional drought", "risk": "critical"},
}

# The Drought Monitor publishes one map a week. Three weeks are requested so that the
# newest map and the one before it (for the trend) are both in range.
USDM_LOOKBACK_DAYS = 21
# A newest map older than this is reported as stale rather than as current conditions.
USDM_MAX_MAP_AGE_DAYS = 14
USDM_KEYS = ("none", "d0", "d1", "d2", "d3", "d4")

GAUGE_RADIUS_MILES = 50.0
GAUGES_TO_POLL = 5
# A gauge observation older than this is not used as the current flood status.
GAUGE_MAX_OBSERVATION_AGE_HOURS = 48
# NWPS observed flood categories that say where the river stands against flood stage.
FLOOD_SCORES = {
    "no_flooding": 0,
    "low_threshold": 0,
    "action": 30,
    "minor": 50,
    "moderate": 70,
    "major": 90,
}
# Categories NWPS uses when it cannot say: no flood stages defined for the gauge, the
# gauge is out of service, or its latest observation is not current.
UNREADABLE_FLOOD_CATEGORIES = ("not_defined", "out_of_service", "obs_not_current")


def _parse_time(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp to an aware UTC datetime; ``None`` if it is not one."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class ClimateClient:
    """Fetches flood risk and drought data from NOAA and partners."""

    def __init__(self, timeout: float = 30.0) -> None:
        self._client = httpx.Client(timeout=timeout)
        self._source_errors: dict[str, str] = {}
        self._source_details: dict[str, dict] = {}
        self._gauge_failures: list[str] = []

    def _fail(self, source: str, reason: str) -> None:
        """Record that a source could not be read, so callers never mistake it for 'clear'."""
        self._source_errors[source] = reason

    def _read(self, source: str, **details: object) -> None:
        """Record what a source that *was* read returned (row counts, newest timestamp)."""
        self._source_details[source] = details

    def _now(self) -> datetime:
        return datetime.now(timezone.utc)

    def _sources(self, names: tuple[str, ...]) -> tuple[dict, dict]:
        errors = {n: self._source_errors[n] for n in names if n in self._source_errors}
        details = {n: self._source_details[n] for n in names if n in self._source_details}
        return errors, details

    def get_drought(self, *, lat: float, lon: float) -> dict:
        """Get current drought conditions for a location.

        Fails closed: if the county lookup or the Drought Monitor cannot be read, the
        payload is not understood, or the newest map is stale, ``drought_score`` is
        ``None`` and ``status`` is ``"unavailable"``. An unreadable source is never
        reported as "No drought".

        The Drought Monitor statistics are county-level: ``drought_level`` is the worst
        category present anywhere in the county containing the point, and
        ``area_percent`` gives the share of the county at each level or worse.
        """
        drought_sources = ("census_county_lookup", "usdm_drought")
        for name in drought_sources:
            self._source_errors.pop(name, None)
            self._source_details.pop(name, None)
        drought_data = self._get_usdm_status(lat=lat, lon=lon)

        # Get precipitation deficit from NOAA
        precip = self._get_precipitation_status(lat=lat, lon=lon)
        source_errors, source_details = self._sources(drought_sources)

        error = self._source_errors.get("usdm_drought")
        if error is None and drought_data.get("level") not in DROUGHT_LEVELS:
            error = f"schema_drift: unknown drought level {drought_data.get('level')!r}"
        if error is not None:
            return {
                "status": "unavailable",
                "unavailable_reasons": [f"usdm_drought: {error}"],
                "source_errors": source_errors,
                "source_details": source_details,
                "evidence_tier": "measured",
                "drought_level": None,
                "drought_score": None,
                "description": "Drought status unavailable",
                "risk": "unknown",
                "precipitation": precip,
                "trend": "unknown",
                "data_source": "US Drought Monitor / NOAA",
                "location": {"lat": lat, "lon": lon},
            }

        level_info = DROUGHT_LEVELS[drought_data["level"]]

        return {
            "status": "ok",
            "unavailable_reasons": [],
            "source_errors": source_errors,
            "source_details": source_details,
            "evidence_tier": "measured",
            "drought_level": drought_data.get("level", "None"),
            "drought_score": level_info["level"],
            "description": level_info["description"],
            "risk": level_info["risk"],
            "precipitation": precip,
            "trend": drought_data.get("trend", "stable"),
            "map_date": drought_data.get("map_date"),
            "county": drought_data.get("county"),
            "area_percent": drought_data.get("area_percent"),
            "spatial_basis": "worst category present in the county containing the point",
            "data_source": "US Drought Monitor / NOAA",
            "location": {"lat": lat, "lon": lon},
        }

    def get_flood_risk(self, *, lat: float, lon: float) -> dict:
        """Get flood risk assessment for a location using NOAA NWPS.

        Fails closed: ``flood_score`` is ``None`` and ``status`` is ``"unavailable"`` if
        gauge discovery fails, if no gauge lies within the search radius, or if no nearby
        gauge reports a current observed flood category. "No gauge to read" and "gauge
        with no flood stages defined" are not reported as "normal".
        """
        flood_sources = ("noaa_nwps_gauges", "noaa_nwps_gauge_status")
        for name in flood_sources:
            self._source_errors.pop(name, None)
            self._source_details.pop(name, None)
        self._gauge_failures = []
        gauges = self._find_nearby_gauges(lat=lat, lon=lon)
        flood_status = "normal"
        flood_score = 0
        gauge_data = []
        # Poll the nearest gauges that the list does not already mark as unreadable.
        candidates = [
            g for g in gauges if g.get("listed_category") not in UNREADABLE_FLOOD_CATEGORIES
        ]
        polled = candidates[:GAUGES_TO_POLL]

        for gauge in polled:
            gauge_id = gauge.get("id", "")
            status = self._get_gauge_status(gauge_id)
            if status:
                if gauge.get("distance_miles") is not None:
                    status.setdefault("distance_miles", gauge["distance_miles"])
                gauge_data.append(status)
                if status.get("flood_category") == "major":
                    flood_status = "major_flooding"
                    flood_score = max(flood_score, 90)
                elif status.get("flood_category") == "moderate":
                    flood_status = "moderate_flooding"
                    flood_score = max(flood_score, 70)
                elif status.get("flood_category") == "minor":
                    flood_status = "minor_flooding"
                    flood_score = max(flood_score, 50)
                elif status.get("flood_category") == "action":
                    if flood_status == "normal":
                        flood_status = "watch"
                    flood_score = max(flood_score, 30)

        if gauge_data:
            observed = [g["observed_at"] for g in gauge_data if g.get("observed_at")]
            self._read(
                "noaa_nwps_gauge_status",
                records=len(gauge_data),
                newest_observation=max(observed) if observed else None,
                oldest_observation=min(observed) if observed else None,
            )

        reasons = []
        if "noaa_nwps_gauges" in self._source_errors:
            reasons.append(f"noaa_nwps_gauges: {self._source_errors['noaa_nwps_gauges']}")
        elif not gauges:
            self._fail(
                "noaa_nwps_gauges",
                f"no_coverage: no NWPS gauge within {GAUGE_RADIUS_MILES:g} miles",
            )
            reasons.append(f"noaa_nwps_gauges: {self._source_errors['noaa_nwps_gauges']}")
        elif not polled:
            listed = Counter(str(g.get("listed_category")) for g in gauges)
            detail = ", ".join(f"{name}: {count}" for name, count in sorted(listed.items()))
            self._fail(
                "noaa_nwps_gauge_status",
                f"0 of {len(gauges)} nearby gauges report a flood category ({detail})",
            )
            reasons.append(
                f"noaa_nwps_gauge_status: {self._source_errors['noaa_nwps_gauge_status']}"
            )
        elif not gauge_data:
            detail = "; ".join(self._gauge_failures[:GAUGES_TO_POLL]) or "no readable status"
            self._fail(
                "noaa_nwps_gauge_status",
                f"0 of {len(polled)} nearby gauges readable ({detail})",
            )
            reasons.append(
                f"noaa_nwps_gauge_status: {self._source_errors['noaa_nwps_gauge_status']}"
            )
        else:
            # At least one gauge was read; per-gauge failures are detail, not a source failure.
            self._source_errors.pop("noaa_nwps_gauge_status", None)
        if reasons:
            flood_status = "unavailable"
            flood_score = None
        source_errors, source_details = self._sources(flood_sources)

        return {
            "status": "unavailable" if reasons else "ok",
            "unavailable_reasons": reasons,
            "source_errors": source_errors,
            "source_details": source_details,
            "gauges_polled": len(polled),
            "gauges_readable": len(gauge_data),
            "gauge_failures": list(self._gauge_failures),
            "evidence_tier": "estimated",
            "flood_status": flood_status,
            "flood_score": flood_score,
            "risk": "unknown" if reasons else self._score_to_risk(flood_score),
            "nearby_gauges": len(gauges),
            "gauge_readings": gauge_data,
            "data_source": "NOAA National Water Prediction Service",
            "location": {"lat": lat, "lon": lon},
            "methodology": {
                "evidence_tier": "estimated",
                "note": "Flood status is the worst current observed flood category among the "
                f"nearest NOAA gauges within {GAUGE_RADIUS_MILES:g} miles that report one. "
                "It is a public risk estimate, not a parcel-specific engineering assessment.",
            },
        }

    def _get_usdm_status(self, *, lat: float, lon: float) -> dict:
        """Query the US Drought Monitor county statistics for the point's county."""
        source = "usdm_drought"
        unknown = {"level": None, "trend": "unknown"}
        county, error = lookup_county(self._client, lat=lat, lon=lon)
        if county is None:
            self._fail("census_county_lookup", str(error))
            self._fail(source, f"county_lookup_failed: {error}")
            return unknown
        self._read("census_county_lookup", records=1, newest_observation=None, county=county)

        try:
            today = self._now().date()
            start = today - timedelta(days=USDM_LOOKBACK_DAYS)
            resp = self._client.get(
                f"{DROUGHT_BASE}/CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent",
                params={
                    "aoi": county["fips"],
                    "startdate": f"{start.month}/{start.day}/{start.year}",
                    "enddate": f"{today.month}/{today.day}/{today.year}",
                    "statisticsType": "1",
                },
                headers={"Accept": "application/json"},
            )
            if resp.status_code != 200:
                self._fail(source, f"http_{resp.status_code}")
                return unknown
            data = resp.json()
            if not isinstance(data, list) or not data:
                # A 200 with no county record is drift or no coverage, not "No drought".
                self._fail(source, "schema_drift: empty or non-list payload")
                return unknown

            weeks = []
            for entry in data:
                map_date = _parse_time(entry.get("mapDate")) if isinstance(entry, dict) else None
                if map_date is None:
                    self._fail(source, "schema_drift: entry without a readable 'mapDate'")
                    return unknown
                weeks.append((map_date, entry))
            weeks.sort(key=lambda item: item[0], reverse=True)
            map_date, entry = weeks[0]

            if str(entry.get("fips")).zfill(5) != county["fips"]:
                self._fail(source, f"schema_drift: record is not for county {county['fips']}")
                return unknown
            percents = self._usdm_percents(entry)
            if percents is None:
                return unknown
            age_days = (today - map_date.date()).days
            if age_days > USDM_MAX_MAP_AGE_DAYS:
                self._fail(
                    source,
                    f"stale: newest map {map_date.date().isoformat()} is {age_days} days old",
                )
                return unknown

            level = "None"
            for name in ("D4", "D3", "D2", "D1", "D0"):
                if percents[name.lower()] > 0:
                    level = name
                    break

            trend = "unknown"
            if len(weeks) > 1:
                previous = self._usdm_percents(weeks[1][1], record_failure=False)
                if previous is not None:
                    now_sum = sum(percents[k] for k in USDM_KEYS[1:])
                    then_sum = sum(previous[k] for k in USDM_KEYS[1:])
                    if now_sum > then_sum + 1:
                        trend = "worsening"
                    elif now_sum < then_sum - 1:
                        trend = "improving"
                    else:
                        trend = "stable"

            self._read(
                source,
                records=len(weeks),
                newest_observation=map_date.date().isoformat(),
                county_fips=county["fips"],
                county_name=county["name"],
            )
            return {
                "level": level,
                "trend": trend,
                "map_date": map_date.date().isoformat(),
                "county": county,
                "area_percent": percents,
            }
        except (httpx.HTTPError, ValueError, KeyError, IndexError, AttributeError, TypeError) as exc:
            self._fail(source, type(exc).__name__)
        return unknown

    def _usdm_percents(self, entry: dict, *, record_failure: bool = True) -> dict | None:
        """Read the cumulative percent-of-area values (none, d0..d4) from one weekly record.

        With ``statisticsType=1`` each dN is the share of the county at level N *or worse*,
        so ``none + d0`` must be 100. A record that does not satisfy that is not one this
        client understands, and "all zeros" is not accepted as "No drought".
        """
        values = {key: entry.get(key) for key in USDM_KEYS}
        problem = None
        for key, value in values.items():
            if not _is_number(value) or not 0 <= value <= 100.5:
                problem = f"schema_drift: missing or non-numeric {key!r} percentage"
                break
        if problem is None and abs(values["none"] + values["d0"] - 100) > 1.0:
            problem = "schema_drift: 'none' and 'd0' percentages do not sum to 100"
        if problem is not None:
            if record_failure:
                self._fail("usdm_drought", problem)
            return None
        return {key: float(value) for key, value in values.items()}

    def _find_nearby_gauges(self, *, lat: float, lon: float) -> list[dict]:
        """Find NOAA NWPS stream gauges within ``GAUGE_RADIUS_MILES``, nearest first."""
        source = "noaa_nwps_gauges"
        try:
            xmin, ymin, xmax, ymax = bounding_box(lat, lon, GAUGE_RADIUS_MILES)
            resp = self._client.get(
                f"{NWPS_BASE}/gauges",
                params={
                    "bbox.xmin": f"{xmin:.5f}",
                    "bbox.ymin": f"{ymin:.5f}",
                    "bbox.xmax": f"{xmax:.5f}",
                    "bbox.ymax": f"{ymax:.5f}",
                    "srid": "EPSG_4326",
                },
            )
            if resp.status_code != 200:
                self._fail(source, f"http_{resp.status_code}")
                return []
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("gauges"), list):
                self._fail(source, "schema_drift: no 'gauges' list")
                return []
            nearby = []
            for g in data["gauges"]:
                if (
                    not isinstance(g, dict)
                    or not isinstance(g.get("lid"), str)
                    or not g["lid"]
                    or not _is_number(g.get("latitude"))
                    or not _is_number(g.get("longitude"))
                ):
                    self._fail(source, "schema_drift: gauge without 'lid', 'latitude', 'longitude'")
                    return []
                distance = haversine_miles(lat, lon, g["latitude"], g["longitude"])
                if distance > GAUGE_RADIUS_MILES:
                    continue
                status = g.get("status") if isinstance(g.get("status"), dict) else {}
                observed = status.get("observed") if isinstance(status.get("observed"), dict) else {}
                nearby.append(
                    {
                        "id": g["lid"],
                        "name": g.get("name", ""),
                        "river": "",
                        "distance_miles": round(distance, 1),
                        "listed_category": observed.get("floodCategory"),
                    }
                )
            nearby.sort(key=lambda item: item["distance_miles"])
            self._read(
                source,
                records=len(nearby),
                newest_observation=None,
                listed_in_bounding_box=len(data["gauges"]),
                radius_miles=GAUGE_RADIUS_MILES,
            )
            return nearby
        except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
            self._fail(source, type(exc).__name__)
        return []

    def _gauge_failed(self, gauge_id: str, reason: str) -> None:
        self._gauge_failures.append(f"{gauge_id}: {reason}")
        self._fail("noaa_nwps_gauge_status", reason)

    def _get_gauge_status(self, gauge_id: str) -> dict | None:
        """Get the current observed flood category of one NWPS gauge.

        Returns ``None`` (and records why) unless the gauge reports a recognised flood
        category from a current observation.
        """
        try:
            resp = self._client.get(f"{NWPS_BASE}/gauges/{gauge_id}")
            if resp.status_code != 200:
                self._gauge_failed(gauge_id, f"http_{resp.status_code}")
                return None
            data = resp.json()
            status = data.get("status") if isinstance(data, dict) else None
            observed = status.get("observed") if isinstance(status, dict) else None
            category = observed.get("floodCategory") if isinstance(observed, dict) else None
            if not isinstance(category, str) or not category:
                self._gauge_failed(gauge_id, "schema_drift: no 'status.observed.floodCategory'")
                return None
            category = category.lower().replace(" ", "_")
            if category in UNREADABLE_FLOOD_CATEGORIES:
                self._gauge_failed(gauge_id, category)
                return None
            if category not in FLOOD_SCORES:
                self._gauge_failed(gauge_id, f"schema_drift: unknown flood category {category!r}")
                return None
            observed_at = _parse_time(observed.get("validTime"))
            if observed_at is None or observed_at.year < 1900:
                self._gauge_failed(gauge_id, "schema_drift: no readable observation time")
                return None
            age_hours = (self._now() - observed_at).total_seconds() / 3600
            if age_hours > GAUGE_MAX_OBSERVATION_AGE_HOURS:
                self._gauge_failed(gauge_id, f"stale_observation: {age_hours:.0f} hours old")
                return None

            forecast = status.get("forecast") if isinstance(status.get("forecast"), dict) else {}
            forecast_category = forecast.get("floodCategory")
            if isinstance(forecast_category, str):
                forecast_category = forecast_category.lower().replace(" ", "_")
            if forecast_category not in FLOOD_SCORES:
                forecast_category = None
            return {
                "gauge_id": gauge_id,
                "flood_category": category,
                "forecast_category": forecast_category,
                "current_level_ft": self._stage_ft(observed),
                "forecast_level_ft": self._stage_ft(forecast) if forecast_category else None,
                "observed_at": observed_at.isoformat().replace("+00:00", "Z"),
                "trend": "unknown",
            }
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError) as exc:
            self._gauge_failed(gauge_id, type(exc).__name__)
        return None

    @staticmethod
    def _stage_ft(reading: dict) -> float | None:
        """Return the primary reading in feet, or ``None`` for NWPS's -999 'no data' value."""
        value = reading.get("primary")
        if not _is_number(value) or value <= -999 or reading.get("primaryUnit") != "ft":
            return None
        return float(value)

    def _get_precipitation_status(self, *, lat: float, lon: float) -> dict:
        """Get precipitation data. Returns basic info; detailed needs CDO API key."""
        return {
            "note": "Detailed precipitation requires NOAA CDO API key (free registration)",
            "source": "ncei.noaa.gov/cdo-web",
        }

    @staticmethod
    def _score_to_risk(score: int) -> str:
        if score >= 80:
            return "critical"
        if score >= 60:
            return "high"
        if score >= 40:
            return "moderate"
        if score >= 20:
            return "low"
        return "minimal"

    def close(self) -> None:
        self._client.close()
