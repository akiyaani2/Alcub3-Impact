"""Surface-water extent from real Sentinel-2 L2A imagery, with no login.

What is real here: the pixels. Green (B03) and near-infrared (B08) surface reflectance
are read from the public Sentinel-2 L2A cloud-optimised GeoTIFFs listed by the Element 84
Earth Search STAC API (an open catalogue; the files sit in a public AWS bucket and are
read anonymously with HTTP range requests, so only the blocks under the window are
fetched). Nothing is synthetic and nothing is interpolated.

What this is not: a validated lake-area product. Water is "NDWI above a fixed
threshold", cloud cover is the catalogue's scene-level figure (no cloud mask is applied),
and the result has not been compared with a reference such as a gauge-derived area.

The run is pinned: the region file lists the exact STAC item ids, the window and the
threshold. Re-running reads the same files and must give the same pixel counts; the
mask's SHA-256 is recorded so a silent change in the source files is detectable.

Fails closed: if an item cannot be fetched, was not offset-harmonised, is in another
projection, or leaves more than the allowed share of the window without data, no area
is written for that date; the date is recorded as abstained with the reason.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

import httpx

PIXEL_M = 10.0
EARTH_RADIUS_M = 6_378_137.0
UTM_K0 = 0.9996
UTM_FALSE_EASTING = 500_000.0
# Reflectance = DN * 0.0001 for Earth Search items whose BOA offset is already applied
# (checked on 2026-12-03: deep-water B08 digital numbers over Boulder Basin are ~20,
# not ~1020). Items without that flag are refused rather than guessed at.
REFLECTANCE_SCALE = 0.0001
BANDS = {"green": "B03", "nir": "B08"}


class ExtentUnavailable(Exception):
    """Raised when a date cannot be measured; carries the reason that is recorded."""


# ---------------------------------------------------------------- pure functions


def ndwi(green, nir):
    """McFeeters NDWI = (green - nir) / (green + nir); NaN where the sum is zero."""
    import numpy as np

    g = green.astype("float32")
    n = nir.astype("float32")
    total = g + n
    out = np.full(g.shape, np.nan, dtype="float32")
    np.divide(g - n, total, out=out, where=total > 0)
    return out


def utm_area_factor(easting_m):
    """True ground area of a unit of UTM map area at a given easting (first order).

    UTM stretches distances by k = k0 * (1 + x^2 / (2 R^2)) away from the central
    meridian, so a 10 m x 10 m map pixel covers 100 / k^2 square metres on the ground.
    """
    x = (easting_m - UTM_FALSE_EASTING) / UTM_K0
    k = UTM_K0 * (1.0 + (x * x) / (2.0 * EARTH_RADIUS_M * EARTH_RADIUS_M))
    return 1.0 / (k * k)


def water_area_km2(mask, xmin: float) -> dict:
    """Area of a boolean water mask on a 10 m UTM grid whose left edge is ``xmin``."""
    import numpy as np

    cols = mask.sum(axis=0, dtype="int64")
    eastings = xmin + (np.arange(mask.shape[1]) + 0.5) * PIXEL_M
    corrected_m2 = float((cols * utm_area_factor(eastings)).sum() * PIXEL_M * PIXEL_M)
    pixels = int(cols.sum())
    return {
        "pixels": pixels,
        "nominal_km2": round(pixels * PIXEL_M * PIXEL_M / 1e6, 4),
        "km2": round(corrected_m2 / 1e6, 4),
    }


def large_water_bodies(mask, min_pixels: int):
    """Water pixels that belong to an 8-connected group of at least ``min_pixels``.

    Returns the filtered mask, the pixel count of each kept group (largest first) and
    the number of groups before filtering.
    """
    import numpy as np
    from scipy import ndimage

    labels, count = ndimage.label(mask, structure=np.ones((3, 3), dtype=bool))
    sizes = np.bincount(labels.ravel())
    sizes[0] = 0
    keep = sizes >= min_pixels
    return keep[labels], sorted((int(s) for s in sizes[keep]), reverse=True), int(count)


def write_quicklook_png(path: Path, water, main, nodata, factor: int = 10) -> None:
    """Small palette PNG: land grey, large water bodies blue, other water orange."""
    import numpy as np

    h = (water.shape[0] // factor) * factor
    w = (water.shape[1] // factor) * factor

    def share(a):
        return a[:h, :w].reshape(h // factor, factor, w // factor, factor).mean(axis=(1, 3))

    img = np.zeros((h // factor, w // factor), dtype="uint8")
    img[share(water) >= 0.5] = 2
    img[share(main) >= 0.5] = 1
    img[share(nodata) >= 0.5] = 3
    palette = bytes([232, 230, 224, 31, 111, 178, 217, 119, 6, 0, 0, 0])

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + row.tobytes() for row in img)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", img.shape[1], img.shape[0], 8, 3, 0, 0, 0))
        + chunk(b"PLTE", palette)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


# ---------------------------------------------------------------- network


def _fetch_item(client: httpx.Client, api: str, collection: str, item_id: str, crs: str) -> dict:
    url = f"{api}/collections/{collection}/items/{item_id}"
    try:
        resp = client.get(url)
    except httpx.HTTPError as exc:
        raise ExtentUnavailable(f"{item_id}: catalogue request failed ({type(exc).__name__})")
    if resp.status_code != 200:
        raise ExtentUnavailable(f"{item_id}: catalogue answered HTTP {resp.status_code}")
    try:
        item = resp.json()
        props = item["properties"]
        assets = {name: item["assets"][name]["href"] for name in BANDS}
    except (ValueError, KeyError, TypeError):
        raise ExtentUnavailable(f"{item_id}: catalogue payload not recognised")
    if props.get("earthsearch:boa_offset_applied") is not True:
        raise ExtentUnavailable(f"{item_id}: reflectance offset state unknown; not guessing")
    if f"EPSG:{props.get('proj:epsg')}" != crs:
        raise ExtentUnavailable(f"{item_id}: projection EPSG:{props.get('proj:epsg')} != {crs}")
    cloud = props.get("eo:cloud_cover")
    if isinstance(cloud, bool) or not isinstance(cloud, (int, float)):
        raise ExtentUnavailable(f"{item_id}: no scene cloud cover in catalogue")
    files = {}
    for name, href in assets.items():
        if not href.startswith("https://"):
            raise ExtentUnavailable(f"{item_id}: {name} asset is not an https URL")
        try:
            head = client.head(href)
        except httpx.HTTPError as exc:
            raise ExtentUnavailable(f"{item_id}: {name} file unreachable ({type(exc).__name__})")
        if head.status_code != 200:
            raise ExtentUnavailable(f"{item_id}: {name} file answered HTTP {head.status_code}")
        files[name] = {
            "band": BANDS[name],
            "url": href,
            "http_status": head.status_code,
            "etag": head.headers.get("etag"),
            "last_modified": head.headers.get("last-modified"),
            "file_bytes": int(head.headers.get("content-length") or 0) or None,
        }
    return {
        "item_id": item_id,
        "item_url": url,
        "http_status": resp.status_code,
        "datetime": props.get("datetime"),
        "platform": props.get("platform"),
        "cloud_cover_percent": float(cloud),
        "processing_baseline": props.get("s2:processing_baseline"),
        "product_uri": props.get("s2:product_uri"),
        "files": files,
    }


def _read_mosaic(items: list[dict], window_utm: list[float]):
    """Place each tile's part of the window on one 10 m grid; first listed tile wins."""
    import numpy as np
    import rasterio
    from rasterio.windows import Window

    xmin, ymin, xmax, ymax = window_utm
    width = int(round((xmax - xmin) / PIXEL_M))
    height = int(round((ymax - ymin) / PIXEL_M))
    green = np.zeros((height, width), dtype="uint16")
    nir = np.zeros((height, width), dtype="uint16")
    env = {
        "AWS_NO_SIGN_REQUEST": "YES",
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_MAX_RETRY": "4",
        "GDAL_HTTP_RETRY_DELAY": "2",
    }
    with rasterio.Env(**env):
        for item in items:
            tiles = {}
            placement = None
            for name in BANDS:
                with rasterio.open("/vsicurl/" + item["files"][name]["url"]) as ds:
                    t = ds.transform
                    if (t.a, t.e) != (PIXEL_M, -PIXEL_M) or (t.c - xmin) % PIXEL_M or (
                        ymax - t.f
                    ) % PIXEL_M:
                        raise ExtentUnavailable(f"{item['item_id']}: {name} grid is not aligned")
                    left = max(xmin, t.c)
                    right = min(xmax, t.c + ds.width * PIXEL_M)
                    top = min(ymax, t.f)
                    bottom = max(ymin, t.f - ds.height * PIXEL_M)
                    if right <= left or top <= bottom:
                        placement = None
                        break
                    win = Window(
                        int((left - t.c) / PIXEL_M),
                        int((t.f - top) / PIXEL_M),
                        int((right - left) / PIXEL_M),
                        int((top - bottom) / PIXEL_M),
                    )
                    tiles[name] = ds.read(1, window=win)
                    placement = (
                        int((ymax - top) / PIXEL_M),
                        int((left - xmin) / PIXEL_M),
                        int(win.height),
                        int(win.width),
                    )
            if placement is None:
                item["window_pixels_used"] = 0
                continue
            r, c, h, w = placement
            valid = (tiles["green"] > 0) & (tiles["nir"] > 0)
            empty = (green[r : r + h, c : c + w] == 0) & (nir[r : r + h, c : c + w] == 0)
            take = valid & empty
            green[r : r + h, c : c + w][take] = tiles["green"][take]
            nir[r : r + h, c : c + w][take] = tiles["nir"][take]
            item["window_pixels_used"] = int(take.sum())
    return green, nir


