# Brazil Flood Map

Interactive flood monitoring, 7-day forecasting, and inundation mapping web application for Brazil, deployed on **Cloudflare Python Workers + Static Assets + R2**, combining **CAMELS-BR v1.2** catchment baselines, automated **ANA HidroWebService** live telemetry, **Open-Meteo Flood API (GloFAS v4)** 7-day ensemble river forecasts, **WorldPop 2025** population exposure curves, and precomputed **30 m DEM / HAND** (Height Above Nearest Drainage) terrain modeling.

## Features

- **Nationwide Catchment Overview (897 Basins):** Browse, search (by river, municipality, state/UF, or ANA station code), and filter CAMELS-BR catchments by live flood severity (`Flooding`, `High Flow`, `Live`, `All`) or upcoming **`7d Forecast`** flood alerts (`?filter=forecast`).
- **7-Day Flood Forecasting & Nationwide Map Playback (Open-Meteo / GloFAS v4):**
  - **Map Playback Scrubber:** Step or animate (`▶`) day-by-day (`Today → +1d … +7d`) across all 897 Brazilian basins to watch forecasted flood waves propagate.
  - **Extended Hydrograph & Ensemble Spread:** Pairs 48 h observed ANA discharge and rain bars with a 7-day dashed forecast curve, shaded `min–max` ensemble band, and a **Time-to-Peak** countdown badge (`Peak today / tomorrow / in Xd`).
  - **Forecast Peak Simulator:** One-click **`7d Peak (~X.X m)`** preview moves the HAND water-level slider directly to the predicted 7-day crest to inspect forecasted flooded area and population at risk.
