"""Composite water health scoring algorithm."""

from __future__ import annotations


# Weights for composite score (must sum to 1.0)
WEIGHTS = {
    "quality": 0.45,    # Water quality is the primary concern
    "drought": 0.30,    # Drought risk affects availability
    "flood": 0.25,      # Flood risk affects safety and infrastructure
}

# The composite is computed but not published. In the 2026-12-03 live audit, 8 of 10
# quality inputs sat at the formula's floor of 10 (the formula subtracts 10 per county
# water system in violation and 5 per sample row over a screening threshold, and predates
# real data), so the weighted number mostly restated the drought level. Until the formula
# is validated against a reference chosen in advance, no overall score and no letter
# grade is issued: output carries the component findings instead.
COMPOSITE_VALIDATED = False
COMPOSITE_WITHHELD_REASON = (
    "composite: withheld, formula not validated (8 of 10 quality inputs sat at the "
    "formula floor in the 2026-12-03 audit); see component findings"
)

# Raw input each component must carry. A missing or null value means "unknown",
# never "fine": the scorer abstains instead of substituting a best-case default.
REQUIRED_INPUT = {
    "quality": "quality_score",
    "drought": "drought_score",
    "flood": "flood_score",
}


class WaterScorer:
    """Computes composite water health score from quality, drought, and flood data."""

    @staticmethod
    def _unavailable_reasons(name: str, payload: dict) -> list[str]:
        """Return why a component cannot be scored, or [] if it can."""
        key = REQUIRED_INPUT[name]
        if payload.get("status") == "unavailable":
            return list(payload.get("unavailable_reasons") or [f"{name}: source unavailable"])
        value = payload.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return [f"{name}: missing {key}"]
        return []

    def compute(self, *, quality: dict, drought: dict, flood: dict) -> dict:
        payloads = {"quality": quality, "drought": drought, "flood": flood}
        unavailable = {
            name: reasons
            for name, payload in payloads.items()
            if (reasons := self._unavailable_reasons(name, payload))
        }
        if unavailable:
            return self._abstain(payloads, unavailable)

        # Extract component scores (0-100 scale, higher = better)
        quality_score = quality["quality_score"]
        drought_score = self._drought_to_score(drought["drought_score"])
        flood_score = self._flood_to_score(flood["flood_score"])

        # Top concerns
        concerns = []
        if quality_score < 60:
            concerns.append({
                "area": "water_quality",
                "severity": "high" if quality_score < 40 else "moderate",
                "detail": f"Water quality score: {quality_score}/100",
            })
        if drought.get("drought_score", 0) >= 2:
            concerns.append({
                "area": "drought",
                "severity": drought.get("risk", "moderate"),
                "detail": drought.get("description", "Drought conditions detected"),
            })
        if flood.get("flood_score", 0) >= 30:
            concerns.append({
                "area": "flood_risk",
                "severity": flood.get("risk", "moderate"),
                "detail": f"Flood status: {flood.get('flood_status', 'unknown')}",
            })

        return {
            "status": "withheld",
            "abstention": None,
            "composite_withheld": {
                "reason": COMPOSITE_WITHHELD_REASON,
                "validated": COMPOSITE_VALIDATED,
            },
            "evidence_tier": "estimated",
            "overall_score": None,
            "findings": self._findings(quality, drought, flood),
            "components": {
                "quality": {
                    "score": quality_score,
                    "weight": WEIGHTS["quality"],
                    "weighted": round(quality_score * WEIGHTS["quality"], 1),
                },
                "drought": {
                    "score": drought_score,
                    "weight": WEIGHTS["drought"],
                    "weighted": round(drought_score * WEIGHTS["drought"], 1),
                    "raw_level": drought.get("drought_level", "None"),
                },
                "flood": {
                    "score": flood_score,
                    "weight": WEIGHTS["flood"],
                    "weighted": round(flood_score * WEIGHTS["flood"], 1),
                    "raw_status": flood.get("flood_status", "normal"),
                },
            },
            "concerns": concerns,
            "methodology": {
                "version": "v0.1",
                "evidence_tier": "estimated",
                "weights": WEIGHTS,
                "note": "No overall score or letter grade is issued: the composite formula "
                        "is not validated. Component findings are reported from EPA "
                        "drinking-water records, Water Quality Portal samples, NOAA gauges "
                        "and the US Drought Monitor.",
            },
        }

    def unvalidated_composite(self, *, quality: dict, drought: dict, flood: dict) -> int | None:
        """The weighted 0-100 number, for research only. Never published, never graded.

        Returns ``None`` if any input is unavailable; no default is substituted.
        """
        payloads = {"quality": quality, "drought": drought, "flood": flood}
        if any(self._unavailable_reasons(name, p) for name, p in payloads.items()):
            return None
        composite = (
            quality["quality_score"] * WEIGHTS["quality"]
            + self._drought_to_score(drought["drought_score"]) * WEIGHTS["drought"]
            + self._flood_to_score(flood["flood_score"]) * WEIGHTS["flood"]
        )
        return max(0, min(100, round(composite)))

    @staticmethod
    def _findings(quality: dict, drought: dict, flood: dict) -> list[dict]:
        """What each component actually read, in counts and categories, not scores."""
        findings = []
        details = (quality.get("source_details") or {}).get("epa_echo_violations") or {}
        if details.get("systems_checked") is not None:
            findings.append({
                "component": "quality",
                "finding": "active community water systems in current violation",
                "value": quality.get("violation_count"),
                "of": details.get("systems_checked"),
                "basis": "county containing the point, not one utility",
            })
        if quality.get("results_screened") is not None:
            findings.append({
                "component": "quality",
                "finding": "sample result rows over a screening threshold",
                "value": len(quality.get("contaminants_exceeding_limits", [])),
                "of": quality.get("results_screened"),
                "basis": "ambient-water samples within the search radius, not tap water",
            })
        if drought.get("drought_level") is not None:
            findings.append({
                "component": "drought",
                "finding": "worst US Drought Monitor category present in the county",
                "value": drought.get("drought_level"),
                "of": None,
                "basis": f"county, map of {drought.get('map_date')}",
            })
        if flood.get("flood_status") is not None:
            findings.append({
                "component": "flood",
                "finding": "worst observed flood category among readable nearby gauges",
                "value": flood.get("flood_status"),
                "of": flood.get("gauges_readable"),
                "basis": "nearest NOAA gauges within 50 miles of the point",
            })
        return findings

    def _abstain(self, payloads: dict, unavailable: dict) -> dict:
        """Refuse to grade when any weighted component is unknown.

        No partial composite is produced: re-weighting the surviving components would
        publish a number that silently means something different from every other score.
        Components that *are* readable are still reported individually.
        """
        to_score = {
            "quality": lambda v: v,
            "drought": self._drought_to_score,
            "flood": self._flood_to_score,
        }
        components = {}
        for name, payload in payloads.items():
            if name in unavailable:
                components[name] = {
                    "status": "unavailable",
                    "score": None,
                    "weight": WEIGHTS[name],
                    "weighted": None,
                    "unavailable_reasons": unavailable[name],
                }
            else:
                score = to_score[name](payload[REQUIRED_INPUT[name]])
                components[name] = {
                    "status": "ok",
                    "score": score,
                    "weight": WEIGHTS[name],
                    "weighted": round(score * WEIGHTS[name], 1),
                }
        reasons = [r for name in sorted(unavailable) for r in unavailable[name]]
        return {
            "status": "unavailable",
            "abstention": {
                "reason": "One or more weighted inputs could not be read; no grade issued.",
                "unavailable_components": sorted(unavailable),
                "details": reasons,
            },
            "evidence_tier": "unavailable",
            "overall_score": None,
            "findings": [],
            "components": components,
            "concerns": [],
            "methodology": {
                "version": "v0.1",
                "evidence_tier": "unavailable",
                "weights": WEIGHTS,
                "note": "No score is issued when a federal source fails, times out, or "
                        "returns a payload BasinKit does not recognise. Missing data is "
                        "never scored as good conditions.",
            },
        }

    @staticmethod
    def _drought_to_score(drought_level: int) -> int:
        """Convert drought level (0-5, higher=worse) to score (0-100, higher=better)."""
        return max(0, 100 - drought_level * 20)

    @staticmethod
    def _flood_to_score(flood_score: int) -> int:
        """Convert flood score (0-100, higher=worse) to score (0-100, higher=better)."""
        return max(0, 100 - flood_score)
