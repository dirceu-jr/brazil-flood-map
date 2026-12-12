"""
Real DEM -> D8 Flow Direction -> Drainage Network -> HAND (Height Above Nearest Drainage) engine.
Uses free AWS Open Data Terrarium 30m elevation tiles (cached locally on disk),
pure NumPy + SciPy + Shapely + Pillow (no GDAL/rasterio required).
"""

from __future__ import annotations

import base64
import heapq
import io
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import requests
from PIL import Image, ImageDraw
from scipy import ndimage
from shapely.geometry import LineString, MultiPolygon, Polygon, mapping

ROOT = Path(__file__).resolve().parent
INPUT_GPKG = ROOT / "input-data" / "12_CAMELS_BR_catchment_boundaries" / "camels_br_catchments.gpkg"
TILE_CACHE = ROOT / "cache" / "terrarium"
HAND_CACHE = ROOT / "cache" / "hand"
TILE_CACHE.mkdir(parents=True, exist_ok=True)
HAND_CACHE.mkdir(parents=True, exist_ok=True)

TERRARIUM_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"

# Lazy-loaded full-res geometries indexed by gauge_id string
_GEOM_INDEX: dict[str, Any] | None = None


def get_catchment_geometry(gauge_id: str):
    global _GEOM_INDEX
    if _GEOM_INDEX is None:
        gdf = gpd.read_file(INPUT_GPKG)
        _GEOM_INDEX = {
            str(int(round(float(row["gauge_id"])))): row.geometry
            for _, row in gdf.iterrows()
        }
    return _GEOM_INDEX.get(str(gauge_id))


# --- Web Mercator Slippy Tile math ---
def lonlat_to_tile_xy(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = 2.0**z
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def tile_xy_to_lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    n = 2.0**z
    lon = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n)))
    lat = math.degrees(lat_rad)
    return lon, lat


def choose_zoom_for_bounds(minx: float, miny: float, maxx: float, maxy: float, max_tiles: int = 16) -> int:
    """Pick the highest zoom (up to z=12 ~30m) where the bbox uses <= max_tiles tiles."""
    for z in range(12, 5, -1):
        x0, y1 = lonlat_to_tile_xy(minx, miny, z)
        x1, y0 = lonlat_to_tile_xy(maxx, maxy, z)
        nx = int(math.floor(x1)) - int(math.floor(x0)) + 1
        ny = int(math.floor(y1)) - int(math.floor(y0)) + 1
        if nx * ny <= max_tiles:
            return z
    return 6


def fetch_terrarium_tile(z: int, x: int, y: int) -> np.ndarray:
    """Fetch a 256x256 Terrarium PNG tile (disk-cached) and decode elevation in meters."""
    tile_path = TILE_CACHE / str(z) / str(x) / f"{y}.png"
    if tile_path.exists():
        raw = tile_path.read_bytes()
    else:
        url = TERRARIUM_URL.format(z=z, x=x, y=y)
        resp = requests.get(url, timeout=20)
        resp.raise_for_status()
        raw = resp.content
        tile_path.parent.mkdir(parents=True, exist_ok=True)
        tile_path.write_bytes(raw)

    img = Image.open(io.BytesIO(raw)).convert("RGB")
    arr = np.asarray(img, dtype=np.float32)
    elev = (arr[:, :, 0] * 256.0 + arr[:, :, 1] + arr[:, :, 2] / 256.0) - 32768.0
    return elev


