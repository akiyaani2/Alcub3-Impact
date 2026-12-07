"""Water Operating Brief v0: generated only from evidence rows, with no grade."""

from __future__ import annotations

import copy
import html
import json
import re
from pathlib import Path

from waterwatch.brief import WHAT_THIS_IS_NOT, build_trail, render
from waterwatch.evidence import validate_trail

ROOT = Path(__file__).resolve().parents[2]
BRIEF_DIR = ROOT / "briefs" / "clark-county-nv"
AUDIT = json.loads((BRIEF_DIR / "pulse-audit.json").read_text())
EXTENT_PATH = ROOT / "observatory" / "results" / "lake-mead-s2-water-extent.json"
EXTENT = json.loads(EXTENT_PATH.read_text())
PLACES = json.loads((ROOT / "waterwatch" / "benchmarks" / "place-resolution-2026-12-03.json").read_text())
DEC3_AUDIT = json.loads(
    (ROOT / "waterwatch" / "benchmarks" / "live-connector-audit-2026-12-03.json").read_text()
)


def _build(audit=AUDIT, extent=EXTENT, places=PLACES):
    trail = build_trail(copy.deepcopy(audit), extent, places, water_body_query="Lake Mead, Nevada")
    quicklooks = {}
    if extent:
        quicklooks = {
            d["quicklook_png"]: (EXTENT_PATH.parent / d["quicklook_png"]).read_bytes()
            for d in extent["dates"]
        }
    markdown, page, demo = render(
        trail,
        county_place=audit["results"][0]["id"],
        water_place=extent["region_id"] if extent else None,
        quicklooks=quicklooks,
        reproduce=["(test)"],
    )
    return trail, markdown, page, demo


def _section(page: str, start: str, end: str) -> str:
    return page[page.index(f"<h2>{start}</h2>") : page.index(f"<h2>{end}</h2>")]


def test_committed_brief_is_what_the_generator_produces():
    trail, _, _, demo = _build()
    assert json.loads((BRIEF_DIR / "evidence.json").read_text()) == trail
    assert json.loads((BRIEF_DIR / "basin-brief.json").read_text()) == demo
    page = (BRIEF_DIR / "brief.html").read_text()
    markdown = (BRIEF_DIR / "brief.md").read_text()
    for row in trail["rows"]:
        if row["kind"] == "measurement" and not row["abstained"]:
            assert f"{row['value']:,.2f}".rstrip("0").rstrip(".") in page
    assert "Clark County" in page and "Clark County" in markdown


def test_trail_behind_the_brief_is_valid():
    trail, _, _, _ = _build()
    assert validate_trail(trail) == []


def test_every_figure_in_the_findings_links_to_an_evidence_row():
    _, markdown, page, _ = _build()
    findings = _section(page, "Findings", "Abstentions and gaps")
    row_ids = set(re.findall(r'<tr id="([^"]+)"', page))
    links = re.findall(r'<a class="fig[^"]*" href="#([^"]+)">', findings)
    assert len(links) >= 20
    assert set(links) <= row_ids
    # Outside the links (and the embedded images) the findings contain no digits at all:
    # a number cannot appear in the brief unless it came from a row.
    bare = re.sub(r"<a class=\"fig.*?</a>", "", findings)
    bare = re.sub(r"<figure>.*?</figure>", "", bare, flags=re.S)
    bare = re.sub(r"<h3>.*?</h3>", " ", bare)  # headings name sources, e.g. "Sentinel-2"
    bare = html.unescape(re.sub(r"<[^>]+>", " ", bare))
    assert not re.search(r"\d", bare), re.findall(r".{20}\d.{20}", bare)[:3]
    # Same for Markdown.
    md_findings = markdown[markdown.index("## Findings") : markdown.index("## Abstentions and gaps")]
    md_bare = re.sub(r"\[[^\]]*\]\(#row-[^)]*\)", "", md_findings)
    md_bare = re.sub(r"!\[[^\]]*\]\([^)]*\)|^###? .*$", "", md_bare, flags=re.M)
    assert not re.search(r"\d", md_bare)
    assert set(re.findall(r"\]\(#(row-[^)]+)\)", md_findings)) <= set(re.findall(r'<a id="([^"]+)"', markdown))


