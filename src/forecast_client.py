"""
Open-Meteo GloFAS v4 7-day river discharge forecast client for Cloudflare Python Workers.
Uses pure Python stdlib + native `workers.fetch` (zero external dependencies).
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from ana_client import USER_AGENT, classify_flood

GLOFAS_API_URL = "https://flood-api.open-meteo.com/v1/flood"
FORECAST_BATCH_SIZE = 50
FORECAST_DAYS = 8  # Day 0 (today baseline) + next 7 days
GLOFAS_DAILY_VARS = "river_discharge,river_discharge_min,river_discharge_max"


def get_glofas_coords(meta: dict[str, Any]) -> tuple[float, float] | None:
    """Return calibrated GloFAS river-channel (lat, lon) if present, else raw gauge coordinates."""
    lat = meta.get("glofas_lat") if meta.get("glofas_lat") is not None else meta.get("gauge_lat")
    lon = meta.get("glofas_lon") if meta.get("glofas_lon") is not None else meta.get("gauge_lon")
    if lat is None or lon is None:
        return None
    return float(lat), float(lon)


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        v = float(val)
        return v if v == v and v >= 0.0 else None
    except (ValueError, TypeError):
        return None


def _extract_raw_station_entry(item: dict[str, Any]) -> dict[str, Any] | None:
    """Compact raw GloFAS daily payload for R2 storage (~220 bytes/station)."""
    daily = item.get("daily")
    if not isinstance(daily, dict):
        return None
    times = daily.get("time") or []
    q_arr = daily.get("river_discharge") or []
    lo_arr = daily.get("river_discharge_min") or []
    hi_arr = daily.get("river_discharge_max") or []
    n = min(len(times), len(q_arr))
    if n < 2:
        return None

    out_t: list[str] = []
    out_q: list[float | None] = []
    out_lo: list[float | None] = []
    out_hi: list[float | None] = []
    any_valid = False
    for i in range(n):
        qv = _safe_float(q_arr[i])
        lov = _safe_float(lo_arr[i]) if i < len(lo_arr) else None
        hiv = _safe_float(hi_arr[i]) if i < len(hi_arr) else None
        if qv is not None:
            any_valid = True
        out_t.append(str(times[i]))
        out_q.append(round(qv, 2) if qv is not None else None)
        out_lo.append(round(lov, 2) if lov is not None else None)
        out_hi.append(round(hiv, 2) if hiv is not None else None)

    if not any_valid:
        return None
    return {"t": out_t, "q": out_q, "lo": out_lo, "hi": out_hi}


async def _fetch_glofas_batch(
    sem: asyncio.Semaphore,
    batch: list[tuple[str, float, float]],
) -> tuple[dict[str, dict[str, Any]], int | str]:
    """Fetch a batch of up to 50 coordinates from Open-Meteo GloFAS v4."""
    from workers import fetch

    lats = ",".join(f"{lat:.4f}" for _, lat, _ in batch)
    lons = ",".join(f"{lon:.4f}" for _, _, lon in batch)
    qs = urlencode(
        {
            "latitude": lats,
            "longitude": lons,
            "daily": GLOFAS_DAILY_VARS,
            "forecast_days": str(FORECAST_DAYS),
        }
    )
    url = f"{GLOFAS_API_URL}?{qs}"
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    last_status: int | str = "error"

    async with sem:
        for attempt in range(2):
            try:
                resp = await fetch(url, headers=headers)
                last_status = resp.status
                if resp.status == 200:
                    payload = json.loads(await resp.text())
                    items = payload if isinstance(payload, list) else [payload]
                    out: dict[str, dict[str, Any]] = {}
                    for (gid, _, _), item in zip(batch, items):
                        if isinstance(item, dict):
                            entry = _extract_raw_station_entry(item)
                            if entry is not None:
                                out[gid] = entry
                    return out, 200
                if resp.status in (429, 500, 502, 503, 504) and attempt == 0:
                    await asyncio.sleep(2.5)
                    continue
                break
            except Exception:
                last_status = "exception"
                if attempt == 0:
                    await asyncio.sleep(1.5)
                    continue
                break
    return {}, last_status


async def fetch_single_station_glofas(
    gid: str, lat: float, lon: float
) -> dict[str, Any] | None:
    """On-demand single-station GloFAS fallback before the first daily Cron populates R2."""
    sem = asyncio.Semaphore(1)
    try:
        res, _ = await _fetch_glofas_batch(sem, [(gid, lat, lon)])
        return res.get(gid)
    except Exception:
        return None


async def refresh_glofas_forecasts(
    metadata: dict[str, dict[str, Any]],
    *,
    part: int = 1,
    total_parts: int = 1,
    prev_forecasts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Fetch 7-day GloFAS v4 forecasts for a shard (`part` of `total_parts`) of all
    catchments, merging into `prev_forecasts` so staggered Cron triggers stay
    safely under Open-Meteo's 600 calls/minute free rate limit.
    """
    t0 = time.monotonic()
    all_coords: list[tuple[str, float, float]] = []
    for gid, m in sorted(metadata.items()):
        c = get_glofas_coords(m)
        if c is not None:
            all_coords.append((gid, c[0], c[1]))

    n_total = len(all_coords)
    parts = max(1, int(total_parts))
    idx_part = max(1, min(parts, int(part)))
    start_idx = (n_total * (idx_part - 1)) // parts
    end_idx = (n_total * idx_part) // parts
    slice_coords = all_coords[start_idx:end_idx]

    batches = [
        slice_coords[i : i + FORECAST_BATCH_SIZE]
        for i in range(0, len(slice_coords), FORECAST_BATCH_SIZE)
    ]
    sem = asyncio.Semaphore(3)
    results = await asyncio.gather(*(_fetch_glofas_batch(sem, b) for b in batches))

    fresh_stations: dict[str, dict[str, Any]] = {}
    failed_batches = 0
    status_counts: dict[str, int] = {}
    for batch_res, status in results:
        st_key = str(status)
        status_counts[st_key] = status_counts.get(st_key, 0) + 1
        if not batch_res:
            failed_batches += 1
        else:
            fresh_stations.update(batch_res)

    merged_stations: dict[str, dict[str, Any]] = {}
    prev_map = (prev_forecasts or {}).get("stations")
    if isinstance(prev_map, dict):
        for gid, entry in prev_map.items():
            if gid in metadata and isinstance(entry, dict):
                merged_stations[gid] = entry
    merged_stations.update(fresh_stations)

    return {
        "fetched_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source": "open-meteo-glofas-v4",
        "part": idx_part,
        "total_parts": parts,
        "slice_size": len(slice_coords),
        "slice_fetched": len(fresh_stations),
        "requests_made": len(batches),
        "failed_batches": failed_batches,
        "status_counts": status_counts,
        "stations_count": len(merged_stations),
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "stations": merged_stations,
    }


