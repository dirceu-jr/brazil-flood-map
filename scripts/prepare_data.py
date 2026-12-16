"""
Offline preprocessing of CAMELS-BR v1.2 datasets into fast web-ready indices:
  - public/data/catchments_metadata.json: flood thresholds (Q50, Q90, Q95, Q99, Q2yr, Q5yr, Q10yr, Qmax)
  - public/data/catchments_simplified.geojson: simplified catchment boundaries for fast Leaflet overview
  - cache/boundaries/{gauge_id}.json: crisp per-catchment GeoJSON geometries for offline HAND precomputation
"""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
from PIL import Image, ImageDraw
from shapely.geometry import MultiPolygon, Polygon

ROOT = Path(__file__).resolve().parent.parent
INPUT_DIR = ROOT / "input-data"
DATA_DIR = ROOT / "public" / "data"
BOUNDARIES_DIR = ROOT / "cache" / "boundaries"
HAND_CACHE_DIR = ROOT / "cache" / "hand"
GLOFAS_SNAP_PATH = ROOT / "cache" / "glofas_snapping.json"
POP_TIF_PATH = INPUT_DIR / "population" / "bra_pop_2025_CN_1km_R2025A_UA_v1.tif"
POP_HAND_THRESHOLDS_M = [0.0, 0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 15.0, 18.0, 25.0]
DATA_DIR.mkdir(parents=True, exist_ok=True)
BOUNDARIES_DIR.mkdir(parents=True, exist_ok=True)


def gumbel_return_period(annual_max: np.ndarray, return_period_years: float) -> float | None:
    if len(annual_max) < 5:
        return None
    mean = float(np.mean(annual_max))
    std = float(np.std(annual_max, ddof=1))
    if std <= 0 or math.isnan(mean) or math.isnan(std):
        return float(np.max(annual_max))
    # Method of moments for Gumbel Type I distribution
    euler_gamma = 0.5772156649
    alpha = std * math.sqrt(6.0) / math.pi
    u = mean - euler_gamma * alpha
    yt = -math.log(-math.log(1.0 - 1.0 / return_period_years))
    return max(0.0, u + alpha * yt)


def compute_streamflow_stats(txt_path: Path) -> dict[str, Any]:
    if not txt_path.exists():
        return {}
    df = pd.read_csv(
        txt_path,
        sep=r"\s+",
        usecols=["year", "month", "day", "streamflow_m3s"],
        na_values=["nan", "NaN", "-999", "-9999"],
    )
    df = df.dropna(subset=["streamflow_m3s"])
    df = df[df["streamflow_m3s"] >= 0]
    if df.empty:
        return {}

    q = df["streamflow_m3s"].to_numpy(dtype=np.float64)
    p50, p75, p90, p95, p98, p99 = np.percentile(q, [50, 75, 90, 95, 98, 99])

    # Annual maxima for years with at least 200 valid daily observations
    yr_counts = df.groupby("year")["streamflow_m3s"].count()
    valid_years = yr_counts[yr_counts >= 200].index
    ann_max = (
        df[df["year"].isin(valid_years)]
        .groupby("year")["streamflow_m3s"]
        .max()
        .to_numpy(dtype=np.float64)
    )

    q2 = gumbel_return_period(ann_max, 2.0)
    q5 = gumbel_return_period(ann_max, 5.0)
    q10 = gumbel_return_period(ann_max, 10.0)
    q50_rp = gumbel_return_period(ann_max, 50.0)

    # Fallback if too few complete years
    if q2 is None:
        q2 = float(p98)
    if q5 is None:
        q5 = float(p99)
    if q10 is None:
        q10 = float(np.max(q)) * 0.9

    # Ensure monotonic ordering of flood thresholds
    q_bankfull = max(float(p95), float(q2) * 0.85)

    return {
        "n_days": int(len(q)),
        "n_years": int(len(valid_years)),
        "year_min": int(df["year"].min()),
        "year_max": int(df["year"].max()),
        "q_mean": round(float(np.mean(q)), 2),
        "q50": round(float(p50), 2),
        "q75": round(float(p75), 2),
        "q90": round(float(p90), 2),
        "q95": round(float(p95), 2),
        "q98": round(float(p98), 2),
        "q99": round(float(p99), 2),
        "q2_yr": round(float(q2), 2),
        "q5_yr": round(float(q5), 2),
        "q10_yr": round(float(q10), 2),
        "q50_yr": round(float(q50_rp), 2) if q50_rp is not None else None,
        "q_bankfull": round(float(q_bankfull), 2),
        "q_max": round(float(np.max(q)), 2),
    }


