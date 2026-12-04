"""Tests for water health scoring algorithm."""

from waterwatch.score import WaterScorer


def test_perfect_score():
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 95},
        drought={"drought_score": 0, "drought_level": "None", "description": "No drought", "risk": "low"},
        flood={"flood_score": 0, "flood_status": "normal", "risk": "minimal"},
    )

    assert len(result["concerns"]) == 0
    assert scorer.unvalidated_composite(
        quality={"quality_score": 95},
        drought={"drought_score": 0},
        flood={"flood_score": 0},
    ) >= 90


def test_poor_quality():
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 30},
        drought={"drought_score": 0, "drought_level": "None"},
        flood={"flood_score": 0, "flood_status": "normal"},
    )

    assert any(c["area"] == "water_quality" for c in result["concerns"])


def test_severe_drought():
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 80},
        drought={"drought_score": 4, "drought_level": "D4", "description": "Exceptional drought", "risk": "critical"},
        flood={"flood_score": 0, "flood_status": "normal"},
    )

    assert any(c["area"] == "drought" for c in result["concerns"])


def test_flooding():
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 80},
        drought={"drought_score": 0, "drought_level": "None"},
        flood={"flood_score": 80, "flood_status": "major_flooding", "risk": "critical"},
    )

    assert any(c["area"] == "flood_risk" for c in result["concerns"])


def test_score_bounds():
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 0},
        drought={"drought_score": 5},
        flood={"flood_score": 100, "flood_status": "major_flooding"},
    )

    assert result["overall_score"] is None
    worst = scorer.unvalidated_composite(
        quality={"quality_score": 0}, drought={"drought_score": 5}, flood={"flood_score": 100}
    )
    assert 0 <= worst <= 100


def test_methodology_included():
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 50},
        drought={"drought_score": 1},
        flood={"flood_score": 10, "flood_status": "normal"},
    )

    assert "methodology" in result
    assert result["methodology"]["version"] == "v0.1"
    assert "weights" in result["methodology"]


def test_no_overall_score_or_letter_grade_is_published():
    """The composite is unvalidated, so healthy inputs still produce no grade."""
    scorer = WaterScorer()
    result = scorer.compute(
        quality={"quality_score": 95},
        drought={"drought_score": 0, "drought_level": "None"},
        flood={"flood_score": 0, "flood_status": "normal"},
    )

    assert result["status"] == "withheld"
    assert result["overall_score"] is None
    assert "grade" not in result and "grade_label" not in result
    assert "not validated" in result["composite_withheld"]["reason"]
    assert set(result["components"]) == {"quality", "drought", "flood"}
    assert {f["component"] for f in result["findings"]} == {"drought", "flood"}


def test_unvalidated_composite_never_substitutes_defaults():
    scorer = WaterScorer()
    assert scorer.unvalidated_composite(
        quality={"quality_score": None}, drought={"drought_score": 0}, flood={"flood_score": 0}
    ) is None
    assert scorer.unvalidated_composite(
        quality={"quality_score": 60}, drought={"drought_score": 1}, flood={"flood_score": 0}
    ) == round(60 * 0.45 + 80 * 0.30 + 100 * 0.25)