def measure_date(client: httpx.Client, config: dict, entry: dict, out_dir: Path) -> dict:
    """Measure one date. Returns a record that either carries an area or abstains."""
    import numpy as np

    record = {
        "date": entry["date"],
        "abstained": False,
        "abstain_reason": None,
        "retrieved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "items": [],
    }
    try:
        record["items"] = [
            _fetch_item(client, config["stac_api"], config["collection"], item_id, config["crs"])
            for item_id in entry["items"]
        ]
        green, nir = _read_mosaic(record["items"], config["window_utm"])
        nodata = (green == 0) | (nir == 0)
        nodata_fraction = float(nodata.mean())
        if nodata_fraction > config["max_nodata_fraction"]:
            raise ExtentUnavailable(
                f"{nodata_fraction:.4%} of the window has no data "
                f"(limit {config['max_nodata_fraction']:.4%})"
            )
        index = ndwi(green, nir)
        water = (index > config["ndwi_threshold"]) & ~nodata
        main, body_pixels, components = large_water_bodies(
            water, int(config["min_body_km2"] * 1e6 / (PIXEL_M * PIXEL_M))
        )
    except ExtentUnavailable as exc:
        record["abstained"] = True
        record["abstain_reason"] = str(exc)
        return record
    except Exception as exc:  # noqa: BLE001 - any read failure must abstain, not crash
        record["abstained"] = True
        record["abstain_reason"] = f"imagery read failed ({type(exc).__name__}: {exc})"
        return record

    xmin = config["window_utm"][0]
    quicklook = f"{config['region_id']}-s2-water-{entry['date']}.png"
    write_quicklook_png(out_dir / quicklook, water, main, nodata)
    covers = [item["cloud_cover_percent"] for item in record["items"]]
    record.update(
        {
            "all_water": water_area_km2(water, xmin),
            "large_water_bodies": {
                **water_area_km2(main, xmin),
                "min_body_km2": config["min_body_km2"],
                "bodies": len(body_pixels),
                "body_nominal_km2": [round(p * PIXEL_M * PIXEL_M / 1e6, 4) for p in body_pixels],
            },
            "water_components": int(components),
            "window_pixels": int(water.size),
            "nodata_pixels": int(nodata.sum()),
            "scene_cloud_cover_percent": {
                "max": round(max(covers), 4),
                "by_item": {i["item_id"]: round(i["cloud_cover_percent"], 4) for i in record["items"]},
                "basis": "catalogue eo:cloud_cover for each whole 110 km tile, not for the "
                "window; no cloud mask was applied",
            },
            "mask_sha256": hashlib.sha256(np.packbits(water).tobytes()).hexdigest(),
            "quicklook_png": quicklook,
        }
    )
    return record