def fetch_dem_for_polygon(geom, target_max_dim: int = 240) -> tuple[np.ndarray, list[float], float]:
    """
    Download and stitch Terrarium tiles covering `geom` (with 5% padding),
    crop tightly to the padded bbox, and resample to <= target_max_dim pixels per side.
    Returns (dem_m, [south, west, north, east], pixel_size_m).
    """
    minx, miny, maxx, maxy = geom.bounds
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
        tiles = list(pool.map(lambda c: fetch_terrarium_tile(*c), coords))

    nx = tx1 - tx0 + 1
    ny = ty1 - ty0 + 1
    mosaic = np.zeros((ny * 256, nx * 256), dtype=np.float32)
    for ( _, tx, ty), tile in zip(coords, tiles):
        r0 = (ty - ty0) * 256
        c0 = (tx - tx0) * 256
        mosaic[r0 : r0 + 256, c0 : c0 + 256] = tile

    # Crop exact pixel window matching [w, s, e, n]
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

    # Resample smoothly if larger than target_max_dim
    scale = min(1.0, target_max_dim / float(max(h, w_px)))
    if scale < 0.99:
        new_h = max(32, int(round(h * scale)))
        new_w = max(32, int(round(w_px * scale)))
        pil_f = Image.fromarray(cropped, mode="F").resize((new_w, new_h), Image.BILINEAR)
        cropped = np.asarray(pil_f, dtype=np.float32)
        h, w_px = cropped.shape

    mid_lat = 0.5 * (south_lat + north_lat)
    km_w = abs(east_lon - west_lon) * 111.32 * math.cos(math.radians(mid_lat))
    km_h = abs(north_lat - south_lat) * 110.57
    pixel_size_m = 0.5 * ((km_w * 1000.0 / w_px) + (km_h * 1000.0 / h))

    return cropped, [south_lat, west_lon, north_lat, east_lon], pixel_size_m


def rasterize_polygon(geom, shape: tuple[int, int], bounds: list[float]) -> np.ndarray:
    """Rasterize a Shapely Polygon/MultiPolygon into a boolean mask (H, W)."""
    h, w = shape
    south, west, north, east = bounds
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)

    def to_px(coords):
        pts = []
        for lon, lat in coords:
            col = (lon - west) / (east - west) * (w - 1)
            row = (north - lat) / (north - south) * (h - 1)
            pts.append((col, row))
        return pts

    polys = [geom] if isinstance(geom, Polygon) else (list(geom.geoms) if isinstance(geom, MultiPolygon) else [])
    for poly in polys:
        ext = to_px(poly.exterior.coords)
        if len(ext) >= 3:
            draw.polygon(ext, fill=1)
        for interior in poly.interiors:
            hole = to_px(interior.coords)
            if len(hole) >= 3:
                draw.polygon(hole, fill=0)

    return np.asarray(img, dtype=np.uint8) > 0


def priority_flood_fill(dem: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """
    Barnes et al. (2014) Priority-Flood depression filling with tiny epsilon gradient
    so every interior pixel has a strictly descending path to the catchment boundary/outlet.
    """
    h, w = dem.shape
    filled = dem.copy().astype(np.float64)
    closed = np.zeros((h, w), dtype=np.bool_)
    heap: list[tuple[float, int, int]] = []

    # Seed from catchment boundary pixels (cells in mask adjacent to outside or grid edge)
    eroded = ndimage.binary_erosion(mask, structure=np.ones((3, 3), dtype=bool), border_value=False)
    boundary = mask & (~eroded)
    br, bc = np.nonzero(boundary)
    for r, c in zip(br.tolist(), bc.tolist()):
        closed[r, c] = True
        heapq.heappush(heap, (float(filled[r, c]), r, c))

    eps = 1e-4
    nbrs = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]

    while heap:
        elev, r, c = heapq.heappop(heap)
        for dr, dc in nbrs:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and mask[nr, nc] and not closed[nr, nc]:
                closed[nr, nc] = True
                ne = float(filled[nr, nc])
                if ne <= elev + eps:
                    ne = elev + eps
                    filled[nr, nc] = ne
                heapq.heappush(heap, (ne, nr, nc))

    return filled