def build_station_forecast(
    raw_fc: dict[str, Any] | None,
    meta: dict[str, Any],
    live: dict[str, Any] | None,
    *,
    target_dates: list[str] | None = None,
) -> dict[str, Any] | None:
    """
    Build a UI-ready 7-day forecast for one station, anchoring GloFAS to live ANA
    discharge when available and guarding against 5 km river-snapping mismatches.
    """
    if not raw_fc or not isinstance(raw_fc.get("t"), list):
        return None

    times = raw_fc.get("t") or []
    q_arr = raw_fc.get("q") or []
    lo_arr = raw_fc.get("lo") or []
    hi_arr = raw_fc.get("hi") or []
    if len(times) < 2 or len(q_arr) < 2:
        return None

    # First valid point serves as GloFAS's today/baseline discharge for ratio anchoring
    q0 = next((v for v in q_arr if v is not None and v > 0), None)
    if q0 is None:
        return None

    stats = meta.get("stats") or {}
    area_km2 = float(meta.get("area_km2") or 0.0)
    q_bf = float(stats.get("q_bankfull") or stats.get("q2_yr") or 10.0)
    q10 = float(stats.get("q10_yr") or q_bf * 2.0)

    live_q = live.get("vazao_m3s") if isinstance(live, dict) else None
    anchored = False
    scale = 1.0
    reliable = True

    if live_q is not None and live_q > 0.0:
        raw_scale = float(live_q) / float(q0)
        # Anchor GloFAS curve to observed ANA discharge when within plausible 25x grid-snap ratio
        if 0.04 <= raw_scale <= 25.0:
            scale = raw_scale
            anchored = True
            reliable = True
        else:
            # Extreme >25x mismatch indicates GloFAS snapped to a much larger/smaller river
            reliable = False
            return None
    else:
        # Unanchored offline basin: suppress small creeks where 5 km grid snapped to a major river
        plausible_cap = max(q10 * 5.0, q_bf * 10.0, 500.0)
        if area_km2 < 500.0 or q0 > plausible_cap:
            reliable = False
            return None

    days: list[dict[str, Any]] = []
    for i in range(len(times)):
        qv = q_arr[i] if i < len(q_arr) else None
        if qv is None:
            continue
        q_scaled = round(qv * scale, 1)
        lo_raw = lo_arr[i] if i < len(lo_arr) and lo_arr[i] is not None else qv
        hi_raw = hi_arr[i] if i < len(hi_arr) and hi_arr[i] is not None else qv
        lo_scaled = round(min(q_scaled, lo_raw * scale), 1)
        hi_scaled = round(max(q_scaled, hi_raw * scale), 1)
        days.append({"d": times[i], "q": q_scaled, "lo": lo_scaled, "hi": hi_scaled})

    if len(days) < 2:
        return None

    # Evaluate peak & per-day severity codes over the upcoming forecast horizon (days[1:])
    horizon = days[1:] if len(days) > 1 else days
    sev_char = {"normal": "n", "attention": "a", "flood": "f", "severe": "s"}
    day_codes: list[str] = []
    code_by_date: dict[str, str] = {}
    peak_day = horizon[0]
    peak_q = -1.0
    peak_flood: dict[str, Any] | None = None
    for d in horizon:
        q_val = float(d["q"])
        fl = classify_flood(q_val, None, None, meta)
        code = sev_char.get(fl["severity"], "n")
        day_codes.append(code)
        code_by_date[d["d"]] = code
        if q_val > peak_q:
            peak_q = q_val
            peak_day = d
            peak_flood = fl

    # Align compact severity string to the overview's calendar dates if a shard was carried forward
    if target_dates:
        aligned_codes: list[str] = []
        matched = 0
        fallback_code = day_codes[-1] if day_codes else "n"
        for td in target_dates:
            if td in code_by_date:
                aligned_codes.append(code_by_date[td])
                fallback_code = code_by_date[td]
                matched += 1
            else:
                aligned_codes.append(fallback_code)
        day_severities = "".join(aligned_codes) if matched >= 4 else ""
    else:
        day_severities = "".join(day_codes)

    assert peak_flood is not None
    return {
        "anchored": anchored,
        "reliable": reliable,
        "peak_q_m3s": round(peak_q, 1),
        "peak_date": peak_day["d"],
        "peak_hand_m": peak_flood["hand_water_level_m"],
        "peak_severity": peak_flood["severity"],
        "peak_severity_rank": peak_flood["severity_rank"],
        "peak_return_period_label": peak_flood["return_period_label"],
        "day_severities": day_severities,
        "days": days,
    }
