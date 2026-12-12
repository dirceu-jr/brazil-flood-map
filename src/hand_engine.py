"""
Cloudflare Python Worker compatible DEM -> D8 Flow Direction -> Drainage Network -> HAND engine.
Uses free AWS Open Data Terrarium 30m elevation tiles (cached in Cloudflare R2),
GeoJSON catchment polygons, and NumPy + Pillow (no SciPy/GDAL/rasterio/geopandas/shapely required).
"""

from __future__ import annotations

import asyncio
import base64
import heapq
import io
import json
import math
from collections import deque
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

TERRARIUM_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"


def _to_py_bytes(buf: Any) -> bytes:
    """Convert JS ArrayBuffer/Uint8Array (PyProxy), memoryview, or Python bytes to bytes."""
    if isinstance(buf, bytes):
        return buf
    if hasattr(buf, "to_bytes"):
        return buf.to_bytes()
    return bytes(buf)


async def _read_binary(obj: Any) -> bytes:
    """Read raw bytes from either a workers.Response (`.bytes()`) or R2ObjectBody (`.arrayBuffer()`)."""
    if hasattr(obj, "bytes") and callable(obj.bytes):
        return _to_py_bytes(await obj.bytes())
    if hasattr(obj, "arrayBuffer") and callable(obj.arrayBuffer):
        return _to_py_bytes(await obj.arrayBuffer())
    if hasattr(obj, "buffer") and callable(obj.buffer):
        return _to_py_bytes(await obj.buffer())
    raise TypeError(f"Unsupported binary response object: {type(obj).__name__}")


def _iter_geojson_polygons(geom: dict[str, Any]) -> list[list[list[list[float]]]]:
    """Return list of polygons, where each polygon is [exterior_ring, *hole_rings]."""
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        return [coords]
    if gtype == "MultiPolygon":
        return list(coords)
    return []


def geojson_bounds(geom: dict[str, Any]) -> tuple[float, float, float, float]:
    """Compute (minx, miny, maxx, maxy) from a GeoJSON Polygon/MultiPolygon dict."""
    minx = float("inf")
    miny = float("inf")
    maxx = float("-inf")
    maxy = float("-inf")
    for poly in _iter_geojson_polygons(geom):
        if not poly:
            continue
        for lon, lat in poly[0]:
            if lon < minx:
                minx = lon
            if lon > maxx:
                maxx = lon
            if lat < miny:
                miny = lat
            if lat > maxy:
                maxy = lat
    if math.isinf(minx):
        raise ValueError("Empty GeoJSON geometry")
    return minx, miny, maxx, maxy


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


def choose_zoom_for_bounds(
    minx: float, miny: float, maxx: float, maxy: float, max_tiles: int = 16
) -> int:
    """Pick the highest zoom (up to z=12 ~30m) where the bbox uses <= max_tiles tiles."""
    for z in range(12, 5, -1):
        x0, y1 = lonlat_to_tile_xy(minx, miny, z)
        x1, y0 = lonlat_to_tile_xy(maxx, maxy, z)
        nx = int(math.floor(x1)) - int(math.floor(x0)) + 1
        ny = int(math.floor(y1)) - int(math.floor(y0)) + 1
        if nx * ny <= max_tiles:
            return z
    return 6


def decode_terrarium_png(raw: bytes) -> np.ndarray:
    """Decode a 256x256 Terrarium PNG byte payload into float32 elevation meters."""
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    arr = np.asarray(img, dtype=np.float32)
    return (arr[:, :, 0] * 256.0 + arr[:, :, 1] + arr[:, :, 2] / 256.0) - 32768.0


