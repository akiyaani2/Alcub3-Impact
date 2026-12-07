"""Water Operating Brief v0: a static brief built only from evidence-trail rows.

The brief is generated, never hand-written: every figure in it is printed by ``fig()``
from a row of the evidence trail and links to that row, where the source URL, HTTP
status, retrieval time and record age are listed. Rows where BasinKit abstained are
shown as abstentions. There is no overall score and no letter grade.

Inputs are recorded files, so the same inputs always give byte-identical output:

* a ``live_connector_audit`` run for one point (county-level federal sources),
* a ``s2_extent`` result (Sentinel-2 water extent), optional,
* a ``record_place_resolution`` record, optional.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import sys
from pathlib import Path

from waterwatch.evidence import (
    SCHEMA_ID,
    SCHEMA_VERSION,
    _parse_time,
    audit_to_trail,
    validate_trail,
)

WHAT_THIS_IS_NOT = [
    "Not about your utility or your tap. Drinking-water figures are for all active "
    "community water systems serving the county, taken together.",
    "Not tap water. Water Quality Portal samples are ambient water (rivers, lakes, wells) "
    "near the point, submitted by many organisations on their own schedules.",
    "Not a compliance determination, a health assessment or advice of any kind. "
    "Thresholds are public screening references.",
    "Not a rating. No overall score or letter grade is given.",
    "Not a forecast and not monitoring. It is one read of public sources at the times "
    "listed, from one machine.",
    "Not a validated lake-area product. The satellite figure is a pixel count under a "
    "stated rule; it has not been checked against a reference.",
]

NO_GRADE_NOTE = (
    "Earlier BasinKit output combined quality, drought and flood into a 0-100 score and a "
    "letter grade. In the first live audit of ten places (3 December 2026 UTC), eight of the "
    "ten quality inputs sat at the formula's lowest possible value, so the grade mostly "
    "restated the drought level. The formula was written before real data was read and has "
    "not been validated, so the grade is withheld and this brief reports what each source "
    "said instead."
)


def _measurement_rows(extent: dict, place_id: str) -> list[dict]:
    rows = []
    basis = (
        f"fixed {extent['method']['crs']} window {extent['method']['window_utm']} "
        f"({extent['method']['window_note']})"
    )
    ids = []
    for date in extent["dates"]:
        urls, statuses = [], []
        for item in date["items"]:
            urls.append(item["item_url"])
            statuses.append(item["http_status"])
            for f in item["files"].values():
                urls.append(f["url"])
                statuses.append(f["http_status"])
        observed = date["items"][0]["datetime"] if date["items"] else None
        retrieved = date["retrieved_at"]
        age = None
        if observed and _parse_time(observed) and _parse_time(retrieved):
            age = round((_parse_time(retrieved) - _parse_time(observed)).total_seconds() / 86400, 2)
        common = {
            "place_id": place_id,
            "kind": "measurement",
            "label": None,
            "source_id": "sentinel2_l2a_earth_search",
            "source_urls": urls,
            "http_statuses": statuses,
            "retrieved_at": retrieved,
            "observed_at": observed,
            "record_age_days": age,
            "derived_from": [],
            "spatial_basis": basis,
        }
        figures = [
            ("water_area_km2", "km2", lambda d: d["large_water_bodies"]["km2"],
             lambda d: {"rule": extent["method"]["headline"], "detail": d["large_water_bodies"],
                        "mask_sha256": d["mask_sha256"], "water_rule": extent["method"]["water_rule"]}),
            ("all_water_km2", "km2", lambda d: d["all_water"]["km2"], lambda d: {"detail": d["all_water"]}),
            ("scene_cloud_cover_max_percent", "percent of each whole tile",
             lambda d: d["scene_cloud_cover_percent"]["max"], lambda d: d["scene_cloud_cover_percent"]),
        ]
        for name, unit, value, extra in figures:
            row = {
                **common,
                "row_id": f"{place_id}/measurement/{name}/{date['date']}",
                "figure": name,
                "unit": unit,
                "value": None if date["abstained"] else value(date),
                "abstained": date["abstained"],
                "abstain_reason": date["abstain_reason"] if date["abstained"] else None,
                "evidence_tag": "Unavailable" if date["abstained"] else "Bounded",
                "extra": {} if date["abstained"] else extra(date),
            }
            rows.append(row)
        ids.append(f"{place_id}/measurement/water_area_km2/{date['date']}")
    change = extent["change"]
    last = extent["dates"][-1]
    for name, unit, key in (
        ("water_area_change_km2", "km2", "large_water_bodies_km2"),
        ("water_area_change_percent", "percent", "large_water_bodies_percent"),
    ):
        rows.append(
            {
                "row_id": f"{place_id}/measurement/{name}",
                "place_id": place_id,
                "kind": "measurement",
                "figure": name,
                "label": None if change["abstained"] else f"{change['from']} to {change['to']}",
                "value": None if change["abstained"] else change[key],
                "unit": unit,
                "source_id": "sentinel2_l2a_earth_search",
                "source_urls": [],
                "http_statuses": [],
                "retrieved_at": last["retrieved_at"],
                "observed_at": None,
                "record_age_days": None,
                "abstained": change["abstained"],
                "abstain_reason": change.get("abstain_reason") if change["abstained"] else None,
                "derived_from": ids,
                "spatial_basis": basis,
                "evidence_tag": "Unavailable" if change["abstained"] else "Bounded",
                "extra": {},
            }
        )
    return rows


def _place_rows(record: dict, query: str, place_id: str) -> list[dict]:
    result = next((r for r in record["results"] if r["query"] == query), None)
    if result is None:
        return []
    resolved = result["status"] == "resolved"
    common = {
        "place_id": place_id,
        "kind": "figure",
        "source_id": "usgs_nhd_and_census_tigerweb",
        "source_urls": [s["url"] for s in result["sources"]],
        "http_statuses": [s["http_status"] for s in result["sources"] if s["http_status"]],
        "retrieved_at": record["recorded_at"],
        "observed_at": None,
        "record_age_days": None,
        "abstained": not resolved,
        "abstain_reason": None if resolved else result["reason"],
        "derived_from": [],
        "evidence_tag": "Bounded" if resolved else "Unavailable",
    }
    rows = [
        {
            **common,
            "row_id": f"{place_id}/figure/place_resolution",
            "figure": "place_resolution",
            "label": query,
            "value": f"{result['kind']}: {result['name']}" if resolved else None,
            "unit": None,
            "spatial_basis": "named feature in the USGS National Hydrography Dataset",
            "extra": {"notes": result["notes"]} if resolved else {},
        },
        {
            **common,
            "row_id": f"{place_id}/figure/counties_touched",
            "figure": "counties_touched",
            "label": query,
            "value": [f"{c['name']}, {c['state']} ({c['fips']})" for c in result["counties"]]
            if resolved
            else None,
            "unit": "counties",
            "spatial_basis": "counties intersecting the outline generalised to about 1 km",
            "extra": {},
        },
    ]
    return rows


def build_trail(audit: dict, extent: dict | None, places: dict | None, *, water_body_query: str) -> dict:
    trail = audit_to_trail(audit, source_document="pulse-audit.json")
    trail["generator"] = {"tool": "waterwatch.brief", "inputs": ["pulse-audit.json"]}
    stamps = [trail["generated_at"]]
    extra_rows: list[dict] = []
    if extent is not None:
        pid = extent["region_id"]
        trail["places"].append(
            {
                "place_id": pid,
                "name": extent["name"],
                "lat": None,
                "lon": None,
                "county_fips": None,
                "county_name": None,
                "extra": {"kind": "waterbody", "limits": extent["limits"], "method": extent["method"]},
            }
        )
        extra_rows += _measurement_rows(extent, pid)
        trail["generator"]["inputs"].append("lake-mead-s2-water-extent.json")
        stamps += [d["retrieved_at"] for d in extent["dates"]]
        if places is not None:
            extra_rows += _place_rows(places, water_body_query, pid)
            trail["generator"]["inputs"].append("place-resolution record")
            stamps.append(places["recorded_at"])
    trail["rows"] += extra_rows
    trail["generated_at"] = max(stamps, key=lambda s: _parse_time(s))
    return trail


# ------------------------------------------------------------------ rendering


class _Brief:
    def __init__(self, trail: dict, county_place: str, water_place: str | None) -> None:
        self.trail = trail
        self.rows = {r["row_id"]: r for r in trail["rows"]}
        self.county = county_place
        self.water = water_place
        self.cited: list[str] = []

    def anchor(self, row_id: str) -> str:
        return "row-" + "".join(ch if ch.isalnum() else "-" for ch in row_id)

    def fig(self, row_id: str, *, field: str = "value", suffix: str = "") -> tuple[str, str]:
        """Return (text, row_id) for a figure; abstentions print as such."""
        row = self.rows[row_id]
        if row_id not in self.cited:
            self.cited.append(row_id)
        if field == "value" and row["abstained"]:
            return "unavailable", row_id
        value = row[field]
        if isinstance(value, float):
            text = f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{value:,.0f}"
        elif isinstance(value, bool) or value is None:
            text = str(value)
        elif isinstance(value, int):
            text = f"{value:,}"
        elif isinstance(value, list):
            text = "; ".join(str(v) for v in value) if value else "none"
        else:
            text = str(value)
            if field in ("observed_at", "retrieved_at") and "T" in text:
                text = _parse_time(text).strftime("%Y-%m-%d %H:%M UTC")
        return text + suffix, row_id

    def findings(self) -> list[tuple[str, list]]:
        """Sections of (heading, sentences); a sentence is a list of str | (text, row_id)."""
        c, f = self.county, self.fig
        p = lambda name: f"{c}/figure/{name}"  # noqa: E731
        sections = []
        sections.append(
            (
                "Drinking-water systems (county-wide, EPA ECHO)",
                [
                    [f(p("systems_with_current_violation")), " of ", f(p("systems_checked")),
                     " active community water systems serving ", f(p("county"), field="label"),
                     " carry EPA's current-violation flag under the Safe Drinking Water Act. The "
                     "flag does not say which rule or how serious, and it is not about any one "
                     "utility. EPA's payload carries no date for this figure."],
                ],
            )
        )
        screened = self.rows[p("results_screened")]
        sample = [
            [f(p("results_screened")), " sample result rows for the screened contaminants were "
             "returned by the Water Quality Portal within the search radius of the point; ",
             f(p("results_exceeding_screening_threshold")), " were over a screening threshold. ",
             f(p("monitoring_stations")), " monitoring stations are listed in the same radius. "
             "PFAS screening status: ", f(p("pfas_risk")), "."],
        ]
        if screened["value"] == 0:
            sample.append(
                ["Zero rows is a gap, not a clean result: nothing was available to screen, so "
                 "this brief says nothing about ambient water quality here."]
            )
        sections.append(("Ambient water samples (near the point, Water Quality Portal)", sample))
        drought = f"{c}/component/drought"
        sections.append(
            (
                "Drought (county-wide, US Drought Monitor)",
                [
                    ["Worst drought category present anywhere in the county: ",
                     f(drought, field="label"), ". Share of county area in no drought category: ",
                     f(p("drought_area_percent.none"), suffix="%"), "; abnormally dry or worse: ",
                     f(p("drought_area_percent.d0"), suffix="%"), "; moderate drought or worse: ",
                     f(p("drought_area_percent.d1"), suffix="%"), ". Map date ",
                     f(p("drought_map_date")), ", ", f(p("drought_map_date"), field="record_age_days"),
                     " days old when read."],
                ],
            )
        )
        flood = f"{c}/component/flood"
        sections.append(
            (
                "River gauges (near the point, NOAA)",
                [
                    ["Worst observed flood category among readable gauges: ",
                     f(flood, field="label") if not self.rows[flood]["abstained"] else f(flood),
                     ". ", f(p("nearby_gauges")), " gauges are listed within the search distance; ",
                     f(p("gauges_polled")), " report a flood category and were polled; ",
                     f(p("gauges_readable")), " could be read. Newest gauge observation: ",
                     f(p("gauges_readable"), field="observed_at"), "."],
                ],
            )
        )
        if self.water:
            w = self.water
            dates = sorted(
                r["row_id"].rsplit("/", 1)[1]
                for r in self.trail["rows"]
                if r["row_id"].startswith(f"{w}/measurement/water_area_km2/")
            )
            sentences = []
            for d in dates:
                sentences.append(
                    ["Scene of ", f(f"{w}/measurement/water_area_km2/{d}", field="observed_at"),
                     ": ", f(f"{w}/measurement/water_area_km2/{d}", suffix=" km²"),
                     " of water in connected bodies of at least one square kilometre (",
                     f(f"{w}/measurement/all_water_km2/{d}", suffix=" km²"),
                     " counting every water pixel); catalogue cloud cover at most ",
                     f(f"{w}/measurement/scene_cloud_cover_max_percent/{d}", suffix="%"),
                     " per tile."]
                )
            sentences.append(
                ["Difference between the two scenes: ",
                 f(f"{w}/measurement/water_area_change_km2", suffix=" km²"), " (",
                 f(f"{w}/measurement/water_area_change_percent", suffix="%"),
                 "). Two scenes are not a trend, and the figure is not validated: water in "
                 "shadowed canyon reaches is missed, and no cloud or shadow mask is applied."]
            )
            if f"{w}/figure/place_resolution" in self.rows:
                sentences.append(
                    ["The name “Lake Mead, Nevada” resolves to ",
                     f(f"{w}/figure/place_resolution"), ", which touches ",
                     f(f"{w}/figure/counties_touched"),
                     ". The lake figure therefore covers water in both states; the county "
                     "figures above cover the Nevada county only."]
                )
            sections.append(("Lake Mead surface water (Sentinel-2 satellite imagery)", sentences))
        return sections

    def abstentions(self) -> list[dict]:
        return [r for r in self.trail["rows"] if r["abstained"]]


def _source_names(row: dict) -> str:
    hosts = []
    for url in row["source_urls"]:
        host = url.split("/")[2]
        if host not in hosts:
            hosts.append(host)
    return ", ".join(hosts)


def render(trail: dict, *, county_place: str, water_place: str | None, quicklooks: dict[str, bytes],
           reproduce: list[str]) -> tuple[str, str, dict]:
    brief = _Brief(trail, county_place, water_place)
    place = next(p for p in trail["places"] if p["place_id"] == county_place)
    title = f"Water Operating Brief v0: {place['name']}"
    sections = brief.findings()
    abstained = brief.abstentions()
    cited = [brief.rows[r] for r in brief.cited]
    for row in abstained:
        if row not in cited:
            cited.append(row)
    esc = html.escape
    intro = (
        f"County-level public water data for {place['county_name']} "
        f"(FIPS {place['county_fips']}), read at the point {place['lat']}, {place['lon']}, "
        "with one satellite measurement of Lake Mead. Evidence tag: Bounded (one recorded "
        "run, one machine; nothing here is validated against a reference). Every figure links "
        "to its evidence row."
    )

    # ---------------- Markdown
    md = [f"# {title}", "", intro, "", "## What this is not", ""]
    md += [f"- {line}" for line in WHAT_THIS_IS_NOT]
    md += ["", "## Findings", ""]
    for heading, sentences in sections:
        md += [f"### {heading}", ""]
        for sentence in sentences:
            md.append(
                "".join(
                    part if isinstance(part, str) else f"[{part[0]}](#{brief.anchor(part[1])})"
                    for part in sentence
                )
            )
            md.append("")
    for name in quicklooks:
        md += [f"![Water mask quicklook, {name}]({name})", ""]
    md += ["## Abstentions and gaps", ""]
    if abstained:
        for row in abstained:
            md.append(f"- [{row['figure']}](#{brief.anchor(row['row_id'])}): {row['abstain_reason']}")
    else:
        md.append("- No source abstained in this run.")
    md += ["", "## Why there is no grade", "", NO_GRADE_NOTE, "", "## Evidence rows", "",
           "| Row | Value | Unit | Area described | Source | HTTP | Retrieved (UTC) | Newest record | Age (days) | Tag |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for row in cited:
        value = "abstained: " + row["abstain_reason"] if row["abstained"] else (
            row["label"] if row["value"] is None else row["value"]
        )
        if isinstance(value, list):
            value = "; ".join(str(v) for v in value) or "none"
        links = " ".join(f"[{i + 1}]({u})" for i, u in enumerate(row["source_urls"])) or (
            "derived from " + ", ".join(f"[{d}](#{brief.anchor(d)})" for d in row["derived_from"])
        )
        cells = [
            f'<a id="{brief.anchor(row["row_id"])}"></a>`{row["row_id"]}`',
            str(value) + (f" ({row['label']})" if row["label"] and row["value"] is not None else ""),
            row["unit"] or "",
            row["spatial_basis"] or "",
            links,
            ", ".join(str(s) for s in sorted(set(row["http_statuses"]))) or "n/a",
            row["retrieved_at"],
            row["observed_at"] or "not in payload",
            "" if row["record_age_days"] is None else str(row["record_age_days"]),
            row["evidence_tag"],
        ]
        md.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
    md += ["", "## Reproduce", ""] + [f"    {cmd}" for cmd in reproduce] + [""]
    markdown = "\n".join(md)

    # ---------------- HTML
    out = [
        "<!doctype html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{esc(title)}</title>",
        "<style>",
        "body{font:16px/1.55 system-ui,-apple-system,'Segoe UI',sans-serif;color:#1b1f23;background:#fbfaf7;margin:0}",
        "main{max-width:60rem;margin:0 auto;padding:2rem 1.25rem 4rem}",
        "h1{font-size:1.7rem;line-height:1.25;margin:0 0 .75rem}h2{font-size:1.2rem;margin:2.25rem 0 .6rem;border-top:1px solid #d9d5cc;padding-top:1.25rem}h3{font-size:1rem;margin:1.4rem 0 .3rem}",
        "p{margin:.4rem 0 .8rem;max-width:46rem}",
        ".not{background:#fff;border:1px solid #d9d5cc;border-left:4px solid #9a3412;padding:.75rem 1rem .75rem 1.2rem;max-width:46rem}.not li{margin:.3rem 0}",
        "a.fig{font-weight:650;color:#0f4c81;text-decoration:underline dotted;text-underline-offset:3px;font-variant-numeric:tabular-nums}",
        "a.fig.na{color:#9a3412}",
        ".scroll{overflow-x:auto}table{border-collapse:collapse;font-size:.8rem;width:100%}th,td{border-bottom:1px solid #e4e0d8;padding:.4rem .5rem;text-align:left;vertical-align:top}th{white-space:nowrap}",
        "td.id{font-family:ui-monospace,Menlo,monospace;font-size:.72rem;word-break:break-all;min-width:11rem}tr:target{background:#fff3c4}",
        ".tag{font-size:.7rem;border:1px solid #8a8577;border-radius:3px;padding:0 .3rem;white-space:nowrap}.tag.Unavailable{border-color:#9a3412;color:#9a3412}",
        "figure{margin:1rem 0;max-width:46rem}figure img{width:100%;height:auto;border:1px solid #d9d5cc}figcaption{font-size:.8rem;color:#55524a}",
        "pre{background:#fff;border:1px solid #d9d5cc;padding:.75rem;overflow-x:auto;font-size:.78rem}",
        ".meta{color:#55524a;font-size:.9rem}",
        "</style>", "</head>", "<body>", "<main>",
        f"<h1>{esc(title)}</h1>", f'<p class="meta">{esc(intro)}</p>',
        "<h2>What this is not</h2>", '<ul class="not">',
    ]
    out += [f"<li>{esc(line)}</li>" for line in WHAT_THIS_IS_NOT]
    out += ["</ul>", "<h2>Findings</h2>"]
    for heading, sentences in sections:
        out.append(f"<h3>{esc(heading)}</h3>")
        for sentence in sentences:
            parts = []
            for part in sentence:
                if isinstance(part, str):
                    parts.append(esc(part))
                else:
                    cls = "fig na" if part[0] == "unavailable" else "fig"
                    parts.append(f'<a class="{cls}" href="#{brief.anchor(part[1])}">{esc(part[0])}</a>')
            out.append("<p>" + "".join(parts) + "</p>")
    for name, data in quicklooks.items():
        out.append(
            f'<figure><img alt="Water mask for Lake Mead, {esc(name)}" '
            f'src="data:image/png;base64,{base64.b64encode(data).decode()}">'
            "<figcaption>Water mask at one-tenth scale. Blue: water bodies of at least one "
            "square kilometre. Orange: smaller groups of water pixels. Grey: not water.</figcaption></figure>"
        )
    out.append("<h2>Abstentions and gaps</h2><ul>")
    if abstained:
        for row in abstained:
            out.append(
                f'<li><a class="fig na" href="#{brief.anchor(row["row_id"])}">{esc(row["figure"])}</a>: '
                f"{esc(row['abstain_reason'])}</li>"
            )
    else:
        out.append("<li>No source abstained in this run.</li>")
    out += ["</ul>", "<h2>Why there is no grade</h2>", f"<p>{esc(NO_GRADE_NOTE)}</p>",
            "<h2>Evidence rows</h2>", '<div class="scroll"><table>',
            "<thead><tr><th>Row</th><th>Value</th><th>Unit</th><th>Area described</th><th>Source</th>"
            "<th>HTTP</th><th>Retrieved (UTC)</th><th>Newest record</th><th>Age (days)</th><th>Tag</th></tr></thead><tbody>"]
    for row in cited:
        if row["abstained"]:
            value = "abstained: " + esc(row["abstain_reason"])
        else:
            raw = row["label"] if row["value"] is None else row["value"]
            if isinstance(raw, list):
                raw = "; ".join(str(v) for v in raw) or "none"
            value = esc(str(raw)) + (
                f" ({esc(row['label'])})" if row["label"] and row["value"] is not None else ""
            )
        if row["source_urls"]:
            links = " ".join(
                f'<a href="{esc(u, quote=True)}" rel="noopener">{i + 1}</a>'
                for i, u in enumerate(row["source_urls"])
            ) + f"<br>{esc(_source_names(row))}"
        else:
            links = "derived from " + ", ".join(
                f'<a href="#{brief.anchor(d)}">{esc(d)}</a>' for d in row["derived_from"]
            )
        out.append(
            f'<tr id="{brief.anchor(row["row_id"])}"><td class="id">{esc(row["row_id"])}</td>'
            f"<td>{value}</td><td>{esc(row['unit'] or '')}</td><td>{esc(row['spatial_basis'] or '')}</td>"
            f"<td>{links}</td><td>{esc(', '.join(str(s) for s in sorted(set(row['http_statuses']))) or 'n/a')}</td>"
            f"<td>{esc(row['retrieved_at'])}</td><td>{esc(row['observed_at'] or 'not in payload')}</td>"
            f"<td>{'' if row['record_age_days'] is None else row['record_age_days']}</td>"
            f'<td><span class="tag {row["evidence_tag"]}">{row["evidence_tag"]}</span></td></tr>'
        )
    out += ["</tbody></table></div>", "<h2>Reproduce</h2>", "<pre>" + esc("\n".join(reproduce)) + "</pre>",
            "</main>", "</body>", "</html>", ""]
    page = "\n".join(out)

    # ---------------- demo data: a valid trail holding only what the brief cites
    keep = set()
    stack = [r["row_id"] for r in cited]
    while stack:
        rid = stack.pop()
        if rid in keep:
            continue
        keep.add(rid)
        # An abstained row states nothing, so its inputs are not pulled in: the withheld
        # composite must not drag the unvalidated quality score into the public file.
        if not brief.rows[rid]["abstained"]:
            stack += brief.rows[rid]["derived_from"]
    demo_rows = [
        {**r, "extra": {}, "derived_from": [d for d in r["derived_from"] if d in keep]}
        for r in trail["rows"]
        if r["row_id"] in keep
    ]
    used_places = {r["place_id"] for r in demo_rows}
    demo = {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "generated_at": trail["generated_at"],
        "generator": {"tool": "waterwatch.brief", "purpose": "website evidence-trail demo"},
        "places": [{**p, "extra": {}} for p in trail["places"] if p["place_id"] in used_places],
        "rows": demo_rows,
        "extra": {
            "title": title,
            "evidence_tag": "Bounded",
            "what_this_is_not": WHAT_THIS_IS_NOT,
            "no_grade_note": NO_GRADE_NOTE,
            "findings": [
                {
                    "heading": heading,
                    "sentences": [
                        [part if isinstance(part, str) else {"text": part[0], "row_id": part[1]}
                         for part in sentence]
                        for sentence in sentences
                    ],
                }
                for heading, sentences in sections
            ],
            "abstained_row_ids": [r["row_id"] for r in abstained],
        },
    }
    return markdown, page, demo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--extent", type=Path)
    parser.add_argument("--places", type=Path)
    parser.add_argument("--water-body-query", default="Lake Mead, Nevada")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--demo-json", type=Path, help="also write the website demo data here")
    args = parser.parse_args(argv)

    audit = json.loads(args.audit.read_text())
    extent = json.loads(args.extent.read_text()) if args.extent else None
    places = json.loads(args.places.read_text()) if args.places else None
    trail = build_trail(audit, extent, places, water_body_query=args.water_body_query)
    problems = validate_trail(trail)
    if problems:
        print("\n".join(problems))
        print("brief refused: evidence trail is invalid")
        return 1
    quicklooks = {}
    if extent is not None:
        for date in extent["dates"]:
            if not date["abstained"]:
                quicklooks[date["quicklook_png"]] = (args.extent.parent / date["quicklook_png"]).read_bytes()
    reproduce = [
        "python -m waterwatch.brief --audit briefs/clark-county-nv/pulse-audit.json \\",
        "    --extent observatory/results/lake-mead-s2-water-extent.json \\",
        "    --places waterwatch/benchmarks/place-resolution-2026-12-03.json \\",
        "    --out briefs/clark-county-nv",
        "python -m waterwatch.evidence validate briefs/clark-county-nv/evidence.json",
    ]
    markdown, page, demo = render(
        trail, county_place=audit["results"][0]["id"],
        water_place=extent["region_id"] if extent else None,
        quicklooks=quicklooks, reproduce=reproduce,
    )
    demo_problems = validate_trail(demo)
    if demo_problems:
        print("\n".join(demo_problems))
        print("brief refused: demo data is not a valid evidence trail")
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "evidence.json").write_text(json.dumps(trail, indent=2) + "\n")
    (args.out / "brief.md").write_text(markdown)
    (args.out / "brief.html").write_text(page)
    for name, data in quicklooks.items():
        (args.out / name).write_bytes(data)
    demo_text = json.dumps(demo, indent=1) + "\n"
    (args.out / "basin-brief.json").write_text(demo_text)
    if args.demo_json:
        args.demo_json.parent.mkdir(parents=True, exist_ok=True)
        args.demo_json.write_text(demo_text)
    print(f"wrote brief.md, brief.html, evidence.json ({len(trail['rows'])} rows), "
          f"basin-brief.json ({len(demo_text.encode())} bytes) to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
