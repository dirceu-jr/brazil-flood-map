"""
Async Starlette + Uvicorn backend for the Live Brazil Flooded Area Map
(CAMELS-BR + ANA HidroWebService + Real 30m DEM/HAND).
Run with: python3 -m uvicorn server:app --app-dir flooded-area-map --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_ana_live import ANA_BASE, fetch_telemetric_batch, run_live_fetch, summarize_station_series
from hand_engine import compute_catchment_hand

# --- In-memory state ---
_METADATA: dict[str, dict[str, Any]] = {}
_STATION_INFO: dict[str, dict[str, Any]] = {}
_LIVE_SNAPSHOT: dict[str, Any] = {}
_ACTIVE_TOKEN: str = ""


def load_default_token() -> str:
    env_tok = os.environ.get("ANA_TOKEN", "").strip()
    if env_tok:
        return env_tok
    readme = ROOT / "README.md"
    if readme.exists():
        for line in readme.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("eyJ") and s.count(".") == 2:
                return s
    return ""


def parse_jwt_expiry(token: str) -> dict[str, Any]:
    if not token or token.count(".") != 2:
        return {"has_token": False, "valid": False, "expires_at_utc": None, "remaining_seconds": 0}
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        exp = int(payload.get("exp", 0))
        now = int(time.time())
        rem = exp - now
        return {
            "has_token": True,
            "valid": rem > 30,
            "expires_at_utc": datetime.fromtimestamp(exp, timezone.utc).isoformat() if exp else None,
            "remaining_seconds": max(0, rem),
        }
    except Exception:
        return {"has_token": True, "valid": True, "expires_at_utc": None, "remaining_seconds": None}


def reload_data_files() -> None:
    global _METADATA, _STATION_INFO, _LIVE_SNAPSHOT, _ACTIVE_TOKEN
    meta_path = DATA_DIR / "catchments_metadata.json"
    info_path = DATA_DIR / "ana_station_info.json"
    snap_path = DATA_DIR / "live_snapshot.json"

    if meta_path.exists():
        _METADATA = json.loads(meta_path.read_text(encoding="utf-8"))
    if info_path.exists():
        _STATION_INFO = json.loads(info_path.read_text(encoding="utf-8"))
    if snap_path.exists():
        _LIVE_SNAPSHOT = json.loads(snap_path.read_text(encoding="utf-8"))
    if not _ACTIVE_TOKEN:
        _ACTIVE_TOKEN = load_default_token()


reload_data_files()


# --- API Handlers ---
async def health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "catchments": len(_METADATA),
            "live_stations": len(_LIVE_SNAPSHOT.get("stations", {})),
            "token": parse_jwt_expiry(_ACTIVE_TOKEN),
        }
    )


async def get_overview(request: Request) -> JSONResponse:
    live_stations = _LIVE_SNAPSHOT.get("stations", {})
    rows: list[dict[str, Any]] = []

    for gid, meta in _METADATA.items():
        info = _STATION_INFO.get(gid, {})
        live = live_stations.get(gid)
        stats = meta.get("stats") or {}

        item = {
            "gauge_id": gid,
            "gauge_name": meta["gauge_name"],
            "gauge_region": meta["gauge_region"],
            "gauge_lat": meta["gauge_lat"],
            "gauge_lon": meta["gauge_lon"],
            "area_km2": meta["area_km2"],
            "elev_gauge_m": meta.get("elev_gauge_m"),
            "bankfull_depth_m": meta.get("bankfull_depth_m", 2.5),
            "bbox": meta["bbox"],
            "rio_nome": info.get("rio_nome") or "",
            "municipio_nome": info.get("municipio_nome") or "",
            "uf": info.get("uf") or "",
            "operadora": info.get("operadora") or "",
            "q50": stats.get("q50"),
            "q90": stats.get("q90"),
            "q_bankfull": stats.get("q_bankfull"),
            "q10_yr": stats.get("q10_yr"),
            "has_live": live is not None,
            "severity": live["severity"] if live else "offline",
            "severity_rank": live["severity_rank"] if live else -1,
            "return_period_label": live["return_period_label"] if live else "No telemetry",
            "timestamp": live["timestamp"] if live else None,
            "cota_m": live["cota_m"] if live else None,
            "vazao_m3s": live["vazao_m3s"] if live else None,
            "chuva_24h_mm": live["chuva_24h_mm"] if live else None,
            "trend": live["trend"] if live else None,
            "cota_trend_cm_6h": live["cota_trend_cm_6h"] if live else None,
            "q_ratio_bankfull": live["q_ratio_bankfull"] if live else None,
            "hand_water_level_m": live["hand_water_level_m"]
            if live
            else round(meta.get("bankfull_depth_m", 2.5) * 0.45, 2),
            "overbank_depth_m": live["overbank_depth_m"] if live else 0.0,
        }
        rows.append(item)

    rows.sort(
        key=lambda x: (
            x["severity_rank"],
            x["q_ratio_bankfull"] if x["q_ratio_bankfull"] is not None else -1.0,
            x["chuva_24h_mm"] if x["chuva_24h_mm"] is not None else -1.0,
        ),
        reverse=True,
    )

    return JSONResponse(
        {
            "fetched_at_utc": _LIVE_SNAPSHOT.get("fetched_at_utc"),
            "refresh_mode": _LIVE_SNAPSHOT.get("refresh_mode", "all"),
            "requests_made": _LIVE_SNAPSHOT.get("requests_made"),
            "stations_polled": _LIVE_SNAPSHOT.get("stations_polled"),
            "elapsed_seconds": _LIVE_SNAPSHOT.get("elapsed_seconds"),
            "total_catchments": len(_METADATA),
            "live_telemetric_count": len(live_stations),
            "severity_counts": _LIVE_SNAPSHOT.get("severity_counts", {}),
            "token": parse_jwt_expiry(_ACTIVE_TOKEN),
            "catchments": rows,
        }
    )


async def get_catchments_geojson(request: Request) -> FileResponse | JSONResponse:
    geo_path = DATA_DIR / "catchments_simplified.geojson"
    if not geo_path.exists():
        return JSONResponse({"detail": "GeoJSON not generated yet"}, status_code=404)
    return FileResponse(
        geo_path,
        media_type="application/geo+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


async def get_catchment_detail(request: Request) -> JSONResponse:
    gid = str(request.path_params.get("gauge_id", "")).strip()
    refresh_live = request.query_params.get("refresh_live", "").lower() in ("1", "true", "yes")

    meta = _METADATA.get(gid)
    if not meta:
        return JSONResponse({"detail": f"Catchment {gid} not found"}, status_code=404)

    info = _STATION_INFO.get(gid, {})
    live = _LIVE_SNAPSHOT.get("stations", {}).get(gid)

    live_refreshed = False
    if refresh_live and _ACTIVE_TOKEN and parse_jwt_expiry(_ACTIVE_TOKEN).get("valid"):
        try:
            headers = {"Authorization": f"Bearer {_ACTIVE_TOKEN}", "Accept": "application/json"}
            sem = asyncio.Semaphore(1)
            async with aiohttp.ClientSession() as session:
                items = await fetch_telemetric_batch(session, sem, [gid], headers, "DIAS_2")
            if items:
                fresh = summarize_station_series(gid, items, meta)
                if fresh:
                    live = fresh
                    _LIVE_SNAPSHOT.setdefault("stations", {})[gid] = fresh
                    live_refreshed = True
        except Exception:
            pass

    try:
        hand_pkg = await asyncio.to_thread(
            compute_catchment_hand, gid, meta["gauge_lat"], meta["gauge_lon"]
        )
    except Exception as exc:
        return JSONResponse({"detail": f"DEM/HAND computation failed: {exc}"}, status_code=502)

    return JSONResponse(
        {
            "gauge_id": gid,
            "meta": meta,
            "station_info": info,
            "live": live,
            "live_refreshed": live_refreshed,
            "hand": hand_pkg,
        }
    )


async def set_ana_token(request: Request) -> JSONResponse:
    global _ACTIVE_TOKEN
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"detail": "Invalid JSON body"}, status_code=400)

    raw_token = (body.get("token") or "").strip()
    identificador = (body.get("identificador") or "").strip()
    senha = (body.get("senha") or "").strip()

    if raw_token:
        if raw_token.lower().startswith("bearer "):
            raw_token = raw_token[7:].strip()
        _ACTIVE_TOKEN = raw_token
        return JSONResponse({"ok": True, "source": "bearer", "token": parse_jwt_expiry(_ACTIVE_TOKEN)})

    if identificador and senha:
        url = f"{ANA_BASE}/OAUth/v1"
        headers = {
            "Identificador": identificador,
            "Senha": senha,
            "Accept": "application/json",
        }
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status != 200:
                    return JSONResponse({"detail": f"ANA OAuth failed (HTTP {resp.status})"}, status_code=401)
                data = await resp.json()
                items = data.get("items") or {}
                tok = (
                    items.get("tokenautenticacao")
                    if isinstance(items, dict)
                    else (items[0].get("tokenautenticacao") if isinstance(items, list) and items else None)
                )
                if not tok:
                    return JSONResponse(
                        {"detail": "ANA OAuth response did not include tokenautenticacao"}, status_code=401
                    )
                _ACTIVE_TOKEN = str(tok).strip()
                return JSONResponse({"ok": True, "source": "oauth", "token": parse_jwt_expiry(_ACTIVE_TOKEN)})

    return JSONResponse(
        {"detail": "Provide either a Bearer token or ANA Identificador + Senha."}, status_code=400
    )


async def refresh_ana_all(request: Request) -> JSONResponse:
    global _LIVE_SNAPSHOT
    if not _ACTIVE_TOKEN:
        return JSONResponse(
            {"detail": "No ANA API token configured. Open ANA API Settings to connect."}, status_code=401
        )
    tok_info = parse_jwt_expiry(_ACTIVE_TOKEN)
    if tok_info.get("valid") is False:
        return JSONResponse(
            {"detail": "ANA API token expired. Paste a new token or sign in via OAuth."}, status_code=401
        )

    mode = request.query_params.get("mode", "telemetric").strip().lower()
    if mode not in ("live", "telemetric", "all"):
        mode = "telemetric"

    try:
        snap = await run_live_fetch(_ACTIVE_TOKEN, fetch_inventory=False, mode=mode)
        _LIVE_SNAPSHOT = snap
        return JSONResponse(
            {
                "ok": True,
                "mode": snap["refresh_mode"],
                "requests_made": snap["requests_made"],
                "stations_polled": snap["stations_polled"],
                "elapsed_seconds": snap["elapsed_seconds"],
                "fetched_at_utc": snap["fetched_at_utc"],
                "live_telemetric_count": snap["live_telemetric_count"],
                "severity_counts": snap["severity_counts"],
            }
        )
    except PermissionError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=401)
    except Exception as exc:
        return JSONResponse({"detail": f"ANA refresh failed: {exc}"}, status_code=502)


# --- Static Frontend ---
async def serve_index(request: Request) -> FileResponse:
    return FileResponse(ROOT / "index.html")


async def serve_css(request: Request) -> FileResponse:
    return FileResponse(ROOT / "style.css", media_type="text/css")


async def serve_js(request: Request) -> FileResponse:
    return FileResponse(ROOT / "script.js", media_type="application/javascript")


async def serve_i18n(request: Request) -> FileResponse:
    return FileResponse(ROOT / "i18n.js", media_type="application/javascript")


routes = [
    Route("/", serve_index, methods=["GET"]),
    Route("/style.css", serve_css, methods=["GET"]),
    Route("/i18n.js", serve_i18n, methods=["GET"]),
    Route("/script.js", serve_js, methods=["GET"]),
    Route("/api/health", health, methods=["GET"]),
    Route("/api/overview", get_overview, methods=["GET"]),
    Route("/api/catchments.geojson", get_catchments_geojson, methods=["GET"]),
    Route("/api/catchment/{gauge_id}/detail", get_catchment_detail, methods=["GET"]),
    Route("/api/ana/token", set_ana_token, methods=["POST"]),
    Route("/api/ana/refresh", refresh_ana_all, methods=["POST"]),
]

app = Starlette(debug=False, routes=routes)