async def fetch_terrarium_tile(
    sem: asyncio.Semaphore, z: int, x: int, y: int, r2_bucket: Any = None
) -> np.ndarray:
    """Fetch a 256x256 Terrarium PNG tile (cached in R2 when available) and decode elevation in meters."""
    from workers import fetch

    tile_key = f"cache/terrarium/{z}/{x}/{y}.png"
    if r2_bucket is not None:
        try:
            cached = await r2_bucket.get(tile_key)
            if cached is not None:
                raw = await _read_binary(cached)
                return decode_terrarium_png(raw)
        except Exception:
            pass

    url = TERRARIUM_URL.format(z=z, x=x, y=y)
    async with sem:
        resp = await fetch(url)
        if resp.status != 200:
            raise RuntimeError(f"Terrarium tile {z}/{x}/{y} returned HTTP {resp.status}")
        raw = await _read_binary(resp)

    if r2_bucket is not None:
        try:
            await r2_bucket.put(tile_key, raw, httpMetadata={"contentType": "image/png"})
        except Exception:
            pass

    return decode_terrarium_png(raw)


async def fetch_dem_for_geojson(
    geom: dict[str, Any], r2_bucket: Any = None, target_max_dim: int = 220
) -> tuple[np.ndarray, list[float], float]:
    """
    Download and stitch Terrarium tiles covering GeoJSON `geom` (with 6% padding),
    crop tightly to the padded bbox, and resample to <= target_max_dim pixels per side.
    Returns (dem_m, [south, west, north, east], pixel_size_m).
    """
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
    sem = asyncio.Semaphore(6)
    tiles = await asyncio.gather(
        *(fetch_terrarium_tile(sem, tz, tx, ty, r2_bucket=r2_bucket) for tz, tx, ty in coords)
    )

    nx = tx1 - tx0 + 1
    ny = ty1 - ty0 + 1
    mosaic = np.zeros((ny * 256, nx * 256), dtype=np.float32)
    for (_, tx, ty), tile in zip(coords, tiles):
        r0 = (ty - ty0) * 256
        c0 = (tx - tx0) * 256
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
        pil_f = Image.fromarray(cropped, mode="F").resize((new_w, new_h), Image.BILINEAR)
        cropped = np.asarray(pil_f, dtype=np.float32)
        h, w_px = cropped.shape

    mid_lat = 0.5 * (south_lat + north_lat)
    km_w = abs(east_lon - west_lon) * 111.32 * math.cos(math.radians(mid_lat))
    km_h = abs(north_lat - south_lat) * 110.57
    pixel_size_m = 0.5 * ((km_w * 1000.0 / w_px) + (km_h * 1000.0 / h))

    return cropped, [south_lat, west_lon, north_lat, east_lon], pixel_size_m


def rasterize_geojson_polygon(
    geom: dict[str, Any], shape: tuple[int, int], bounds: list[float]
) -> np.ndarray:
    """Rasterize a GeoJSON Polygon/MultiPolygon into a boolean mask (H, W)."""
    h, w = shape
    south, west, north, east = bounds
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)

    def to_px(ring: list[list[float]]) -> list[tuple[float, float]]:
        pts = []
        for lon, lat in ring:
            col = (lon - west) / (east - west) * (w - 1)
            row = (north - lat) / (north - south) * (h - 1)
            pts.append((col, row))
        return pts

    for poly in _iter_geojson_polygons(geom):
        if not poly:
            continue
        ext = to_px(poly[0])
        if len(ext) >= 3:
            draw.polygon(ext, fill=1)
        for interior in poly[1:]:
            hole = to_px(interior)
            if len(hole) >= 3:
                draw.polygon(hole, fill=0)

    return np.asarray(img, dtype=np.uint8) > 0


def _binary_erosion_3x3(mask: np.ndarray) -> np.ndarray:
    """3x3 binary erosion with False outside grid edges (replaces scipy.ndimage.binary_erosion)."""
    h, w = mask.shape
    out = np.zeros((h, w), dtype=np.bool_)
    if h < 3 or w < 3:
        return out
    out[1:-1, 1:-1] = (
        mask[0:-2, 0:-2]
        & mask[0:-2, 1:-1]
        & mask[0:-2, 2:]
        & mask[1:-1, 0:-2]
        & mask[1:-1, 1:-1]
        & mask[1:-1, 2:]
        & mask[2:, 0:-2]
        & mask[2:, 1:-1]
        & mask[2:, 2:]
    )
    return out


