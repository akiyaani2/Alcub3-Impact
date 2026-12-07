"""Water quality data from USGS, EPA, and Water Quality Portal."""

from __future__ import annotations

import csv
import io
from datetime import date

import httpx

from waterwatch.geo import lookup_county

# Water Quality Portal (USGS / EPA / NWQMC). Stations are requested as GeoJSON and
# results as CSV: the legacy "/data" services do not serve JSON for results.
# Docs: https://www.waterqualitydata.us/webservices_documentation/
# Known limit: the portal states that USGS data added since 2024-03-11 is only in its
# WQX 3.0 ("/wqx3", beta) profiles, so results read here from 2024 onward are in practice
# the EPA WQX (STORET) submissions of states, tribes and other organisations. The 3.0
# profiles use different column names and are not read by this client yet.
WQP_BASE = "https://www.waterqualitydata.us"
# EPA ECHO Safe Drinking Water Act REST services. The search is keyed by county FIPS
# (there is no latitude/longitude filter) and is two-step: get_systems returns a QueryID,
# get_qid returns the water-system rows.
# Docs: https://echo.epa.gov/tools/web-services/facility-search-drinking-water
ECHO_BASE = "https://echodata.epa.gov/echo"
# USGS Water Services — real-time monitoring stations
USGS_BASE = "https://waterservices.usgs.gov/nwis"

# Common contaminants to check (EPA regulated)
PRIORITY_CONTAMINANTS = [
    "Arsenic",
    "Lead",
    "Nitrate",
    "PFOS",
    "PFOA",
    "Chromium",
    "Uranium",
    "Radium-226",
    "Fluoride",
    "Copper",
]

# The Water Quality Portal rejects the whole query (HTTP 400) if any characteristicName
# is not in its enumerated list, and "PFOS" / "PFOA" are not. These are the portal's own
# names for each priority contaminant, checked against
# https://www.waterqualitydata.us/Codes/characteristicname on 2026-12-02.
WQP_CHARACTERISTIC_NAMES = {
    "Arsenic": ("Arsenic",),
    "Lead": ("Lead",),
    "Nitrate": ("Nitrate",),
    "PFOS": (
        "Perfluorooctanesulfonate",
        "Perfluorooctane sulfonic acid",
        "Perfluorooctanesulfonate (PFOS)",
    ),
    "PFOA": (
        "Perfluorooctanoic acid",
        "PFOA ion",
        "Perfluorooctanoate (anionic form)",
    ),
    "Chromium": ("Chromium",),
    "Uranium": ("Uranium",),
    "Radium-226": ("Radium-226",),
    "Fluoride": ("Fluoride",),
    "Copper": ("Copper",),
}

# Earliest sample date requested from the portal (MM-DD-YYYY).
WQP_RESULT_START_DATE = "01-01-2024"
# Columns the result CSV must carry for a row to be screened.
WQP_RESULT_REQUIRED_COLUMNS = (
    "CharacteristicName",
    "ResultMeasureValue",
    "ResultMeasure/MeasureUnitCode",
    "ActivityStartDate",
)
# All result rows are screened; only the newest ones are echoed in the payload.
RESULT_PAYLOAD_LIMIT = 50

# ECHO result columns requested with qcolumns (IDs from sdw_rest_services.metadata):
# PWSName, PWSId, CountiesServed, PWSTypeCode, PopulationServedCount, PWSActivityCode,
# SeriousViolator, HealthFlag, MrFlag, PnFlag, OtherFlag, RulesVio,
# SDWAContaminantsInCurViol, FIPSCodes, SNC, CurrVioFlag.
ECHO_QCOLUMNS = "1,2,6,10,14,15,21,22,23,24,25,28,43,48,49,57"
ECHO_MAX_PAGES = 25

