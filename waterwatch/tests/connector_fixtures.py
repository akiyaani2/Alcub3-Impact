"""Recorded-shape fixtures for the federal connectors. No test touches the network.

The ``*_OK`` fixtures reproduce the shape of real responses captured from the live
services on 2026-12-03 UTC: envelopes, key names, value types and sentinel values are as
received. Row counts are cut down, and some identifiers and values are edited so that one
small payload exercises the branch under test (noted where it matters); they are not a
record of conditions at any place. Every ``*_DRIFTED`` fixture is the same payload with
one contract change of the kind these services have made or could make: a renamed key, a
moved field, or a different key casing. A drifted payload must make the component
abstain; it must never be read as "no violations", "no drought" or "no flooding".
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

# The moment the recordings were taken; tests pin the clients' clock to it.
NOW = datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)

# --- US Census geocoder: geographies/coordinates?layers=Counties -------------------------

CENSUS_OK = {
    "result": {
        "geographies": {
            "Counties": [
                {
                    "GEOID": "26049",
                    "CENTLAT": "+43.0215786",
                    "AREAWATER": 32740390,
                    "STATE": "26",
                    "BASENAME": "Genesee",
                    "LSADC": "06",
                    "FUNCSTAT": "A",
                    "NAME": "Genesee County",
                    "COUNTY": "049",
                }
            ]
        },
        "input": {
            "location": {"x": -83.6875, "y": 43.0125},
            "benchmark": {"benchmarkName": "Public_AR_Current"},
        },
    }
}
# Real response for a point in the open ocean: an empty "geographies" object.
CENSUS_NO_COUNTY = {"result": {"geographies": {}, "input": {"location": {"x": -60.0, "y": 30.0}}}}
# Drift: the layer key is renamed.
CENSUS_DRIFTED = {
    "result": {"geographies": {"County": [{"GEOID": "26049", "NAME": "Genesee County"}]}}
}

# --- Water Quality Portal: /data/Station/search?mimeType=geojson -------------------------

WQP_STATIONS_OK = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-83.5732790, 42.7669729]},
            "properties": {
                "ProviderName": "NWIS",
                "OrganizationIdentifier": "USGS-MI",
                "OrganizationFormalName": "USGS Michigan Water Science Center",
                "MonitoringLocationIdentifier": "USGS-04143700",
                "MonitoringLocationName": "SHIAWASSEE RIVER AT EAGLE RD NEAR DAVISBURG, MI",
                "MonitoringLocationTypeName": "Stream",
                "ResolvedMonitoringLocationTypeName": "Stream",
                "HUCEightDigitCode": "04080203",
                "activityCount": "2",
                "resultCount": "27",
                "StateName": "Michigan",
                "CountyName": "Oakland County",
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-83.5788348, 42.7716951]},
            "properties": {
                "ProviderName": "NWIS",
                "OrganizationIdentifier": "USGS-MI",
                "OrganizationFormalName": "USGS Michigan Water Science Center",
                "MonitoringLocationIdentifier": "USGS-04143701",
                "MonitoringLocationName": "SHIAWASSEE RIVER AT RATTALEE ROAD NR DAVISBURG, MI",
                "MonitoringLocationTypeName": "Stream",
                "activityCount": "8",
                "resultCount": "343",
            },
        },
    ],
}
# Drift: the station identifier is renamed (the portal's newer WQX 3.0 profiles use
# "Location_Identifier").
WQP_STATIONS_DRIFTED = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-83.5732790, 42.7669729]},
            "properties": {"Location_Identifier": "USGS-04143700", "Location_Type": "Stream"},
        }
    ],
}

# --- Water Quality Portal: /data/Result/search?mimeType=csv ------------------------------

# The full header row of the legacy result profile, in the order the portal sends it.
WQP_RESULT_COLUMNS = [
    "OrganizationIdentifier", "OrganizationFormalName", "ActivityIdentifier",
    "ActivityTypeCode", "ActivityMediaName", "ActivityMediaSubdivisionName",
    "ActivityStartDate", "ActivityStartTime/Time", "ActivityStartTime/TimeZoneCode",
    "ActivityEndDate", "ActivityEndTime/Time", "ActivityEndTime/TimeZoneCode",
    "ActivityDepthHeightMeasure/MeasureValue", "ActivityDepthHeightMeasure/MeasureUnitCode",
    "ActivityDepthAltitudeReferencePointText", "ActivityTopDepthHeightMeasure/MeasureValue",
    "ActivityTopDepthHeightMeasure/MeasureUnitCode",
    "ActivityBottomDepthHeightMeasure/MeasureValue",
    "ActivityBottomDepthHeightMeasure/MeasureUnitCode", "ProjectIdentifier",
    "ActivityConductingOrganizationText", "MonitoringLocationIdentifier",
    "ActivityCommentText", "SampleAquifer", "HydrologicCondition", "HydrologicEvent",
    "SampleCollectionMethod/MethodIdentifier",
    "SampleCollectionMethod/MethodIdentifierContext", "SampleCollectionMethod/MethodName",
    "SampleCollectionEquipmentName", "ResultDetectionConditionText", "CharacteristicName",
    "ResultSampleFractionText", "ResultMeasureValue", "ResultMeasure/MeasureUnitCode",
    "MeasureQualifierCode", "ResultStatusIdentifier", "StatisticalBaseCode",
    "ResultValueTypeName", "ResultWeightBasisText", "ResultTimeBasisText",
    "ResultTemperatureBasisText", "ResultParticleSizeBasisText", "PrecisionValue",
    "ResultCommentText", "USGSPCode", "ResultDepthHeightMeasure/MeasureValue",
    "ResultDepthHeightMeasure/MeasureUnitCode", "ResultDepthAltitudeReferencePointText",
    "SubjectTaxonomicName", "SampleTissueAnatomyName",
    "ResultAnalyticalMethod/MethodIdentifier",
    "ResultAnalyticalMethod/MethodIdentifierContext", "ResultAnalyticalMethod/MethodName",
    "MethodDescriptionText", "LaboratoryName", "AnalysisStartDate",
    "ResultLaboratoryCommentText", "DetectionQuantitationLimitTypeName",
    "DetectionQuantitationLimitMeasure/MeasureValue",
    "DetectionQuantitationLimitMeasure/MeasureUnitCode", "PreparationStartDate",
    "ProviderName",
]

_WQP_COMMON = {
    "OrganizationIdentifier": "GLEC",
    "OrganizationFormalName": "Great Lakes Environmental Center",
    "ActivityTypeCode": "Sample-Routine",
    "ActivityMediaName": "Water",
    "ActivityStartDate": "2026-03-27",
    "ActivityStartTime/Time": "12:40:00",
    "ActivityStartTime/TimeZoneCode": "MST",
    "MonitoringLocationIdentifier": "GLEC-CGMEAUSGS",
    # A real comment field: commas inside quotes must not break row parsing.
    "ActivityCommentText": "Yes; Normal Flow | Max depth limited by anchor, strong winds",
    "ResultStatusIdentifier": "Final",
    "ResultValueTypeName": "Actual",
    "ProviderName": "STORET",
}
WQP_RESULT_ROWS_OK = [
    {
        **_WQP_COMMON,
        "ActivityIdentifier": "GLEC-CGMEAUSGS-2:20260327:1240:S:21.0",
        "CharacteristicName": "Arsenic",
        "ResultSampleFractionText": "Dissolved",
        "ResultMeasureValue": "2.0",
        "ResultMeasure/MeasureUnitCode": "ug/L",
    },
    {
        **_WQP_COMMON,
        "ActivityIdentifier": "GLEC-CGMEAUSGS-1:20260327:1240:PFAS:S:0.1",
        "ResultDetectionConditionText": "Not Detected",
        "CharacteristicName": "Perfluorooctanoic acid",
        "ResultMeasureValue": "ND",
        "ResultMeasure/MeasureUnitCode": "ng/L",
    },
    {
        **_WQP_COMMON,
        "ActivityIdentifier": "GLEC-CGMEAUSGS-1:20260327:1240:S:10.69",
        "ActivityStartDate": "2025-11-04",
        "ResultDetectionConditionText": "Not Detected",
        "CharacteristicName": "Lead",
        "ResultSampleFractionText": "Total",
        "ResultMeasureValue": "ND",
        "ResultMeasure/MeasureUnitCode": "ug/L",
    },
]
# A sample over the arsenic screening threshold (10 ug/L).
WQP_RESULT_ROW_EXCEEDANCE = {
    **_WQP_COMMON,
    "ActivityIdentifier": "GLEC-CGMEAUSGS-3:20260601:0900:S:1.0",
    "ActivityStartDate": "2026-06-01",
    "CharacteristicName": "Arsenic",
    "ResultSampleFractionText": "Total",
    "ResultMeasureValue": "20",
    "ResultMeasure/MeasureUnitCode": "ug/L",
}
# Drift: the header row of the portal's WQX 3.0 profile, which renames the columns this
# client reads ("Activity_StartDate" and "Result_Characteristic" are the real 3.0 names).
WQP_RESULT_COLUMNS_DRIFTED = [
    "Org_Identifier", "Org_FormalName", "Location_Identifier", "Activity_Media",
    "Activity_StartDate", "Result_Characteristic", "Result_Measure", "Result_MeasureUnit",
]
WQP_RESULT_ROWS_DRIFTED = [
    {
        "Org_Identifier": "GLEC",
        "Location_Identifier": "GLEC-CGMEAUSGS",
        "Activity_Media": "Water",
        "Activity_StartDate": "2026-03-27",
        "Result_Characteristic": "Arsenic",
        "Result_Measure": "20",
        "Result_MeasureUnit": "ug/L",
    }
]


def wqp_csv(rows: list[dict], columns: list[str] | None = None) -> str:
    """Render rows the way the portal does: a header row, then one line per result."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns or WQP_RESULT_COLUMNS, restval="")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


