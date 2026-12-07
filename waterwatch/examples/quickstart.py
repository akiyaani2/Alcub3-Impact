"""Minimal BasinKit quickstart example."""

from __future__ import annotations

from basinkit import WaterIntel


def main() -> None:
    intel = WaterIntel(timeout=15.0)
    try:
        pulse = intel.pulse(lat=33.4484, lon=-112.0740)
    finally:
        intel.close()

    print("Phoenix Water Pulse")
    print("-------------------")
    # No overall score or letter grade is issued: the composite formula is not validated.
    if pulse["score"]["status"] == "unavailable":
        print("Component findings: unavailable")
        for reason in pulse["score"]["abstention"]["details"]:
            print(f"  - {reason}")
    else:
        for finding in pulse["score"]["findings"]:
            of = f" of {finding['of']}" if finding["of"] is not None else ""
            print(f"  - {finding['finding']}: {finding['value']}{of} ({finding['basis']})")
    print(f"Drought level: {pulse['drought']['drought_level']}")
    print(f"Flood status: {pulse['flood']['flood_status']}")


if __name__ == "__main__":
    main()
