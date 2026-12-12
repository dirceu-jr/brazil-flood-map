"""
Optional offline HAND precomputation utility for populating Cloudflare R2 cache.
Computes HAND JSON packages locally using AWS Terrarium tiles + public/data/boundaries/*.json
and writes them to cache/hand/{gauge_id}_v2.json (ready for upload to R2 under cache/hand/).

Usage:
  python3 scripts/precompute_hand.py 64380000 58040000
  python3 scripts/precompute_hand.py --live-only
"""

from __future__ import annotations

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from hand_engine import (  # noqa: E402
    TERRARIUM_URL,
    choose_zoom_for_bounds,
    compute_hand_from_dem,
    decode_terrarium_png,
    geojson_bounds,
    lonlat_to_tile_xy,
    tile_xy_to_lonlat,
)

DATA_DIR = ROOT / "public" / "data"
BOUNDARIES_DIR = DATA_DIR / "boundaries"
TILE_CACHE = ROOT / "cache" / "terrarium"
HAND_CACHE = ROOT / "cache" / "hand"
TILE_CACHE.mkdir(parents=True, exist_ok=True)
HAND_CACHE.mkdir(parents=True, exist_ok=True)


def fetch_tile_local(z: int, x: int, y: int) -> np.ndarray:
    tile_path = TILE_CACHE / str(z) / str(x) / f"{y}.png"
    if tile_path.exists():
        raw = tile_path.read_bytes()
    else:
        resp = requests.get(TERRARIUM_URL.format(z=z, x=x, y=y), timeout=20)
        resp.raise_for_status()
        raw = resp.content
        tile_path.parent.mkdir(parents=True, exist_ok=True)
        tile_path.write_bytes(raw)
    return decode_terrarium_png(raw)


def fetch_dem_local(geom: dict[str, Any], target_max_dim: int = 220) -> tuple[np.ndarray, list[float], float]:
    minx, miny, maxx, maxy = geojson_bounds(geom)
    pad_x = max((maxx - minx) * 0.06, 0.005)
    pad_y = max((maxy - miny) * 0.06, 0.005)
    w, s, e, n = minx - pad_x, miny - pad_y, maxx + pad_x, maxy + pad_y

    z = choose_zoom_for_bounds(w, s, e, n, max_tiles=16)
    tx0_f, ty1_f = lonlat_to_tile_xy(w, s, z)
    tx1_f, ty0_f = lonlat_to_tile_xy(e, n, z)
    tx0, tx1 = int(math.floor(tx0_f)), int(math.floor(tx1_f))
    ty0, ty1 = int(math.floor(ty0_f)), int(math.floor(ty1_f))

    coords = [(z, tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        tiles = list(pool.map(lambda c: fetch_tile_local(*c), coords))

    nx, ny = tx1 - tx0 + 1, ty1 - ty0 + 1
    mosaic = np.zeros((ny * 256, nx * 256), dtype=np.float32)
    for (_, tx, ty), tile in zip(coords, tiles):
        r0, c0 = (ty - ty0) * 256, (tx - tx0) * 256
        mosaic[r0 : r0 + 256, c0 : c0 + 256] = tile

    px0 = max(0, int(round((tx0_f - tx0) * 256)))
    px1 = min(mosaic.shape[1], int(round((tx1_f - tx0) * 256)))
    py0 = max(0, int(round((ty0_f - ty0) * 256)))
    py1 = min(mosaic.shape[0], int(round((ty1_f - ty0) * 256)))

    cropped = mosaic[py0:py1, px0:px1]
    h, w_px = cropped.shape
    if h < 16 or w_px < 16:
        cropped = mosaic
        h, w_px = cropped.shape
        west_lon, north_lat = tile_xy_to_lonlat(tx0, ty0, z)
        east_lon, south_lat = tile_xy_to_lonlat(tx1 + 1, ty1 + 1, z)
    else:
        west_lon, north_lat = tile_xy_to_lonlat(tx0 + px0 / 256.0, ty0 + py0 / 256.0, z)
        east_lon, south_lat = tile_xy_to_lonlat(tx0 + px1 / 256.0, ty0 + py1 / 256.0, z)

    scale = min(1.0, target_max_dim / float(max(h, w_px)))
    if scale < 0.99:
        new_h = max(32, int(round(h * scale)))
        new_w = max(32, int(round(w_px * scale)))
        cropped = np.asarray(
            Image.fromarray(cropped, mode="F").resize((new_w, new_h), Image.BILINEAR),
            dtype=np.float32,
        )
        h, w_px = cropped.shape

    mid_lat = 0.5 * (south_lat + north_lat)
    km_w = abs(east_lon - west_lon) * 111.32 * math.cos(math.radians(mid_lat))
    km_h = abs(north_lat - south_lat) * 110.57
    pixel_size_m = 0.5 * ((km_w * 1000.0 / w_px) + (km_h * 1000.0 / h))
    return cropped, [south_lat, west_lon, north_lat, east_lon], pixel_size_m


def main() -> None:
    metadata = json.loads((DATA_DIR / "catchments_metadata.json").read_text(encoding="utf-8"))
    args = sys.argv[1:]
    if not args or "--all" in args:
        target_ids = sorted(metadata.keys())
    elif "--live-only" in args:
        snap = json.loads((DATA_DIR / "live_snapshot.json").read_text(encoding="utf-8"))
        target_ids = sorted(snap.get("stations", {}).keys())
    else:
        target_ids = [a for a in args if a in metadata]

    print(f"Precomputing HAND for {len(target_ids)} catchment(s)...")
    for idx, gid in enumerate(target_ids, 1):
        out_path = HAND_CACHE / f"{gid}_v2.json"
        if out_path.exists():
            continue
        meta = metadata[gid]
        boundary = json.loads((BOUNDARIES_DIR / f"{gid}.json").read_text(encoding="utf-8"))
        dem, bounds, pixel_size_m = fetch_dem_local(boundary)
        result = compute_hand_from_dem(
            gid, meta["gauge_lat"], meta["gauge_lon"], boundary, dem, bounds, pixel_size_m
        )
        out_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        print(f"  [{idx}/{len(target_ids)}] {gid} -> {out_path.name}")


if __name__ == "__main__":
    main()
