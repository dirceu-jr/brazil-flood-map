"""
Offline HAND precomputation & Cloudflare R2 upload utility for all 897 CAMELS-BR basins.
Computes HAND JSON packages locally using AWS Terrarium 30m tiles + catchment boundaries
(uses crisp `cache/boundaries/*.json` when present, or falls back to the committed
`public/data/catchments_simplified.geojson` on a fresh clone) and writes compact JSON to
`cache/hand/{gauge_id}_v2.json`.

Usage (with uv — no extra virtualenv setup required):
  uv run --with numpy --with pillow --with requests python scripts/precompute_hand.py --all --workers 6 --upload-r2 --bucket brazil-flood-map-data
  uv run --with numpy --with pillow --with requests python scripts/precompute_hand.py --upload-only --bucket brazil-flood-map-data
  uv run --with numpy --with pillow --with requests python scripts/precompute_hand.py 64380000 58040000 --upload-r2 --local
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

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
BOUNDARIES_DIR = ROOT / "cache" / "boundaries"
TILE_CACHE = ROOT / "cache" / "terrarium"
HAND_CACHE = ROOT / "cache" / "hand"
TILE_CACHE.mkdir(parents=True, exist_ok=True)
HAND_CACHE.mkdir(parents=True, exist_ok=True)

_THREAD_LOCAL = threading.local()
_TILE_LOCKS_GUARD = threading.Lock()
_TILE_LOCKS: dict[tuple[int, int, int], threading.Lock] = {}


def _get_session() -> requests.Session:
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "BrazilFloodMap-Precompute/0.2 (+https://igapo.tech/)"})
        _THREAD_LOCAL.session = sess
    return sess


def _get_tile_lock(key: tuple[int, int, int]) -> threading.Lock:
    with _TILE_LOCKS_GUARD:
        lock = _TILE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _TILE_LOCKS[key] = lock
        return lock


def fetch_tile_local(z: int, x: int, y: int) -> np.ndarray:
    tile_path = TILE_CACHE / str(z) / str(x) / f"{y}.png"
    with _get_tile_lock((z, x, y)):
        if tile_path.exists() and tile_path.stat().st_size > 0:
            raw = tile_path.read_bytes()
        else:
            url = TERRARIUM_URL.format(z=z, x=x, y=y)
            sess = _get_session()
            raw = b""
            last_err: Exception | None = None
            for attempt in range(3):
                try:
                    resp = sess.get(url, timeout=25)
                    resp.raise_for_status()
                    raw = resp.content
                    break
                except Exception as exc:
                    last_err = exc
                    if attempt < 2:
                        time.sleep(0.8 * (attempt + 1))
            if not raw:
                raise RuntimeError(f"Failed to fetch Terrarium tile {z}/{x}/{y}: {last_err}")
            tile_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = tile_path.with_suffix(".png.tmp")
            tmp_path.write_bytes(raw)
            tmp_path.replace(tile_path)
    return decode_terrarium_png(raw)


def fetch_dem_local(
    geom: dict[str, Any], target_max_dim: int = 220, tile_workers: int = 6
) -> tuple[np.ndarray, list[float], float]:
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
    if tile_workers > 1 and len(coords) > 1:
        with ThreadPoolExecutor(max_workers=min(tile_workers, len(coords))) as pool:
            tiles = list(pool.map(lambda c: fetch_tile_local(*c), coords))
    else:
        tiles = [fetch_tile_local(*c) for c in coords]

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


def _load_simplified_boundaries() -> dict[str, dict[str, Any]]:
    geo_path = DATA_DIR / "catchments_simplified.geojson"
    if not geo_path.exists():
        return {}
    fc = json.loads(geo_path.read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for feat in fc.get("features") or []:
        gid = str((feat.get("properties") or {}).get("gauge_id") or feat.get("id") or "")
        geom = feat.get("geometry")
        if gid and isinstance(geom, dict):
            out[gid] = geom
    return out


def _precompute_one(
    gid: str,
    meta: dict[str, Any],
    force: bool,
    fallback_boundaries: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str]:
    out_path = HAND_CACHE / f"{gid}_v2.json"
    if not force and out_path.exists() and out_path.stat().st_size > 100:
        return gid, "skipped"

    crisp_path = BOUNDARIES_DIR / f"{gid}.json"
    if crisp_path.exists():
        boundary = json.loads(crisp_path.read_text(encoding="utf-8"))
    elif fallback_boundaries and gid in fallback_boundaries:
        boundary = fallback_boundaries[gid]
    else:
        raise FileNotFoundError(
            f"Missing boundary for {gid} in {BOUNDARIES_DIR} and public/data/catchments_simplified.geojson"
        )

    dem, bounds, pixel_size_m = fetch_dem_local(boundary, tile_workers=4)
    result = compute_hand_from_dem(
        gid, meta["gauge_lat"], meta["gauge_lon"], boundary, dem, bounds, pixel_size_m
    )
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp_path.replace(out_path)
    return gid, "computed"


def _resolve_wrangler_cmd() -> list[str]:
    if shutil.which("wrangler"):
        return ["wrangler"]
    if shutil.which("npx"):
        return ["npx", "--yes", "wrangler"]
    raise RuntimeError("Could not find `wrangler` or `npx` on PATH.")


def upload_hand_cache_to_r2(
    target_ids: list[str], bucket: str, workers: int = 8, remote: bool = True
) -> None:
    wrangler = _resolve_wrangler_cmd()
    files = [
        (gid, HAND_CACHE / f"{gid}_v2.json")
        for gid in target_ids
        if (HAND_CACHE / f"{gid}_v2.json").exists()
    ]
    if not files:
        print(
            f"No precomputed HAND files found in {HAND_CACHE}.\n"
            f"Run precomputation first (remove --upload-only and pass --all --upload-r2).",
            file=sys.stderr,
        )
        sys.exit(1)
    target_label = "remote" if remote else "local"
    print(f"Uploading {len(files)} HAND JSON file(s) to {target_label} R2 bucket '{bucket}' ({workers} workers)...")
    t0 = time.monotonic()
    uploaded = 0
    failed: list[tuple[str, str]] = []

    def _upload_one(item: tuple[str, Path]) -> tuple[str, str | None]:
        gid, fpath = item
        key = f"cache/hand/{gid}_v2.json"
        cmd = [
            *wrangler,
            "r2",
            "object",
            "put",
            f"{bucket}/{key}",
            "--file",
            str(fpath),
            "--content-type",
            "application/json; charset=utf-8",
            "--remote" if remote else "--local",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
            return gid, err
        return gid, None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_upload_one, item) for item in files]
        for idx, fut in enumerate(as_completed(futures), 1):
            gid, err = fut.result()
            if err:
                failed.append((gid, err))
                print(f"  [{idx}/{len(files)}] FAILED {gid}: {err[:160]}")
            else:
                uploaded += 1
                if idx % 50 == 0 or idx == len(files):
                    elapsed = time.monotonic() - t0
                    print(f"  [{idx}/{len(files)}] uploaded={uploaded} failed={len(failed)} ({elapsed:.1f}s)")

    if failed:
        print(f"Finished with {len(failed)} upload failure(s). Re-run to retry.", file=sys.stderr)
        sys.exit(1)
    print(f"Done! Uploaded all {uploaded} HAND packages to R2 in {time.monotonic() - t0:.1f}s.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Precompute HAND JSON packages locally and optionally upload them to Cloudflare R2."
    )
    parser.add_argument("gauge_ids", nargs="*", help="Specific ANA gauge IDs to process")
    parser.add_argument("--all", action="store_true", help="Process all 897 CAMELS-BR catchments")
    parser.add_argument("--live-only", action="store_true", help="Process only stations in live_snapshot.json")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent worker threads (default: 4)")
    parser.add_argument("--force", action="store_true", help="Recompute even if cache/hand/{id}_v2.json exists")
    parser.add_argument("--upload-r2", action="store_true", help="Upload cached HAND files to Cloudflare R2")
    parser.add_argument("--upload-only", action="store_true", help="Skip computation and only upload existing files to R2")
    parser.add_argument("--bucket", default="brazil-flood-map-data", help="Cloudflare R2 bucket name")
    parser.add_argument("--local", action="store_true", help="Upload to local Wrangler dev R2 instead of remote")
    args = parser.parse_args()

    metadata = json.loads((DATA_DIR / "catchments_metadata.json").read_text(encoding="utf-8"))
    if args.gauge_ids:
        target_ids = [g for g in args.gauge_ids if g in metadata]
    elif args.live_only:
        snap = json.loads((DATA_DIR / "live_snapshot.json").read_text(encoding="utf-8"))
        target_ids = sorted(g for g in snap.get("stations", {}).keys() if g in metadata)
    else:
        target_ids = sorted(metadata.keys())

    if not args.upload_only:
        missing_crisp = any(not (BOUNDARIES_DIR / f"{g}.json").exists() for g in target_ids)
        fallback_boundaries: dict[str, dict[str, Any]] | None = None
        if missing_crisp:
            fallback_boundaries = _load_simplified_boundaries()
            print(
                "Note: cache/boundaries/ is incomplete; falling back to "
                "public/data/catchments_simplified.geojson for missing boundaries."
            )

        t0 = time.monotonic()
        computed = 0
        skipped = 0
        failed: list[tuple[str, str]] = []
        print(
            f"Precomputing HAND for {len(target_ids)} catchment(s) "
            f"(workers={args.workers}, force={args.force})..."
        )
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {
                pool.submit(
                    _precompute_one, gid, metadata[gid], args.force, fallback_boundaries
                ): gid
                for gid in target_ids
            }
            for idx, fut in enumerate(as_completed(futures), 1):
                gid = futures[fut]
                try:
                    _, status = fut.result()
                    if status == "computed":
                        computed += 1
                    else:
                        skipped += 1
                except Exception as exc:
                    failed.append((gid, str(exc)))
                    print(f"  [{idx}/{len(target_ids)}] FAILED {gid}: {exc}")
                if idx % 50 == 0 or idx == len(target_ids):
                    elapsed = time.monotonic() - t0
                    print(
                        f"  [{idx}/{len(target_ids)}] computed={computed} "
                        f"skipped={skipped} failed={len(failed)} ({elapsed:.1f}s)"
                    )

        if failed:
            print(f"Completed with {len(failed)} failure(s): {[g for g, _ in failed]}", file=sys.stderr)
            sys.exit(1)
        print(
            f"HAND precomputation complete: {computed} computed, {skipped} skipped "
            f"in {time.monotonic() - t0:.1f}s."
        )

    if args.upload_r2 or args.upload_only:
        upload_hand_cache_to_r2(
            target_ids,
            bucket=args.bucket,
            workers=max(4, args.workers * 2),
            remote=not args.local,
        )


if __name__ == "__main__":
    main()