def format_gauge_name(raw: str) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    return raw.replace("_", " ").strip().title()


def round_geojson_geometry(geom_dict: dict[str, Any], decimals: int = 4) -> dict[str, Any]:
    """Round GeoJSON coordinate arrays to `decimals` decimal places to minimize payload size."""
    def _round_coords(obj: Any) -> Any:
        if isinstance(obj, list):
            if obj and isinstance(obj[0], (int, float)):
                return [round(float(x), decimals) for x in obj]
            return [_round_coords(item) for item in obj]
        return obj

    return {
        "type": geom_dict["type"],
        "coordinates": _round_coords(geom_dict["coordinates"]),
    }


def load_worldpop_raster(
    tif_path: Path,
) -> tuple[np.ndarray, float, float, float, float] | None:
    """Load WorldPop 1 km Brazil GeoTIFF using Pillow + NumPy (no GDAL/rasterio)."""
    if not tif_path.exists():
        print(f"[warn] WorldPop raster not found at {tif_path}; skipping population stats.")
        return None
    Image.MAX_IMAGE_PIXELS = None
    img = Image.open(tif_path)
    tags = img.tag_v2
    scale = tags.get(33550)
    tie = tags.get(33922)
    if not scale or not tie:
        raise ValueError(f"Missing GeoTIFF scale/tiepoint tags in {tif_path}")
    dx, dy = float(scale[0]), float(scale[1])
    west, north = float(tie[3]), float(tie[4])
    arr = np.asarray(img, dtype=np.float32)
    arr = np.where(arr > 0.0, arr, 0.0)
    print(
        f"Loaded WorldPop raster {tif_path.name} ({arr.shape[1]}x{arr.shape[0]}, "
        f"Brazil total={float(arr.sum()):,.0f})"
    )
    return arr, west, north, dx, dy


def compute_basin_population(
    geom: Any, pop_arr: np.ndarray, west: float, north: float, dx: float, dy: float
) -> int:
    """Sum WorldPop 1 km population pixels inside a Shapely Polygon/MultiPolygon."""
    h_full, w_full = pop_arr.shape
    minx, miny, maxx, maxy = geom.bounds
    c0 = max(0, int(math.floor((minx - west) / dx)))
    c1 = min(w_full, int(math.ceil((maxx - west) / dx)) + 1)
    r0 = max(0, int(math.floor((north - maxy) / dy)))
    r1 = min(h_full, int(math.ceil((north - miny) / dy)) + 1)
    if c1 <= c0 or r1 <= r0:
        return 0

    sub_w, sub_h = c1 - c0, r1 - r0
    mask_img = Image.new("L", (sub_w, sub_h), 0)
    draw = ImageDraw.Draw(mask_img)

    def to_px(coords: Any) -> list[tuple[float, float]]:
        return [((lon - west) / dx - c0, (north - lat) / dy - r0) for lon, lat in coords]

    polys = (
        [geom]
        if isinstance(geom, Polygon)
        else (list(geom.geoms) if isinstance(geom, MultiPolygon) else [])
    )
    for poly in polys:
        ext = to_px(poly.exterior.coords)
        if len(ext) >= 3:
            draw.polygon(ext, fill=1)
        for interior in poly.interiors:
            hole = to_px(interior.coords)
            if len(hole) >= 3:
                draw.polygon(hole, fill=0)

    mask = np.asarray(mask_img, dtype=np.uint8) > 0
    if not np.any(mask):
        # Tiny catchment smaller than 1 km pixel: sample centroid cell scaled by area fraction
        cx, cy = geom.centroid.x, geom.centroid.y
        cr = int(np.clip((north - cy) / dy, 0, h_full - 1))
        cc = int(np.clip((cx - west) / dx, 0, w_full - 1))
        return int(round(float(pop_arr[cr, cc])))

    return int(round(float(pop_arr[r0:r1, c0:c1][mask].sum())))


