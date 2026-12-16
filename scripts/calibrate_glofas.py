"""
One-time offline calibration of Open-Meteo GloFAS v4 0.05° (~5 km) grid cells
for all 897 CAMELS-BR gauges.

Open-Meteo snaps coordinates to the single nearest 0.05° grid cell, which often
lands on a dry hillside pixel adjacent to the actual routed river channel (e.g.,
Óbidos on the Amazon returns 0.0 m³/s at the gauge pixel vs 72,276 m³/s one cell
west). This script:
  1. Checks each gauge's center GloFAS cell against live ANA discharge (when
     available) or historical seasonal median discharge (December / overall Q50).
  2. For stations whose center cell is zero or off by > 3x, inspects the 3x3
     neighborhood (±0.05°) and picks the grid cell whose discharge best matches
     the gauge's expected flow in log-ratio space (preventing small tributaries
     from jumping onto adjacent mainstem rivers).
  3. Writes the snapped coordinates into `cache/glofas_snapping.json` and merges
     `glofas_lat` / `glofas_lon` into `public/data/catchments_metadata.json`
     for every station that shifted off its raw gauge pixel.

Usage:
    python3 scripts/calibrate_glofas.py
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
META_PATH = ROOT / "public" / "data" / "catchments_metadata.json"
SF_DIR = ROOT / "input-data" / "03_CAMELS_BR_streamflow_selected_catchments"
SNAP_CACHE_PATH = ROOT / "cache" / "glofas_snapping.json"
PROD_OVERVIEW_URL = "https://brazil-flood-map.igapo-tech.workers.dev/api/overview"
GLOFAS_API_URL = "https://flood-api.open-meteo.com/v1/flood"
USER_AGENT = "BrazilFloodMap/0.2 (+https://igapo.tech/)"

BATCH_SIZE = 50
MAX_CALLS_PER_WINDOW = 450
WINDOW_SECONDS = 65.0
GRID_STEP_DEG = 0.05


def load_live_discharge_map() -> dict[str, float]:
    """Fetch current live ANA vazao_m3s from production overview for apples-to-apples matching."""
    try:
        req = urllib.request.Request(PROD_OVERVIEW_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            ov = json.loads(resp.read())
        out: dict[str, float] = {}
        for c in ov.get("catchments") or []:
            v = c.get("vazao_m3s")
            if c.get("has_live") and v is not None and float(v) > 0:
                out[str(c["gauge_id"])] = float(v)
        print(f"Loaded {len(out)} live ANA discharge readings from production overview")
        return out
    except Exception as exc:
        print(f"[warn] Could not fetch production overview ({exc}); falling back to CAMELS-BR seasonal medians")
        return {}


def compute_month_median(gid: str, target_month: int) -> float | None:
    """Compute historical median daily streamflow for `target_month` from CAMELS-BR txt."""
    sf_path = SF_DIR / f"{gid}_streamflow.txt"
    if not sf_path.exists():
        return None
    vals: list[float] = []
    with open(sf_path, encoding="utf-8") as f:
        header = f.readline().split()
        try:
            m_idx = header.index("month")
            q_idx = header.index("streamflow_m3s")
        except ValueError:
            return None
        for line in f:
            parts = line.split()
            if len(parts) <= max(m_idx, q_idx):
                continue
            try:
                if int(parts[m_idx]) != target_month:
                    continue
                q = float(parts[q_idx])
                if q == q and q >= 0.0:
                    vals.append(q)
            except ValueError:
                continue
    if len(vals) < 30:
        return None
    vals.sort()
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 == 1 else 0.5 * (vals[mid - 1] + vals[mid])


class PacedGlofasClient:
    """Rate-limit-safe Open-Meteo Flood API client (stays under 600 calls/min)."""

    def __init__(self) -> None:
        self.window_start = time.monotonic()
        self.window_calls = 0
        self.total_calls = 0

    def _pace(self, n_coords: int) -> None:
        now = time.monotonic()
        elapsed = now - self.window_start
        if elapsed >= WINDOW_SECONDS:
            self.window_start = now
            self.window_calls = 0
        elif self.window_calls + n_coords > MAX_CALLS_PER_WINDOW:
            wait_s = max(1.0, WINDOW_SECONDS - elapsed)
            print(f"  [pace] {self.window_calls} calls in current window; sleeping {wait_s:.1f}s...")
            time.sleep(wait_s)
            self.window_start = time.monotonic()
            self.window_calls = 0

    def fetch_points(self, points: list[tuple[float, float]]) -> list[tuple[float, float, float | None]]:
        """Query river_discharge for a list of (lat, lon) points, returning (snap_lat, snap_lon, q0)."""
        results: list[tuple[float, float, float | None]] = []
        for i in range(0, len(points), BATCH_SIZE):
            chunk = points[i : i + BATCH_SIZE]
            self._pace(len(chunk))
            qs = urllib.parse.urlencode(
                {
                    "latitude": ",".join(f"{lat:.4f}" for lat, _ in chunk),
                    "longitude": ",".join(f"{lon:.4f}" for _, lon in chunk),
                    "daily": "river_discharge",
                    "forecast_days": "2",
                }
            )
            url = f"{GLOFAS_API_URL}?{qs}"
            payload = None
            for attempt in range(4):
                req = urllib.request.Request(
                    url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
                )
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        payload = json.loads(resp.read())
                    self.window_calls += len(chunk)
                    self.total_calls += len(chunk)
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 429:
                        wait_s = 65.0 if attempt >= 1 else 30.0
                        print(f"  [429] Rate limited on batch {i // BATCH_SIZE}; sleeping {wait_s:.0f}s...")
                        time.sleep(wait_s)
                        self.window_start = time.monotonic()
                        self.window_calls = 0
                        continue
                    if exc.code in (500, 502, 503, 504) and attempt < 3:
                        time.sleep(3.0 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    if attempt < 3:
                        time.sleep(3.0 * (attempt + 1))
                        continue
                    raise

            items = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
            for (lat, lon), item in zip(chunk, items):
                q_arr = (item.get("daily") or {}).get("river_discharge") or []
                q0 = next((float(v) for v in q_arr if v is not None and float(v) >= 0.0), None)
                snap_lat = round(float(item.get("latitude", lat)), 4)
                snap_lon = round(float(item.get("longitude", lon)), 4)
                results.append((snap_lat, snap_lon, q0))
            time.sleep(0.25)
        return results


def snap_to_grid_center(val: float) -> float:
    """Map a lat/lon coordinate to its nearest GloFAS 0.05° grid-cell center (..., .025, .075)."""
    return round(math.floor(val / GRID_STEP_DEG) * GRID_STEP_DEG + 0.5 * GRID_STEP_DEG, 3)


def log_err(q_val: float | None, target_q: float) -> float:
    if q_val is None or q_val <= 0.0 or target_q <= 0.0:
        return float("inf")
    return abs(math.log(q_val / target_q))


def main() -> None:
    meta: dict[str, dict[str, Any]] = json.loads(META_PATH.read_text(encoding="utf-8"))
    sorted_ids = sorted(meta.keys())
    live_q_map = load_live_discharge_map()
    cur_month = datetime.now(timezone.utc).month

    # Build target reference discharge for each basin: live ANA Q if online, else seasonal median / Q50
    targets: dict[str, tuple[float, str]] = {}
    for gid in sorted_ids:
        if gid in live_q_map:
            targets[gid] = (live_q_map[gid], "live_ana")
            continue
        m_med = compute_month_median(gid, cur_month)
        stats = meta[gid].get("stats") or {}
        if m_med is not None and m_med > 0.0:
            targets[gid] = (m_med, f"camels_m{cur_month:02d}")
        else:
            fallback = float(stats.get("q50") or stats.get("q_mean") or 1.0)
            targets[gid] = (max(fallback, 0.1), "camels_q50")

    client = PacedGlofasClient()

    # Pass 1: Query exact raw gauge coordinates for all 897 stations
    print(f"Pass 1: Querying raw center GloFAS cells for {len(sorted_ids)} basins...")
    center_pts = [(float(meta[g]["gauge_lat"]), float(meta[g]["gauge_lon"])) for g in sorted_ids]
    center_res = client.fetch_points(center_pts)
    center_by_id = dict(zip(sorted_ids, center_res))

    # Identify stations whose center cell is zero/missing or off by > 4.5x from target discharge
    # (off-channel misses are typically 0.0 m³/s or 20x–100,000x off, while natural day-to-day flow varies ~3–4x)
    needs_snap: list[str] = []
    for gid in sorted_ids:
        _, _, q0 = center_by_id[gid]
        target_q, target_src = targets[gid]
        area_km2 = float(meta[gid].get("area_km2") or 0.0)
        # Skip 3x3 scan for small offline creeks (<500 km²) which GloFAS 5 km cannot resolve unanchored
        if target_src != "live_ana" and area_km2 < 500.0:
            continue
        err = log_err(q0, target_q)
        if err > math.log(4.5):
            needs_snap.append(gid)

    print(
        f"Pass 1 complete: {len(sorted_ids) - len(needs_snap)}/{len(sorted_ids)} already within 4.5x; "
        f"{len(needs_snap)} stations need 3x3 neighborhood check."
    )

    # Pass 2: Query deduplicated 0.05° grid-cell centers in the 3x3 neighborhood for off-channel stations
    center_grid_map: dict[tuple[float, float], tuple[float, float, float | None]] = {}
    for gid in sorted_ids:
        c_lat, c_lon, c_q = center_by_id[gid]
        center_grid_map[(snap_to_grid_center(c_lat), snap_to_grid_center(c_lon))] = (c_lat, c_lon, c_q)

    unique_neighbor_keys: dict[tuple[float, float], int] = {}
    unique_neighbor_pts: list[tuple[float, float]] = []
    station_neighbor_keys: dict[str, list[tuple[float, float]]] = {}

    for gid in needs_snap:
        c_lat, c_lon, _ = center_by_id[gid]
        g_lat = snap_to_grid_center(c_lat)
        g_lon = snap_to_grid_center(c_lon)
        keys: list[tuple[float, float]] = []
        for dlat in (-GRID_STEP_DEG, 0.0, GRID_STEP_DEG):
            for dlon in (-GRID_STEP_DEG, 0.0, GRID_STEP_DEG):
                if dlat == 0.0 and dlon == 0.0:
                    continue
                k = (round(g_lat + dlat, 3), round(g_lon + dlon, 3))
                keys.append(k)
                if k not in center_grid_map and k not in unique_neighbor_keys:
                    unique_neighbor_keys[k] = len(unique_neighbor_pts)
                    unique_neighbor_pts.append(k)
        station_neighbor_keys[gid] = keys

    print(
        f"Pass 2: Querying {len(unique_neighbor_pts)} unique neighbor grid cells "
        f"for {len(needs_snap)} stations..."
    )
    neighbor_res = client.fetch_points(unique_neighbor_pts) if unique_neighbor_pts else []

    # Select best snapped cell per station
    snapping_report: dict[str, dict[str, Any]] = {}
    shifted_count = 0
    recovered_from_zero = 0
    recovered_from_25x = 0

    for gid in sorted_ids:
        c_lat, c_lon, c_q = center_by_id[gid]
        target_q, target_src = targets[gid]
        c_err = log_err(c_q, target_q)

        best_lat, best_lon, best_q, best_err = c_lat, c_lon, c_q, c_err
        shifted = False

        if gid in station_neighbor_keys:
            for k in station_neighbor_keys[gid]:
                if k in center_grid_map:
                    n_lat, n_lon, n_q = center_grid_map[k]
                else:
                    n_lat, n_lon, n_q = neighbor_res[unique_neighbor_keys[k]]
                n_err = log_err(n_q, target_q)
                if n_err < best_err:
                    best_lat, best_lon, best_q, best_err = n_lat, n_lon, n_q, n_err

            # Accept neighbor only if it yields a plausible match (within 20x) AND
            # clearly improves over center (center was zero/bad or error drops by >= 0.35)
            max_allowed_err = math.log(20.0)
            if best_err <= max_allowed_err and (
                c_err > max_allowed_err or (c_err - best_err) >= 0.35
            ):
                # Only mark shifted if snapped cell differs from center cell
                if abs(best_lat - c_lat) > 1e-3 or abs(best_lon - c_lon) > 1e-3:
                    shifted = True
                    shifted_count += 1
                    if c_q is None or c_q <= 0.0:
                        recovered_from_zero += 1
                    elif c_err > math.log(25.0):
                        recovered_from_25x += 1

        if shifted:
            meta[gid]["glofas_lat"] = round(best_lat, 4)
            meta[gid]["glofas_lon"] = round(best_lon, 4)
            snapping_report[gid] = {
                "glofas_lat": round(best_lat, 4),
                "glofas_lon": round(best_lon, 4),
                "center_q": c_q,
                "snapped_q": best_q,
                "target_q": round(target_q, 2),
                "target_source": target_src,
            }
        else:
            meta[gid].pop("glofas_lat", None)
            meta[gid].pop("glofas_lon", None)

    SNAP_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAP_CACHE_PATH.write_text(
        json.dumps(
            {
                "calibrated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "total_basins": len(sorted_ids),
                "shifted_count": shifted_count,
                "recovered_from_zero": recovered_from_zero,
                "recovered_from_25x": recovered_from_25x,
                "total_api_calls": client.total_calls,
                "stations": snapping_report,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    META_PATH.write_text(
        json.dumps(meta, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    # Summarize final expected coverage after snapping
    within_25x_before = sum(
        1 for g in sorted_ids if log_err(center_by_id[g][2], targets[g][0]) <= math.log(25.0)
    )
    within_25x_after = sum(
        1
        for g in sorted_ids
        if log_err(
            snapping_report[g]["snapped_q"] if g in snapping_report else center_by_id[g][2],
            targets[g][0],
        )
        <= math.log(25.0)
    )
    print(f"\nCalibration complete (total Open-Meteo calls: {client.total_calls}):")
    print(f"  Shifted stations: {shifted_count} / {len(sorted_ids)}")
    print(f"  Recovered from 0.0 m³/s: {recovered_from_zero}")
    print(f"  Recovered from >25x mismatch: {recovered_from_25x}")
    print(f"  Stations within 25x of reference Q: {within_25x_before} -> {within_25x_after} / {len(sorted_ids)}")
    print(f"  Wrote {SNAP_CACHE_PATH}")
    print(f"  Updated {META_PATH} ({META_PATH.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