# --- EPA ECHO: sdw_rest_services.get_systems, then get_qid ------------------------------

ECHO_SYSTEMS_OK = {
    "Results": {
        "Message": "Success",
        "Version": "SDWA v2020-02-05 1500",
        "QueryRows": "2",
        "IndianCountryRows": "0",
        "SVRows": "0",
        "CVRows": "1",
        "V3Rows": "1",
        "FEARows": "0",
        "InfFEARows": "0",
        "INSPRows": "2",
        "BadSystemIDs": None,
        "QueryID": "245",
    }
}
ECHO_ROW_IN_VIOLATION = {
    "PWSName": "NEW YORK CITY SYSTEM",
    "PWSId": "NY7003493",
    "CountiesServed": "Bronx, Kings, New York, Queens, Richmond",
    "PWSTypeCode": "CWS",
    "PopulationServedCount": "8271000",
    "PWSActivityCode": "A",
    "SeriousViolator": "No",
    "HealthFlag": "Yes",
    "MrFlag": "No",
    "PnFlag": "No",
    "OtherFlag": "No",
    "RulesVio": "1",
    "SDWAContaminantsInCurViol": "0800=Long Term 2 Enhanced Surface Water Treatment Rule",
    "FIPSCodes": "36005, 36047, 36061, 36081, 36085",
    "SNC": "In Violation",
    "CurrVioFlag": "1",
}
# Constructed: the same columns as the recorded row, for a system with no current violation.
ECHO_ROW_CLEAN = {
    "PWSName": "EXAMPLE WATER DISTRICT",
    "PWSId": "NV0000001",
    "CountiesServed": "Clark",
    "PWSTypeCode": "CWS",
    "PopulationServedCount": "12000",
    "PWSActivityCode": "A",
    "SeriousViolator": "No",
    "HealthFlag": "No",
    "MrFlag": "No",
    "PnFlag": "No",
    "OtherFlag": "No",
    "RulesVio": "0",
    "SDWAContaminantsInCurViol": None,
    "FIPSCodes": "32003",
    "SNC": "No Violation",
    "CurrVioFlag": "0",
}
ECHO_ROW_CLEAN_2 = {**ECHO_ROW_CLEAN, "PWSName": "EXAMPLE MUTUAL WATER CO", "PWSId": "NV0000002"}
ECHO_QID_OK = {
    "Results": {
        "Message": "Working",
        "QueryRows": "2",
        "QueryID": "245",
        "PageNo": "1",
        "WaterSystems": [ECHO_ROW_IN_VIOLATION, ECHO_ROW_CLEAN],
    }
}
# Drift: the current-violation flag is renamed. Rows that no longer say whether a system
# is in violation must not be counted as clean systems.
ECHO_QID_DRIFTED = {
    "Results": {
        "Message": "Working",
        "QueryRows": "2",
        "QueryID": "245",
        "PageNo": "1",
        "WaterSystems": [
            {k: v for k, v in ECHO_ROW_IN_VIOLATION.items() if k != "CurrVioFlag"}
            | {"CurrentViolationFlag": "1"},
            {k: v for k, v in ECHO_ROW_CLEAN.items() if k != "CurrVioFlag"}
            | {"CurrentViolationFlag": "0"},
        ],
    }
}
# Real response when the search is not selective (ECHO ignores unknown parameters such as
# p_lat / p_long, so a coordinate-only query asks for every system in the country).
ECHO_ERROR = {
    "Results": {
        "Error": {
            "ErrorMessage": "Rows Returned would be 434757. Queryset Limit would be "
            "exceeded - please make search parameters more selective."
        }
    }
}