def run(config_path: Path, out_dir: Path) -> dict:
    config = json.loads(config_path.read_text())
    out_dir.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60.0, follow_redirects=False) as client:
        dates = [measure_date(client, config, entry, out_dir) for entry in config["dates"]]
    result = {
        "product": "sentinel2_ndwi_water_extent",
        "evidence_tag": "Bounded",
        "region_id": config["region_id"],
        "name": config["name"],
        "method": {
            "index": "NDWI (McFeeters) = (B03 - B08) / (B03 + B08)",
            "water_rule": f"NDWI > {config['ndwi_threshold']}",
            "reflectance": "surface reflectance, Sentinel-2 L2A, DN * 0.0001 (offset already applied)",
            "pixel_m": PIXEL_M,
            "crs": config["crs"],
            "window_utm": config["window_utm"],
            "window_note": config["window_note"],
            "mosaic_rule": "tiles are placed in the listed order; the first tile with data wins",
            "area_rule": "pixel count x 100 m2, corrected per column for UTM scale distortion",
            "headline": "large_water_bodies = water pixels in 8-connected groups of at least "
            f"{config['min_body_km2']} km2; all_water also counts every smaller group",
        },
        "source": {
            "catalogue": config["stac_api"],
            "collection": config["collection"],
            "login_required": False,
        },
        "limits": [
            "Not validated against a reference area; NDWI > 0 is a convention, not a calibration.",
            "No cloud, cloud-shadow or terrain-shadow mask. Low-sun November scenes have deep "
            "canyon shadows, which NDWI can misread in either direction.",
            "Cloud cover is the catalogue's whole-tile figure, not measured inside the window.",
            "The window cuts the Colorado River east of Pearce Ferry and includes about 3 km "
            "of river below Hoover Dam.",
            "The minimum-size rule was chosen after looking at the first mask: the lake "
            "classifies as several pieces because the shadowed canyon at The Narrows "
            "(between Boulder Basin and Virgin Basin) does not classify as water, so a "
            "'largest piece' rule dropped Boulder Basin. Water in such shadowed reaches is "
            "missing from both figures.",
            "Two dates only. A difference between them is not a trend.",
            "Overlapping tiles are processed separately upstream and differ slightly; the "
            "mosaic order is fixed so the result is repeatable, not because one tile is better.",
        ],
        "dates": dates,
    }
    ok = [d for d in dates if not d["abstained"]]
    if len(ok) == 2:
        a, b = ok[0]["large_water_bodies"]["km2"], ok[1]["large_water_bodies"]["km2"]
        result["change"] = {
            "from": ok[0]["date"],
            "to": ok[1]["date"],
            "large_water_bodies_km2": round(b - a, 4),
            "large_water_bodies_percent": round((b - a) / a * 100, 2) if a else None,
            "abstained": False,
        }
    else:
        result["change"] = {
            "abstained": True,
            "abstain_reason": "one or both dates could not be measured",
        }
    return result