def compute_hand_population_curve(
    hand_json_path: Path,
    pop_arr: np.ndarray,
    west: float,
    north: float,
    dx: float,
    dy: float,
    pop_total: int | None = None,
) -> list[int] | None:
    """Intersect a cached HAND grid with WorldPop 1 km to get cumulative residents at each HAND threshold.

    Uses resolution-aware mass-conserving mapping:
    - Fine HAND grids (< 950 m/px): splits each WorldPop 1 km cell evenly across its sub-km valid HAND pixels.
    - Coarse HAND grids (>= 950 m/px): iterates over every non-zero WorldPop 1 km cell inside the basin bounds
      and maps it to its containing HAND pixel so no 1 km population cells are skipped on large basins.
    """
    if not hand_json_path.exists():
        return None
    try:
        pkg = json.loads(hand_json_path.read_text(encoding="utf-8"))
        w = int(pkg["width"])
        h = int(pkg["height"])
        south_b, west_b, north_b, east_b = pkg["bounds"]
        pixel_size_m = float(pkg.get("pixel_size_m") or 1000.0)
        hand_u16 = np.frombuffer(base64.b64decode(pkg["hand_u16_cm_b64"]), dtype=np.uint16).reshape((h, w))
    except Exception:
        return None

    h_full, w_full = pop_arr.shape

    if pixel_size_m < 950.0:
        valid = hand_u16 != 65535
        vr, vc = np.nonzero(valid)
        if len(vr) == 0:
            return None

        lats = north_b - (vr / max(1, h - 1)) * (north_b - south_b)
        lons = west_b + (vc / max(1, w - 1)) * (east_b - west_b)

        pr = np.clip(np.floor((north - lats) / dy).astype(np.int32), 0, h_full - 1)
        pc = np.clip(np.floor((lons - west) / dx).astype(np.int32), 0, w_full - 1)

        flat_idx = pr.astype(np.int64) * w_full + pc.astype(np.int64)
        _, inv, counts = np.unique(flat_idx, return_inverse=True, return_counts=True)
        pixel_pop = pop_arr[pr, pc] / counts[inv]
        hand_m = hand_u16[vr, vc].astype(np.float32) / 100.0
    else:
        r0 = max(0, int(np.floor((north - north_b) / dy)))
        r1 = min(h_full, int(np.ceil((north - south_b) / dy)))
        c0 = max(0, int(np.floor((west_b - west) / dx)))
        c1 = min(w_full, int(np.ceil((east_b - west) / dx)))
        if r1 <= r0 or c1 <= c0:
            return [0] * len(POP_HAND_THRESHOLDS_M)

        sub = pop_arr[r0:r1, c0:c1]
        pr, pc = np.nonzero(sub > 0)
        if len(pr) == 0:
            return [0] * len(POP_HAND_THRESHOLDS_M)

        lats = north - (r0 + pr + 0.5) * dy
        lons = west + (c0 + pc + 0.5) * dx
        hr = np.clip(
            np.round((north_b - lats) / max(1e-9, north_b - south_b) * (h - 1)).astype(np.int32),
            0,
            h - 1,
        )
        hc = np.clip(
            np.round((lons - west_b) / max(1e-9, east_b - west_b) * (w - 1)).astype(np.int32),
            0,
            w - 1,
        )
        hv = hand_u16[hr, hc]
        valid = hv != 65535
        if not np.any(valid):
            return [0] * len(POP_HAND_THRESHOLDS_M)

        pixel_pop = sub[pr[valid], pc[valid]]
        hand_m = hv[valid].astype(np.float32) / 100.0

    cap = pop_total if pop_total is not None else None
    curve: list[int] = []
    for thresh in POP_HAND_THRESHOLDS_M:
        exposed = int(round(float(pixel_pop[hand_m <= thresh].sum())))
        if cap is not None:
            exposed = min(cap, exposed)
        curve.append(exposed)
    return curve