def echo_systems(*, query_rows: int, cv_rows: int | None) -> dict:
    results = dict(ECHO_SYSTEMS_OK["Results"], QueryRows=str(query_rows))
    if cv_rows is None:
        results.pop("CVRows")
    else:
        results["CVRows"] = str(cv_rows)
    return {"Results": results}


def echo_page(rows: list[dict], *, query_rows: int, page: int = 1) -> dict:
    return {
        "Results": {
            "Message": "Working",
            "QueryRows": str(query_rows),
            "QueryID": "245",
            "PageNo": str(page),
            "WaterSystems": rows,
        }
    }


# --- US Drought Monitor: CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent -----
# Two consecutive weekly records (percentages as recorded; county relabelled to match
# CENSUS_OK). With statisticsType=1 each dN is cumulative: the area at level N or worse.

USDM_OK = [
    {
        "mapDate": "2026-11-24T00:00:00",
        "fips": "26049",
        "county": "Genesee County",
        "state": "MI",
        "none": 34.70,
        "d0": 65.30,
        "d1": 0.00,
        "d2": 0.00,
        "d3": 0.00,
        "d4": 0.00,
        "validStart": "2026-11-24T00:00:00",
        "validEnd": "2026-11-30T23:59:59",
        "statisticFormatID": 1,
    },
    {
        "mapDate": "2026-11-17T00:00:00",
        "fips": "26049",
        "county": "Genesee County",
        "state": "MI",
        "none": 9.98,
        "d0": 90.02,
        "d1": 29.63,
        "d2": 0.00,
        "d3": 0.00,
        "d4": 0.00,
        "validStart": "2026-11-17T00:00:00",
        "validEnd": "2026-11-23T23:59:59",
        "statisticFormatID": 1,
    },
]
# Drift: upper-case category keys, the casing the pre-2026-12 client looked for. Reading
# these with the lower-case contract finds no drought percentages at all.
USDM_DRIFTED = [
    {
        "MapDate": "2026-11-24T00:00:00",
        "FIPS": "26049",
        "None": 0.0,
        "D0": 100.0,
        "D1": 100.0,
        "D2": 62.5,
        "D3": 0.0,
        "D4": 0.0,
    }
]


