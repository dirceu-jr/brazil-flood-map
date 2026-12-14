"""
Fetch live ANA HidroWebService telemetric readings + station metadata for all 897 CAMELS-BR gauges.
Uses HidroinfoanaSerieTelemetricaAdotada/v2 in concurrent batches of 10 stations.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "public" / "data"
ANA_BASE = "https://www.ana.gov.br/hidrowebservice/EstacoesTelemetricas"
USER_AGENT = "BrazilFloodMap/0.2 (+https://igapo.tech/)"

UFS = [
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO",
    "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI",
    "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO",
]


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
    # When Q > Q_bf, excess depth above bankfull drives overbank inundation across the HAND grid.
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
        est_channel_depth_m = round(bankfull_depth * ((max(vazao_m3s, 0.01) / q_bankfull) ** 0.40), 2)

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
        # Fallback if a station reports stage (cota) but no rating-curve vazao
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
        # HAND threshold for inundation visualization:
        # Channel water depth in meters relative to stream bed (HAND=0 at thalweg)
        "hand_water_level_m": est_channel_depth_m if est_channel_depth_m is not None else round(bankfull_depth * 0.45, 2),
    }


async def fetch_uf_inventory(
    session: aiohttp.ClientSession, sem: asyncio.Semaphore, uf: str, headers: dict[str, str], camels_ids: set[str]
) -> dict[str, dict[str, Any]]:
    url = f"{ANA_BASE}/HidroInventarioEstacoes/v1"
    async with sem:
        try:
            async with session.get(url, headers=headers, params={"Unidade Federativa": uf}, timeout=aiohttp.ClientTimeout(total=35)) as resp:
                if resp.status != 200:
                    return {}
                data = await resp.json()
                out = {}
                for it in data.get("items") or []:
                    cid = str(it.get("codigoestacao") or "").strip()
                    if cid in camels_ids:
                        out[cid] = {
                            "rio_nome": (it.get("Rio_Nome") or "").strip().title(),
                            "municipio_nome": (it.get("Municipio_Nome") or "").strip().title(),
                            "uf": (it.get("UF_Estacao") or uf).strip().upper(),
                            "bacia_nome": (it.get("Bacia_Nome") or "").strip().title(),
                            "sub_bacia_nome": (it.get("Sub_Bacia_Nome") or "").strip().title(),
                            "operadora": (it.get("Operadora_Sigla") or "").strip(),
                            "telemetrica": str(it.get("Tipo_Estacao_Telemetrica") or "") == "1"
                            or bool(it.get("Data_Periodo_Telemetrica_Inicio")),
                            "operando": str(it.get("Operando") or "") == "1",
                            "altitude_ana": parse_float(it.get("Altitude")),
                            "area_ana": parse_float(it.get("Area_Drenagem")),
                        }
                return out
        except Exception as e:
            print(f"  [warn] UF {uf} inventory failed: {e}")
            return {}


async def fetch_telemetric_batch(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    codes: list[str],
    headers: dict[str, str],
    range_str: str = "DIAS_2",
) -> list[dict[str, Any]]:
    url = f"{ANA_BASE}/HidroinfoanaSerieTelemetricaAdotada/v2"
    today_brt = datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%d")
    params = {
        "Codigos_Estacoes": ",".join(codes),
        "Tipo Filtro Data": "DATA_LEITURA",
        "Data de Busca (yyyy-MM-dd)": today_brt,
        "Range Intervalo de busca": range_str,
    }
    async with sem:
        for attempt in range(2):
            try:
                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=35)) as resp:
                    if resp.status == 401:
                        raise PermissionError("ANA API returned 401 Unauthorized (token expired or invalid)")
                    if resp.status != 200:
                        return []
                    data = await resp.json()
                    return data.get("items") or []
            except PermissionError:
                raise
            except Exception:
                if attempt == 1:
                    return []
                await asyncio.sleep(0.5)
        return []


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

    # Latest non-null values (some sensors report rain every 15m and stage every 1h)
    latest_cota = next((x for x in reversed(parsed) if x["cota_m"] is not None), None)
    latest_vazao = next((x for x in reversed(parsed) if x["vazao_m3s"] is not None), None)
    latest_any = parsed[-1]

    cota_m = latest_cota["cota_m"] if latest_cota else None
    cota_cm = latest_cota["cota_cm"] if latest_cota else None
    vazao_m3s = latest_vazao["vazao_m3s"] if latest_vazao else None

    # Compute 24h and 48h rain totals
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

    # Downsample to hourly buckets for compact hydrograph display (explicit -03:00 BRT ISO-8601)
    hourly: dict[str, dict[str, Any]] = {}
    for p in parsed:
        hour_key = p["ts"][:13] + ":00"
        cur = hourly.get(hour_key)
        if cur is None:
            hourly[hour_key] = {
                "ts": f"{hour_key.replace(' ', 'T')}:00-03:00",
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
        "timestamp": f"{latest_any['ts'].replace(' ', 'T')}-03:00",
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


async def run_live_fetch(
    token: str, fetch_inventory: bool = True, mode: str = "telemetric"
) -> dict[str, Any]:
    """
    Poll live ANA telemetric readings.
    mode:
      - "live": only stations present in the previous live_snapshot.json (~264 gauges, 27 requests)
      - "telemetric" (default): active telemetric gauges + any previously-live gauges (~405 gauges, 41 requests)
      - "all": all 897 CAMELS-BR gauges (90 requests)
    """
    t_start = asyncio.get_running_loop().time()
    meta_path = DATA_DIR / "catchments_metadata.json"
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    all_ids = sorted(metadata.keys())
    camels_set = set(all_ids)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }

    snap_path = DATA_DIR / "live_snapshot.json"
    prev_live_ids: set[str] = set()
    if snap_path.exists():
        try:
            prev_live_ids = set(json.loads(snap_path.read_text(encoding="utf-8")).get("stations", {}).keys())
        except Exception:
            prev_live_ids = set()

    connector = aiohttp.TCPConnector(limit=12)
    async with aiohttp.ClientSession(connector=connector) as session:
        inv_path = DATA_DIR / "ana_station_info.json"
        if fetch_inventory or not inv_path.exists():
            print("Fetching ANA station inventory across 27 UFs...")
            sem_inv = asyncio.Semaphore(6)
            inv_tasks = [fetch_uf_inventory(session, sem_inv, uf, headers, camels_set) for uf in UFS]
            inv_results = await asyncio.gather(*inv_tasks)
            station_info: dict[str, dict[str, Any]] = {}
            for d in inv_results:
                station_info.update(d)
            inv_path.write_text(json.dumps(station_info, ensure_ascii=False), encoding="utf-8")
            print(f"Matched {len(station_info)} CAMELS-BR stations in ANA inventory.")
        else:
            station_info = json.loads(inv_path.read_text(encoding="utf-8"))

        if mode == "live" and prev_live_ids:
            target_ids = sorted(prev_live_ids & camels_set)
        elif mode == "telemetric" and station_info:
            tele_ids = {
                gid
                for gid, info in station_info.items()
                if info.get("telemetrica") and info.get("operando", True)
            }
            target_ids = sorted((tele_ids | prev_live_ids) & camels_set)
        else:
            mode = "all"
            target_ids = all_ids

        batches = [target_ids[i : i + 10] for i in range(0, len(target_ids), 10)]
        print(
            f"Querying live ANA telemetric data (mode={mode}) across {len(batches)} requests ({len(target_ids)} stations)..."
        )
        sem_tel = asyncio.Semaphore(10)
        tasks = [fetch_telemetric_batch(session, sem_tel, b, headers, "DIAS_2") for b in batches]
        batch_results = await asyncio.gather(*tasks)

    by_station: dict[str, list[dict[str, Any]]] = {}
    total_rows = 0
    for items in batch_results:
        total_rows += len(items)
        for it in items:
            cid = str(it.get("codigoestacao") or "").strip()
            if cid in metadata:
                by_station.setdefault(cid, []).append(it)

    stations_live: dict[str, dict[str, Any]] = {}
    counts = {"severe": 0, "flood": 0, "attention": 0, "normal": 0}
    for gid, rows in by_station.items():
        summary = summarize_station_series(gid, rows, metadata[gid])
        if summary:
            stations_live[gid] = summary
            counts[summary["severity"]] = counts.get(summary["severity"], 0) + 1

    elapsed = round(asyncio.get_running_loop().time() - t_start, 2)
    snapshot = {
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "refresh_mode": mode,
        "requests_made": len(batches),
        "stations_polled": len(target_ids),
        "elapsed_seconds": elapsed,
        "total_camels_catchments": len(all_ids),
        "live_telemetric_count": len(stations_live),
        "total_raw_readings": total_rows,
        "severity_counts": counts,
        "stations": stations_live,
    }

    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    print(
        f"Saved {snap_path}: {len(stations_live)} live stations in {elapsed}s ({len(batches)} reqs), counts={counts}"
    )
    return snapshot


def load_ana_token() -> str:
    """Load ANA HidroWebService JWT token from ANA_TOKEN env var or .env file."""
    env_tok = os.environ.get("ANA_TOKEN", "").strip()
    if env_tok:
        return env_tok
    env_file = ROOT / ".env"
    if env_file.exists():
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == "ANA_TOKEN":
                val = value.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1].strip()
                if val:
                    return val
    return ""


def main() -> None:
    token = load_ana_token()
    if not token:
        print("Error: set ANA_TOKEN environment variable or add ANA_TOKEN to .env", file=sys.stderr)
        sys.exit(1)

    skip_inv = "--skip-inventory" in sys.argv
    mode = "telemetric"
    for arg in sys.argv[1:]:
        if arg.startswith("--mode="):
            mode = arg.split("=", 1)[1].strip().lower()
    asyncio.run(run_live_fetch(token, fetch_inventory=not skip_inv, mode=mode))


if __name__ == "__main__":
    main()
