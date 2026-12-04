"""Resolve a US place name to what it actually is, or say that it cannot be resolved.

Why this exists: BasinKit's federal sources are keyed by county. A label such as
"Lake Mead, Nevada" attached to a single coordinate silently became Mohave County,
Arizona, because the point sat east of the state line that runs through the reservoir.

``resolve_place`` never picks silently:

* a reservoir or lake resolves to the water body itself (USGS National Hydrography
  Dataset polygon), with every county its outline touches. If it touches more than one
  county, ``county`` is ``None`` and the caller must choose one explicitly;
* a county name resolves to that county;
* a populated place resolves only if exactly one matches;
* anything else (no match, several matches, a stated state the feature does not touch,
  or a source that cannot be read) returns ``status: "unresolved"`` with the reason and
  the candidates.

Sources (public, no login): USGS NHD and GNIS map services, Census TIGERweb.
"""

from __future__ import annotations

import json

import httpx

NHD_WATERBODY_URL = "https://hydro.nationalmap.gov/arcgis/rest/services/nhd/MapServer/12/query"
GNIS_PLACES_URL = "https://carto.nationalmap.gov/arcgis/rest/services/geonames/MapServer/3/query"
TIGER_COUNTY_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query"
)
# Outlines are generalised to about 1 km before the county test; enough to tell which
# counties a reservoir touches, not a survey boundary.
OUTLINE_TOLERANCE_DEG = 0.01
MAX_POLYGONS = 40
WATER_WORDS = ("lake", "reservoir", "pond", "bay", "lagoon", "sea")
COUNTY_SUFFIXES = (" county", " parish", " borough", " census area", " municipio")

_STATES = (
    "AL:01:Alabama AK:02:Alaska AZ:04:Arizona AR:05:Arkansas CA:06:California CO:08:Colorado "
    "CT:09:Connecticut DE:10:Delaware DC:11:District_of_Columbia FL:12:Florida GA:13:Georgia "
    "HI:15:Hawaii ID:16:Idaho IL:17:Illinois IN:18:Indiana IA:19:Iowa KS:20:Kansas KY:21:Kentucky "
    "LA:22:Louisiana ME:23:Maine MD:24:Maryland MA:25:Massachusetts MI:26:Michigan MN:27:Minnesota "
    "MS:28:Mississippi MO:29:Missouri MT:30:Montana NE:31:Nebraska NV:32:Nevada "
    "NH:33:New_Hampshire NJ:34:New_Jersey NM:35:New_Mexico NY:36:New_York NC:37:North_Carolina "
    "ND:38:North_Dakota OH:39:Ohio OK:40:Oklahoma OR:41:Oregon PA:42:Pennsylvania "
    "RI:44:Rhode_Island SC:45:South_Carolina SD:46:South_Dakota TN:47:Tennessee TX:48:Texas "
    "UT:49:Utah VT:50:Vermont VA:51:Virginia WA:53:Washington WV:54:West_Virginia "
    "WI:55:Wisconsin WY:56:Wyoming"
)
STATES = {
    abbr: {"abbr": abbr, "fips": fips, "name": name.replace("_", " ")}
    for abbr, fips, name in (entry.split(":") for entry in _STATES.split())
}
_STATE_BY_NAME = {s["name"].lower(): s for s in STATES.values()}
_STATE_BY_FIPS = {s["fips"]: s for s in STATES.values()}


class _SourceFailed(Exception):
    pass


def _state(text: str) -> dict | None:
    cleaned = text.strip()
    return STATES.get(cleaned.upper()) or _STATE_BY_NAME.get(cleaned.lower())


def _quote(text: str) -> str:
    return text.replace("'", "''")


