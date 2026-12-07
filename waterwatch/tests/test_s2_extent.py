"""Sentinel-2 water-extent maths and fail-closed behaviour. No network, no imagery."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

np = pytest.importorskip("numpy")

from waterwatch import s2_extent  # noqa: E402

CONFIG = {
    "region_id": "test",
    "stac_api": "https://stac.example",
    "collection": "sentinel-2-l2a",
    "crs": "EPSG:32611",
    "window_utm": [700000, 4000000, 700100, 4000100],
    "ndwi_threshold": 0.0,
    "min_body_km2": 1.0,
    "max_nodata_fraction": 0.001,
}


def test_ndwi_is_positive_over_water_and_negative_over_land():
    green = np.array([[150, 900, 0]], dtype="uint16")
    nir = np.array([[20, 2400, 0]], dtype="uint16")
    out = s2_extent.ndwi(green, nir)
    assert out[0, 0] == pytest.approx((150 - 20) / 170)
    assert out[0, 1] < 0
    assert np.isnan(out[0, 2])  # no data is not water and not land


def test_area_counts_pixels_and_corrects_for_utm_scale():
    mask = np.ones((100, 100), dtype=bool)  # 1 km x 1 km of map pixels
    on_meridian = s2_extent.water_area_km2(mask, xmin=499500.0)
    at_edge = s2_extent.water_area_km2(mask, xmin=749500.0)
    assert on_meridian["pixels"] == at_edge["pixels"] == 10_000
    assert on_meridian["nominal_km2"] == 1.0
    # On the central meridian the map shrinks ground distances (k = 0.9996).
    assert on_meridian["km2"] == pytest.approx(1 / 0.9996**2, abs=1e-4)
    # 250 km east of it the map stretches them, so the ground area is smaller.
    assert at_edge["km2"] < 1.0 < on_meridian["km2"]


def test_small_water_groups_are_dropped_from_the_headline_only():
    pytest.importorskip("scipy")
    mask = np.zeros((50, 50), dtype=bool)
    mask[0:10, 0:10] = True   # 100 pixels
    mask[20:25, 20:25] = True  # 25 pixels
    mask[40, 40] = True        # 1 pixel
    kept, sizes, groups = s2_extent.large_water_bodies(mask, min_pixels=25)
    assert sizes == [100, 25] and groups == 3
    assert int(kept.sum()) == 125 and not kept[40, 40]


def test_quicklook_is_a_png(tmp_path: Path):
    water = np.zeros((40, 40), dtype=bool)
    water[:20] = True
    path = tmp_path / "q.png"
    s2_extent.write_quicklook_png(path, water, water, ~water & False, factor=10)
    assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def _measure(handler, tmp_path: Path) -> dict:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        return s2_extent.measure_date(
            client, CONFIG, {"date": "2026-11-12", "items": ["S2X_TEST"]}, tmp_path
        )
    finally:
        client.close()


def _item(**props) -> dict:
    base = {
        "datetime": "2026-11-12T18:34:15Z",
        "eo:cloud_cover": 0.05,
        "proj:epsg": 32611,
        "earthsearch:boa_offset_applied": True,
    }
    base.update(props)
    return {
        "properties": base,
        "assets": {
            "green": {"href": "https://files.example/B03.tif"},
            "nir": {"href": "https://files.example/B08.tif"},
        },
    }


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (lambda r: httpx.Response(404, json={"code": "NotFound"}), "HTTP 404"),
        (lambda r: httpx.Response(200, text="<html>login</html>"), "payload not recognised"),
        (
            lambda r: httpx.Response(200, json=_item(**{"earthsearch:boa_offset_applied": False})),
            "offset state unknown",
        ),
        (lambda r: httpx.Response(200, json=_item(**{"proj:epsg": 32612})), "projection"),
        (lambda r: httpx.Response(200, json=_item(**{"eo:cloud_cover": None})), "cloud cover"),
        (
            lambda r: httpx.Response(200, json=_item())
            if "stac.example" in str(r.url)
            else httpx.Response(403),
            "HTTP 403",
        ),
    ],
    ids=["missing_item", "html", "offset_unknown", "wrong_projection", "no_cloud", "file_forbidden"],
)
def test_a_date_that_cannot_be_read_abstains_with_no_area(handler, expected, tmp_path: Path):
    record = _measure(handler, tmp_path)
    assert record["abstained"] is True
    assert expected in record["abstain_reason"]
    assert "large_water_bodies" not in record and "all_water" not in record
    assert list(tmp_path.iterdir()) == []


def test_timeout_abstains(tmp_path: Path):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    record = _measure(handler, tmp_path)
    assert record["abstained"] and "ReadTimeout" in record["abstain_reason"]


def test_recorded_lake_mead_result_is_real_imagery_and_internally_consistent():
    import json

    path = Path(__file__).resolve().parents[2] / "observatory" / "results" / "lake-mead-s2-water-extent.json"
    result = json.loads(path.read_text())
    assert result["source"]["login_required"] is False
    assert len(result["dates"]) == 2
    for date in result["dates"]:
        assert not date["abstained"]
        assert date["nodata_pixels"] / date["window_pixels"] <= 0.001
        assert date["large_water_bodies"]["pixels"] <= date["all_water"]["pixels"]
        assert len(date["mask_sha256"]) == 64
        for item in date["items"]:
            assert item["http_status"] == 200
            assert all(f["http_status"] == 200 for f in item["files"].values())
            assert all(f["url"].endswith((".tif",)) for f in item["files"].values())
