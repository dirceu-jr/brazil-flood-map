"""
ANA HidroWebService async client & flood classification logic for Cloudflare Python Workers.
Uses native `workers.fetch` (zero external HTTP library dependencies).
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

ANA_BASE = "https://www.ana.gov.br/hidrowebservice/EstacoesTelemetricas"
USER_AGENT = "BrazilFloodMap/0.2 (+https://igapo.tech/)"
BRT_TZ = timezone(timedelta(hours=-3))


def _to_brt_iso(raw_ts: str) -> str:
    """Convert ANA's naive Brasília timestamp ('YYYY-MM-DD HH:MM:SS') to RFC 3339 ('...-03:00')."""
    s = (raw_ts or "").strip()[:19]
    if not s:
        return ""
    if "T" in s and (s.endswith("Z") or "+" in s[10:] or "-" in s[10:]):
        return s
    if len(s) == 16:
        s = f"{s}:00"
    return f"{s.replace(' ', 'T')}-03:00"


def _parse_ana_brt_datetime(raw_ts: str) -> datetime | None:
    """Parse either ISO-8601 (with offset) or legacy naive ANA BRT timestamp into aware datetime."""
    if not raw_ts or not isinstance(raw_ts, str):
        return None
    s = raw_ts.strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=BRT_TZ)
    except ValueError:
        try:
            return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BRT_TZ)
        except ValueError:
            return None


def parse_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        v = float(str(val).replace(",", "."))
        return v if v == v else None
    except (ValueError, TypeError):
        return None