# Thresholds are used here as public screening guidance, not as a substitute for direct
# utility notices, lab tests, or a full regulatory compliance determination.
CONTAMINANT_THRESHOLDS = {
    "Arsenic": {"value": 10.0, "unit": "ug/L", "basis": "EPA MCL"},
    "Lead": {"value": 15.0, "unit": "ug/L", "basis": "EPA action level"},
    "Nitrate": {"value": 10.0, "unit": "mg/L", "basis": "EPA MCL as N"},
    "PFOS": {"value": 4.0, "unit": "ng/L", "basis": "EPA MCL"},
    "PFOA": {"value": 4.0, "unit": "ng/L", "basis": "EPA MCL"},
    "Chromium": {"value": 100.0, "unit": "ug/L", "basis": "EPA MCL (total chromium)"},
    "Uranium": {"value": 30.0, "unit": "ug/L", "basis": "EPA MCL"},
    "Radium-226": {
        "value": 5.0,
        "unit": "pCi/L",
        "basis": "EPA combined radium screening threshold",
    },
    "Fluoride": {"value": 4.0, "unit": "mg/L", "basis": "EPA MCL"},
    "Copper": {"value": 1.3, "unit": "mg/L", "basis": "EPA action level"},
}

CONTAMINANT_ALIASES = {
    "Arsenic": ("arsenic",),
    "Lead": ("lead",),
    "Nitrate": ("nitrate", "nitrate as n", "nitrite+nitrate"),
    "PFOS": (
        "pfos",
        "perfluorooctane sulfonate",
        "perfluorooctanesulfonate",
        "perfluorooctane sulfonic acid",
    ),
    "PFOA": ("pfoa", "perfluorooctanoic acid", "perfluorooctanoate"),
    "Chromium": ("chromium",),
    "Uranium": ("uranium",),
    "Radium-226": ("radium-226", "radium 226", "radium,226"),
    "Fluoride": ("fluoride",),
    "Copper": ("copper",),
}

UNIT_FACTORS_TO_NG_L = {
    "mg/l": 1_000_000.0,
    "mg/l as n": 1_000_000.0,
    "mg/l as nitrogen": 1_000_000.0,
    "ug/l": 1_000.0,
    "µg/l": 1_000.0,
    "ng/l": 1.0,
    "ppt": 1.0,
}

UNIT_FACTORS_TO_PCI_L = {
    "pci/l": 1.0,
    "pci l-1": 1.0,
}


def _normalize_text(value: str) -> str:
    return " ".join(value.lower().replace("_", " ").split())


def _canonical_contaminant_name(name: str) -> str:
    normalized = _normalize_text(name)
    for canonical, aliases in CONTAMINANT_ALIASES.items():
        if any(alias in normalized for alias in aliases):
            return canonical
    return name


def _normalize_unit(unit: str) -> str:
    normalized = _normalize_text(unit)
    return (
        normalized.replace("micrograms per liter", "ug/l")
        .replace("milligrams per liter", "mg/l")
        .replace("nanograms per liter", "ng/l")
        .replace("picocuries per liter", "pci/l")
        .replace("μ", "µ")
    )


def _convert_value(value: float, *, source_unit: str, target_unit: str) -> float | None:
    source = _normalize_unit(source_unit)
    target = _normalize_unit(target_unit)

    if target in UNIT_FACTORS_TO_NG_L:
        source_factor = UNIT_FACTORS_TO_NG_L.get(source)
        target_factor = UNIT_FACTORS_TO_NG_L.get(target)
        if source_factor is None or target_factor is None:
            return None
        return value * source_factor / target_factor

    if target == "pci/l":
        factor = UNIT_FACTORS_TO_PCI_L.get(source)
        if factor is None:
            return None
        return value * factor

    return None