def compute_d8_and_hand(
    dem: np.ndarray,
    mask: np.ndarray,
    pixel_size_m: float,
    gauge_rc: tuple[int, int] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Compute D8 flow accumulation, stream network mask, and HAND (Height Above Nearest Drainage, meters).
    """
    h, w = dem.shape
    # Subtle denoising preserves valley walls while eliminating 30m quantization jitter
    smooth = ndimage.gaussian_filter(dem.astype(np.float64), sigma=0.7)
    filled = priority_flood_fill(smooth, mask)

    # D8 steepest descent receiver indices
    nbrs = [
        (-1, 0, 1.0),
        (1, 0, 1.0),
        (0, -1, 1.0),
        (0, 1, 1.0),
        (-1, -1, math.sqrt(2.0)),
        (-1, 1, math.sqrt(2.0)),
        (1, -1, math.sqrt(2.0)),
        (1, 1, math.sqrt(2.0)),
    ]

    receiver_r = np.full((h, w), -1, dtype=np.int32)
    receiver_c = np.full((h, w), -1, dtype=np.int32)
    best_slope = np.zeros((h, w), dtype=np.float64)

    for dr, dc, dist in nbrs:
        r0_s = max(0, -dr)
        r1_s = min(h, h - dr)
        c0_s = max(0, -dc)
        c1_s = min(w, w - dc)

        r0_d = r0_s + dr
        r1_d = r1_s + dr
        c0_d = c0_s + dc
        c1_d = c1_s + dc

        valid = mask[r0_s:r1_s, c0_s:c1_s] & mask[r0_d:r1_d, c0_d:c1_d]
        slope = (filled[r0_s:r1_s, c0_s:c1_s] - filled[r0_d:r1_d, c0_d:c1_d]) / dist
        better = valid & (slope > best_slope[r0_s:r1_s, c0_s:c1_s])

        if np.any(better):
            best_slope[r0_s:r1_s, c0_s:c1_s][better] = slope[better]
            rr, cc = np.nonzero(better)
            receiver_r[r0_s + rr, c0_s + cc] = r0_d + rr
            receiver_c[r0_s + rr, c0_s + cc] = c0_d + cc

    # Topological order: descending elevation for flow accumulation
    valid_r, valid_c = np.nonzero(mask)
    valid_elev = filled[valid_r, valid_c]
    order_desc = np.argsort(-valid_elev)

    acc = np.zeros((h, w), dtype=np.int32)
    acc[mask] = 1

    rr_list = valid_r[order_desc].tolist()
    cc_list = valid_c[order_desc].tolist()
    for r, c in zip(rr_list, cc_list):
        nr = receiver_r[r, c]
        if nr >= 0:
            nc = receiver_c[r, c]
            acc[nr, nc] += acc[r, c]

    n_cells = max(1, int(np.sum(mask)))
    # Stream threshold: ~0.9% of catchment area (clean main stem + major tributaries)
    stream_thresh = max(18, int(n_cells * 0.009))
    streams = mask & (acc >= stream_thresh)

    # Guarantee at least a connected main stem if catchment is tiny or very flat
    if np.sum(streams) < 12:
        q97 = float(np.percentile(acc[mask], 97))
        streams = mask & (acc >= max(5, q97))

    # Propagate nearest drainage elevation upstream (ascending elevation order = reverse of order_desc)
    drain_elev = np.full((h, w), np.nan, dtype=np.float64)
    # Use raw (lightly smoothed) elevation at stream pixels so HAND reflects true vertical drop
    raw_smooth = ndimage.gaussian_filter(dem.astype(np.float64), sigma=0.4)
    drain_elev[streams] = raw_smooth[streams]

    for r, c in zip(reversed(rr_list), reversed(cc_list)):
        if math.isnan(drain_elev[r, c]):
            nr = receiver_r[r, c]
            if nr >= 0:
                nc = receiver_c[r, c]
                de = drain_elev[nr, nc]
                if not math.isnan(de):
                    drain_elev[r, c] = de

    # Fill any remaining masked cells (e.g. tiny edge sub-basins) via nearest stream cell
    missing = mask & np.isnan(drain_elev)
    if np.any(missing) and np.any(streams):
        _, indices = ndimage.distance_transform_edt(~streams, return_indices=True)
        mr, mc = np.nonzero(missing)
        drain_elev[mr, mc] = raw_smooth[indices[0, mr, mc], indices[1, mr, mc]]

    hand = np.where(mask, np.maximum(0.0, raw_smooth - drain_elev), -1.0).astype(np.float32)
    hand[streams] = 0.0
    return hand, streams, acc


def extract_stream_polylines(
    streams: np.ndarray, acc: np.ndarray, bounds: list[float]
) -> list[list[list[float]]]:
    """Trace stream pixels into compact lon/lat polylines for crisp Leaflet vector rendering."""
    h, w = streams.shape
    south, west, north, east = bounds

    def rc_to_latlon(r: int, c: int) -> list[float]:
        lat = round(north - (r / max(1, h - 1)) * (north - south), 5)
        lon = round(west + (c / max(1, w - 1)) * (east - west), 5)
        return [lat, lon]

    # Simple receiver-based polyline tracing from headwaters downstream
    # Find each stream cell's highest-accumulation 8-neighbor that has >= acc
    sr, sc = np.nonzero(streams)
    stream_set = set(zip(sr.tolist(), sc.tolist()))
    downstream: dict[tuple[int, int], tuple[int, int] | None] = {}
    in_degree: dict[tuple[int, int], int] = {pt: 0 for pt in stream_set}

    for r, c in stream_set:
        best = None
        best_acc = int(acc[r, c])
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nb = (r + dr, c + dc)
                if nb in stream_set and int(acc[nb]) > best_acc:
                    best_acc = int(acc[nb])
                    best = nb
        downstream[(r, c)] = best
        if best is not None:
            in_degree[best] = in_degree.get(best, 0) + 1

    visited_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    lines: list[list[list[float]]] = []

    # Start from headwaters (in_degree == 0)
    starts = [pt for pt, deg in in_degree.items() if deg == 0]
    for st in starts:
        cur = st
        pts = [rc_to_latlon(cur[0], cur[1])]
        while True:
            nxt = downstream.get(cur)
            if nxt is None or (cur, nxt) in visited_edges:
                break
            visited_edges.add((cur, nxt))
            pts.append(rc_to_latlon(nxt[0], nxt[1]))
            cur = nxt
            if in_degree.get(cur, 0) > 1 and len(pts) > 2:
                # Continue along main trunk if not yet traversed
                pass
        if len(pts) >= 2:
            # Decimate lightly if very dense
            if len(pts) > 60:
                step = max(1, len(pts) // 50)
                pts = pts[::step] + ([pts[-1]] if pts[-1] != pts[::step][-1] else [])
            lines.append(pts)

    return lines


def compute_default_transect(
    hand: np.ndarray,
    streams: np.ndarray,
    acc: np.ndarray,
    mask: np.ndarray,
    bounds: list[float],
    gauge_lat: float,
    gauge_lon: float,
    pixel_size_m: float,
) -> dict[str, Any]:
    """
    Place an optimal valley cross-section A — A' crossing the main river stem
    (near the lower/mid reach of the catchment, perpendicular to the channel direction),
    matching the Valley Cross-Section diagram in example-of-user-interface.png.
    """
    h, w = hand.shape
    south, west, north, east = bounds

    # Find main stem pixels (top 25% of stream accumulation, away from extreme edge)
    sr, sc = np.nonzero(streams)
    if len(sr) == 0:
        cr, cc = h // 2, w // 2
        perp_dr, perp_dc = 0.0, 1.0
    else:
        s_acc = acc[sr, sc]
        top_cut = np.percentile(s_acc, 65)
        main_idx = np.nonzero(s_acc >= top_cut)[0]
        # Pick a point roughly 35% upstream from the gauge along the main stem so both banks are inside the catchment
        gr = (north - gauge_lat) / (north - south) * (h - 1)
        gc = (gauge_lon - west) / (east - west) * (w - 1)

        # Rank main stem candidates by being inside the catchment body (far from mask edge) and reasonably near gauge
        dist_edge = ndimage.distance_transform_edt(mask)
        mr = sr[main_idx]
        mc = sc[main_idx]
        ed = dist_edge[mr, mc]
        dg = np.hypot(mr - gr, mc - gc)
        # Prefer interior points (high dist_edge) not too far from gauge
        score = ed - 0.18 * dg
        best_i = int(np.argmax(score))
        cr, cc = int(mr[best_i]), int(mc[best_i])

        # Local stream tangent via nearby main-stem pixels
        near = np.hypot(mr - cr, mc - cc) <= max(6.0, min(h, w) * 0.08)
        if np.sum(near) >= 3:
            pts = np.column_stack([mr[near] - cr, mc[near] - cc])
            cov = np.cov(pts.T)
            eigvals, eigvecs = np.linalg.eigh(cov)
            tangent = eigvecs[:, int(np.argmax(eigvals))]  # principal axis = river direction
            perp_dr, perp_dc = -float(tangent[1]), float(tangent[0])
        else:
            perp_dr, perp_dc = 0.0, 1.0

        norm = math.hypot(perp_dr, perp_dc) or 1.0
        perp_dr /= norm
        perp_dc /= norm

        # Ensure A is on the west/left side and A' is on the east/right side
        if perp_dc < 0 or (abs(perp_dc) < 0.15 and perp_dr > 0):
            perp_dr, perp_dc = -perp_dr, -perp_dc

    # March out from (cr, cc) in both directions until hitting catchment edge or upper valley wall (HAND > 28m)
    max_steps = max(12, int(min(h, w) * 0.28))
    min_steps = max(7, int(min(h, w) * 0.10))

    def walk_side(sign: float) -> int:
        reached = 0
        for k in range(1, max_steps + 1):
            rr = int(round(cr + sign * perp_dr * k))
            cc2 = int(round(cc + sign * perp_dc * k))
            if 0 <= rr < h and 0 <= cc2 < w and mask[rr, cc2]:
                reached = k
                # Stop once we have clearly climbed the valley wall above the floodplain
                if k >= min_steps and float(hand[rr, cc2]) >= 26.0:
                    break
            else:
                break
        return reached

    step_neg = walk_side(-1.0)
    step_pos = walk_side(+1.0)

    half_span = max(min_steps, max(step_neg, step_pos))
    s_neg = min(half_span, max(step_neg, 4))
    s_pos = min(half_span, max(step_pos, 4))
    ar = np.clip(cr - perp_dr * s_neg, 0, h - 1)
    ac = np.clip(cc - perp_dc * s_neg, 0, w - 1)
    br = np.clip(cr + perp_dr * s_pos, 0, h - 1)
    bc = np.clip(cc + perp_dc * s_pos, 0, w - 1)

    return sample_transect(hand, mask, bounds, (ar, ac), (br, bc), (cr, cc), pixel_size_m)


def sample_transect(
    hand: np.ndarray,
    mask: np.ndarray,
    bounds: list[float],
    a_rc: tuple[float, float],
    b_rc: tuple[float, float],
    center_rc: tuple[float, float] | None,
    pixel_size_m: float,
    n_samples: int = 120,
) -> dict[str, Any]:
    h, w = hand.shape
    south, west, north, east = bounds

    rs = np.linspace(a_rc[0], b_rc[0], n_samples)
    cs = np.linspace(a_rc[1], b_rc[1], n_samples)

    # Bilinear interpolation of HAND along transect
    hand_clean = np.where(mask, hand, np.nan)
    vals = []
    for r, c in zip(rs, cs):
        ri = int(np.clip(round(r), 0, h - 1))
        ci = int(np.clip(round(c), 0, w - 1))
        v = hand_clean[ri, ci]
        vals.append(float(v) if not math.isnan(v) else None)

    # Fill isolated None edges
    valid_vals = [v for v in vals if v is not None]
    fill_edge = valid_vals[-1] if valid_vals else 0.0
    profile_m = [round(v if v is not None else fill_edge, 2) for v in vals]

    # Snap 0 km to the lowest HAND point along the transect (valley thalweg)
    min_idx = int(np.argmin(profile_m))
    total_len_km = math.hypot(b_rc[0] - a_rc[0], b_rc[1] - a_rc[1]) * pixel_size_m / 1000.0
    total_len_km = max(0.2, total_len_km)

    dist_km = [
        round(((i - min_idx) / max(1, n_samples - 1)) * total_len_km, 2)
        for i in range(n_samples)
    ]

    def rc_to_latlon(r: float, c: float) -> list[float]:
        lat = round(north - (r / max(1, h - 1)) * (north - south), 5)
        lon = round(west + (c / max(1, w - 1)) * (east - west), 5)
        return [lat, lon]

    return {
        "point_a": rc_to_latlon(a_rc[0], a_rc[1]),
        "point_b": rc_to_latlon(b_rc[0], b_rc[1]),
        "thalweg": rc_to_latlon(rs[min_idx], cs[min_idx]),
        "length_km": round(total_len_km, 2),
        "dist_km": dist_km,
        "hand_m": profile_m,
    }


def compute_catchment_hand(gauge_id: str, gauge_lat: float, gauge_lon: float) -> dict[str, Any]:
    """
    Compute (or load from disk cache) full HAND analysis package for a CAMELS-BR catchment.
    Returns compact JSON-serializable dict including quantized HAND grid (16-bit base64)
    so the browser can render arbitrary water levels at 60 FPS!
    """
    cache_file = HAND_CACHE / f"{gauge_id}_v2.json"
    if cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    geom = get_catchment_geometry(gauge_id)
    if geom is None:
        raise KeyError(f"Catchment {gauge_id} not found in CAMELS-BR GeoPackage")

    dem, bounds, pixel_size_m = fetch_dem_for_polygon(geom, target_max_dim=220)
    h, w = dem.shape
    mask = rasterize_polygon(geom, (h, w), bounds)

    # Guarantee mask has enough pixels for tiny catchments
    if np.sum(mask) < 25:
        mask = np.ones((h, w), dtype=bool)

    south, west, north, east = bounds
    gr = int(np.clip(round((north - gauge_lat) / (north - south) * (h - 1)), 0, h - 1))
    gc = int(np.clip(round((gauge_lon - west) / (east - west) * (w - 1)), 0, w - 1))

    hand, streams, acc = compute_d8_and_hand(dem, mask, pixel_size_m, gauge_rc=(gr, gc))
    stream_lines = extract_stream_polylines(streams, acc, bounds)
    transect = compute_default_transect(hand, streams, acc, mask, bounds, gauge_lat, gauge_lon, pixel_size_m)

    # Quantize HAND in centimeters (uint16: 0..65534 cm = 0..655.34 m; 65535 = outside catchment mask)
    hand_cm = np.where(mask, np.clip(np.round(hand * 100.0), 0, 65534), 65535).astype(np.uint16)
    hand_b64 = base64.b64encode(hand_cm.tobytes()).decode("ascii")

    # Compute exact area per pixel in km^2
    pixel_area_km2 = (pixel_size_m * pixel_size_m) / 1e6
    valid_hand = hand[mask]

    # Full-resolution boundary simplified gently for crisp overlay
    simp_geom = geom.simplify(0.0008, preserve_topology=True)
    boundary_geojson = mapping(simp_geom)

    result = {
        "gauge_id": str(gauge_id),
        "width": int(w),
        "height": int(h),
        "bounds": [round(x, 6) for x in bounds],  # [south, west, north, east]
        "pixel_size_m": round(pixel_size_m, 1),
        "pixel_area_km2": round(pixel_area_km2, 6),
        "catchment_pixels": int(np.sum(mask)),
        "hand_max_m": round(float(np.max(valid_hand)), 1) if len(valid_hand) else 50.0,
        "hand_p50_m": round(float(np.percentile(valid_hand, 50)), 1) if len(valid_hand) else 15.0,
        "dem_min_m": round(float(np.min(dem[mask])), 1) if np.any(mask) else 0.0,
        "dem_max_m": round(float(np.max(dem[mask])), 1) if np.any(mask) else 100.0,
        "hand_u16_cm_b64": hand_b64,
        "streams": stream_lines,
        "transect": transect,
        "boundary_geojson": boundary_geojson,
    }

    cache_file.write_text(json.dumps(result), encoding="utf-8")
    return result
