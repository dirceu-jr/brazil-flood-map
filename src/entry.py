"""
Cloudflare Python Worker entrypoint for Brazil Flood Map.
- HTTP API (`fetch`): Read-only flood overview & on-demand/cached DEM/HAND endpoints.
- Cron Trigger (`scheduled`): Automated ANA HidroWebService OAuth + telemetry refresh into R2.
- Static Frontend (`ASSETS`): Served directly from ./public by Cloudflare Workers Static Assets.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any
from urllib.parse import urlparse

from workers import Response, WorkerEntrypoint

from ana_client import (
    authenticate_ana,
    build_overview_payload,
    inspect_jwt_expiry,
    refresh_live_snapshot,
)
from hand_engine import get_or_compute_catchment_hand_json

R2_LIVE_SNAPSHOT_KEY = "live/snapshot.json"
R2_LIVE_OVERVIEW_KEY = "live/overview.json"
DETAIL_PATH_RE = re.compile(r"^/api/catchment/([0-9A-Za-z_-]+)/detail$")
API_CACHE_CONTROL = "public, max-age=60, stale-while-revalidate=300"
ISOLATE_LIVE_TTL_S = 60.0

# Pure-data isolate caches (never store env, request, or binding handles here).
# Static asset dicts are immutable for the lifetime of a deploy; live R2 blobs use a short TTL.
_METADATA_CACHE: dict[str, dict[str, Any]] | None = None
_STATION_INFO_CACHE: dict[str, dict[str, Any]] | None = None
_SNAPSHOT_CACHE: tuple[float, dict[str, Any], str] | None = None
_OVERVIEW_RAW_CACHE: tuple[float, str] | None = None


def _log(level: str, event: str, **fields: Any) -> None:
    """Emit structured JSON logs for Cloudflare Workers Logs."""
    print(json.dumps({"level": level, "event": event, **fields}, ensure_ascii=False))


def _raw_json_response(
    body: str, status: int = 200, cache_control: str = "no-store"
) -> Response:
    return Response(
        body,
        status=status,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": cache_control,
        },
    )


def _json_response(
    payload: dict[str, Any], status: int = 200, cache_control: str = "no-store"
) -> Response:
    return _raw_json_response(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        status=status,
        cache_control=cache_control,
    )


async def _load_asset_json(env: Any, asset_path: str) -> Any | None:
    resp = await env.ASSETS.fetch(f"https://assets.local{asset_path}")
    if resp.status != 200:
        return None
    return json.loads(await resp.text())


async def _load_r2_text(env: Any, key: str) -> str | None:
    bucket = getattr(env, "FLOOD_DATA", None)
    if bucket is None:
        return None
    try:
        obj = await bucket.get(key)
        if obj is None:
            return None
        return await obj.text()
    except Exception as exc:
        _log("warn", "r2_read_failed", key=key, error=str(exc))
        return None


async def _put_r2_json_text(bucket: Any, key: str, raw_json: str) -> None:
    """Write a pre-serialized JSON string to R2 (wrapped as a Python coroutine for asyncio.gather)."""
    await bucket.put(
        key,
        raw_json,
        httpMetadata={"contentType": "application/json; charset=utf-8"},
    )


async def _load_r2_json(env: Any, key: str) -> Any | None:
    raw = await _load_r2_text(env, key)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception as exc:
        _log("warn", "r2_json_parse_failed", key=key, error=str(exc))
        return None


async def _load_live_snapshot(
    env: Any, *, bypass_cache: bool = False
) -> tuple[dict[str, Any], str]:
    global _SNAPSHOT_CACHE
    now = time.monotonic()
    if not bypass_cache and _SNAPSHOT_CACHE is not None:
        cached_at, snap, source = _SNAPSHOT_CACHE
        if now - cached_at < ISOLATE_LIVE_TTL_S:
            return snap, source

    r2_snap = await _load_r2_json(env, R2_LIVE_SNAPSHOT_KEY)
    if isinstance(r2_snap, dict) and "stations" in r2_snap:
        _SNAPSHOT_CACHE = (now, r2_snap, "r2")
        return r2_snap, "r2"
    asset_snap = await _load_asset_json(env, "/data/live_snapshot.json")
    if isinstance(asset_snap, dict):
        _SNAPSHOT_CACHE = (now, asset_snap, "assets_seed")
        return asset_snap, "assets_seed"
    return {"stations": {}, "severity_counts": {}}, "empty"


async def _load_station_info(env: Any) -> dict[str, dict[str, Any]]:
    global _STATION_INFO_CACHE
    if _STATION_INFO_CACHE is not None:
        return _STATION_INFO_CACHE
    asset_info = await _load_asset_json(env, "/data/ana_station_info.json")
    if isinstance(asset_info, dict):
        _STATION_INFO_CACHE = asset_info
        return asset_info
    return {}


async def _load_metadata(env: Any) -> dict[str, dict[str, Any]]:
    global _METADATA_CACHE
    if _METADATA_CACHE is not None:
        return _METADATA_CACHE
    meta = await _load_asset_json(env, "/data/catchments_metadata.json")
    if isinstance(meta, dict):
        _METADATA_CACHE = meta
        return meta
    return {}


async def _load_or_build_overview_raw(env: Any) -> str:
    """Return pre-built overview JSON from isolate/R2 cache, backfilling R2 once if absent."""
    global _OVERVIEW_RAW_CACHE
    now = time.monotonic()
    if _OVERVIEW_RAW_CACHE is not None:
        cached_at, raw = _OVERVIEW_RAW_CACHE
        if now - cached_at < ISOLATE_LIVE_TTL_S:
            return raw

    r2_raw = await _load_r2_text(env, R2_LIVE_OVERVIEW_KEY)
    if r2_raw:
        r2_raw = r2_raw.strip()
        if r2_raw.startswith("{") and r2_raw.endswith("}"):
            _OVERVIEW_RAW_CACHE = (now, r2_raw)
            return r2_raw

    # Cold-deploy fallback before the next Cron run populates live/overview.json
    metadata, station_info, (snapshot, snap_source) = await asyncio.gather(
        _load_metadata(env),
        _load_station_info(env),
        _load_live_snapshot(env),
    )
    payload = build_overview_payload(metadata, station_info, snapshot)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    _OVERVIEW_RAW_CACHE = (now, raw)

    bucket = getattr(env, "FLOOD_DATA", None)
    if bucket is not None and snap_source == "r2":
        try:
            await _put_r2_json_text(bucket, R2_LIVE_OVERVIEW_KEY, raw)
        except Exception as exc:
            _log("warn", "r2_overview_backfill_failed", error=str(exc))

    return raw


class Default(WorkerEntrypoint):
    async def fetch(self, request: Any) -> Response:
        url = urlparse(request.url)
        path = url.path

        if request.method != "GET" and path.startswith("/api/"):
            return _json_response({"detail": "Method not allowed"}, status=405)

        if path == "/api/health":
            metadata, (snapshot, source) = await asyncio.gather(
                _load_metadata(self.env),
                _load_live_snapshot(self.env, bypass_cache=True),
            )
            return _json_response(
                {
                    "ok": True,
                    "catchments": len(metadata),
                    "live_stations": len(snapshot.get("stations", {})),
                    "snapshot_source": source,
                    "fetched_at_utc": snapshot.get("fetched_at_utc"),
                }
            )

        if path == "/api/overview":
            raw_overview = await _load_or_build_overview_raw(self.env)
            return _raw_json_response(raw_overview, cache_control=API_CACHE_CONTROL)

        match = DETAIL_PATH_RE.match(path)
        if match:
            gid = match.group(1)
            metadata = await _load_metadata(self.env)
            meta = metadata.get(gid)
            if not meta:
                return _json_response({"detail": f"Catchment {gid} not found"}, status=404)

            async def _lazy_load_boundary() -> Any | None:
                return await _load_asset_json(self.env, f"/data/boundaries/{gid}.json")

            try:
                station_info, (snapshot, _), hand_json = await asyncio.gather(
                    _load_station_info(self.env),
                    _load_live_snapshot(self.env),
                    get_or_compute_catchment_hand_json(
                        gauge_id=gid,
                        gauge_lat=meta["gauge_lat"],
                        gauge_lon=meta["gauge_lon"],
                        load_boundary=_lazy_load_boundary,
                        r2_bucket=getattr(self.env, "FLOOD_DATA", None),
                    ),
                )
            except FileNotFoundError as exc:
                return _json_response({"detail": str(exc)}, status=404)
            except Exception as exc:
                _log("error", "hand_compute_failed", gauge_id=gid, error=str(exc))
                return _json_response(
                    {"detail": f"DEM/HAND computation failed: {exc}"},
                    status=502,
                )

            live = snapshot.get("stations", {}).get(gid)
            envelope = json.dumps(
                {
                    "gauge_id": gid,
                    "meta": meta,
                    "station_info": station_info.get(gid, {}),
                    "live": live,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            # Splice pre-serialized HAND JSON directly to avoid parsing & re-dumping 150-400 KB
            body = f'{envelope[:-1]},"hand":{hand_json}}}'
            return _raw_json_response(body, cache_control=API_CACHE_CONTROL)

        if path.startswith("/api/"):
            return _json_response({"detail": "Not found"}, status=404)

        return await self.env.ASSETS.fetch(request)

    async def scheduled(
        self, controller: Any, env: Any = None, ctx: Any = None
    ) -> None:
        """Cron Trigger handler: authenticate with ANA OAuth and refresh live telemetry in R2."""
        global _SNAPSHOT_CACHE, _OVERVIEW_RAW_CACHE
        runtime_env = self.env if getattr(self, "env", None) is not None else env
        cron_expr = getattr(controller, "cron", "unknown")
        mode = getattr(runtime_env, "ANA_REFRESH_MODE", "telemetric") or "telemetric"
        _log("info", "ana_cron_started", cron=cron_expr, mode=mode)

        try:
            token, auth_source = await authenticate_ana(
                identificador=getattr(runtime_env, "ANA_IDENTIFICADOR", ""),
                senha=getattr(runtime_env, "ANA_SENHA", ""),
            )
            jwt_info = inspect_jwt_expiry(token)
            _log(
                "info",
                "ana_auth_ok",
                cron=cron_expr,
                auth_source=auth_source,
                is_jwt=jwt_info["is_jwt"],
                token_remaining_seconds=jwt_info["remaining_seconds"],
            )
            metadata, station_info, (prev_snapshot, _) = await asyncio.gather(
                _load_metadata(runtime_env),
                _load_station_info(runtime_env),
                _load_live_snapshot(runtime_env, bypass_cache=True),
            )

            snapshot = await refresh_live_snapshot(
                metadata=metadata,
                station_info=station_info,
                prev_snapshot=prev_snapshot,
                token=token,
                mode=mode,
            )
            overview_payload = build_overview_payload(metadata, station_info, snapshot)

            bucket = getattr(runtime_env, "FLOOD_DATA", None)
            if bucket is None:
                raise RuntimeError("Missing R2 binding FLOOD_DATA")

            snapshot_raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
            overview_raw = json.dumps(overview_payload, ensure_ascii=False, separators=(",", ":"))

            await asyncio.gather(
                _put_r2_json_text(bucket, R2_LIVE_SNAPSHOT_KEY, snapshot_raw),
                _put_r2_json_text(bucket, R2_LIVE_OVERVIEW_KEY, overview_raw),
            )
            now = time.monotonic()
            _SNAPSHOT_CACHE = (now, snapshot, "r2")
            _OVERVIEW_RAW_CACHE = (now, overview_raw)

            _log(
                "info",
                "ana_cron_completed",
                cron=cron_expr,
                mode=snapshot["refresh_mode"],
                requests_made=snapshot["requests_made"],
                stations_polled=snapshot["stations_polled"],
                failed_batches=snapshot["failed_batches"],
                retries_used=snapshot["retries_used"],
                carried_forward=snapshot["carried_forward"],
                status_counts=snapshot["status_counts"],
                live_telemetric_count=snapshot["live_telemetric_count"],
                severity_counts=snapshot["severity_counts"],
                elapsed_seconds=snapshot["elapsed_seconds"],
            )
        except Exception as exc:
            _log("error", "ana_cron_failed", cron=cron_expr, error=str(exc))
            raise