- **Automated ANA Telemetry & Daily GloFAS Crons:**
  - `*/30 * * * *`: Authenticates with ANA OAuth using Worker Secrets, polls active telemetric gauges (`HidroinfoanaSerieTelemetricaAdotada/v2`), and writes `live/snapshot.json` + pre-built `live/overview.json` to **Cloudflare R2**.
  - `5 9 * * *` & `10 9 * * *`: Fetches daily 7-day ensemble river discharge forecasts for all 897 catchments from **Open-Meteo Flood API (GloFAS v4)** across two staggered shards (~450 snapped river-channel coordinates each, staying safely below Open-Meteo's 600 calls/min free rate limit), merges `live/forecasts.json` in R2, and dynamically anchors forecasts to live ANA discharge when available.
- **Zero-Dependency Python Worker & Precomputed R2 HAND Grids:** All 897 catchments' 30 m DEM / HAND grids are precomputed offline (`scripts/precompute_hand.py` + `scripts/hand_engine.py`) and served directly from **Cloudflare R2** (`cache/hand/{gauge_id}_v2.json`) with exact resolution-aware **WorldPop 2025 × HAND** population exposure curves — keeping the deployed Worker pure Python stdlib (< 50 KB) with near-instant cold starts and full Free-tier compatibility.
- **Interactive Valley Cross-Section (A–A′), Hover Tooltips & Stage Simulator:** Drag endpoints **A** and **A′** on the Leaflet map to slice terrain and water depth across any valley, hover/scrub either chart for exact distance/depth or timestamp/flow/rain readouts, simulate water levels (`km²`, `%`, and estimated **WorldPop 2025** population at risk), inspect official station pages via direct **ANA HidroWeb** links, and share direct URLs (`?basin=...&level=...&filter=...`).
- **Edge Static Assets, Auto-Refresh & Bilingual UI:** Frontend assets and simplified GeoJSON are served directly from Cloudflare's edge CDN (`public/_headers`); the dashboard auto-refreshes every 5 minutes (with a 90-minute staleness indicator and unified Brasília `BRT` timestamps) and ships with a plain-language **`pt-BR` (default) / `en`** UI plus a native **Info** methodology modal.

## Project Structure

```text
brazil-flood-map/
├── wrangler.jsonc              # Cloudflare Workers config (Python runtime, Assets, R2, Cron, Observability)
├── pyproject.toml              # Python Worker config (stdlib-only runtime; workers-py dev CLI)
├── .dev.vars.example           # Local Worker secret template (ANA_IDENTIFICADOR, ANA_SENHA)
├── src/
│   ├── entry.py                # WorkerEntrypoint: HTTP API (`fetch`) + ANA & GloFAS Crons (`scheduled`)
│   ├── ana_client.py           # Async ANA OAuth + batch telemetry polling & flood classification
│   └── forecast_client.py      # Async Open-Meteo GloFAS v4 7-day forecast polling & ANA anchoring
├── public/                     # Cloudflare Workers Static Assets (served from edge)
│   ├── _headers                # Edge Cache-Control headers for static GeoJSON & icons
│   ├── index.html
│   ├── style.css
│   ├── script.js
│   ├── i18n.js
│   └── data/
│       ├── catchments_simplified.geojson
│       ├── catchments_metadata.json  # Includes exact WorldPop 2025 x HAND curves for all 897 basins
│       ├── ana_station_info.json
│       └── live_snapshot.json  # Fallback seed snapshot before first Cron run
├── scripts/
│   ├── hand_engine.py          # Offline 30 m Terrarium DEM -> D8 -> HAND engine (NumPy + Pillow)
│   ├── prepare_data.py         # Offline CAMELS-BR v1.2 + WorldPop preprocessing -> public/data/
│   ├── fetch_ana_live.py       # Optional offline CLI to refresh public/data/live_snapshot.json
│   ├── calibrate_glofas.py     # Offline 3x3 GloFAS 0.05° river-channel coordinate calibration
│   └── precompute_hand.py      # Offline HAND precomputation & Cloudflare R2 batch uploader
├── input-data/                 # (Git-ignored) Raw CAMELS-BR v1.2 + WorldPop 2025 GeoTIFF
├── cache/                      # (Git-ignored) Local boundaries, Terrarium tiles & HAND cache
├── LICENSE                     # MIT License (source code)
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

> **Local dev note:** Local Wrangler starts with an empty local R2 store. To view basin details locally, either seed a few basins into local R2 (`python3 scripts/precompute_hand.py 58040000 64380000 --upload-only --local`) or connect to your remote R2 bucket.

Open [http://localhost:8787](http://localhost:8787) in your browser.

To trigger the Cron jobs locally while `pywrangler dev --test-scheduled` is running:

```bash
# ANA live telemetry refresh (every 30 min)
curl "http://localhost:8787/cdn-cgi/local/scheduled?cron=*/30+*+*+*+*"

# Open-Meteo GloFAS 7-day forecast refresh (daily 09:05 & 09:10 UTC shards)
curl "http://localhost:8787/cdn-cgi/local/scheduled?cron=5+9+*+*+*"
curl "http://localhost:8787/cdn-cgi/local/scheduled?cron=10+9+*+*+*"
```

### 3. Provision R2 Bucket, Secrets & Deploy

```bash
# 1. Create the R2 bucket referenced in wrangler.jsonc
npx wrangler r2 bucket create brazil-flood-map-data

# 2. Configure ANA OAuth credentials as Worker Secrets (never committed to git)
npx wrangler secret put ANA_IDENTIFICADOR
npx wrangler secret put ANA_SENHA

# 3. Upload precomputed HAND JSON packages to your R2 bucket
python3 scripts/precompute_hand.py --upload-only --bucket brazil-flood-map-data

# 4. Deploy Worker + Static Assets + Cron Trigger
uv run pywrangler deploy
```

> **Workers Free Tier Compatibility:**
> - **Zero external dependencies:** The Worker uses only the Python standard library (< 50 KB bundle).
> - **Cron subrequests:** `ANA_REFRESH_MODE = "telemetric"` stays within the 50-subrequest Free tier limit.
> - **Sub-millisecond HAND reads:** Every basin detail request reads a precomputed JSON straight from R2 without on-demand DEM computation.

## API Endpoints (Read-Only)

All manual refresh and token-configuration endpoints have been removed; live ANA updates happen exclusively in the scheduled Cron handler.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Service status, catchment count, live station count, and snapshot source (`r2` / `assets_seed`) |
| `GET` | `/api/overview` | Pre-built overview of all 897 catchments sorted by live flood severity (written by Cron to R2) |
| `GET` | `/data/catchments_simplified.geojson` | Simplified 897-catchment GeoJSON served directly from Cloudflare Static Assets |
| `GET` | `/api/catchment/{gauge_id}/detail` | Catchment metadata, live 48 h telemetry, and precomputed R2 DEM/HAND package |

## Offline Data Pipelines & HAND Precomputation

### Precompute All 897 HAND Grids & Exact Population Curves (Recommended)

Precomputing HAND grids offline gives **instant basin loading** from Cloudflare R2 (zero on-demand DEM computation in the Worker) and replaces the uniform-density fallback with exact pixel-level **WorldPop 2025 × HAND** population curves (`pop_by_hand`) for all 897 catchments:

```bash
# 1. Precompute compact HAND JSON packages for all 897 basins into cache/hand/
#    (resumable: skips already-computed basins; use --live-only for live stations only)
python3 scripts/precompute_hand.py --all --workers 6

# 2. Rebuild public/data/catchments_metadata.json (computes exact WorldPop x HAND
#    population curves for every basin present in cache/hand/)
#    Requires raw CAMELS-BR v1.2 + WorldPop 2025 1 km GeoTIFF in ./input-data/
python3 scripts/prepare_data.py

# 3. Upload all precomputed HAND JSON packages to your Cloudflare R2 bucket
python3 scripts/precompute_hand.py --upload-only --bucket brazil-flood-map-data

# 4. Redeploy so the updated catchments_metadata.json is published to Static Assets
uv run pywrangler deploy
```

> **Optional local snapshot seed:** To refresh the static fallback seed (`public/data/live_snapshot.json`) locally:
> ```bash
> python3 scripts/fetch_ana_live.py --mode=telemetric
> ```

## Methodology & Caveats

- **Flood Classification:** Live ANA discharge (`vazão`) is compared against historical CAMELS-BR percentiles and Gumbel Type I return periods (`Q90`, bankfull / `Q2yr`, `Q5yr`, `Q10yr`). Overbank depth is estimated via regional hydraulic geometry scaling relative to estimated bankfull depth.
- **DEM Choice & 30 m Alternatives:** `scripts/hand_engine.py` uses **AWS Open Data Terrarium (~30 m)** RGB PNG tiles (primarily NASA SRTM C-band radar in Brazil) because they are open and unauthenticated. Because SRTM is a Digital Surface Model (DSM) with residual forest-canopy and building bias, the offline precomputation pipeline can swap in higher-accuracy bare-earth **30 m** elevation models for Brazil:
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
- **7-Day River Forecasts:** [Open-Meteo Flood API](https://open-meteo.com/en/docs/flood-api) / Copernicus [GloFAS v4](https://global-flood.emergency.copernicus.eu/) (CC BY 4.0; non-commercial free API tier)
- **Project Notes:** [INITIAL-PROMPT.md](INITIAL-PROMPT.md) · [FUTURE-WORK.md](FUTURE-WORK.md)

## License

- **Source code** (`src/`, `public/*.html|css|js`, `scripts/`): Licensed under the [MIT License](LICENSE).
- **Derived datasets** (`public/data/`): Subject to their upstream licenses and attribution requirements — **CAMELS-BR v1.2** and **WorldPop 2025** under **CC BY 4.0**, and **ANA HidroWebService** under Brazilian public open data terms.
- **Third-party APIs:** Open-Meteo's free Flood API tier is restricted to non-commercial use (the underlying Copernicus GloFAS v4 dataset is CC BY 4.0); commercial deployments should use a paid Open-Meteo plan or ingest GloFAS directly from Copernicus EWDS.