def _gaussian_filter_2d(arr: np.ndarray, sigma: float) -> np.ndarray:
    """Separable 2D Gaussian blur in pure NumPy (replaces scipy.ndimage.gaussian_filter)."""
    rad = max(1, int(round(3.0 * sigma)))
    xs = np.arange(-rad, rad + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (xs / sigma) ** 2)
    kernel /= np.sum(kernel)

    h, w = arr.shape
    pad_x = np.pad(arr, ((0, 0), (rad, rad)), mode="edge")
    tmp = np.zeros((h, w), dtype=np.float64)
    for i, k in enumerate(kernel):
        tmp += float(k) * pad_x[:, i : i + w]

    pad_y = np.pad(tmp, ((rad, rad), (0, 0)), mode="edge")
    out = np.zeros((h, w), dtype=np.float64)
    for i, k in enumerate(kernel):
        out += float(k) * pad_y[i : i + h, :]
    return out


def _distance_from_boundary(mask: np.ndarray) -> np.ndarray:
    """Approximate distance in pixels from catchment boundary inward (replaces distance_transform_edt)."""
    h, w = mask.shape
    dist = np.zeros((h, w), dtype=np.float32)
    boundary = mask & (~_binary_erosion_3x3(mask))
    visited = ~mask | boundary
    q: deque[tuple[int, int]] = deque()

    br, bc = np.nonzero(boundary)
    for r, c in zip(br.tolist(), bc.tolist()):
        dist[r, c] = 1.0
        q.append((r, c))

    nbrs = ((-1, 0), (1, 0), (0, -1), (0, 1))
    while q:
        r, c = q.popleft()
        nd = dist[r, c] + 1.0
        for dr, dc in nbrs:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and not visited[nr, nc]:
                visited[nr, nc] = True
                dist[nr, nc] = nd
                q.append((nr, nc))
    return dist


def _fill_missing_drain_elev(
    drain_elev: np.ndarray, raw_smooth: np.ndarray, mask: np.ndarray, streams: np.ndarray
) -> None:
    """Fill any remaining masked cells with nearest stream elevation via multi-source BFS."""
    h, w = mask.shape
    visited = np.zeros((h, w), dtype=np.bool_)
    src_val = np.full((h, w), np.nan, dtype=np.float64)
    q: deque[tuple[int, int]] = deque()

    sr, sc = np.nonzero(streams)
    for r, c in zip(sr.tolist(), sc.tolist()):
        visited[r, c] = True
        src_val[r, c] = raw_smooth[r, c]
        q.append((r, c))

    remaining = int(np.sum(mask & np.isnan(drain_elev)))
    nbrs = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1))
    while q and remaining > 0:
        r, c = q.popleft()
        val = src_val[r, c]
        for dr, dc in nbrs:
            nr, nc = r + dr, c + dc
            if 0 <= nr < h and 0 <= nc < w and not visited[nr, nc]:
                visited[nr, nc] = True
                src_val[nr, nc] = val
                if mask[nr, nc] and math.isnan(drain_elev[nr, nc]):
                    drain_elev[nr, nc] = val
                    remaining -= 1
                q.append((nr, nc))