def classify_flood(
    vazao_m3s: float | None,
    cota_m: float | None,
    chuva_24h: float | None,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Compare live discharge against CAMELS-BR historical thresholds to determine flood state and HAND depth."""
    stats = meta.get("stats") or {}
    q50 = stats.get("q50") or 1.0
    q90 = stats.get("q90") or q50 * 2.5
    q95 = stats.get("q95") or q50 * 3.5
    q2 = stats.get("q2_yr") or stats.get("q_bankfull") or q95 * 1.4
    q5 = stats.get("q5_yr") or q2 * 1.5
    q10 = stats.get("q10_yr") or q2 * 2.0
    q_bankfull = stats.get("q_bankfull") or q2
    bankfull_depth = float(meta.get("bankfull_depth_m") or 2.5)

    # Hydraulic geometry depth scaling: d / d_bf = (Q / Q_bf)^0.40
    severity = "normal"
    severity_rank = 0
    return_period_label = "< 1 yr"
    q_ratio_bankfull = None
    q_ratio_median = None
    est_channel_depth_m = None
    overbank_depth_m = 0.0

    if vazao_m3s is not None and vazao_m3s >= 0 and q_bankfull > 0:
        q_ratio_bankfull = round(vazao_m3s / q_bankfull, 3)
        q_ratio_median = round(vazao_m3s / max(q50, 0.1), 2)
        est_channel_depth_m = round(
            bankfull_depth * ((max(vazao_m3s, 0.01) / q_bankfull) ** 0.40), 2
        )

        if vazao_m3s >= q10:
            severity = "severe"
            severity_rank = 3
            return_period_label = ">= 10-yr flood"
        elif vazao_m3s >= q5:
            severity = "flood"
            severity_rank = 2
            return_period_label = "5-10 yr flood"
        elif vazao_m3s >= q_bankfull:
            severity = "flood"
            severity_rank = 2
            return_period_label = "2-5 yr flood"
        elif vazao_m3s >= q90:
            severity = "attention"
            severity_rank = 1
            return_period_label = "High flow (>Q90)"
        else:
            severity = "normal"
            severity_rank = 0
            return_period_label = "Normal"

        overbank_depth_m = round(max(0.0, est_channel_depth_m - bankfull_depth), 2)
    elif cota_m is not None:
        est_channel_depth_m = round(max(0.2, cota_m), 2)
        if cota_m >= bankfull_depth * 1.4:
            severity = "flood"
            severity_rank = 2
            return_period_label = "High stage"
            overbank_depth_m = round(cota_m - bankfull_depth, 2)
        elif cota_m >= bankfull_depth:
            severity = "attention"
            severity_rank = 1
            return_period_label = "Elevated stage"

    return {
        "severity": severity,
        "severity_rank": severity_rank,
        "return_period_label": return_period_label,
        "q_ratio_bankfull": q_ratio_bankfull,
        "q_ratio_median": q_ratio_median,
        "bankfull_depth_m": bankfull_depth,
        "est_channel_depth_m": est_channel_depth_m,
        "overbank_depth_m": overbank_depth_m,
        "hand_water_level_m": (
            est_channel_depth_m
            if est_channel_depth_m is not None
            else round(bankfull_depth * 0.45, 2)
        ),
    }


def summarize_station_series(
    gid: str, rows: list[dict[str, Any]], meta: dict[str, Any]
) -> dict[str, Any] | None:
    if not rows:
        return None

    parsed = []
    for r in rows:
        ts = r.get("Data_Hora_Medicao")
        if not ts:
            continue
        cota_cm = parse_float(r.get("Cota_Adotada"))
        vazao = parse_float(r.get("Vazao_Adotada"))
        chuva = parse_float(r.get("Chuva_Adotada"))
        if cota_cm is None and vazao is None and chuva is None:
            continue
        parsed.append(
            {
                "ts": ts[:19],
                "cota_cm": cota_cm,
                "cota_m": round(cota_cm / 100.0, 3) if cota_cm is not None else None,
                "vazao_m3s": round(vazao, 2) if vazao is not None else None,
                "chuva_mm": round(chuva, 2) if chuva is not None else None,
            }
        )

    if not parsed:
        return None

    parsed.sort(key=lambda x: x["ts"])

    latest_cota = next((x for x in reversed(parsed) if x["cota_m"] is not None), None)
    latest_vazao = next((x for x in reversed(parsed) if x["vazao_m3s"] is not None), None)
    latest_any = parsed[-1]

    cota_m = latest_cota["cota_m"] if latest_cota else None
    cota_cm = latest_cota["cota_cm"] if latest_cota else None
    vazao_m3s = latest_vazao["vazao_m3s"] if latest_vazao else None

    try:
        latest_dt = datetime.strptime(latest_any["ts"], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        latest_dt = None

    chuva_24h = 0.0
    chuva_48h = 0.0
    cota_6h_ago = None

    for p in parsed:
        try:
            dt = datetime.strptime(p["ts"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        age_h = (latest_dt - dt).total_seconds() / 3600.0 if latest_dt else 0.0
        if p["chuva_mm"] is not None and p["chuva_mm"] > 0:
            if age_h <= 24.0:
                chuva_24h += p["chuva_mm"]
            if age_h <= 48.0:
                chuva_48h += p["chuva_mm"]
        if p["cota_cm"] is not None and 5.0 <= age_h <= 7.5:
            cota_6h_ago = p["cota_cm"]

    trend_cm_6h = None
    trend_label = "steady"
    if cota_cm is not None and cota_6h_ago is not None:
        trend_cm_6h = round(cota_cm - cota_6h_ago, 1)
        if trend_cm_6h >= 3.0:
            trend_label = "rising"
        elif trend_cm_6h <= -3.0:
            trend_label = "falling"

    hourly: dict[str, dict[str, Any]] = {}
    for p in parsed:
        hour_key = p["ts"][:13] + ":00"
        cur = hourly.get(hour_key)
        if cur is None:
            hourly[hour_key] = {
                "ts": _to_brt_iso(hour_key),
                "cota_m": p["cota_m"],
                "vazao_m3s": p["vazao_m3s"],
                "chuva_mm": p["chuva_mm"] or 0.0,
            }
        else:
            if p["cota_m"] is not None:
                cur["cota_m"] = p["cota_m"]
            if p["vazao_m3s"] is not None:
                cur["vazao_m3s"] = p["vazao_m3s"]
            if p["chuva_mm"] is not None:
                cur["chuva_mm"] = round(cur["chuva_mm"] + p["chuva_mm"], 2)

    series = list(hourly.values())[-48:]
    flood = classify_flood(vazao_m3s, cota_m, round(chuva_24h, 1), meta)

    return {
        "gauge_id": gid,
        "timestamp": _to_brt_iso(latest_any["ts"]),
        "cota_cm": cota_cm,
        "cota_m": cota_m,
        "vazao_m3s": vazao_m3s,
        "chuva_24h_mm": round(chuva_24h, 1),
        "chuva_48h_mm": round(chuva_48h, 1),
        "cota_trend_cm_6h": trend_cm_6h,
        "trend": trend_label,
        "n_readings_48h": len(parsed),
        "series": series,
        **flood,
    }


def build_overview_payload(
    metadata: dict[str, dict[str, Any]],
    station_info: dict[str, dict[str, Any]],
    live_snapshot: dict[str, Any],
    forecasts_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the compact /api/overview JSON payload sorted by flood severity."""
    from forecast_client import build_station_forecast

    live_stations = live_snapshot.get("stations", {})
    fc_stations = (forecasts_snapshot or {}).get("stations", {})
    forecast_dates: list[str] = []
    for raw_fc in fc_stations.values():
        t_list = raw_fc.get("t") if isinstance(raw_fc, dict) else None
        if isinstance(t_list, list) and len(t_list) >= 2:
            cand = [str(d) for d in t_list[1:8]]
            if not forecast_dates or (cand and cand[0] > forecast_dates[0]):
                forecast_dates = cand
    keyed_rows: list[tuple[tuple[int, float, float], dict[str, Any]]] = []

    for gid, meta in metadata.items():
        info = station_info.get(gid, {})
        live = live_stations.get(gid)
        stats = meta.get("stats") or {}

        severity_rank = live["severity_rank"] if live else -1
        q_ratio = live["q_ratio_bankfull"] if live else None
        chuva_24h = live["chuva_24h_mm"] if live else None
        sort_key = (
            severity_rank,
            q_ratio if q_ratio is not None else -1.0,
            chuva_24h if chuva_24h is not None else -1.0,
        )

        fc_sev: str | None = None
        fc_days: str | None = None
        raw_fc = fc_stations.get(gid)
        if raw_fc:
            fc = build_station_forecast(raw_fc, meta, live, target_dates=forecast_dates or None)
            if fc:
                fc_days = fc.get("day_severities") or None
                if fc["peak_severity"] in ("severe", "flood", "attention"):
                    fc_sev = fc["peak_severity"]

        keyed_rows.append(
            (
                sort_key,
                {
                    "gauge_id": gid,
                    "gauge_name": meta["gauge_name"],
                    "gauge_region": meta["gauge_region"],
                    "gauge_lat": meta["gauge_lat"],
                    "gauge_lon": meta["gauge_lon"],
                    "area_km2": meta["area_km2"],
                    "rio_nome": info.get("rio_nome") or "",
                    "municipio_nome": info.get("municipio_nome") or "",
                    "uf": info.get("uf") or "",
                    "q50": stats.get("q50"),
                    "has_live": live is not None,
                    "severity": live["severity"] if live else "offline",
                    "cota_m": live["cota_m"] if live else None,
                    "vazao_m3s": live["vazao_m3s"] if live else None,
                    "trend": live["trend"] if live else None,
                    "q_ratio_bankfull": q_ratio,
                    "forecast_severity": fc_sev,
                    "fc_days": fc_days,
                },
            )
        )

    keyed_rows.sort(key=lambda item: item[0], reverse=True)
    rows = [row for _, row in keyed_rows]

    return {
        "fetched_at_utc": live_snapshot.get("fetched_at_utc"),
        "forecast_fetched_at_utc": (forecasts_snapshot or {}).get("fetched_at_utc"),
        "forecast_dates": forecast_dates,
        "total_catchments": len(metadata),
        "live_telemetric_count": len(live_stations),
        "severity_counts": live_snapshot.get("severity_counts", {}),
        "catchments": rows,
    }


def _strip_bearer(raw: str) -> str:
    tok = (raw or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return tok


def inspect_jwt_expiry(token: str) -> dict[str, Any]:
    """Decode JWT `exp` claim for safe diagnostic logging (never logs the token itself)."""
    if not token or token.count(".") != 2:
        return {"is_jwt": False, "remaining_seconds": None}
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        exp = int(payload.get("exp", 0))
        rem = exp - int(time.time()) if exp else None
        return {"is_jwt": True, "remaining_seconds": rem}
    except Exception:
        return {"is_jwt": True, "remaining_seconds": None}


async def authenticate_ana(
    identificador: str = "",
    senha: str = "",
) -> tuple[str, str]:
    """Obtain a fresh ANA HidroWebService Bearer JWT via OAuth.

    Returns (token, 'oauth').
    """
    from workers import fetch

    ident = (identificador or "").strip()
    pwd = (senha or "").strip()

    if not ident or not pwd:
        raise PermissionError(
            "Missing ANA credentials: set Worker secrets ANA_IDENTIFICADOR and ANA_SENHA."
        )

    oauth_headers = {
        "Identificador": ident,
        "Senha": pwd,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    last_status = None
    for attempt in range(3):
        resp = await fetch(f"{ANA_BASE}/OAUth/v1", headers=oauth_headers)
        if resp.status == 200:
            payload = json.loads(await resp.text())
            items = payload.get("items") or {}
            tok = (
                items.get("tokenautenticacao")
                if isinstance(items, dict)
                else (
                    items[0].get("tokenautenticacao")
                    if isinstance(items, list) and items
                    else None
                )
            )
            tok = _strip_bearer(str(tok or ""))
            if not tok:
                raise PermissionError("ANA OAuth response did not include tokenautenticacao")
            # Short settle pause avoids transient 401s from ANA backend node clock skew right after minting
            await asyncio.sleep(OAUTH_SETTLE_DELAY_S)
            return tok, "oauth"
        last_status = resp.status
        if resp.status in (502, 503, 504) and attempt < 2:
            await asyncio.sleep(1.5 * (attempt + 1))
            continue
        break
    raise PermissionError(f"ANA OAuth failed with HTTP {last_status}")


OAUTH_SETTLE_DELAY_S = 2.0
RETRYABLE_HTTP_STATUSES = {401, 429, 500, 502, 503, 504}
CARRY_FORWARD_MAX_AGE_HOURS = 48.0


def _is_recent_station_reading(station: dict[str, Any], now_utc: datetime) -> bool:
    """Return True if a previous station reading is within CARRY_FORWARD_MAX_AGE_HOURS."""
    dt = _parse_ana_brt_datetime(station.get("timestamp", ""))
    if dt is None:
        return False
    age_hours = (now_utc - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
    return -1.0 <= age_hours <= CARRY_FORWARD_MAX_AGE_HOURS


def _today_brt_iso() -> str:
    """Return current Brasília date (yyyy-MM-dd) for ANA's `Data de Busca (yyyy-MM-dd)` param."""
    return datetime.now(BRT_TZ).strftime("%Y-%m-%d")


async def fetch_telemetric_batch(
    sem: asyncio.Semaphore,
    codes: list[str],
    headers: dict[str, str],
    retry_budget: dict[str, int],
    range_str: str = "DIAS_2",
    search_date_brt: str | None = None,
) -> dict[str, Any]:
    from workers import fetch

    qs = urlencode(
        {
            "Codigos_Estacoes": ",".join(codes),
            "Tipo Filtro Data": "DATA_LEITURA",
            "Data de Busca (yyyy-MM-dd)": search_date_brt or _today_brt_iso(),
            "Range Intervalo de busca": range_str,
        },
        quote_via=quote,
    )
    url = f"{ANA_BASE}/HidroinfoanaSerieTelemetricaAdotada/v2?{qs}"

    retries = 0
    last_status: int | str = "error"
    async with sem:
        for attempt in range(2):
            try:
                resp = await fetch(url, headers=headers)
                last_status = resp.status
                if resp.status == 200:
                    data = json.loads(await resp.text())
                    return {
                        "ok": True,
                        "codes": codes,
                        "status": 200,
                        "items": data.get("items") or [],
                        "retries": retries,
                    }
                if (
                    resp.status in RETRYABLE_HTTP_STATUSES
                    and attempt == 0
                    and retry_budget["remaining"] > 0
                ):
                    retry_budget["remaining"] -= 1
                    retries += 1
                    await asyncio.sleep(1.5 if resp.status == 401 else 1.0)
                    continue
                break
            except Exception:
                last_status = "exception"
                if attempt == 0 and retry_budget["remaining"] > 0:
                    retry_budget["remaining"] -= 1
                    retries += 1
                    await asyncio.sleep(1.0)
                    continue
                break

    return {
        "ok": False,
        "codes": codes,
        "status": last_status,
        "items": [],
        "retries": retries,
    }


async def refresh_live_snapshot(
    metadata: dict[str, dict[str, Any]],
    station_info: dict[str, dict[str, Any]],
    prev_snapshot: dict[str, Any] | None,
    token: str,
    mode: str = "telemetric",
) -> dict[str, Any]:
    """
    Poll live ANA telemetric readings for CAMELS-BR gauges (max 10 stations/request).
    Uses gentle concurrency (Semaphore(3)), a bounded retry budget to stay within Cloudflare's
    50-subrequest Free plan limit, and carries forward recent readings for any failed batches.
    """
    t0 = time.monotonic()
    now_utc = datetime.now(timezone.utc)
    all_ids = sorted(metadata.keys())
    camels_set = set(all_ids)
    prev_stations: dict[str, dict[str, Any]] = (prev_snapshot or {}).get("stations") or {}
    prev_live_ids = set(prev_stations.keys())

    normalized_mode = (mode or "telemetric").strip().lower()
    if normalized_mode == "live" and prev_live_ids:
        target_ids = sorted(prev_live_ids & camels_set)
    elif normalized_mode == "telemetric" and station_info:
        tele_ids = {
            gid
            for gid, info in station_info.items()
            if info.get("telemetrica") and info.get("operando", True)
        }
        target_ids = sorted((tele_ids | prev_live_ids) & camels_set)
    else:
        normalized_mode = "all"
        target_ids = all_ids

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    batches = [target_ids[i : i + 10] for i in range(0, len(target_ids), 10)]

    # Keep total outbound fetches (OAuth + batches + retries) safely under 50 on Workers Free
    retry_budget = {"remaining": max(0, min(6, 48 - 1 - len(batches)))}

    # Gentle concurrency reduces ANA gateway 504/429 timeouts
    sem = asyncio.Semaphore(3)
    search_date = now_utc.astimezone(BRT_TZ).strftime("%Y-%m-%d")
    batch_results = await asyncio.gather(
        *(
            fetch_telemetric_batch(sem, batch, headers, retry_budget, "DIAS_2", search_date)
            for batch in batches
        )
    )

    by_station: dict[str, list[dict[str, Any]]] = {}
    total_rows = 0
    failed_batches = 0
    retries_used = 0
    status_counts: dict[str, int] = {}
    failed_codes: set[str] = set()

    for res in batch_results:
        st_key = str(res["status"])
        status_counts[st_key] = status_counts.get(st_key, 0) + 1
        retries_used += int(res["retries"])
        if not res["ok"]:
            failed_batches += 1
            failed_codes.update(res["codes"])
            continue
        items = res["items"]
        total_rows += len(items)
        for it in items:
            cid = str(it.get("codigoestacao") or "").strip()
            if cid in metadata:
                by_station.setdefault(cid, []).append(it)

    if status_counts.get("200", 0) == 0 and status_counts.get("401", 0) > 0:
        raise PermissionError("ANA API returned 401 Unauthorized across all batches")

    stations_live: dict[str, dict[str, Any]] = {}
    counts = {"severe": 0, "flood": 0, "attention": 0, "normal": 0}
    for gid, rows in by_station.items():
        summary = summarize_station_series(gid, rows, metadata[gid])
        if summary:
            stations_live[gid] = summary
            counts[summary["severity"]] = counts.get(summary["severity"], 0) + 1

    # Preserve recent previous readings for stations in failed batches instead of flipping them offline
    carried_forward = 0
    for gid in failed_codes:
        if gid in stations_live:
            continue
        prev = prev_stations.get(gid)
        if isinstance(prev, dict) and _is_recent_station_reading(prev, now_utc):
            stations_live[gid] = prev
            sev = prev.get("severity") or "normal"
            counts[sev] = counts.get(sev, 0) + 1
            carried_forward += 1

    elapsed = round(time.monotonic() - t0, 2)
    return {
        "fetched_at_utc": now_utc.isoformat(),
        "refresh_mode": normalized_mode,
        "requests_made": len(batches) + retries_used,
        "stations_polled": len(target_ids),
        "failed_batches": failed_batches,
        "retries_used": retries_used,
        "carried_forward": carried_forward,
        "status_counts": status_counts,
        "elapsed_seconds": elapsed,
        "total_camels_catchments": len(all_ids),
        "live_telemetric_count": len(stations_live),
        "total_raw_readings": total_rows,
        "severity_counts": counts,
        "stations": stations_live,
    }