def comparable(result: dict) -> list:
    """The parts of a result that must be identical on a re-run."""
    return [
        (d["date"], d.get("mask_sha256"), d.get("large_water_bodies"), d.get("all_water"), d["abstained"])
        for d in result["dates"]
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path, help="output directory")
    parser.add_argument(
        "--check",
        type=Path,
        help="compare with a recorded result file instead of overwriting it; exit 1 on any difference",
    )
    args = parser.parse_args(argv)
    recorded = json.loads(args.check.read_text()) if args.check else None
    result = run(args.config, args.out)
    name = f"{result['region_id']}-s2-water-extent.json"
    (args.out / name).write_text(json.dumps(result, indent=2) + "\n")
    for d in result["dates"]:
        if d["abstained"]:
            print(f"{d['date']}: UNAVAILABLE - {d['abstain_reason']}")
        else:
            print(
                f"{d['date']}: large water bodies {d['large_water_bodies']['km2']} km2 in "
                f"{d['large_water_bodies']['bodies']} pieces, all water "
                f"{d['all_water']['km2']} km2, scene cloud cover <= "
                f"{d['scene_cloud_cover_percent']['max']}%, mask {d['mask_sha256'][:12]}"
            )
    if args.check:
        same = comparable(recorded) == comparable(result)
        print("re-run matches the recorded result" if same else "RE-RUN DIFFERS from the record")
        return 0 if same else 1
    return 1 if any(d["abstained"] for d in result["dates"]) else 0


if __name__ == "__main__":
    sys.exit(main())