def test_every_cited_row_shows_a_source_link_status_and_retrieval_time():
    trail, _, page, demo = _build()
    rows = {r["row_id"]: r for r in demo["rows"]}
    table = page[page.index("<h2>Evidence rows</h2>") : page.index("<h2>Reproduce</h2>")]
    for tr in re.findall(r"<tr id=.*?</tr>", table, flags=re.S):
        row_id = re.search(r'<td class="id">([^<]+)</td>', tr).group(1)
        row = rows[row_id]
        if row["source_urls"]:
            assert 'href="https://' in tr and ">200<" in tr, row_id
        else:
            assert "derived from" in tr, row_id
        assert row["retrieved_at"] in tr


def test_no_grade_and_no_overall_score_anywhere():
    _, markdown, page, demo = _build()
    for text in (markdown, re.sub(r'src="data:image/png;base64,[^"]+"', "", page), json.dumps(demo)):
        assert not re.search(r"\bgrade[\s:=\"']+[A-F]\b", text, flags=re.I)
        assert not re.search(r"\b[A-F][+-]?\s+grade\b", text)
        assert not re.search(r"overall[ _]score[\"']?\s*[:=]\s*\d", text, flags=re.I)
        assert "quality_grade" not in text and '"poor"' not in text
        assert "Why there is no grade" in text or "no_grade_note" in text
    composite = next(r for r in demo["rows"] if r["kind"] == "composite")
    assert composite["abstained"] and composite["value"] is None and composite["label"] is None


def test_what_this_is_not_says_county_level_ambient_water_not_your_utility():
    _, markdown, page, _ = _build()
    section = _section(page, "What this is not", "Findings")
    for phrase in ("Not about your utility", "county", "ambient water", "Not tap water", "advice"):
        assert phrase in section and phrase in markdown
    assert len(WHAT_THIS_IS_NOT) >= 5


def test_an_abstaining_source_is_shown_as_unavailable_not_hidden():
    fresno = copy.deepcopy(DEC3_AUDIT)
    fresno["results"] = [r for r in fresno["results"] if r["id"] == "fresno-ca"]
    _, markdown, page, demo = _build(audit=fresno, extent=None, places=None)
    findings = _section(page, "Findings", "Abstentions and gaps")
    assert '<a class="fig na" href="#row-fresno-ca-component-flood">unavailable</a>' in findings
    gaps = _section(page, "Abstentions and gaps", "Why there is no grade")
    assert "0 of 21 nearby gauges report a flood category" in gaps
    assert "0 of 21 nearby gauges report a flood category" in markdown
    assert "fresno-ca/component/flood" in demo["extra"]["abstained_row_ids"]


def test_a_satellite_date_that_could_not_be_read_is_shown_as_unavailable():
    extent = copy.deepcopy(EXTENT)
    bad = extent["dates"][1]
    for key in ("large_water_bodies", "all_water", "scene_cloud_cover_percent", "mask_sha256"):
        bad.pop(key)
    bad.update(abstained=True, abstain_reason="S2A_TEST: catalogue answered HTTP 503")
    extent["change"] = {"abstained": True, "abstain_reason": "one or both dates could not be measured"}
    trail, _, page, _ = _build(extent=extent)
    assert validate_trail(trail) == []
    gaps = _section(page, "Abstentions and gaps", "Why there is no grade")
    assert "HTTP 503" in gaps and "one or both dates could not be measured" in gaps
    findings = _section(page, "Findings", "Abstentions and gaps")
    assert findings.count(">unavailable</a>") >= 4


def test_website_demo_data_is_small_valid_and_carries_no_credentials():
    _, _, _, demo = _build()
    text = json.dumps(demo, indent=1)
    assert len(text.encode()) < 200_000
    assert validate_trail(demo) == []
    assert not re.search(r"api[_-]?key|token=|secret|password|Authorization", text, flags=re.I)
    cited = {
        part["row_id"]
        for section in demo["extra"]["findings"]
        for sentence in section["sentences"]
        for part in sentence
        if isinstance(part, dict)
    }
    assert cited <= {r["row_id"] for r in demo["rows"]}