def priority_flood_fill(dem: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """
    Barnes et al. (2014) Priority-Flood depression filling with tiny epsilon gradient
    so every interior pixel has a strictly descending path to the catchment boundary/outlet.
    """
    h, w = dem.shape
    filled = dem.copy().astype(np.float64)
    closed = np.zeros((h, w), dtype=np.bool_)
    heap: list[tuple[float, int, int]] = []

    eroded = _binary_erosion_3x3(mask)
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
    """Compute D8 flow accumulation, stream network mask, and HAND (meters)."""
    h, w = dem.shape
    smooth = _gaussian_filter_2d(dem.astype(np.float64), sigma=0.7)
    filled = priority_flood_fill(smooth, mask)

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
    stream_thresh = max(18, int(n_cells * 0.009))
    streams = mask & (acc >= stream_thresh)

    if np.sum(streams) < 12:
        q97 = float(np.percentile(acc[mask], 97))
        streams = mask & (acc >= max(5, q97))

    drain_elev = np.full((h, w), np.nan, dtype=np.float64)
    raw_smooth = _gaussian_filter_2d(dem.astype(np.float64), sigma=0.4)
    drain_elev[streams] = raw_smooth[streams]

    for r, c in zip(reversed(rr_list), reversed(cc_list)):
        if math.isnan(drain_elev[r, c]):
            nr = receiver_r[r, c]
            if nr >= 0:
                nc = receiver_c[r, c]
                de = drain_elev[nr, nc]
                if not math.isnan(de):
                    drain_elev[r, c] = de

    missing = mask & np.isnan(drain_elev)
    if np.any(missing) and np.any(streams):
        _fill_missing_drain_elev(drain_elev, raw_smooth, mask, streams)

    hand = np.where(mask, np.maximum(0.0, raw_smooth - drain_elev), -1.0).astype(np.float32)
    hand[streams] = 0.0
    return hand, streams, acc


def extract_stream_polylines(
    streams: np.ndarray, acc: np.ndarray, bounds: list[float]
) -> list[list[list[float]]]:
    """Trace stream pixels into compact lat/lon polylines for crisp Leaflet vector rendering."""
    h, w = streams.shape
    south, west, north, east = bounds

    def rc_to_latlon(r: int, c: int) -> list[float]:
        lat = round(north - (r / max(1, h - 1)) * (north - south), 5)
        lon = round(west + (c / max(1, w - 1)) * (east - west), 5)
        return [lat, lon]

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
        if len(pts) >= 2:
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
    """Place an optimal valley cross-section A — A' perpendicular to the main river stem."""
    h, w = hand.shape
    south, west, north, east = bounds

    sr, sc = np.nonzero(streams)
    if len(sr) == 0:
        cr, cc = h // 2, w // 2
        perp_dr, perp_dc = 0.0, 1.0
    else:
        s_acc = acc[sr, sc]
        top_cut = np.percentile(s_acc, 65)
        main_idx = np.nonzero(s_acc >= top_cut)[0]
        gr = (north - gauge_lat) / (north - south) * (h - 1)
        gc = (gauge_lon - west) / (east - west) * (w - 1)

        dist_edge = _distance_from_boundary(mask)
        mr = sr[main_idx]
        mc = sc[main_idx]
        ed = dist_edge[mr, mc]
        dg = np.hypot(mr - gr, mc - gc)
        score = ed - 0.18 * dg
        best_i = int(np.argmax(score))
        cr, cc = int(mr[best_i]), int(mc[best_i])

        near = np.hypot(mr - cr, mc - cc) <= max(6.0, min(h, w) * 0.08)
        if np.sum(near) >= 3:
            pts = np.column_stack([mr[near] - cr, mc[near] - cc])
            cov = np.cov(pts.T)
            eigvals, eigvecs = np.linalg.eigh(cov)
            tangent = eigvecs[:, int(np.argmax(eigvals))]
            perp_dr, perp_dc = -float(tangent[1]), float(tangent[0])
        else:
            perp_dr, perp_dc = 0.0, 1.0

        norm = math.hypot(perp_dr, perp_dc) or 1.0
        perp_dr /= norm
        perp_dc /= norm

        if perp_dc < 0 or (abs(perp_dc) < 0.15 and perp_dr > 0):
            perp_dr, perp_dc = -perp_dr, -perp_dc

    max_steps = max(12, int(min(h, w) * 0.28))
    min_steps = max(7, int(min(h, w) * 0.10))

    def walk_side(sign: float) -> int:
        reached = 0
        for k in range(1, max_steps + 1):
            rr = int(round(cr + sign * perp_dr * k))
            cc2 = int(round(cc + sign * perp_dc * k))
            if 0 <= rr < h and 0 <= cc2 < w and mask[rr, cc2]:
                reached = k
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
    ar = float(np.clip(cr - perp_dr * s_neg, 0, h - 1))
    ac = float(np.clip(cc - perp_dc * s_neg, 0, w - 1))
    br = float(np.clip(cr + perp_dr * s_pos, 0, h - 1))
    bc = float(np.clip(cc + perp_dc * s_pos, 0, w - 1))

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

    hand_clean = np.where(mask, hand, np.nan)
    vals = []
    for r, c in zip(rs, cs):
        ri = int(np.clip(round(r), 0, h - 1))
        ci = int(np.clip(round(c), 0, w - 1))
        v = hand_clean[ri, ci]
        vals.append(float(v) if not math.isnan(v) else None)

    valid_vals = [v for v in vals if v is not None]
    fill_edge = valid_vals[-1] if valid_vals else 0.0
    profile_m = [round(v if v is not None else fill_edge, 2) for v in vals]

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
        "thalweg": rc_to_latlon(float(rs[min_idx]), float(cs[min_idx])),
        "length_km": round(total_len_km, 2),
        "dist_km": dist_km,
        "hand_m": profile_m,
    }


