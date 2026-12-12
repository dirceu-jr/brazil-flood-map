"""
Offline preprocessing of CAMELS-BR v1.2 datasets into fast web-ready indices:
  - public/data/catchments_metadata.json: flood thresholds (Q50, Q90, Q95, Q99, Q2yr, Q5yr, Q10yr, Qmax)
  - public/data/catchments_simplified.geojson: simplified catchment boundaries for fast Leaflet overview
  - public/data/boundaries/{gauge_id}.json: crisp per-catchment GeoJSON geometries for Worker HAND engine
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
INPUT_DIR = ROOT / "input-data"
DATA_DIR = ROOT / "public" / "data"
BOUNDARIES_DIR = DATA_DIR / "boundaries"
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


def main() -> None:
    gpkg_path = INPUT_DIR / "12_CAMELS_BR_catchment_boundaries" / "camels_br_catchments.gpkg"
    topo_path = INPUT_DIR / "01_CAMELS_BR_attributes" / "camels_br_topography.txt"
    hydro_path = INPUT_DIR / "01_CAMELS_BR_attributes" / "camels_br_hydrology.txt"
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

    metadata: dict[str, dict[str, Any]] = {}
    features: list[dict[str, Any]] = []

    print(f"Processing {len(gdf)} catchments...")
    for idx, row in gdf.iterrows():
        gid = row["gauge_id_str"]
        geom = row.geometry
        minx, miny, maxx, maxy = geom.bounds

        t = topo_map.get(gid, {})
        h = hydro_map.get(gid, {})
        sf_stats = compute_streamflow_stats(sf_dir / f"{gid}_streamflow.txt")

        area_km2 = t.get("area")
        if area_km2 is None or (isinstance(area_km2, float) and math.isnan(area_km2)):
            area_km2 = round(float(geom.area) * 111.0 * 111.0, 1)
        else:
            area_km2 = round(float(area_km2), 1)

        elev_gauge = t.get("elev_gauge")
        elev_mean = t.get("elev_mean")
        slope_mean = t.get("slope_mean")

        # Estimate bankfull depth (m) from catchment area via regional hydraulic geometry
        # (Leopold-Maddock empirical scaling for Brazilian rivers, bounded 1.2m - 8.0m)
        bankfull_depth_m = round(float(np.clip(0.65 * (max(area_km2, 10.0) ** 0.22), 1.2, 8.0)), 2)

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
            "baseflow_index": round(float(h["baseflow_index"]), 3) if pd.notna(h.get("baseflow_index")) else None,
            "runoff_ratio": round(float(h["runoff_ratio"]), 3) if pd.notna(h.get("runoff_ratio")) else None,
            "bankfull_depth_m": bankfull_depth_m,
            "bbox": [round(minx, 4), round(miny, 4), round(maxx, 4), round(maxy, 4)],
            "stats": sf_stats,
        }
        metadata[gid] = meta

        # Crisp per-catchment boundary GeoJSON for Cloudflare Worker HAND computation
        crisp = geom.simplify(0.0008, preserve_topology=True)
        if crisp.is_empty:
            crisp = geom
        crisp_geojson = json.loads(gpd.GeoSeries([crisp]).to_json())["features"][0]["geometry"]
        (BOUNDARIES_DIR / f"{gid}.json").write_text(
            json.dumps(crisp_geojson, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

        # Adaptive simplification: keep small basins detailed, simplify huge Amazon basins
        tol = 0.004 if area_km2 < 1000 else (0.008 if area_km2 < 15000 else 0.02)
        simp = geom.simplify(tol, preserve_topology=True)
        if simp.is_empty:
            simp = geom

        features.append(
            {
                "type": "Feature",
                "id": gid,
                "properties": {
                    "gauge_id": gid,
                    "gauge_name": meta["gauge_name"],
                    "gauge_region": meta["gauge_region"],
                    "area_km2": area_km2,
                    "gauge_lat": meta["gauge_lat"],
                    "gauge_lon": meta["gauge_lon"],
                },
                "geometry": json.loads(gpd.GeoSeries([simp]).to_json())["features"][0]["geometry"],
            }
        )

    meta_out = DATA_DIR / "catchments_metadata.json"
    with open(meta_out, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False)

    geo_out = DATA_DIR / "catchments_simplified.geojson"
    with open(geo_out, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f, ensure_ascii=False)

    print(f"Wrote {meta_out} ({meta_out.stat().st_size / 1024:.1f} KB)")
    print(f"Wrote {geo_out} ({geo_out.stat().st_size / 1024:.1f} KB)")
    print(f"Wrote {len(features)} per-catchment boundary files in {BOUNDARIES_DIR}")


if __name__ == "__main__":
    main()