def usdm_week(*, map_date: str = "2026-11-24T00:00:00", fips: str = "26049", **percents) -> dict:
    """One weekly record with cumulative percentages; unspecified levels are zero."""
    values = {"d0": 0.0, "d1": 0.0, "d2": 0.0, "d3": 0.0, "d4": 0.0, **percents}
    values.setdefault("none", round(100.0 - values["d0"], 2))
    return {
        "mapDate": map_date,
        "fips": fips,
        "county": "Genesee County",
        "state": "MI",
        **values,
        "statisticFormatID": 1,
    }


# --- NOAA NWPS: /gauges?bbox...&srid=EPSG_4326 and /gauges/{lid} -------------------------

_NO_FORECAST = {
    "primary": -999,
    "primaryUnit": "",
    "secondary": -999,
    "secondaryUnit": "",
    "floodCategory": "fcst_not_current",
    "validTime": "0001-01-01T00:00:00Z",
}


def nwps_gauge(
    lid: str,
    *,
    lat: float,
    lon: float,
    category: str = "no_flooding",
    valid_time: str = "2026-12-03T03:00:00Z",
    stage: float = 3.9,
) -> dict:
    """One gauge as it appears in the list response."""
    readable = category not in ("out_of_service",)
    return {
        "lid": lid,
        "name": f"Test Creek near {lid}",
        "rfc": {"abbreviation": "NCRFC", "name": "North Central River Forecast Center"},
        "wfo": {"abbreviation": "DTX", "name": "White Lake"},
        "state": {"abbreviation": "MI", "name": "Michigan"},
        "latitude": lat,
        "longitude": lon,
        "pedts": {"observed": "HGIRG", "forecast": "HGIFF"},
        "status": {
            "observed": {
                "primary": stage if readable else -999,
                "primaryUnit": "ft" if readable else "",
                "secondary": 0.044 if readable else -999,
                "secondaryUnit": "kcfs" if readable else "",
                "floodCategory": category,
                "validTime": valid_time if readable else "0001-01-01T00:00:00Z",
            },
            "forecast": dict(_NO_FORECAST),
        },
    }