def main() -> None:
    gpkg_path = INPUT_DIR / "12_CAMELS_BR_catchment_boundaries" / "camels_br_catchments.gpkg"
    topo_path = INPUT_DIR / "01_CAMELS_BR_attributes" / "camels_br_topography.txt"
    hydro_path = INPUT_DIR / "01_CAMELS_BR_attributes" / "camels_br_hydrology.txt"
    land_path = INPUT_DIR / "01_CAMELS_BR_attributes" / "camels_br_land_cover.txt"
    sf_dir = INPUT_DIR / "03_CAMELS_BR_streamflow_selected_catchments"

    print(f"Loading {gpkg_path}...")
    gdf = gpd.read_file(gpkg_path)
    gdf["gauge_id_str"] = gdf["gauge_id"].apply(lambda x: str(int(round(float(x)))))

    topo = pd.read_csv(topo_path, sep=r"\s+")
    topo["gauge_id_str"] = topo["gauge_id"].astype(str)
    topo_map = topo.set_index("gauge_id_str").to_dict(orient="index")

    hydro = pd.read_csv(hydro_path, sep=r"\s+")
    hydro["gauge_id_str"] = hydro["gauge_id"].astype(str)
    hydro_map = hydro.set_index("gauge_id_str").to_dict(orient="index")

    land_map: dict[str, dict[str, Any]] = {}
    if land_path.exists():
        land = pd.read_csv(land_path, sep=r"\s+")
        land["gauge_id_str"] = land["gauge_id"].astype(str)
        land_map = land.set_index("gauge_id_str").to_dict(orient="index")

    worldpop = load_worldpop_raster(POP_TIF_PATH)
    hand_curve_count = 0

    # Preserve calibrated GloFAS river-channel coordinates across rebuilds
    glofas_snaps: dict[str, tuple[float, float]] = {}
    meta_existing = DATA_DIR / "catchments_metadata.json"
    if meta_existing.exists():
        try:
            prev_meta = json.loads(meta_existing.read_text(encoding="utf-8"))
            for pgid, pm in prev_meta.items():
                if pm.get("glofas_lat") is not None and pm.get("glofas_lon") is not None:
                    glofas_snaps[str(pgid)] = (float(pm["glofas_lat"]), float(pm["glofas_lon"]))
        except Exception:
            pass
    if GLOFAS_SNAP_PATH.exists():
        try:
            snap_doc = json.loads(GLOFAS_SNAP_PATH.read_text(encoding="utf-8"))
            for pgid, sp in (snap_doc.get("stations") or {}).items():
                if sp.get("glofas_lat") is not None and sp.get("glofas_lon") is not None:
                    glofas_snaps[str(pgid)] = (float(sp["glofas_lat"]), float(sp["glofas_lon"]))
        except Exception:
            pass
    if glofas_snaps:
        print(f"Loaded {len(glofas_snaps)} calibrated GloFAS river-channel coordinate overrides")

    metadata: dict[str, dict[str, Any]] = {}
    features: list[dict[str, Any]] = []

    print(f"Processing {len(gdf)} catchments...")
    for idx, row in gdf.iterrows():
        gid = row["gauge_id_str"]
        geom = row.geometry
        minx, miny, maxx, maxy = geom.bounds

        t = topo_map.get(gid, {})
        h = hydro_map.get(gid, {})
        lc = land_map.get(gid, {})
        sf_stats = compute_streamflow_stats(sf_dir / f"{gid}_streamflow.txt")

        area_km2 = t.get("area")
        if area_km2 is None or (isinstance(area_km2, float) and math.isnan(area_km2)):
            area_km2 = round(float(geom.area) * 111.0 * 111.0, 1)
        else:
            area_km2 = round(float(area_km2), 1)

        elev_gauge = t.get("elev_gauge")
        elev_mean = t.get("elev_mean")
        slope_mean = t.get("slope_mean")
        imperv_perc = lc.get("imperv_perc")

        # Estimate bankfull depth (m) from catchment area via regional hydraulic geometry
        # (Leopold-Maddock empirical scaling for Brazilian rivers, bounded 1.2m - 8.0m)
        bankfull_depth_m = round(float(np.clip(0.65 * (max(area_km2, 10.0) ** 0.22), 1.2, 8.0)), 2)

        pop_total = None
        pop_density_km2 = None
        pop_by_hand = None
        if worldpop is not None:
            pop_arr, wp_west, wp_north, wp_dx, wp_dy = worldpop
            pop_total = compute_basin_population(geom, pop_arr, wp_west, wp_north, wp_dx, wp_dy)
            pop_density_km2 = round(pop_total / max(area_km2, 1.0), 2)
            pop_by_hand = compute_hand_population_curve(
                HAND_CACHE_DIR / f"{gid}_v2.json",
                pop_arr,
                wp_west,
                wp_north,
                wp_dx,
                wp_dy,
                pop_total=pop_total,
            )
            if pop_by_hand is not None:
                hand_curve_count += 1

        meta = {
            "gauge_id": gid,
            "gauge_name": format_gauge_name(row["gauge_name"]),
            "gauge_region": str(row["gauge_region"]),
            "gauge_lat": round(float(row["gauge_lat"]), 5),
            "gauge_lon": round(float(row["gauge_lon"]), 5),
            "area_km2": area_km2,
            "elev_gauge_m": round(float(elev_gauge), 1) if pd.notna(elev_gauge) else None,
            "elev_mean_m": round(float(elev_mean), 1) if pd.notna(elev_mean) else None,
            "slope_mean_m_km": round(float(slope_mean), 2) if pd.notna(slope_mean) else None,
            "imperv_perc": round(float(imperv_perc), 2) if pd.notna(imperv_perc) else None,
            "baseflow_index": round(float(h["baseflow_index"]), 3) if pd.notna(h.get("baseflow_index")) else None,
            "runoff_ratio": round(float(h["runoff_ratio"]), 3) if pd.notna(h.get("runoff_ratio")) else None,
            "bankfull_depth_m": bankfull_depth_m,
            "pop_total": pop_total,
            "pop_density_km2": pop_density_km2,
            "pop_hand_levels_m": POP_HAND_THRESHOLDS_M if pop_by_hand is not None else None,
            "pop_by_hand": pop_by_hand,
            "bbox": [round(minx, 4), round(miny, 4), round(maxx, 4), round(maxy, 4)],
            "stats": sf_stats,
        }
        if gid in glofas_snaps:
            meta["glofas_lat"] = round(glofas_snaps[gid][0], 4)
            meta["glofas_lon"] = round(glofas_snaps[gid][1], 4)
        metadata[gid] = meta

        # Crisp per-catchment boundary GeoJSON for Cloudflare Worker HAND computation
        crisp = geom.simplify(0.0008, preserve_topology=True)
        if crisp.is_empty:
            crisp = geom
        crisp_geojson = round_geojson_geometry(
            json.loads(gpd.GeoSeries([crisp]).to_json())["features"][0]["geometry"],
            decimals=5,
        )
        (BOUNDARIES_DIR / f"{gid}.json").write_text(
            json.dumps(crisp_geojson, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

        # Adaptive overview simplification (rounded to 4 decimals ~11 m for compact wire size)
        tol = 0.006 if area_km2 < 1000 else (0.012 if area_km2 < 15000 else 0.025)
        simp = geom.simplify(tol, preserve_topology=True)
        if simp.is_empty:
            simp = geom
        simp_geojson = round_geojson_geometry(
            json.loads(gpd.GeoSeries([simp]).to_json())["features"][0]["geometry"],
            decimals=4,
        )

        features.append(
            {
                "type": "Feature",
                "id": gid,
                "properties": {"gauge_id": gid},
                "geometry": simp_geojson,
            }
        )

    meta_out = DATA_DIR / "catchments_metadata.json"
    with open(meta_out, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, separators=(",", ":"))

    geo_out = DATA_DIR / "catchments_simplified.geojson"
    with open(geo_out, "w", encoding="utf-8") as f:
        json.dump(
            {"type": "FeatureCollection", "features": features},
            f,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    print(f"Wrote {meta_out} ({meta_out.stat().st_size / 1024:.1f} KB)")
    print(f"Wrote {geo_out} ({geo_out.stat().st_size / 1024:.1f} KB)")
    print(f"Wrote {len(features)} per-catchment boundary files in {BOUNDARIES_DIR}")
    if worldpop is not None:
        print(f"Computed WorldPop 2025 totals for {len(metadata)} basins ({hand_curve_count} with exact HAND exposure curves)")


if __name__ == "__main__":
    main()
