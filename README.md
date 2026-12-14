# Brazil Flood Map

Interactive flood monitoring and inundation mapping web application for Brazil, deployed on **Cloudflare Python Workers + Static Assets**, combining **CAMELS-BR v1.2** catchment baselines, automated **ANA HidroWebService** Cron telemetry, and **30 m DEM / HAND** (Height Above Nearest Drainage) modeling.

## Features

- **Nationwide Catchment Overview (897 Basins):** Browse, search (by river, municipality, state/UF, or ANA station code), and filter CAMELS-BR catchments by live flood severity (`Severe`, `Flood`, `Attention`, `Normal`, `Offline`).
- **Automated ANA Telemetry via Cron Trigger:** A scheduled Worker (`*/30 * * * *`) authenticates automatically with ANA OAuth using Worker Secrets, polls active telemetric gauges (`HidroinfoanaSerieTelemetricaAdotada/v2`), classifies flood severity, and persists the latest snapshot to **Cloudflare R2** (`live/snapshot.json`). Manual UI refresh/token controls have been removed so credentials never touch the browser.
- **Edge Static Assets (`public/`):** Frontend files (`index.html`, `style.css`, `script.js`, `i18n.js`) and baseline CAMELS-BR GeoJSON/metadata are served directly from Cloudflare's edge CDN with zero Worker invocations.
- **Cloudflare-Ready 30 m DEM / HAND Engine:** Pure `NumPy` + `Pillow` (no `SciPy`, `GDAL`, `rasterio`, `geopandas`, or `shapely`) operating on pre-exported per-catchment GeoJSON boundaries (`public/data/boundaries/`), fetching AWS Open Data Terrarium tiles and caching both tiles and computed HAND grids in **R2**.
- **Interactive Valley Cross-Section (A–A′) & Stage Simulator:** Drag endpoints **A** and **A′** on the Leaflet map to slice terrain and water depth across any valley, drag the HAND water-level slider to simulate inundation extent (`km²`, `%`, and estimated **WorldPop 2025** population at risk), and share direct links (`?basin=...&level=...&filter=...`).
- **Live Auto-Refresh & Staleness Indicator:** Automatically polls `/api/overview` every 5 minutes while the tab is visible and surfaces an amber warning badge if the ANA snapshot is older than 90 minutes.
- **Bilingual Interface:** Built-in `pt-BR` (default) and `en` language toggle (`public/i18n.js`).

## Project Structure

```text
brazil-flood-map/
├── wrangler.jsonc              # Cloudflare Workers config (Python runtime, Assets, R2, Cron, Observability)
├── pyproject.toml              # Python Worker dependencies (numpy, pillow, workers-py)
├── .dev.vars.example           # Local Worker secret template (ANA_IDENTIFICADOR, ANA_SENHA)
├── src/
│   ├── entry.py                # WorkerEntrypoint: HTTP API (`fetch`) + ANA Cron Trigger (`scheduled`)
│   ├── ana_client.py           # Async ANA OAuth + batch telemetry polling & flood classification
│   └── hand_engine.py          # GeoJSON + 30 m Terrarium DEM -> D8 -> HAND engine with R2 caching
├── public/                     # Cloudflare Workers Static Assets (served from edge)
│   ├── index.html
│   ├── style.css
│   ├── script.js
│   ├── i18n.js
│   └── data/
│       ├── catchments_simplified.geojson
│       ├── catchments_metadata.json
│       ├── ana_station_info.json
│       ├── live_snapshot.json  # Fallback seed snapshot before first Cron run
│       └── boundaries/         # 897 crisp per-catchment GeoJSON polygons for HAND
├── scripts/
│   ├── prepare_data.py         # Offline CAMELS-BR v1.2 preprocessing -> public/data/
│   ├── fetch_ana_live.py       # Optional offline CLI to refresh public/data/live_snapshot.json
│   └── precompute_hand.py      # Optional offline HAND precomputation for R2 pre-warming
├── input-data/                 # (Git-ignored) Raw CAMELS-BR v1.2 datasets from Zenodo
├── cache/                      # (Git-ignored) Local Terrarium & HAND cache for offline scripts
├── INITIAL-PROMPT.md           # Original project prompt & architecture notes
└── FUTURE-WORK.md              # Planned improvements & roadmap ideas
```

## Cloudflare Setup & Deployment

### 1. Prerequisites