def compute_hand_from_dem(
    gauge_id: str,
    gauge_lat: float,
    gauge_lon: float,
    boundary_geojson: dict[str, Any],
    dem: np.ndarray,
    bounds: list[float],
    pixel_size_m: float,
) -> dict[str, Any]:
    """Compute the full HAND JSON package from a prepared DEM array and GeoJSON boundary."""
    h, w = dem.shape
    mask = rasterize_geojson_polygon(boundary_geojson, (h, w), bounds)
    if np.sum(mask) < 25:
        mask = np.ones((h, w), dtype=bool)

    south, west, north, east = bounds
    gr = int(np.clip(round((north - gauge_lat) / (north - south) * (h - 1)), 0, h - 1))
    gc = int(np.clip(round((gauge_lon - west) / (east - west) * (w - 1)), 0, w - 1))

    hand, streams, acc = compute_d8_and_hand(dem, mask, pixel_size_m, gauge_rc=(gr, gc))
    stream_lines = extract_stream_polylines(streams, acc, bounds)
    transect = compute_default_transect(
        hand, streams, acc, mask, bounds, gauge_lat, gauge_lon, pixel_size_m
    )

    hand_cm = np.where(mask, np.clip(np.round(hand * 100.0), 0, 65534), 65535).astype(np.uint16)
    hand_b64 = base64.b64encode(hand_cm.tobytes()).decode("ascii")

    pixel_area_km2 = (pixel_size_m * pixel_size_m) / 1e6
    valid_hand = hand[mask]

    return {
        "gauge_id": str(gauge_id),
        "width": int(w),
        "height": int(h),
        "bounds": [round(x, 6) for x in bounds],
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


async def get_or_compute_catchment_hand(
    gauge_id: str,
    gauge_lat: float,
    gauge_lon: float,
    boundary_geojson: dict[str, Any],
    r2_bucket: Any = None,
) -> dict[str, Any]:
    """
    Load a catchment's HAND package from R2 cache if present; otherwise compute it
    from AWS Terrarium 30m DEM tiles and persist the result in R2.
    """
    cache_key = f"cache/hand/{gauge_id}_v2.json"
    if r2_bucket is not None:
        try:
            cached = await r2_bucket.get(cache_key)
            if cached is not None:
                return json.loads(await cached.text())
        except Exception:
            pass

    dem, bounds, pixel_size_m = await fetch_dem_for_geojson(
        boundary_geojson, r2_bucket=r2_bucket, target_max_dim=220
    )
    result = compute_hand_from_dem(
        gauge_id, gauge_lat, gauge_lon, boundary_geojson, dem, bounds, pixel_size_m
    )

    if r2_bucket is not None:
        try:
            await r2_bucket.put(
                cache_key,
                json.dumps(result, ensure_ascii=False),
                httpMetadata={"contentType": "application/json; charset=utf-8"},
            )
        except Exception:
            pass

    return result