class PlaceResolver:
    def __init__(self, client: httpx.Client | None = None, timeout: float = 90.0) -> None:
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None
        self._log: list[dict] = []

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # ------------------------------------------------------------ transport

    def _query(self, source: str, url: str, params: dict, *, post: bool = False) -> list[dict]:
        params = {**params, "f": "json"}
        try:
            resp = self._client.post(url, data=params) if post else self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            self._log.append({"source": source, "url": url, "http_status": None})
            raise _SourceFailed(f"{source}: {type(exc).__name__}") from exc
        self._log.append({"source": source, "url": str(resp.request.url), "http_status": resp.status_code})
        if resp.status_code != 200:
            raise _SourceFailed(f"{source}: http_{resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise _SourceFailed(f"{source}: non_json_payload") from exc
        # ArcGIS reports errors inside HTTP 200.
        if not isinstance(data, dict) or "error" in data or not isinstance(data.get("features"), list):
            raise _SourceFailed(f"{source}: schema_drift or service error in HTTP 200")
        if data.get("exceededTransferLimit"):
            raise _SourceFailed(f"{source}: result truncated by the service")
        return data["features"]

    def _counties_touching(self, rings: list) -> list[dict]:
        features = self._query(
            "census_tigerweb_counties",
            TIGER_COUNTY_URL,
            {
                "geometry": json.dumps({"rings": rings, "spatialReference": {"wkid": 4326}}),
                "geometryType": "esriGeometryPolygon",
                "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "GEOID,NAME,STATE",
                "returnGeometry": "false",
            },
            post=True,
        )
        return [self._county(f) for f in features]

    @staticmethod
    def _county(feature: dict) -> dict:
        attrs = feature.get("attributes") or {}
        geoid, state = attrs.get("GEOID"), attrs.get("STATE")
        if not (isinstance(geoid, str) and len(geoid) == 5 and geoid.isdigit()):
            raise _SourceFailed("census_tigerweb_counties: county without a 5-digit GEOID")
        return {
            "fips": geoid,
            "name": str(attrs.get("NAME") or ""),
            "state": (_STATE_BY_FIPS.get(state) or {}).get("abbr"),
        }

    # ------------------------------------------------------------ candidates

    def _waterbodies(self, name: str) -> list[dict]:
        features = self._query(
            "usgs_nhd_waterbody",
            NHD_WATERBODY_URL,
            {
                "where": f"UPPER(gnis_name)='{_quote(name.upper())}'",
                "outFields": "gnis_id,gnis_name,areasqkm,ftype",
                "returnGeometry": "true",
                "maxAllowableOffset": OUTLINE_TOLERANCE_DEG,
                "geometryPrecision": 3,
                "outSR": 4326,
            },
        )
        if len(features) > MAX_POLYGONS:
            raise _SourceFailed(f"usgs_nhd_waterbody: {len(features)} polygons share this name")
        groups: dict[str, dict] = {}
        for feature in features:
            attrs = feature.get("attributes") or {}
            rings = (feature.get("geometry") or {}).get("rings")
            gnis_id, area = attrs.get("GNIS_ID"), attrs.get("AREASQKM")
            if not (isinstance(gnis_id, str) and isinstance(area, (int, float)) and rings):
                raise _SourceFailed("usgs_nhd_waterbody: schema_drift in feature")
            xs = [p[0] for ring in rings for p in ring]
            ys = [p[1] for ring in rings for p in ring]
            group = groups.setdefault(
                gnis_id,
                {
                    "kind": "waterbody",
                    "name": attrs.get("GNIS_NAME"),
                    "gnis_id": gnis_id.lstrip("0"),
                    "mapped_area_km2": 0.0,
                    "polygons": 0,
                    "bbox": [min(xs), min(ys), max(xs), max(ys)],
                    "counties": {},
                },
            )
            group["mapped_area_km2"] += float(area)
            group["polygons"] += 1
            box = group["bbox"]
            group["bbox"] = [min(box[0], min(xs)), min(box[1], min(ys)), max(box[2], max(xs)), max(box[3], max(ys))]
            for county in self._counties_touching(rings):
                group["counties"][county["fips"]] = county
        out = []
        for group in groups.values():
            group["mapped_area_km2"] = round(group["mapped_area_km2"], 3)
            group["counties"] = [group["counties"][k] for k in sorted(group["counties"])]
            group["states"] = sorted({c["state"] for c in group["counties"] if c["state"]})
            out.append(group)
        return sorted(out, key=lambda g: -g["mapped_area_km2"])

    def _populated_places(self, name: str, state: dict | None) -> list[dict]:
        where = f"gaz_name='{_quote(name)}'"
        if state:
            where += f" AND state_alpha='{state['abbr']}'"
        features = self._query(
            "usgs_gnis_populated_places",
            GNIS_PLACES_URL,
            {
                "where": where,
                "outFields": "gaz_id,gaz_name,state_alpha,county_name",
                "returnGeometry": "false",
            },
        )
        out = []
        for feature in features:
            attrs = feature.get("attributes") or {}
            out.append(
                {
                    "kind": "populated_place",
                    "name": attrs.get("gaz_name"),
                    "gnis_id": str(attrs.get("gaz_id")),
                    "states": [attrs.get("state_alpha")],
                    "county_name": attrs.get("county_name"),
                }
            )
        return sorted(out, key=lambda p: (p["states"], p["county_name"] or "", p["gnis_id"]))

    def _county_by_name(self, name: str, state: dict | None, *, basename: bool = False) -> list[dict]:
        field = "BASENAME" if basename else "NAME"
        where = f"{field}='{_quote(name)}'"
        if state:
            where += f" AND STATE='{state['fips']}'"
        features = self._query(
            "census_tigerweb_counties",
            TIGER_COUNTY_URL,
            {"where": where, "outFields": "GEOID,NAME,STATE", "returnGeometry": "false"},
        )
        return sorted((self._county(f) for f in features), key=lambda c: c["fips"])

    # ------------------------------------------------------------ public

    def resolve(self, query: str) -> dict:
        self._log = []
        result = {
            "query": query,
            "status": "unresolved",
            "kind": None,
            "name": None,
            "reason": None,
            "county": None,
            "counties": [],
            "states": [],
            "candidates": [],
            "notes": [],
        }
        try:
            self._resolve(query, result)
        except _SourceFailed as exc:
            result.update(status="unresolved", kind=None, name=None, county=None, counties=[], states=[])
            result["reason"] = f"source unavailable: {exc}"
        result["sources"] = list(self._log)
        return result

    def _resolve(self, query: str, result: dict) -> None:
        parts = [p.strip() for p in query.split(",") if p.strip()]
        if not parts or len(parts) > 2:
            result["reason"] = "expected 'Name' or 'Name, State'"
            return
        base = parts[0]
        state = None
        if len(parts) == 2:
            state = _state(parts[1])
            if state is None:
                result["reason"] = f"'{parts[1]}' is not a US state name or abbreviation"
                return

        if base.lower().endswith(COUNTY_SUFFIXES):
            counties = self._county_by_name(base, state)
            self._finish(result, "county", counties, f"no county named '{base}'" + self._in(state))
            if result["status"] == "resolved":
                county = result["candidates"][0]
                result.update(name=f"{county['name']}, {county['state']}", county=county,
                              counties=[county], states=[county["state"]])
            return

        waterbodies = self._waterbodies(base)
        if state:
            off_state = [w for w in waterbodies if state["abbr"] not in w["states"]]
            waterbodies = [w for w in waterbodies if state["abbr"] in w["states"]]
        else:
            off_state = []
        water_named = any(word in base.lower().split() for word in WATER_WORDS)
        places = [] if water_named else self._populated_places(base, state)

        if waterbodies and places:
            result["candidates"] = waterbodies + places
            result["reason"] = (
                f"ambiguous: '{base}' is both a water body and a populated place" + self._in(state)
            )
            return
        if waterbodies:
            self._finish(result, "waterbody", waterbodies, "")
            if result["status"] == "resolved":
                body = waterbodies[0]
                result.update(name=body["name"], counties=body["counties"], states=body["states"])
                if len(body["counties"]) == 1:
                    result["county"] = body["counties"][0]
                else:
                    result["notes"].append(
                        f"The water body touches {len(body['counties'])} counties in "
                        f"{len(body['states'])} state(s); county-keyed sources need one named "
                        "explicitly. No county was chosen."
                    )
                result["notes"].append(
                    "mapped_area_km2 is the National Hydrography Dataset's mapped polygon "
                    "area, not the current water surface."
                )
            return
        if places:
            self._finish(result, "populated_place", places, "")
            if result["status"] == "resolved":
                place = places[0]
                place_state = _state(place["states"][0] or "")
                counties = self._county_by_name(place["county_name"] or "", place_state, basename=True)
                if len(counties) != 1:
                    result.update(status="unresolved", kind=None)
                    result["reason"] = (
                        f"'{place['name']}' was found but its county "
                        f"'{place['county_name']}' did not match exactly one Census county"
                    )
                    return
                result.update(name=f"{place['name']}, {place['states'][0]}", county=counties[0],
                              counties=counties, states=place["states"])
                result["notes"].append(
                    "County is the one the names register lists for the place; a city can "
                    "extend into other counties."
                )
            return
        if off_state:
            result["candidates"] = off_state
            result["reason"] = (
                f"no water body named '{base}' touches {state['name']}; "
                f"{len(off_state)} elsewhere share the name"
            )
            return
        result["reason"] = (
            f"'{base}' was not found as a named water body"
            + ("" if water_named else " or populated place")
            + self._in(state)
            + " in the sources read"
        )

    @staticmethod
    def _in(state: dict | None) -> str:
        return f" in {state['name']}" if state else ""

    @staticmethod
    def _finish(result: dict, kind: str, candidates: list[dict], not_found: str) -> None:
        result["candidates"] = candidates
        if len(candidates) == 1:
            result.update(status="resolved", kind=kind)
        elif not candidates:
            result["reason"] = not_found
        else:
            where = ", ".join(
                sorted({"/".join(c.get("states") or [c.get("state") or "?"]) for c in candidates})
            )
            result["reason"] = (
                f"ambiguous: {len(candidates)} {kind.replace('_', ' ')} candidates share this "
                f"name ({where}); add a state or be more specific"
            )


def resolve_place(query: str, *, client: httpx.Client | None = None) -> dict:
    resolver = PlaceResolver(client=client)
    try:
        return resolver.resolve(query)
    finally:
        resolver.close()
