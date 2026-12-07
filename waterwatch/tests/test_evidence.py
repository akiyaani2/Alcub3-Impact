"""Evidence-trail schema, validator and lossless conversion of the recorded audit."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from waterwatch.evidence import (
    SCHEMA_PATH,
    audit_to_trail,
    json_schema,
    trail_to_audit,
    validate_trail,
)

AUDIT_PATH = Path(__file__).resolve().parents[1] / "benchmarks" / "live-connector-audit-2026-12-03.json"
AUDIT = json.loads(AUDIT_PATH.read_text())


@pytest.fixture()
def trail() -> dict:
    return audit_to_trail(copy.deepcopy(AUDIT), source_document=AUDIT_PATH.name)


def _row(trail: dict, row_id: str) -> dict:
    return next(r for r in trail["rows"] if r["row_id"] == row_id)


def test_schema_file_matches_the_models():
    assert json.loads(SCHEMA_PATH.read_text()) == json_schema()


def test_recorded_audit_converts_and_validates(trail):
    assert validate_trail(trail) == []
    assert len(trail["places"]) == 10
    # Survives a JSON round trip unchanged, so the file on disk is the same trail.
    assert json.loads(json.dumps(trail)) == trail


def test_conversion_is_lossless(trail):
    assert trail_to_audit(json.loads(json.dumps(trail))) == AUDIT


def test_committed_trail_is_the_conversion_of_the_committed_audit(trail):
    committed = json.loads(AUDIT_PATH.with_suffix(".evidence.json").read_text())
    assert committed == trail


def test_every_stated_figure_carries_its_source(trail):
    figures = [r for r in trail["rows"] if r["kind"] == "figure" and not r["abstained"]]
    assert figures
    for row in figures:
        assert row["source_urls"] and row["http_statuses"], row["row_id"]
        assert all(status == 200 for status in row["http_statuses"]), row["row_id"]
        assert row["retrieved_at"] and row["spatial_basis"]


def test_the_fresno_abstention_is_visible(trail):
    flood = _row(trail, "fresno-ca/component/flood")
    assert flood["abstained"] and flood["value"] is None
    assert "0 of 21 nearby gauges" in flood["abstain_reason"]
    assert flood["evidence_tag"] == "Unavailable"
    composite = _row(trail, "fresno-ca/component/composite")
    assert composite["abstained"] and composite["label"] is None


def test_record_age_is_carried(trail):
    row = _row(trail, "phoenix-az/figure/results_screened")
    assert row["observed_at"] == "2026-06-03" and row["record_age_days"] == 183.2


def _break(trail: dict, row_id: str, **changes) -> list[str]:
    broken = copy.deepcopy(trail)
    _row(broken, row_id).update(changes)
    return validate_trail(broken)


def test_validator_rejects_a_value_on_an_abstained_row(trail):
    problems = _break(trail, "fresno-ca/component/flood", value=0)
    assert any("abstained rows must not carry a value" in p for p in problems)


def test_validator_rejects_abstention_without_a_reason(trail):
    problems = _break(trail, "fresno-ca/component/flood", abstain_reason="  ")
    assert any("abstained without a reason" in p for p in problems)


def test_validator_rejects_a_missing_value_that_is_not_an_abstention(trail):
    problems = _break(trail, "phoenix-az/figure/systems_checked", value=None)
    assert any("no value and not abstained" in p for p in problems)


def test_validator_rejects_a_figure_with_no_source(trail):
    problems = _break(trail, "phoenix-az/figure/systems_checked", source_urls=[], derived_from=[])
    assert any("needs a source URL or derived_from" in p for p in problems)


def test_validator_rejects_credentials_in_urls(trail):
    url = "https://example.gov/data?api_key=abc123&x=1"
    problems = _break(trail, "phoenix-az/figure/systems_checked", source_urls=[url])
    assert any("credential-like query parameter 'api_key'" in p for p in problems)
    problems = _break(trail, "phoenix-az/figure/systems_checked", source_urls=["http://example.gov/x"])
    assert any("not an https URL" in p for p in problems)


def test_validator_rejects_wrong_record_age(trail):
    problems = _break(trail, "phoenix-az/figure/results_screened", record_age_days=3.0)
    assert any("does not match retrieved_at - observed_at" in p for p in problems)


def test_validator_rejects_duplicates_dangling_links_and_unknown_fields(trail):
    broken = copy.deepcopy(trail)
    broken["rows"].append(copy.deepcopy(broken["rows"][0]))
    assert any("duplicate row_id" in p for p in validate_trail(broken))
    problems = _break(trail, "phoenix-az/component/quality", derived_from=["nowhere"])
    assert any("derived_from unknown row" in p for p in problems)
    problems = _break(trail, "phoenix-az/component/quality", grade="A")
    assert any(p.startswith("schema:") for p in problems)
    problems = _break(trail, "phoenix-az/component/quality", evidence_tag="Validated")
    assert any(p.startswith("schema:") for p in problems)
