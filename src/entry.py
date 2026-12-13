"""
Cloudflare Python Worker entrypoint for Brazil Flood Map.
- HTTP API (`fetch`): Read-only flood overview & on-demand/cached DEM/HAND endpoints.
- Cron Trigger (`scheduled`): Automated ANA HidroWebService OAuth + telemetry refresh into R2.
- Static Frontend (`ASSETS`): Served directly from ./public by Cloudflare Workers Static Assets.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

from workers import Response, WorkerEntrypoint

from ana_client import (
    authenticate_ana,
    build_overview_payload,
    inspect_jwt_expiry,
    refresh_live_snapshot,
)
from hand_engine import get_or_compute_catchment_hand

R2_LIVE_SNAPSHOT_KEY = "live/snapshot.json"
R2_STATION_INFO_KEY = "live/station_info.json"
DETAIL_PATH_RE = re.compile(r"^/api/catchment/([0-9A-Za-z_-]+)/detail$")


def _log(level: str, event: str, **fields: Any) -> None:
    """Emit structured JSON logs for Cloudflare Workers Logs."""
    print(json.dumps({"level": level, "event": event, **fields}, ensure_ascii=False))


def _json_response(
    payload: dict[str, Any], status: int = 200, cache_control: str = "no-store"
) -> Response:
    return Response(
        json.dumps(payload, ensure_ascii=False),
        status=status,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": cache_control,
        },
    )


async def _load_asset_json(env: Any, asset_path: str) -> Any | None:
    resp = await env.ASSETS.fetch(f"https://assets.local{asset_path}")
    if resp.status != 200:
        return None
    return json.loads(await resp.text())


async def _load_r2_json(env: Any, key: str) -> Any | None:
    bucket = getattr(env, "FLOOD_DATA", None)
    if bucket is None:
        return None
    try:
        obj = await bucket.get(key)
        if obj is None:
            return None
        return json.loads(await obj.text())
    except Exception as exc:
        _log("warn", "r2_read_failed", key=key, error=str(exc))
        return None


async def _load_live_snapshot(env: Any) -> tuple[dict[str, Any], str]:
    r2_snap = await _load_r2_json(env, R2_LIVE_SNAPSHOT_KEY)
    if isinstance(r2_snap, dict) and "stations" in r2_snap:
        return r2_snap, "r2"
    asset_snap = await _load_asset_json(env, "/data/live_snapshot.json")
    if isinstance(asset_snap, dict):
        return asset_snap, "assets_seed"
    return {"stations": {}, "severity_counts": {}}, "empty"


async def _load_station_info(env: Any) -> dict[str, dict[str, Any]]:
    r2_info = await _load_r2_json(env, R2_STATION_INFO_KEY)
    if isinstance(r2_info, dict) and r2_info:
        return r2_info
    asset_info = await _load_asset_json(env, "/data/ana_station_info.json")
    return asset_info if isinstance(asset_info, dict) else {}


async def _load_metadata(env: Any) -> dict[str, dict[str, Any]]:
    meta = await _load_asset_json(env, "/data/catchments_metadata.json")
    return meta if isinstance(meta, dict) else {}


class Default(WorkerEntrypoint):
    async def fetch(self, request: Any) -> Response:
        url = urlparse(request.url)
        path = url.path

        if request.method != "GET" and path.startswith("/api/"):
            return _json_response({"detail": "Method not allowed"}, status=405)

        if path == "/api/health":
            metadata = await _load_metadata(self.env)
            snapshot, source = await _load_live_snapshot(self.env)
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
            metadata = await _load_metadata(self.env)
            station_info = await _load_station_info(self.env)
            snapshot, _ = await _load_live_snapshot(self.env)
            payload = build_overview_payload(metadata, station_info, snapshot)
            return _json_response(payload, cache_control="public, max-age=60")

        if path == "/api/catchments.geojson":
            return await self.env.ASSETS.fetch(
                "https://assets.local/data/catchments_simplified.geojson"
            )

        match = DETAIL_PATH_RE.match(path)
        if match:
            gid = match.group(1)
            metadata = await _load_metadata(self.env)
            meta = metadata.get(gid)
            if not meta:
                return _json_response({"detail": f"Catchment {gid} not found"}, status=404)

            boundary = await _load_asset_json(self.env, f"/data/boundaries/{gid}.json")
            if not boundary:
                return _json_response(
                    {"detail": f"Boundary geometry for catchment {gid} not found"},
                    status=404,
                )

            station_info = await _load_station_info(self.env)
            snapshot, _ = await _load_live_snapshot(self.env)
            live = snapshot.get("stations", {}).get(gid)

            try:
                hand_pkg = await get_or_compute_catchment_hand(
                    gauge_id=gid,
                    gauge_lat=meta["gauge_lat"],
                    gauge_lon=meta["gauge_lon"],
                    boundary_geojson=boundary,
                    r2_bucket=getattr(self.env, "FLOOD_DATA", None),
                )
            except Exception as exc:
                _log("error", "hand_compute_failed", gauge_id=gid, error=str(exc))
                return _json_response(
                    {"detail": f"DEM/HAND computation failed: {exc}"},
                    status=502,
                )

            return _json_response(
                {
                    "gauge_id": gid,
                    "meta": meta,
                    "station_info": station_info.get(gid, {}),
                    "live": live,
                    "hand": hand_pkg,
                },
                cache_control="public, max-age=60",
            )

        if path.startswith("/api/"):
            return _json_response({"detail": "Not found"}, status=404)

        return await self.env.ASSETS.fetch(request)

    async def scheduled(
        self, controller: Any, env: Any = None, ctx: Any = None
    ) -> None:
        """Cron Trigger handler: authenticate with ANA OAuth and refresh live telemetry in R2."""
        runtime_env = self.env if getattr(self, "env", None) is not None else env
        cron_expr = getattr(controller, "cron", "unknown")
        mode = getattr(runtime_env, "ANA_REFRESH_MODE", "telemetric") or "telemetric"
        _log("info", "ana_cron_started", cron=cron_expr, mode=mode)

        try:
            token, auth_source = await authenticate_ana(
                identificador=getattr(runtime_env, "ANA_IDENTIFICADOR", ""),
                senha=getattr(runtime_env, "ANA_SENHA", ""),
                fallback_token=getattr(runtime_env, "ANA_TOKEN", ""),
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
            metadata = await _load_metadata(runtime_env)
            station_info = await _load_station_info(runtime_env)
            prev_snapshot, _ = await _load_live_snapshot(runtime_env)

            snapshot = await refresh_live_snapshot(
                metadata=metadata,
                station_info=station_info,
                prev_snapshot=prev_snapshot,
                token=token,
                mode=mode,
            )

            bucket = getattr(runtime_env, "FLOOD_DATA", None)
            if bucket is None:
                raise RuntimeError("Missing R2 binding FLOOD_DATA")

            await bucket.put(
                R2_LIVE_SNAPSHOT_KEY,
                json.dumps(snapshot, ensure_ascii=False),
                httpMetadata={"contentType": "application/json; charset=utf-8"},
            )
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