# Three gauges near Flint, MI (43.0125, -83.6875) as listed on 2026-12-03: one out of
# service, one with no flood stages defined, one reporting a flood category.
NWPS_GAUGES_OK = {
    "gauges": [
        nwps_gauge("CHSM4", lat=43.183333333333, lon=-84.115277777778, category="out_of_service"),
        nwps_gauge(
            "COLM4",
            lat=43.159444444444,
            lon=-83.350833333333,
            category="not_defined",
            valid_time="2026-12-03T03:45:00Z",
            stage=2.02,
        ),
        nwps_gauge("DAVM4", lat=43.033611111111, lon=-83.581388888889),
    ]
}
# Drift: the envelope becomes GeoJSON-style.
NWPS_GAUGES_DRIFTED = {
    "type": "FeatureCollection",
    "features": [{"properties": {"lid": "DAVM4"}, "geometry": {"coordinates": [-83.58, 43.03]}}],
}


def nwps_detail(lid: str = "DAVM4", **kwargs) -> dict:
    """The single-gauge response: the list entry plus gauge metadata."""
    gauge = nwps_gauge(lid, lat=43.033611111111, lon=-83.581388888889, **kwargs)
    gauge.update(
        {
            "usgsId": "04148140",
            "county": "Genesee",
            "timeZone": "EST5EDT",
            "inService": {"enabled": True, "message": ""},
            "flood": {
                "stageUnits": "ft",
                "categories": {
                    "action": {"stage": 9, "flow": -9999},
                    "minor": {"stage": 10, "flow": -9999},
                    "moderate": {"stage": 11, "flow": -9999},
                    "major": {"stage": 12, "flow": -9999},
                },
            },
        }
    )
    return gauge


NWPS_GAUGE_OK = nwps_detail()
# Drift: the flood category sits directly under "status", the shape the pre-2026-12 client
# read. Under the current contract there is no observed category to read.
NWPS_GAUGE_DRIFTED = {
    "lid": "DAVM4",
    "status": {"floodCategory": "no_flooding", "trend": "steady"},
}