- [uv](https://docs.astral.sh/uv/) (used by Cloudflare's `pywrangler` CLI)
- Node.js (required by Wrangler under the hood)
- A Cloudflare account with **R2** enabled
- ANA API credentials (`Identificador` and `Senha`) from the [ANA API Access Portal](https://www.snirh.gov.br/hidroweb/acesso-api)

### 2. Local Development

```bash
# 1. Copy local secrets template and fill in your ANA OAuth credentials
cp .dev.vars.example .dev.vars

# 2. Run the Python Worker + Static Assets locally (with Cron test endpoint enabled)
uv run pywrangler dev --test-scheduled
```

Open [http://localhost:8787](http://localhost:8787) in your browser.

To trigger the ANA Cron job locally while `pywrangler dev --test-scheduled` is running:

```bash
curl "http://localhost:8787/cdn-cgi/local/scheduled?cron=*/30+*+*+*+*"
```

### 3. Provision R2 Bucket, Secrets & Deploy

```bash
# 1. Create the R2 bucket referenced in wrangler.jsonc
npx wrangler r2 bucket create brazil-flood-map-data

# 2. Configure ANA OAuth credentials as Worker Secrets (never committed to git)
npx wrangler secret put ANA_IDENTIFICADOR
npx wrangler secret put ANA_SENHA

# 3. Deploy Worker + Static Assets + Cron Trigger
uv run pywrangler deploy
```

> **Workers Free vs. Paid Tier Notes:**
> - **Cron subrequests:** The default `ANA_REFRESH_MODE = "telemetric"` makes ~42 outbound requests (1 OAuth + ~41 telemetry batches), fitting within even the 50-subrequest Free tier limit.
> - **DEM/HAND CPU time:** Serving cached HAND JSONs from R2 uses minimal CPU and works on any plan. On-demand HAND computation (NumPy D8 + Priority-Flood on a cache miss) benefits from a Workers Paid plan; if deploying on the Free tier, you can precompute HAND files locally with `scripts/precompute_hand.py` and upload them to R2 under `cache/hand/`.

## API Endpoints (Read-Only)

All manual refresh and token-configuration endpoints have been removed; live ANA updates happen exclusively in the scheduled Cron handler.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Service status, catchment count, live station count, and snapshot source (`r2` / `assets_seed`) |
| `GET` | `/api/overview` | Pre-built overview of all 897 catchments sorted by live flood severity (written by Cron to R2) |
| `GET` | `/data/catchments_simplified.geojson` | Simplified 897-catchment GeoJSON served directly from Cloudflare Static Assets |
| `GET` | `/api/catchment/{gauge_id}/detail` | Catchment metadata, live 48 h telemetry, and cached/computed DEM/HAND package |

## Offline Data Pipelines (Optional)

Rebuilding baseline datasets from raw [CAMELS-BR v1.2](https://zenodo.org/records/15025488) archives extracted into `./input-data/`:

```bash
# Rebuild public/data/ metadata, simplified GeoJSON, and 897 per-catchment boundaries
python3 scripts/prepare_data.py

# Optionally refresh the seed snapshot locally
python3 scripts/fetch_ana_live.py --mode=telemetric

# Optionally precompute HAND JSON packages locally (into cache/hand/) for R2 upload
python3 scripts/precompute_hand.py --live-only
```

## Methodology & Caveats

- **Flood Classification:** Live ANA discharge (`vazão`) is compared against historical CAMELS-BR percentiles and Gumbel Type I return periods (`Q90`, bankfull / `Q2yr`, `Q5yr`, `Q10yr`). Overbank depth is estimated via regional hydraulic geometry scaling relative to estimated bankfull depth.
- **DEM Choice & 30 m Alternatives:** `src/hand_engine.py` uses **AWS Open Data Terrarium (~30 m)** RGB PNG tiles (primarily NASA SRTM C-band radar in Brazil) because they are fully open, unauthenticated, and lightweight enough for on-demand Cloudflare Python Worker execution. Because SRTM is a Digital Surface Model (DSM) with residual forest-canopy and building bias, future offline HAND precomputation pipelines can swap in higher-accuracy **30 m** elevation models for Brazil:
  - **FABDEM (30 m)** (*Forest And Buildings removed Copernicus DEM*): Copernicus GLO-30 with tree canopies and buildings removed via ML — significantly improves floodplain accuracy along forested Brazilian riverbanks (open for non-commercial use).
  - **ANADEM (30 m)** (IPH/UFRGS): Open South American bare-earth DTM derived from Copernicus GLO-30, specifically calibrated for Brazilian river basins.
  - **Copernicus GLO-30 (30 m)**: Fully open, newer global radar DEM with better vertical accuracy than 2000-era SRTM (still a DSM unless vegetation-corrected via FABDEM/ANADEM).
- **HAND Limitations:** HAND assumes a uniform water surface above the nearest drainage channel across each basin and does not model levees, urban drainage, reservoirs, or hydrodynamic backwater effects.
- **Not for Emergency Decision-Making:** Exploratory hydrological visualization only. For official flood alerts in Brazil, consult **ANA**, **SGB/CPRM**, and **CEMADEN**.

## Data Sources & References

- **CAMELS-BR v1.2:** Chagas et al. ([Zenodo](https://zenodo.org/records/15025488))
- **ANA HidroWebService:** Agência Nacional de Águas e Saneamento Básico ([Swagger API](https://www.ana.gov.br/hidrowebservice/swagger-ui/index.html#/))
- **Elevation Data:** [Mapzen / AWS Open Data Terrarium Elevation Tiles](https://registry.opendata.aws/terrain-tiles/)
- **Population Data:** [WorldPop Global 2015–2030 (R2025A, Brazil 2025 1 km Constrained)](https://www.worldpop.org/)
- **Project Notes:** [INITIAL-PROMPT.md](INITIAL-PROMPT.md) · [FUTURE-WORK.md](FUTURE-WORK.md)