def _strict_int(value: object) -> int | None:
    """Parse an integer the way ECHO sends them ("384"); ``None`` if it is not one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _iso_date(value: object) -> str | None:
    """Return ``value`` if it is a YYYY-MM-DD date, else ``None``."""
    if not isinstance(value, str):
        return None
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return None
    return value[:10]


class WaterQualityClient:
    """Fetches water quality data from federal APIs."""

    # Sources whose failure makes the quality score unknowable. Station discovery is
    # reported but not scored, so its failure is surfaced without forcing abstention.
    # The county lookup is not scored itself, but ECHO cannot be queried without it, so
    # its failure is also recorded against ``epa_echo_violations``.
    SCORED_SOURCES = ("epa_echo_violations", "usgs_wqp_results")

    def __init__(self, timeout: float = 30.0) -> None:
        self._client = httpx.Client(timeout=timeout)
        self._source_errors: dict[str, str] = {}
        self._source_details: dict[str, dict] = {}

    def _fail(self, source: str, reason: str) -> None:
        """Record that a source could not be read, so callers never mistake it for 'clean'."""
        self._source_errors[source] = reason

    def _read(self, source: str, **details: object) -> None:
        """Record what a source that *was* read returned (row counts, newest sample date)."""
        self._source_details[source] = details

    def get_quality(self, *, lat: float, lon: float, radius_miles: float = 25) -> dict:
        """Get water quality summary for a location.

        Fails closed: if a scored source errors, times out, or returns a payload this
        client no longer understands, ``quality_score`` is ``None`` and ``status`` is
        ``"unavailable"`` with the reasons listed. An unreadable source is never scored
        as "no violations found".

        Every result row the portal returns is screened against the thresholds.
        ``contaminants_detected`` echoes only the newest ``RESULT_PAYLOAD_LIMIT`` rows;
        ``results_screened`` is the number actually screened.
        """
        self._source_errors = {}
        self._source_details = {}
        stations = self._find_stations(lat=lat, lon=lon, radius_miles=radius_miles)
        violations = self._get_violations(lat=lat, lon=lon)
        contaminants = self._get_recent_results(lat=lat, lon=lon, radius_miles=radius_miles)
        source_errors = dict(self._source_errors)
        blocking = {s: r for s, r in source_errors.items() if s in self.SCORED_SOURCES}

        violation_count = len(violations)
        contaminant_flags = [c for c in contaminants if c.get("exceeds_limit")]

        if blocking:
            quality_grade = "unavailable"
            quality_score = None
        elif violation_count == 0 and len(contaminant_flags) == 0:
            quality_grade = "good"
            quality_score = 85
        elif violation_count <= 2 and len(contaminant_flags) <= 1:
            quality_grade = "fair"
            quality_score = 60
        else:
            quality_grade = "poor"
            quality_score = max(10, 60 - violation_count * 10 - len(contaminant_flags) * 5)

        return {
            "status": "unavailable" if blocking else "ok",
            "unavailable_reasons": [f"{s}: {r}" for s, r in sorted(blocking.items())],
            "source_errors": source_errors,
            "source_details": dict(self._source_details),
            "evidence_tier": "measured",
            "quality_score": quality_score,
            "quality_grade": quality_grade,
            "monitoring_stations": len(stations),
            "violations": violations,
            "violation_count": violation_count,
            "results_screened": len(contaminants),
            "contaminants_detected": contaminants[:RESULT_PAYLOAD_LIMIT],
            "contaminants_exceeding_limits": contaminant_flags,
            "pfas_risk": self._assess_pfas_risk(contaminants),
            "data_sources": ["USGS Water Quality Portal", "EPA ECHO"],
            "location": {"lat": lat, "lon": lon, "radius_miles": radius_miles},
            "methodology": {
                "evidence_tier": "measured",
                "comparison_tier": "estimated",
                "note": "Quality inputs are public measured records. Threshold screening is a "
                "derived estimate for public triage, not a full compliance determination. "
                "Drinking-water violations are read for the active community water systems "
                "of the county containing the point, not for one utility's service area; "
                "portal samples are ambient water within the search radius, not tap water.",
            },
        }

    def _find_stations(self, *, lat: float, lon: float, radius_miles: float) -> list[dict]:
        """Find Water Quality Portal monitoring stations near a location (GeoJSON)."""
        source = "usgs_wqp_stations"
        try:
            resp = self._client.get(
                f"{WQP_BASE}/data/Station/search",
                params={
                    "lat": str(lat),
                    "long": str(lon),
                    "within": str(radius_miles),
                    "siteType": "Well;Spring;Stream;Lake, Reservoir, Impoundment",
                    "mimeType": "geojson",
                    "sorted": "no",
                    "minresults": "1",
                    "providers": "NWIS;STORET",
                },
            )
            if resp.status_code != 200:
                self._fail(source, f"http_{resp.status_code}")
                return []
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("features"), list):
                self._fail(source, "schema_drift: no 'features' list")
                return []
            stations = []
            for feature in data["features"]:
                props = feature.get("properties") if isinstance(feature, dict) else None
                station_id = (
                    props.get("MonitoringLocationIdentifier") if isinstance(props, dict) else None
                )
                if not isinstance(station_id, str) or not station_id:
                    self._fail(
                        source,
                        "schema_drift: feature without 'properties.MonitoringLocationIdentifier'",
                    )
                    return []
                stations.append(
                    {
                        "id": station_id,
                        "name": props.get("MonitoringLocationName", ""),
                        "type": props.get("MonitoringLocationTypeName", ""),
                        "org": props.get("OrganizationFormalName", ""),
                    }
                )
            self._read(source, records=len(stations), newest_observation=None)
            return stations
        except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
            self._fail(source, type(exc).__name__)
        return []

    def _get_violations(self, *, lat: float, lon: float) -> list[dict]:
        """Get current SDWA violations for the county's active community water systems.

        ECHO's drinking-water search has no coordinate filter, so the point is first
        resolved to a county FIPS. Returns one entry per system that ECHO flags as
        currently in violation (``CurrVioFlag == "1"``). An empty list is returned as
        "no current violations" only when every system row was read and each one
        positively carries ``CurrVioFlag == "0"``; anything else fails closed.
        """
        source = "epa_echo_violations"
        county, error = lookup_county(self._client, lat=lat, lon=lon)
        if county is None:
            self._fail("census_county_lookup", str(error))
            self._fail(source, f"county_lookup_failed: {error}")
            return []
        self._read("census_county_lookup", records=1, newest_observation=None, county=county)

        try:
            systems, version = self._fetch_echo_systems(county["fips"])
            if systems is None:
                return []
            violations = [
                self._violation_from_system(row) for row in systems if row["CurrVioFlag"] == "1"
            ]
            self._read(
                source,
                records=len(systems),
                newest_observation=None,
                county_fips=county["fips"],
                county_name=county["name"],
                system_scope="active community water systems (CWS) serving the county",
                systems_checked=len(systems),
                systems_with_current_violation=len(violations),
                echo_version=version,
            )
            return violations
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError) as exc:
            self._fail(source, type(exc).__name__)
        return []

    def _fetch_echo_systems(self, county_fips: str) -> tuple[list | None, str | None]:
        """Run the two-step ECHO query. Returns ``(rows, version)`` or ``(None, None)``.

        Rows are returned only if every system the summary counted was read exactly once,
        each row says ``CurrVioFlag`` 0 or 1, and the number in violation matches the
        summary's own count.
        """
        source = "epa_echo_violations"
        resp = self._client.get(
            f"{ECHO_BASE}/sdw_rest_services.get_systems",
            params={
                "output": "JSON",
                "p_fips": county_fips,
                "p_act": "Y",
                "p_systyp": "CWS",
                "qcolumns": ECHO_QCOLUMNS,
            },
        )
        summary = self._echo_results(resp, step="get_systems")
        if summary is None:
            return None, None
        expected = _strict_int(summary.get("QueryRows"))
        query_id = summary.get("QueryID")
        if expected is None or expected < 0 or not query_id:
            self._fail(source, "schema_drift: get_systems without QueryRows and QueryID")
            return None, None
        if expected == 0:
            # No systems listed is "nothing to read", not "nothing in violation".
            self._fail(
                source,
                f"no_coverage: ECHO lists no active community water systems for county {county_fips}",
            )
            return None, None

        rows: list = []
        for page in range(1, ECHO_MAX_PAGES + 1):
            resp = self._client.get(
                f"{ECHO_BASE}/sdw_rest_services.get_qid",
                params={
                    "output": "JSON",
                    "qid": str(query_id),
                    "qcolumns": ECHO_QCOLUMNS,
                    "pageno": str(page),
                },
            )
            results = self._echo_results(resp, step="get_qid")
            if results is None:
                return None, None
            page_rows = results.get("WaterSystems")
            if not isinstance(page_rows, list):
                self._fail(source, "schema_drift: get_qid without 'Results.WaterSystems' list")
                return None, None
            rows.extend(page_rows)
            if len(rows) >= expected or not page_rows:
                break
        if len(rows) != expected:
            self._fail(source, f"incomplete: read {len(rows)} of {expected} water systems")
            return None, None

        seen_ids = set()
        for row in rows:
            flag = row.get("CurrVioFlag") if isinstance(row, dict) else None
            flag = str(flag).strip() if isinstance(flag, (str, int)) else None
            if not isinstance(row, dict) or not row.get("PWSId") or flag not in ("0", "1"):
                # A row that does not say whether the system is in violation is drift,
                # not a clean system.
                self._fail(source, "schema_drift: system row without PWSId and CurrVioFlag 0/1")
                return None, None
            row["CurrVioFlag"] = flag
            seen_ids.add(row["PWSId"])
        if len(seen_ids) != len(rows):
            self._fail(source, "incomplete: the same water system was returned more than once")
            return None, None

        in_violation = sum(1 for row in rows if row["CurrVioFlag"] == "1")
        reported = _strict_int(summary.get("CVRows"))
        if reported is not None and reported != in_violation:
            self._fail(
                source,
                f"inconsistent: ECHO summary reports {reported} systems in current violation, "
                f"rows show {in_violation}",
            )
            return None, None
        version = summary.get("Version")
        return rows, version if isinstance(version, str) else None

    def _echo_results(self, resp: httpx.Response, *, step: str) -> dict | None:
        """Validate an ECHO envelope. ECHO reports errors inside an HTTP 200."""
        source = "epa_echo_violations"
        if resp.status_code != 200:
            self._fail(source, f"{step}: http_{resp.status_code}")
            return None
        data = resp.json()
        results = data.get("Results") if isinstance(data, dict) else None
        if not isinstance(results, dict):
            self._fail(source, f"schema_drift: {step} without 'Results' object")
            return None
        if "Error" in results:
            error = results["Error"]
            message = error.get("ErrorMessage") if isinstance(error, dict) else error
            self._fail(source, f"echo_error: {step}: {str(message)[:160]}")
            return None
        return results

    @staticmethod
    def _violation_from_system(row: dict) -> dict:
        kinds = [
            label
            for key, label in (
                ("HealthFlag", "Health-based"),
                ("MrFlag", "Monitoring and reporting"),
                ("PnFlag", "Public notice"),
                ("OtherFlag", "Other"),
            )
            if str(row.get(key, "")).strip().lower() == "yes"
        ]
        return {
            "system_name": row.get("PWSName", ""),
            "pwsid": row.get("PWSId", ""),
            "violation_type": "; ".join(kinds) if kinds else "Unresolved violation",
            "contaminant": row.get("SDWAContaminantsInCurViol") or "",
            # The systems search does not expose a compliance period per violation.
            "compliance_period": None,
            "compliance_status": row.get("SNC") or "",
            "serious_violator": str(row.get("SeriousViolator", "")).strip().lower() == "yes",
            "population_served": _strict_int(row.get("PopulationServedCount")),
            "rules_in_violation": _strict_int(row.get("RulesVio")),
        }

    def _get_recent_results(
        self, *, lat: float, lon: float, radius_miles: float
    ) -> list[dict]:
        """Get recent water-sample results from the Water Quality Portal (CSV).

        Returns every row, newest first. An empty list means the portal positively
        reported zero matching results (``Total-Result-Count: 0`` with a well-formed
        header row); a body that is not the expected CSV, or one that carries fewer rows
        than the portal says it sent, fails closed.
        """
        source = "usgs_wqp_results"
        names = [n for canonical in PRIORITY_CONTAMINANTS for n in WQP_CHARACTERISTIC_NAMES[canonical]]
        try:
            resp = self._client.get(
                f"{WQP_BASE}/data/Result/search",
                params={
                    "lat": str(lat),
                    "long": str(lon),
                    "within": str(min(radius_miles, 10)),
                    "characteristicName": ";".join(names),
                    "sampleMedia": "Water",
                    "startDateLo": WQP_RESULT_START_DATE,
                    "mimeType": "csv",
                    "sorted": "no",
                },
            )
            if resp.status_code != 200:
                self._fail(source, f"http_{resp.status_code}")
                return []
            reader = csv.DictReader(io.StringIO(resp.text))
            columns = reader.fieldnames or []
            missing = [c for c in WQP_RESULT_REQUIRED_COLUMNS if c not in columns]
            if missing:
                self._fail(source, f"schema_drift: result CSV without column {missing[0]!r}")
                return []
            rows = list(reader)
            expected = _strict_int(resp.headers.get("Total-Result-Count"))
            if expected is None:
                self._fail(source, "schema_drift: no 'Total-Result-Count' header")
                return []
            if expected != len(rows):
                self._fail(source, f"incomplete: parsed {len(rows)} of {expected} result rows")
                return []

            results = []
            for row in rows:
                value = row.get("ResultMeasureValue") or ""
                try:
                    numeric_val = float(value) if value else None
                except (ValueError, TypeError):
                    numeric_val = None
                result = self._annotate_contaminant_result(
                    contaminant=row.get("CharacteristicName") or "",
                    value=numeric_val,
                    unit=row.get("ResultMeasure/MeasureUnitCode") or "",
                    date=row.get("ActivityStartDate") or "",
                )
                result["station_id"] = row.get("MonitoringLocationIdentifier") or ""
                result["detection_condition"] = row.get("ResultDetectionConditionText") or ""
                result["sample_fraction"] = row.get("ResultSampleFractionText") or ""
                result["activity_type"] = row.get("ActivityTypeCode") or ""
                results.append(result)
            results.sort(key=lambda r: r["date"], reverse=True)
            dates = [d for d in (_iso_date(r["date"]) for r in results) if d]
            self._read(
                source,
                records=len(results),
                newest_observation=max(dates) if dates else None,
                oldest_observation=min(dates) if dates else None,
                requested_since=WQP_RESULT_START_DATE,
            )
            return results
        except (httpx.HTTPError, ValueError, csv.Error, AttributeError, TypeError) as exc:
            self._fail(source, type(exc).__name__)
        return []

    def _annotate_contaminant_result(
        self, *, contaminant: str, value: float | None, unit: str, date: str
    ) -> dict:
        canonical = _canonical_contaminant_name(contaminant)
        threshold = CONTAMINANT_THRESHOLDS.get(canonical)

        result = {
            "contaminant": contaminant,
            "canonical_contaminant": canonical,
            "value": value,
            "unit": unit,
            "date": date,
            "comparison_supported": False,
            "exceeds_limit": False,
            "threshold_value": threshold["value"] if threshold else None,
            "threshold_unit": threshold["unit"] if threshold else None,
            "threshold_basis": threshold["basis"] if threshold else None,
            "normalized_value": None,
            "screening_note": (
                "Public screening threshold only; not a full regulatory compliance determination."
                if threshold
                else None
            ),
        }

        if threshold is None or value is None:
            return result

        normalized = _convert_value(value, source_unit=unit, target_unit=threshold["unit"])
        if normalized is None:
            return result

        result["comparison_supported"] = True
        result["normalized_value"] = round(normalized, 4)
        result["exceeds_limit"] = normalized > threshold["value"]
        return result

    def _assess_pfas_risk(self, contaminants: list[dict]) -> str:
        """Assess PFOS/PFOA screening status from the result rows that were read.

        ``no_data`` means no PFOS/PFOA rows at all; ``not_detected`` means rows exist but
        none reports a measured value (the portal lists non-detects without one).
        """
        pfas_found = [
            c for c in contaminants
            if _canonical_contaminant_name(
                str(c.get("canonical_contaminant") or c.get("contaminant") or "")
            ) in ("PFOS", "PFOA")
        ]
        if any(c.get("exceeds_limit") for c in pfas_found):
            return "elevated"
        if any(
            (isinstance(c.get("value"), (int, float)) and c["value"] > 0)
            or str(c.get("detection_condition", "")).lower().startswith("present")
            for c in pfas_found
        ):
            return "detected"
        if pfas_found:
            return "not_detected"
        return "no_data"

    def close(self) -> None:
        self._client.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
